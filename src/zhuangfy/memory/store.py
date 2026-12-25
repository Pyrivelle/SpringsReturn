"""One local memory ledger per transcript, with independent per-room consent.

Only accepted text pairs are sources.  The ledger stores pointers to pairs, not a
second conversation history. No component relies on an account number in text.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4

from ..core.text import sensitive
from . import followup

KINDS = {"fact": "事实", "preference": "偏好", "episode": "共同经历", "habit": "交流习惯",
         "decision": "决定", "topic": "进行中的话题", "experience": "庄方宜的经历"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS policy(
    room TEXT PRIMARY KEY, enabled INTEGER NOT NULL, remote INTEGER NOT NULL,
    start_seq INTEGER NOT NULL, remote_seq INTEGER NOT NULL, revision INTEGER NOT NULL,
    requested INTEGER NOT NULL DEFAULT 0, last_run REAL NOT NULL DEFAULT 0,
    result TEXT NOT NULL DEFAULT '', retry REAL NOT NULL DEFAULT 0,
    calls INTEGER NOT NULL DEFAULT 0, tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0, last_model TEXT NOT NULL DEFAULT '',
    failures INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS notes(
    id TEXT PRIMARY KEY, room TEXT NOT NULL, kind TEXT NOT NULL,
    body TEXT NOT NULL, cues TEXT NOT NULL, slot TEXT NOT NULL,
    origin TEXT NOT NULL, state TEXT NOT NULL, created REAL NOT NULL,
    expires REAL NOT NULL DEFAULT 0, sources TEXT NOT NULL, prior TEXT NOT NULL DEFAULT '',
    legacy_key TEXT UNIQUE, edited INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS active_by_owner ON notes(room, state, created);
CREATE INDEX IF NOT EXISTS note_slot ON notes(room, slot, state);
CREATE TABLE IF NOT EXISTS pairs(
    room TEXT NOT NULL, seq INTEGER NOT NULL, turn TEXT NOT NULL,
    state TEXT NOT NULL, PRIMARY KEY(room,seq)
);
CREATE INDEX IF NOT EXISTS pair_state ON pairs(room,state,seq);
CREATE TABLE IF NOT EXISTS traces(
    room TEXT NOT NULL, turn TEXT PRIMARY KEY, injected INTEGER NOT NULL DEFAULT 0,
    searched INTEGER NOT NULL DEFAULT 0, hits INTEGER NOT NULL DEFAULT 0,
    elapsed_ms INTEGER NOT NULL DEFAULT 0, method TEXT NOT NULL DEFAULT ''
);
PRAGMA user_version=1;
"""

_REMEMBER = re.compile(r"^(?:麻烦|请)?(?:你)?(?:帮我)?(?:请)?(?:记住|记一下|记下)[，,：:、\s]*(.{2,240})$")
_NAME = re.compile(r"^(?:以后|今后|从现在起|现在|请|你|都|请你|改为|改)+[，, ]*(?:就|改)?叫我[「“]?([^。，,！!？?\n」”]{1,24})[」”]?[。！!]*$")


def sidecar(transcript: Path) -> Path:
    return Path(transcript).with_suffix(".memory.sqlite3")


def explicit(text: str) -> tuple[str, str] | None:
    text = text.strip()
    if sensitive(text) or "?" in text or "？" in text or text.startswith(("假设", "如果")):
        return None
    match = _REMEMBER.fullmatch(text)
    content = match[1].strip() if match else text
    if content.startswith(("假设", "如果", "假如")):
        return None
    if _NAME.fullmatch(content):
        return "preference", "称呼"
    return ("fact", "") if match and content else None


@dataclass(frozen=True, slots=True, repr=False)
class Note:
    id: str
    kind: str
    body: str
    cues: str
    slot: str
    origin: str
    state: str
    created: float
    expires: float
    sources: tuple[int, ...]
    edited: bool

    @classmethod
    def read(cls, row: sqlite3.Row):
        return cls(*(row[k] for k in ("id", "kind", "body", "cues", "slot", "origin",
                                       "state", "created", "expires")),
                   tuple(json.loads(row["sources"])), bool(row["edited"]))

    @property
    def active(self) -> bool:
        return self.state == "active" and (not self.expires or self.expires > time.time())


@dataclass(frozen=True, slots=True, repr=False)
class Pair:
    seq: int
    question: str
    answer: str
    created: float


@dataclass(frozen=True, slots=True)
class Policy:
    enabled: bool = False
    remote: bool = False
    revision: int = 0
    pending: int = 0
    requested: bool = False
    last_run: float = 0
    result: str = ""
    retry: float = 0
    calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    last_model: str = field(default="", repr=False)
    failures: int = 0


