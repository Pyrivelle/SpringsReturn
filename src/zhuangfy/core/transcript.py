"""Local direct-chat transcripts. A model sees only completed user/assistant pairs."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from ..paths import Paths
from .usage import CallUsage, DailyUsage, TokenUsage
from .web import WebUse

DEFAULT_TURNS = 6
MAX_TURNS = 32
SCHEMA_VERSION = 7

_METRICS = "input_tokens,output_tokens,cached_tokens,usage_partial,cache_write_tokens,usage_calls"


def _metrics(row: tuple) -> tuple[TokenUsage, tuple[CallUsage, ...]]:
    inputs, outputs, cached, partial, written, calls = row
    return TokenUsage(inputs, outputs, cached, bool(partial), written), CallUsage.read(calls)


def _filters(room: str, source: str, query: str) -> tuple[str, tuple]:
    # Use the identical filter for the visible timeline and the whole local day.
    where, values = [], []
    if room:
        where.append("room=?")
        values.append(room)
    if source in ("qq_group", "qq_private"):
        where.append("source='qq'")
        where.append("scope='group'" if source == "qq_group" else "scope<>'group'")
    elif source:
        where.append("source=?")
        values.append(source)
    if query:
        where.append("(instr(lower(question),lower(?)) OR instr(lower(answer),lower(?)))")
        values.extend((query, query))
    return " AND ".join(where) or "1", tuple(values)


def direct_root() -> Path:
    paths = Paths.current()
    if paths.environment.get("ZHUANGFY_DATA_DIR", "").strip():
        return paths.data_root / "direct"
    return paths.project_data_root / "direct"


def check_turns(n: int) -> int:
    if type(n) is not int or not 0 <= n <= MAX_TURNS:
        raise ValueError(f"上下文轮数应在 0 到 {MAX_TURNS} 之间")
    return n


def room_key(*parts: object) -> str:
    """Channel addresses are bound by the entry point, never parsed from message text."""
    return sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Room:
    id: str
    title: str
    updated: float


@dataclass(frozen=True, slots=True)
class Turn:
    id: str
    room: str
    source: str
    text: str = field(repr=False)
    answer: str = field(repr=False)
    state: str
    created: float
    model: str
    confirmed: int
    total: int
    image: bytes | None = field(default=None, repr=False)
    copy_state: str = ""
    skill: str = ""
    scope: str = "private"
    usage: TokenUsage = TokenUsage()
    web: WebUse = WebUse()
    calls: tuple[CallUsage, ...] = ()

    @classmethod
    def from_row(cls, row: tuple) -> "Turn":
        usage, calls = _metrics(row[15:])
        return cls(*row[:9], len(json.loads(row[9])), *row[10:14], usage=usage,
                   web=WebUse.read(row[14]), calls=calls)


@dataclass(frozen=True, slots=True)
class PendingParts:
    turn: str
    parts: tuple[str, ...] = field(repr=False)
    confirmed: int


class Transcript:
    """A single database per local profile. No timeline, embeddings or memory service."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.on_clear = None  # Optional local derivatives, deleted in this same transaction.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if not 0 <= version <= SCHEMA_VERSION:
                raise ValueError("无法打开更新版本的直聊数据库")
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                                "AND name NOT LIKE 'sqlite_%'")}
            expected = {"turns", "rooms", "options"}
            if version >= 2:
                expected.add("received")
            if version >= 3:
                expected.add("copies")
            if (version and tables != expected) or (not version and tables):
                raise ValueError("资料库格式不符，未写入任何内容")
            if version == SCHEMA_VERSION:
                return
            columns = {r[1] for r in db.execute("PRAGMA table_info(turns)")}
            additions = ""
            if columns:
                if "skill" not in columns:
                    additions += "ALTER TABLE turns ADD COLUMN skill TEXT NOT NULL DEFAULT '';"
                if "scope" not in columns:
                    additions += "ALTER TABLE turns ADD COLUMN scope TEXT NOT NULL DEFAULT 'private';"
                for column in ("input_tokens", "output_tokens", "cached_tokens", "cache_write_tokens"):
                    if column not in columns:
                        additions += f"ALTER TABLE turns ADD COLUMN {column} INTEGER;"
                if "usage_partial" not in columns:
                    additions += "ALTER TABLE turns ADD COLUMN usage_partial INTEGER NOT NULL DEFAULT 0;"
                if "web_receipt" not in columns:
                    additions += "ALTER TABLE turns ADD COLUMN web_receipt TEXT NOT NULL DEFAULT '';"
                if "usage_calls" not in columns:
                    additions += "ALTER TABLE turns ADD COLUMN usage_calls TEXT NOT NULL DEFAULT '';"
            db.executescript("BEGIN IMMEDIATE;" + additions + """
                CREATE TABLE IF NOT EXISTS rooms (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, updated REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS turns (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    id TEXT UNIQUE NOT NULL, room TEXT NOT NULL,
                    source TEXT NOT NULL, origin TEXT UNIQUE,
                    question TEXT NOT NULL, answer TEXT NOT NULL DEFAULT '',
                    created REAL NOT NULL, model TEXT NOT NULL DEFAULT '',
                    state TEXT NOT NULL DEFAULT 'working' CHECK(state IN
                        ('working','failed','sending','uncertain','delivered','cancelled')),
                    parts TEXT NOT NULL DEFAULT '[]', confirmed INTEGER NOT NULL DEFAULT 0,
                    photo BLOB, skill TEXT NOT NULL DEFAULT '',
                    scope TEXT NOT NULL DEFAULT 'private',
                    input_tokens INTEGER, output_tokens INTEGER, cached_tokens INTEGER,
                    usage_partial INTEGER NOT NULL DEFAULT 0, web_receipt TEXT NOT NULL DEFAULT '',
                    cache_write_tokens INTEGER, usage_calls TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS room_order ON turns(room,seq);
                CREATE INDEX IF NOT EXISTS turn_date ON turns(created);
                CREATE TABLE IF NOT EXISTS options (name TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS received (origin TEXT PRIMARY KEY);
                INSERT OR IGNORE INTO received SELECT origin FROM turns WHERE origin IS NOT NULL;
                CREATE TABLE IF NOT EXISTS copies (
                    turn_id TEXT PRIMARY KEY,
                    state TEXT NOT NULL CHECK(state IN ('sending','delivered','uncertain'))
                );
                PRAGMA user_version=7;
                COMMIT;
            """)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=3)
        try:
            with db:
                yield db
        finally:
            db.close()

    def recover(self) -> None:
        """Only the single active application may recover interrupted work."""
        with self._db() as db:
            db.execute("UPDATE turns SET state='cancelled' WHERE state='working'")
            db.execute("UPDATE turns SET state='uncertain' WHERE state='sending'")
            db.execute("UPDATE copies SET state='uncertain' WHERE state='sending'")

    def options(self) -> dict:
        with self._db() as db:
            return {k: json.loads(v) for k, v in db.execute("SELECT name,value FROM options")}

    def save_options(self, **values) -> None:
        if "turns" in values:
            check_turns(values["turns"])
        with self._db() as db:
            db.executemany("INSERT OR REPLACE INTO options(name,value) VALUES (?,?)",
                           [(k, json.dumps(v, ensure_ascii=False)) for k, v in values.items()])

    def rooms(self) -> list[Room]:
        with self._db() as db:
            return [Room(*row) for row in db.execute(
                "SELECT id,title,updated FROM rooms ORDER BY updated DESC")]

    def create_local(self) -> str:
        room = "local-" + uuid4().hex
        with self._db() as db:
            db.execute("INSERT INTO rooms VALUES (?,?,?)", (room, "新对话", time.time()))
        return room

    def is_local(self, room: str) -> bool:
        with self._db() as db:
            return db.execute("SELECT 1 FROM rooms WHERE id=?", (room,)).fetchone() is not None

    def clear(self, room: str, *, remove_local: bool = False) -> None:
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM turns WHERE room=? AND state IN ('working','sending')",
                          (room,)).fetchone():
                raise RuntimeError("当前对话仍在处理中")
            if db.execute("SELECT 1 FROM copies JOIN turns ON id=turn_id "
                          "WHERE room=? AND copies.state='sending'", (room,)).fetchone():
                raise RuntimeError("当前会话正在同步")
            if self.on_clear is not None:
                self.on_clear(db, room)
            db.execute("DELETE FROM copies WHERE turn_id IN (SELECT id FROM turns WHERE room=?)",
                       (room,))
            db.execute("DELETE FROM turns WHERE room=?", (room,))
            if remove_local:
                db.execute("DELETE FROM rooms WHERE id=?", (room,))

    def begin(self, turn: str, room: str, source: str, text: str, *,
              origin: str | None = None, image: bytes | None = None,
              scope: str = "private") -> bool:
        """Deduplicate by authenticated transport and message ID, including across restarts."""
        if not text.strip() or len(text.encode("utf-8")) > 15_000:
            raise ValueError("消息为空或过长")
        if image is not None and (type(image) is not bytes or len(image) > 2_500_000):
            raise ValueError("图片过大")
        now = time.time()
        with self._db() as db:
            if origin and not self._claim(db, origin):
                return False
            row = db.execute(
                "INSERT INTO turns (id,room,source,origin,question,created,photo,scope) VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(origin) DO NOTHING", (turn, room, source, origin, text, now, image, scope))
            if row.rowcount != 1:
                return False
            db.execute("UPDATE rooms SET updated=?,title=CASE WHEN title='新对话' "
                       "THEN ? ELSE title END WHERE id=?",
                       (now, " ".join(text.split())[:26], room))
            return True

    @staticmethod
    def _claim(db, origin: str) -> bool:
        # Keep only a digest for replay protection, even if chat contents are cleared.
        return db.execute("INSERT OR IGNORE INTO received VALUES (?)", (origin,)).rowcount == 1

    def claim_command(self, origin: str) -> bool:
        with self._db() as db:
            return self._claim(db, origin)

    def received(self, origin: str) -> bool:
        with self._db() as db:
            return db.execute("SELECT 1 FROM received WHERE origin=?", (origin,)).fetchone() is not None

    def last_qq(self, room: str) -> tuple[str, str, bytes | None] | None:
        with self._db() as db:
            return db.execute("SELECT state,question,photo FROM turns WHERE room=? AND source='qq' "
                              "ORDER BY seq DESC LIMIT 1", (room,)).fetchone()

    def page(self, room: str, *, limit: int = 60, offset: int = 0) -> list[Turn]:
        with self._db() as db:
            rows = db.execute(
                "SELECT id,room,source,question,answer,turns.state,created,model,confirmed,parts,photo,"
                f"COALESCE(copies.state,''),skill,scope,web_receipt,{_METRICS} "
                "FROM turns LEFT JOIN copies ON turn_id=id "
                "WHERE room=? ORDER BY seq DESC LIMIT ? OFFSET ?",
                (room, limit, offset)).fetchall()
        return [Turn.from_row(row) for row in reversed(rows)]

    def record_usage(self, turn: str, usage: TokenUsage, calls: tuple[CallUsage, ...] = ()) -> None:
        """Save counts once generation ends, independently of subsequent delivery."""
        if not usage.reported and not calls:
            return
        with self._db() as db:
            db.execute("UPDATE turns SET input_tokens=?,output_tokens=?,cached_tokens=?,usage_partial=?,"
                       "cache_write_tokens=?,usage_calls=? "
                       "WHERE id=? AND state='working'",
                       (usage.input_tokens, usage.output_tokens, usage.cached_tokens, usage.partial,
                        usage.cache_write_tokens, CallUsage.dump(calls), turn))

    def record_web(self, turn: str, receipt: WebUse) -> None:
        """Keep public source metadata on the same private turn, including on clear."""
        if not receipt.label:
            return
        with self._db() as db:
            db.execute("UPDATE turns SET web_receipt=? WHERE id=? AND state='working' AND scope='private' "
                       "AND source IN ('desktop','qq')", (receipt.dump(), turn))

    def record_skill(self, turn: str, marker: str) -> None:
        """Store the document ID only. The reference never becomes conversation history."""
        with self._db() as db:
            db.execute("UPDATE turns SET skill=? WHERE id=? AND state='working'", (marker, turn))

    def stream(self, *, room: str = "", source: str = "", query: str = "",
               limit: int = 60) -> list[Turn]:
        """Read-only desktop timeline. Does not load attachment bytes or change routing."""
        where, params = _filters(room, source, query)
        with self._db() as db:
            rows = db.execute(
                "SELECT id,room,source,question,answer,turns.state,created,model,confirmed,parts,NULL,"
                f"COALESCE(copies.state,''),skill,scope,web_receipt,{_METRICS} "
                "FROM turns LEFT JOIN copies ON turn_id=id "
                f"WHERE {where} ORDER BY seq DESC LIMIT ?", (*params, limit)).fetchall()
        return [Turn.from_row(row) for row in rows]

    def daily_usage(self, day: date | None = None, *, room: str = "", source: str = "",
                    query: str = "") -> DailyUsage:
        """All matching turns started on a local calendar day, regardless of delivery or pagination."""
        midnight = datetime.combine(day or date.today(), datetime.min.time())
        end = midnight + timedelta(days=1)
        where, params = _filters(room, source, query)
        report = DailyUsage()
        with self._db() as db:
            for row in db.execute(f"SELECT {_METRICS} FROM turns WHERE created>=? AND created<? AND {where}",
                                  (midnight.timestamp(), end.timestamp(), *params)):
                report.add_turn(*_metrics(row))
        return report

    def begin_copy(self, turn: str, primary: str, limit: int) -> str | None:
        """One explicit text copy to the owner, independent of original desktop delivery."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT question,answer FROM turns WHERE id=? AND room=? AND "
                             "state='delivered' AND source IN ('desktop','voice')",
                             (turn, primary)).fetchone()
            if not row:
                return None
            body = f"桌面提问\n{row[0]}\n\n回复\n{row[1]}"
            if len(body) > limit:
                raise ValueError("本轮内容超过 QQ 单条上限")
            result = db.execute("INSERT OR IGNORE INTO copies VALUES (?, 'sending')", (turn,))
            return body if result.rowcount == 1 else None

    def finish_copy(self, turn: str, confirmed: bool):
        with self._db() as db:
            db.execute("UPDATE copies SET state=? WHERE turn_id=? AND state='sending'",
                       ("delivered" if confirmed else "uncertain", turn))

    def recent(self, room: str, turns: int) -> list[dict[str, str]]:
        count = check_turns(turns)
        if not count:
            return []
        with self._db() as db:
            # The owner can read shared-group answers in the transcript. Do not replay
            # them to unverified rooms/providers after a disconnect, exit or erasure.
            rows = db.execute("SELECT question,answer FROM turns WHERE room=? AND state='delivered' AND question<>'' "
                              "AND scope<>'private_shared_v1' "
                              "ORDER BY seq DESC LIMIT ?", (room, count)).fetchall()
        return [{"role": role, "content": text} for pair in reversed(rows)
                for role, text in zip(("user", "assistant"), pair)]

    def pending_input(self, turn: str, room: str, source: str) -> tuple[str, bytes | None]:
        with self._db() as db:
            row = db.execute("SELECT question,photo FROM turns WHERE id=? AND room=? "
                             "AND source=? AND state='working'", (turn, room, source)).fetchone()
        if not row:
            raise KeyError("unknown turn")
        return row

    def settle(self, turn: str, *, accepted: bool, text: str, model: str | None = None,
               earlier_topic: bool = False) -> bool:
        """Desktop commits after display. A QQ reply also needs all segment receipts."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT state,parts,confirmed,source FROM turns WHERE id=?",
                             (turn,)).fetchone()
            if not row or row[0] not in ("working", "sending"):
                return False
            state, raw, confirmed, source = row
            parts = json.loads(raw)
            if source == "qq" and not (state == "sending" and parts and confirmed == len(parts)):
                accepted = False
            if accepted:
                answer = "\n".join(parts) if parts else text
                if not answer.strip():
                    raise ValueError("不能确认空回复")
                # A remark about an earlier public topic is not a pairing with
                # the speaker who happened to trigger this observation. Never
                # persist a different speaker's text to manufacture such a pair.
                db.execute("UPDATE turns SET state='delivered',answer=?,model=COALESCE(?,model),parts='[]',"
                           "question=CASE WHEN ? AND source='qq' AND scope='group' THEN '' ELSE question END,"
                           "confirmed=0 WHERE id=?", (answer, model, earlier_topic, turn))
            else:
                db.execute("UPDATE turns SET state=?,model=COALESCE(?,model) WHERE id=?",
                           ("uncertain" if state == "sending" else "failed", model, turn))
            return accepted

    def quiet_group(self, turn: str, model: str = "") -> None:
        """Retain usage and replay protection, never make listening a delivered pair."""
        with self._db() as db:
            db.execute("UPDATE turns SET state='cancelled',question='',model=? "
                       "WHERE id=? AND source='qq' AND scope='group' AND state='working'", (model, turn))

    def fail(self, turn: str, *, cancelled: bool = False) -> None:
        with self._db() as db:
            db.execute("UPDATE turns SET state=CASE WHEN state='sending' THEN 'uncertain' ELSE ? END "
                       "WHERE id=? AND state IN ('working','sending')",
                       ("cancelled" if cancelled else "failed", turn))

    def prepare_qq(self, turn: str, parts: tuple[str, ...]) -> None:
        if not 1 <= len(parts) <= 3 or not all(p.strip() for p in parts):
            raise ValueError("invalid reply segments")
        with self._db() as db:
            row = db.execute("UPDATE turns SET state='sending',parts=? WHERE id=? "
                             "AND state='working' AND source='qq'", (json.dumps(parts), turn))
            if row.rowcount != 1:
                raise ValueError("unexpected delivery")

    def ack_part(self, turn: str, index: int) -> None:
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT parts,confirmed FROM turns WHERE id=? AND state='sending'",
                                 (turn,)).fetchone()
            if not current or current[1] != index:
                raise ValueError("out of order receipt")
            parts = json.loads(current[0])
            if not 0 <= index < len(parts):
                raise ValueError("invalid segment")
            db.execute("UPDATE turns SET confirmed=?,answer=? WHERE id=?",
                       (index + 1, "\n".join(parts[:index+1]), turn))

    def resume_qq(self, room: str, *, discard: bool = False) -> PendingParts | None:
        """Only resume the latest unresolved message for this exact QQ conversation."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id,state,parts,confirmed FROM turns WHERE room=? AND source='qq' "
                             "ORDER BY seq DESC LIMIT 1", (room,)).fetchone()
            if not row or row[1] != "uncertain":
                return None
            if discard:
                db.execute("UPDATE turns SET state='cancelled',parts='[]' WHERE id=?", (row[0],))
                return None
            db.execute("UPDATE turns SET state='sending' WHERE id=?", (row[0],))
            return PendingParts(row[0], tuple(json.loads(row[2])), row[3])
