"""Local decisions, including batches that never reach a model. No source or model text."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import sqlite3
import time

from ..core.group import LISTENING_REASONS

TRIGGERS = {"chat": "普通讨论", "at": "明确 @", "name": "提及名字", "quote": "引用本人",
            "follow": "继续聊", "watch": "关注话题", "revisit": "静默重看"}
ACTIONS = {"": "", "reply": "接话", "watch": "继续听", "stop": "旁听结束", "wait": "等补充",
           "sticker": "仅发表情包"}
RESULTS = {"sample": "未抽中", "resample": "未抽中，安排重看", "cooldown": "间隔保护",
           "view_cap": "查看额度已用完", "quota": "发言额度已用完", "stale": "讨论已变化或过时",
           "invalid": "决策格式无效", "draft": "正文无效或重复", "deadline": "剩余时间不足",
           "withdrawn": "发送前撤下", "uncertain": "未收到完整回执", "delivered": "确认送达",
           "quiet": "已查看，未发言", "failed": "本轮未完成", "cancelled": "中断",
           "unavailable": "表情包已不可用"}
TTL = 7 * 86400
MAX_ROWS = 2000


@dataclass(slots=True)
class Record:
    cue: str
    result: str = "failed"
    action: str = ""
    merged: int = 1
    direct: int = 0
    context: int = 0
    members: int = 0
    profiles: int = 0
    photo: int = 0
    planner: int = 0
    writer: int = 0
    target: int = 0
    quoted: int = 0
    remaining: int = 0
    waiting: int = 0
    topics: int = 0
    jargon: int = 0
    sticker: int = 0
    learned: int = 0
    pending: int = 0
    elapsed: int = 0
    position: int = 0
    photo_row: int = 0
    reason: str = ""
    focus: tuple[int, ...] = ()

    def __post_init__(self):
        if isinstance(self.focus, list):
            self.focus = tuple(self.focus)

    def validate(self):
        if self.cue not in TRIGGERS or self.result not in RESULTS or self.action not in ACTIONS:
            raise ValueError("unknown decision")
        if self.reason != "" and self.reason not in LISTENING_REASONS:
            raise ValueError("invalid feedback")
        if (type(self.focus) is not tuple or len(self.focus) > 3
                or any(type(i) is not int or not 1 <= i <= 31 for i in self.focus)):
            raise ValueError("invalid focus")
        for key, value in asdict(self).items():
            if key not in ("cue", "result", "action", "reason", "focus") and (
                    type(value) is not int or not 0 <= value <= 10000000):
                raise ValueError("invalid counter")
        if (self.context > 30 or max(self.position, self.photo_row, *self.focus) > self.context + 1
                or (self.reason or self.focus) and self.action not in ("wait", "stop", "watch")):
            raise ValueError("unexpected snapshot info")

    def feedback(self) -> str:
        if self.result != "quiet":
            return RESULTS[self.result]
        if self.action == "watch":
            result = "继续听，有新消息再看" if self.remaining else "想继续听，本次关注已结束"
        elif self.action == "wait":
            result = (f"等补充，计划 {self.waiting} 秒后重看一次" if self.waiting
                      else "想等对方补充，本轮未安排重看")
        elif self.action == "stop":
            result = "这轮不接话，结束关注"
        else:
            return "本轮未发言，未记录具体决策"
        return result + " · " + LISTENING_REASONS.get(self.reason, "模型未提供具体原因")

    def describe(self, *, compact=False) -> str:
        parts = [TRIGGERS[self.cue], "直接呼叫" if self.direct else "自然参与", f"合并 {self.merged} 条"]
        if self.position:
            parts.extend((f"共 {self.context + 1} 条", f"触发 #{self.position}", f"群友 {self.members} 人"))
        elif self.members:
            parts.extend((f"前文 {self.context} 条", f"群友 {self.members} 人"))
        if self.focus:
            parts.append("关注 " + "、".join(f"#{i}" for i in self.focus))
        for count, name in ((self.profiles, "画像"), (self.topics, "话题"), (self.jargon, "群内梗"),
                            (self.photo, "附图")):
            if count:
                parts.append(f"附图 #{self.photo_row}" if name == "附图" and self.photo_row else f"{name} {count}")
        if self.planner and not compact:
            parts.append("Planner " + (ACTIONS[self.action] or "未取得有效决策"))
        if self.action in ("reply", "sticker"):
            parts.append(f"接第 {self.target} 条" if self.target else "接整个话题")
        if self.writer:
            parts.append("调用 Replyer")
        if self.sticker:
            parts.append("表情包")
        if self.quoted:
            parts.append("引用")
        if not compact:
            parts.append(self.feedback())
        if self.remaining:
            parts.append(f"关注剩余 {self.remaining} 批")
        if self.learned:
            parts.append(f"本群记忆更新 {self.learned} 项")
        if self.pending:
            parts.append("表情包待审核")
        if self.elapsed:
            parts.append(f"{self.elapsed / 1000:.1f} 秒")
        return " · ".join(parts)


class Journal:
    def __init__(self, transcript: Path):
        self.path = transcript.with_name("qq-decisions.sqlite3")

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=.25)
        try:
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS decisions_v1("
                           "id INTEGER PRIMARY KEY, stamp REAL, scope TEXT, turn TEXT, metrics TEXT)")
                db.execute("CREATE INDEX IF NOT EXISTS by_turn ON decisions_v1(turn)")
                yield db
        finally:
            db.close()

    def save(self, scope: str, turn: str, record: Record):
        record.validate()
        if not re.fullmatch(r"[a-f0-9]{64}", scope) or turn and not re.fullmatch(r"[a-f0-9]{32}", turn):
            raise ValueError("invalid local identifier")
        now = time.time()
        with self._db() as db:
            db.execute("INSERT INTO decisions_v1(stamp,scope,turn,metrics) VALUES(?,?,?,?)",
                       (now, scope, turn, json.dumps(asdict(record), separators=(",", ":"))))
            db.execute("DELETE FROM decisions_v1 WHERE stamp<=? OR id<=(SELECT max(id) FROM decisions_v1)-?",
                       (now - TTL, MAX_ROWS))

    def read(self, turns: list[str] | None = None):
        if not self.path.exists() or turns == []:
            return []
        ids = set(turns) if turns is not None else None
        out = []
        with self._db() as db:
            where = "stamp>?"
            args = [time.time() - TTL]
            if ids and len(ids) <= 800:
                where += " AND turn IN (" + ",".join("?" for _ in ids) + ")"
                args.extend(ids)
            rows = db.execute("SELECT stamp,scope,turn,metrics FROM decisions_v1 WHERE " + where + " ORDER BY id DESC",
                              args)
            for stamp, scope, turn, raw in rows:
                if ids is not None and turn not in ids:
                    continue
                try:
                    record = Record(**json.loads(raw))
                    record.validate()
                except (ValueError, TypeError, RecursionError):
                    continue
                out.append((stamp, scope, turn, record))
            if ids is None:
                db.execute("DELETE FROM decisions_v1 WHERE stamp<=?", (time.time() - TTL,))
        return out

    def clear(self):
        if self.path.exists():
            with self._db() as db:
                db.execute("DELETE FROM decisions_v1")