def clear_attached(db: sqlite3.Connection, room: str, path: Path) -> None:
    """Called in the same local SQLite transaction as deleting source messages."""
    db.execute("ATTACH DATABASE ? AS memories", (str(path),))
    if followup.exists(db, "memories."):
        db.execute("DELETE FROM memories.followup_v1 WHERE room=?", (room,))
    for table in ("pairs", "traces"):
        db.execute(f"DELETE FROM memories.{table} WHERE room=?", (room,))
    db.execute("DELETE FROM memories.notes WHERE room=? AND origin!='legacy'", (room,))
    db.execute("UPDATE memories.policy SET revision=revision+1,requested=0,retry=0,failures=0,"
               "result='' WHERE room=?", (room,))


class Book:
    def __init__(self, transcript: Path, room: str):
        self.chat = Path(transcript).resolve()
        self.path = sidecar(self.chat)
        self.room = room

    @contextmanager
    def connect(self, *, write=False, sources=False):
        with_path = self.path.as_uri() + ("?mode=rw" if write else "?mode=ro")
        db = sqlite3.connect(with_path, uri=True, timeout=1.5)
        db.row_factory = sqlite3.Row
        try:
            if db.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise ValueError("不兼容的记忆数据库")
            if sources:
                db.execute("ATTACH DATABASE ? AS chat", (self.chat.as_uri()+"?mode=ro",))
            if write:
                db.execute("PRAGMA secure_delete=ON")
                db.execute("BEGIN IMMEDIATE")
            else:
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
            with db:
                yield db
        finally:
            db.close()

    def initialize(self):
        if not self.chat.is_file() or self.path.is_symlink():
            raise ValueError("没有可用的主会话资料库")
        db = sqlite3.connect(self.path)
        try:
            ver = db.execute("PRAGMA user_version").fetchone()[0]
            if ver == 0 and not db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
                db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nCOMMIT;")
            elif ver != 1 or not db.execute("SELECT 1 FROM sqlite_master WHERE name='policy'").fetchone():
                raise ValueError("不兼容的记忆数据库")
        finally:
            db.close()

    def configure(self, *, enabled: bool, remote: bool) -> None:
        """New consent starts strictly after the latest *created* turn, including drafts."""
        if type(enabled) is not bool or type(remote) is not bool or remote and not enabled:
            raise ValueError("记忆设置无效")
        self.initialize()
        with self.connect(write=True, sources=True) as db:
            prev = db.execute("SELECT * FROM policy WHERE room=?", (self.room,)).fetchone()
            seq = db.execute("SELECT COALESCE(MAX(seq),0) FROM chat.turns").fetchone()[0]
            if prev and (prev["enabled"], prev["remote"]) == (enabled, remote):
                return
            local_start = prev["start_seq"] if prev and prev["enabled"] and enabled else seq
            db.execute("""INSERT INTO policy(room,enabled,remote,start_seq,remote_seq,revision)
                       VALUES (?,?,?,?,?,1) ON CONFLICT(room) DO UPDATE SET
                       enabled=excluded.enabled,remote=excluded.remote,start_seq=excluded.start_seq,
                       remote_seq=excluded.remote_seq,revision=revision+1,requested=0,retry=0,failures=0,result=''""",
                       (self.room, enabled, remote, local_start, seq))
            db.execute("UPDATE pairs SET state='local' WHERE room=? AND state='pending'", (self.room,))
            if not remote and followup.exists(db):
                db.execute("DELETE FROM followup_v1 WHERE room=?", (self.room,))

    def policy(self) -> Policy:
        if not self.path.is_file():
            return Policy()
        with self.connect() as db:
            p = db.execute("SELECT * FROM policy WHERE room=?", (self.room,)).fetchone()
            if not p:
                return Policy()
            n = db.execute("SELECT COUNT(*) FROM pairs WHERE room=? AND state='pending'",
                           (self.room,)).fetchone()[0]
            return Policy(bool(p["enabled"]), bool(p["remote"]), p["revision"], n,
                          bool(p["requested"]), p["last_run"], p["result"], p["retry"],
                          p["calls"], p["tokens_in"], p["tokens_out"], p["last_model"], p["failures"])

    def request(self):
        with self.connect(write=True) as db:
            db.execute("UPDATE policy SET requested=1,retry=0,failures=0 WHERE room=? AND enabled=1 AND remote=1",
                       (self.room,))

    def collect(self) -> int:
        """Pick up whole pairs, including QQ deliveries acknowledged after a retry."""
        # The common idle poll should take no write locks. Always re-check inside the transaction.
        with self.connect(sources=True) as db:
            if not db.execute("""SELECT 1 FROM policy p JOIN chat.turns t ON p.room=t.room
                WHERE p.room=? AND p.enabled AND t.seq>p.start_seq AND t.state='delivered'
                AND t.scope='private' AND t.photo IS NULL AND t.source IN ('desktop','qq','voice')
                AND NOT EXISTS (SELECT 1 FROM pairs x WHERE x.room=t.room AND x.seq=t.seq)
                LIMIT 1""", (self.room,)).fetchone():
                return 0
        with self.connect(write=True, sources=True) as db:
            p = db.execute("SELECT * FROM policy WHERE room=? AND enabled=1", (self.room,)).fetchone()
            if not p:
                return 0
            rows = db.execute("""SELECT t.seq,t.id,t.question,t.answer,t.created
                FROM chat.turns t LEFT JOIN pairs x ON x.room=t.room AND x.seq=t.seq
                WHERE t.room=? AND t.seq>? AND t.state='delivered' AND t.scope='private'
                AND t.source IN ('desktop','qq','voice') AND t.photo IS NULL AND x.seq IS NULL
                ORDER BY t.seq LIMIT 100""", (self.room, p["start_seq"])).fetchall()
            for seq, turn, q, a, created in rows:
                if sensitive(q) or sensitive(a):
                    state = "blocked"
                else:
                    state = "pending" if p["remote"] and seq > p["remote_seq"] else "local"
                    if item := explicit(q):
                        kind, slot = item
                        # The entire user statement, never an assistant rewrite.
                        self.insert(db, kind=kind, body=q, slot=slot, origin="explicit",
                                    cues="称呼 名字 叫法" if slot else "", sources=(seq,), created=created)
                db.execute("INSERT INTO pairs VALUES (?,?,?,?)", (self.room, seq, turn, state))
            return len(rows)

    def insert(self, db, *, kind, body, origin, created, cues="", slot="", sources=(),
               state="active", expires=0, prior="", legacy_key=None) -> str:
        if not body.strip() or kind not in KINDS:
            raise ValueError("无效记忆")
        if state == "active" and slot:
            old = db.execute("SELECT id,created FROM notes WHERE room=? AND slot=? AND state='active' "
                             "ORDER BY created DESC LIMIT 1", (self.room, slot)).fetchone()
            if old:
                if old["created"] > created:
                    return ""
                prior = old["id"]
        if prior:
            if not db.execute("UPDATE notes SET state='superseded' WHERE room=? AND id=? AND state='active'",
                              (self.room, prior)).rowcount:
                return ""
        note_id = uuid4().hex
        db.execute("""INSERT INTO notes(id,room,kind,body,cues,slot,origin,state,created,expires,
                   sources,prior,legacy_key) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (note_id, self.room, kind, body.strip(), cues, slot, origin, state, created,
                    expires, json.dumps(list(sources)), prior, legacy_key))
        return note_id

    def notes(self, *, review=False) -> list[Note]:
        if not self.path.exists():
            return []
        with self.connect() as db:
            return self._notes(db, review)

    def _notes(self, db, review=False) -> list[Note]:
        where = "state IN ('active','pending')" if review else (
            "state='active' AND (expires=0 OR expires>?) AND EXISTS"
            "(SELECT 1 FROM policy WHERE room=notes.room AND enabled=1)")
        params = (self.room,) if review else (self.room, time.time())
        return [Note.read(row) for row in db.execute(
            f"SELECT * FROM notes WHERE room=? AND {where} ORDER BY created DESC,rowid DESC", params)]

    def review(self, note_id: str, action: str, value: str = ""):
        """Local UI only. A discarded legacy key is kept without text for idempotent import."""
        with self.connect(write=True) as db:
            row = db.execute("SELECT * FROM notes WHERE room=? AND id=? AND state IN ('active','pending')",
                             (self.room, note_id)).fetchone()
            if row is None:
                raise ValueError("记忆已发生变化，请刷新")
            if action == "approve" and row["state"] == "pending":
                db.execute("UPDATE notes SET state='active' WHERE id=?", (note_id,))
            elif action == "finish" and row["kind"] == "topic" and row["state"] == "active":
                db.execute("UPDATE notes SET state='superseded' WHERE room=? AND id=?", (self.room, note_id))
            elif action in ("edit", "forget"):
                # Never resurrect a removed or corrected fact from its raw source.
                source_ids = set(json.loads(row["sources"]))
                prior = row["prior"]
                while prior:
                    old = db.execute("SELECT sources,prior FROM notes WHERE id=? AND room=?",
                                     (prior, self.room)).fetchone()
                    if not old:
                        break
                    source_ids.update(json.loads(old[0]))
                    db.execute("UPDATE notes SET body='',cues='',slot='',sources='[]',state='forgotten' "
                               "WHERE id=?", (prior,))
                    prior = old[1]
                db.executemany("UPDATE pairs SET state='blocked' WHERE room=? AND seq=?",
                               [(self.room, seq) for seq in source_ids])
                if source_ids:
                    # A second automatic summary of the same evidence cannot bring a
                    # correction or deletion back into the model's context.
                    db.execute("""UPDATE notes SET state='forgotten',body='',cues='',slot='',sources='[]'
                        WHERE room=? AND id!=? AND origin='dream' AND edited=0 AND EXISTS
                        (SELECT 1 FROM json_each(notes.sources) WHERE value IN
                            (SELECT value FROM json_each(?)))""",
                               (self.room, note_id, json.dumps(list(source_ids))))
                if action == "forget":
                    db.execute("UPDATE notes SET state='forgotten',body='',cues='',slot='',sources='[]' "
                               "WHERE id=?", (note_id,))
                else:
                    value = value.strip()
                    if not value or len(value) > 400 or sensitive(value):
                        raise ValueError("请输入不含敏感凭据的简短记忆，最多 400 字")
                    db.execute("UPDATE notes SET body=?,cues='',edited=1,expires=0,sources='[]' WHERE id=?",
                               (value, note_id))
            else:
                raise ValueError("这条记忆当前不能执行此操作")
            followup.prune(db, self.room)
            db.execute("UPDATE policy SET revision=revision+1 WHERE room=?", (self.room,))

    def history(self, *, limit=250, pending_only=False, sources=(), related_only=False) -> list[Pair]:
        """Read text lazily via exact pair handles. Never read photos, pre-consent or blocked turns."""
        with self.connect(sources=True) as db:
            condition = ("p.state='pending' AND cfg.remote=1 AND p.seq>cfg.remote_seq" if pending_only else
                         "p.state='done' AND cfg.remote=1 AND p.seq>cfg.remote_seq" if related_only else
                         "p.state IN ('pending','done','local')")
            args = [self.room]
            if not sources and not pending_only:
                condition += """ AND p.seq NOT IN (SELECT s.value FROM notes n, json_each(n.sources) s
                    WHERE n.room=? AND (n.state='superseded' OR (n.expires>0 AND n.expires<=?)))"""
                args.extend((self.room, time.time()))
            if sources:
                condition += " AND p.seq IN (SELECT value FROM json_each(?))"
                args.append(json.dumps(list(sources)))
            order = "ASC" if pending_only else "DESC"
            return [Pair(*r) for r in db.execute(f"""SELECT t.seq,t.question,t.answer,t.created
                FROM pairs p JOIN chat.turns t ON t.seq=p.seq AND t.id=p.turn AND t.room=p.room
                JOIN policy cfg ON cfg.room=p.room WHERE p.room=? AND cfg.enabled=1 AND
                t.state='delivered' AND t.scope='private' AND t.photo IS NULL
                AND t.source IN ('desktop','qq','voice') AND {condition}
                ORDER BY p.seq {order} LIMIT ?""", [*args, limit])]

    def trace(self, turn: str, count: int, elapsed: int, method: str, *, tool=False):
        with self.connect(write=True) as db:
            db.execute("INSERT OR IGNORE INTO traces(room,turn) VALUES (?,?)", (self.room, turn))
            if tool:
                db.execute("UPDATE traces SET searched=searched+1,hits=hits+?,elapsed_ms=elapsed_ms+? "
                           "WHERE room=? AND turn=?", (count, elapsed, self.room, turn))
            else:
                db.execute("UPDATE traces SET injected=?,elapsed_ms=?,method=? WHERE room=? AND turn=?",
                           (count, elapsed, method, self.room, turn))

    def traces(self, turns: list[str]):
        if not turns or not self.path.is_file():
            return {}
        with self.connect() as db:
            marks = ",".join("?" for _ in turns)
            result = {r["turn"]: dict(r) for r in db.execute(
                f"SELECT * FROM traces WHERE room=? AND turn IN ({marks})", [self.room, *turns])}
            if followup.exists(db):
                for (key,) in db.execute(f"SELECT turn FROM followup_v1 WHERE room=? AND turn IN ({marks})",
                                         [self.room, *turns]):
                    if key in result:
                        result[key]["followup"] = True
            return result
