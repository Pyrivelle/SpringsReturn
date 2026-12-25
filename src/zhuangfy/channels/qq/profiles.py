"""Per-bot/per-group public notes. No raw conversation, account IDs or media."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
import sqlite3
import time
from typing import Iterable

from ...core.transcript import room_key
from ...community import store as community_store
from ...core.embeddings import LocalEncoder
from ...people import store as people_store
from ...people.recall import (DAY, EXTRA_KINDS, KINDS, MAX_PROFILES, RECENT_DAYS, STABLE,
                              STABLE_DAYS, Detail, reference)
from .onebot import Incoming
from .profile_evidence import PublicMoment, VerifiedFact, valid_correction

DAYS = RECENT_DAYS
TTL = DAYS * DAY
SCHEMA = 1


def statements(msg: Incoming) -> dict[str, str]:
    """Transport metadata only. Never turn a substring of a message into a fact."""
    return {k: v for k, v in (("nick", msg.nickname), ("card", msg.card)) if v}


def group_key(bot: int, gid: int) -> str:
    return room_key("qq-public-room", bot, gid)


def member_key(bot: int, gid: int, uid: int) -> str:
    return room_key("qq-public-member", bot, gid, uid)


@dataclass(frozen=True, slots=True, repr=False)
class Interaction:
    scope: str
    member: str
    at: float
    facts: dict[str, str]
    outgoing: bool = False

    @classmethod
    def received(cls, bot: int, msg: Incoming) -> Interaction:
        if not msg.group_id or msg.kind != "group" or not bot or bot == msg.user_id:
            raise ValueError("invalid group actor")
        return cls(group_key(bot, msg.group_id), member_key(bot, msg.group_id, msg.user_id),
                   msg.received_at, statements(msg))

    @classmethod
    def answered(cls, bot: int, gid: int, uid: int) -> Interaction:
        return cls(group_key(bot, gid), member_key(bot, gid, uid), time.time(), {}, True)


@dataclass(frozen=True, slots=True, repr=False)
class Profile:
    member: str
    facts: dict[str, str]
    seen: float
    messages: int
    replies: int
    sources: dict[str, float] = field(default_factory=dict)
    details: tuple[Detail, ...] = ()

    def for_model(self, topic: str | None = None, *, extended: bool = True, focus: bool = True,
                  encoder=None) -> dict:
        allowed = self.details if extended else tuple(d for d in self.details if d.kind not in EXTRA_KINDS)
        info = reference(allowed, topic, focus=focus, encoder=encoder if extended else None)
        if self.replies:
            info["近期接过对方的话"] = self.replies
        return info


@dataclass(frozen=True, slots=True, repr=False)
class MomentDetail(Detail):
    token: str

    @property
    def label(self):
        return "参与话题"


class GroupProfiles:
    """A separate, versioned file beside the desktop transcript, including for isolated tests."""

    def __init__(self, transcript: Path):
        self.path = transcript.with_name("qq-group-profiles.sqlite3")
        self._encoder = LocalEncoder()

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=2)
        try:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if not version:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
                    raise ValueError("unknown group profile format")
                db.execute("CREATE TABLE facts(scope TEXT,member TEXT,kind TEXT,value TEXT,at REAL,"
                           "PRIMARY KEY(scope,member,kind))")
                db.execute("CREATE TABLE activity(scope TEXT,member TEXT,hour INTEGER,messages INTEGER,"
                           "replies INTEGER,seen REAL,PRIMARY KEY(scope,member,hour))")
                db.execute("CREATE INDEX fact_expiry ON facts(at)")
                db.execute("CREATE INDEX activity_expiry ON activity(hour)")
                db.execute(f"PRAGMA user_version={SCHEMA}")
            elif version != SCHEMA:
                raise ValueError("unsupported group profile version")
            now = time.time()
            people_store.prepare(db, now)
            community_store.purge(db, now)
            # Optional, versioned side table. Existing v1 profiles need no backfill.
            db.execute("CREATE TABLE IF NOT EXISTS public_moments_v1("
                       "scope TEXT, member TEXT, token TEXT, at REAL, topic TEXT, point TEXT,"
                       "PRIMARY KEY(scope,member,token))")
            cutoff = now - TTL
            db.execute("DELETE FROM public_moments_v1 WHERE at<=?", (cutoff,))
            db.execute("DELETE FROM facts WHERE at<=?", (cutoff,))
            db.execute("DELETE FROM activity WHERE hour<=?", (cutoff,))
            yield db
            db.commit()
        finally:
            db.close()

    def purge(self):
        if self.path.is_file():
            with self._db():
                pass

    def community_db(self):
        """Keep group material and erasure of its sources inside one SQLite transaction."""
        return self._db()

    def configure(self, bot: int, groups: dict[int, frozenset[str]]) -> None:
        if not self.path.is_file():
            return
        with self._db() as db:
            for gid, features in groups.items():
                if "profiles" in features:
                    people_store.retention(db, group_key(bot, gid), long_term="profile_180d" in features,
                                           now=time.time())

    def add(self, entries: Iterable[Interaction]):
        with self._db() as db:
            for item in entries:
                scope, member, at = item.scope, item.member, item.at
                if at <= time.time() - TTL:
                    continue
                if not item.outgoing:
                    # Clearing a member removes this boundary too. A late model result
                    # cannot recreate the old profile after a subsequent interaction.
                    db.execute("INSERT OR IGNORE INTO facts VALUES(?,?,'since','',?)", (scope, member, at))
                for key, value in item.facts.items():
                    if key not in ("nick", "card"):
                        continue
                    db.execute("INSERT INTO facts VALUES(?,?,?,?,?) ON CONFLICT(scope,member,kind) DO UPDATE "
                               "SET value=excluded.value, at=excluded.at WHERE excluded.at>=facts.at",
                               (scope, member, key, value[:48], at))
                db.execute("INSERT INTO activity VALUES(?,?,?,?,?,?) ON CONFLICT(scope,member,hour) DO UPDATE "
                           "SET messages=messages+excluded.messages,replies=replies+excluded.replies,"
                           "seen=max(seen,excluded.seen)",
                           (scope, member, int(at // 3600) * 3600, int(not item.outgoing), int(item.outgoing), at))

    def apply(self, bot: int, gid: int, facts: Iterable[VerifiedFact], *,
              features: frozenset[str] = frozenset({"names", "profiles", "planner"})) -> int:
        """Update only the field supported by the message. Never count it twice."""
        if not {"names", "profiles", "planner"} <= features:
            return 0
        scope = group_key(bot, gid)
        written = 0
        with self._db() as db:
            now = time.time()
            for fact in facts:
                if fact.kind in EXTRA_KINDS and "profile_topics" not in features:
                    continue
                member = member_key(bot, gid, fact.uid)
                at = fact.at
                if fact.kind not in KINDS or not fact.value or not now - TTL < at <= now or not db.execute(
                        "SELECT 1 FROM facts WHERE scope=? AND member=? AND kind='since' AND at<=?",
                        (scope, member, at)).fetchone():
                    continue
                days = STABLE_DAYS if fact.kind in STABLE and "profile_180d" in features else RECENT_DAYS
                source = "exchange" if fact.kind == "interaction" else "context" if fact.contextual else "direct"
                written += people_store.record(
                    db, scope, member, kind=fact.kind, value=fact.value, at=at, expires=at + days * DAY,
                    token=room_key(scope, member, fact.token) if fact.token else "",
                    source=source)
        return written

    def current(self, bot: int, gid: int, sources: tuple[tuple[int, float], ...]) -> bool:
        """A pre-clear bubble in the socket ring may not start a new background review."""
        if not self.path.is_file() or not sources:
            return False
        with self._db() as db:
            return all(db.execute("SELECT 1 FROM facts WHERE scope=? AND member=? AND kind='since' AND at<=?",
                                  (group_key(bot, gid), member_key(bot, gid, uid), at)).fetchone()
                       for uid, at in sources)

    def remember(self, bot: int, gid: int, moment: PublicMoment, features: frozenset[str]) -> bool:
        if not {"names", "profiles", "planner", "profile_topics", "shared_public"} <= features:
            return False
        scope, member = group_key(bot, gid), member_key(bot, gid, moment.uid)
        now = time.time()
        if (not now - TTL < moment.at <= now or not 2 <= len(moment.topic) <= 18 or len(moment.point) > 14
                or not valid_correction(moment.topic) or (moment.point and not valid_correction(moment.point))):
            return False
        with self._db() as db:
            saved = db.execute("INSERT OR IGNORE INTO public_moments_v1 "
                               "SELECT scope, member, ?, ?, ?, ? FROM facts "
                               "WHERE scope=? AND member=? AND kind='since' AND at<=?",
                               (room_key(scope, member, moment.token), moment.at, moment.topic, moment.point,
                                scope, member, moment.at)).rowcount
            return saved == 1

    def moments(self, scope: str) -> list[tuple]:
        if not self.path.is_file():
            return []
        with self._db() as db:
            return db.execute("SELECT member,at,topic,point FROM public_moments_v1 WHERE scope=? "
                              "ORDER BY at DESC LIMIT 256", (scope,)).fetchall()

    def inspect(self, scope: str) -> list[Profile]:
        """The desktop can inspect or remove public moments. They never become group-side person facts."""
        people = self.list(scope)
        if not self.path.is_file():
            return people
        with self._db() as db:
            moments = {}
            for member, token, at, topic, point in db.execute(
                    "SELECT member,token,at,topic,point FROM public_moments_v1 WHERE scope=?", (scope,)):
                body = topic + (" · 小庄回应「" + point + "」" if point else "")
                moments.setdefault(member, []).append(
                    MomentDetail("moment", body, at, at + TTL, "public", (at,), token))
        return [replace(p, details=tuple(sorted((*p.details, *moments.get(p.member, ())),
                                                 key=lambda d: -d.at))) for p in people]

    def list(self, scope: str, members: Iterable[str] | None = None) -> list[Profile]:
        if not self.path.is_file():
            return []
        keys = tuple(members) if members is not None else None
        if keys == ():
            return []
        clause = " WHERE scope=?"
        args = [scope]
        if keys:
            clause += " AND member IN (" + ",".join("?" for _ in keys) + ")"
            args.extend(keys)
        names = {}
        with self._db() as db:
            for key, kind, value in db.execute("SELECT member,kind,value FROM facts" + clause
                                               + " AND kind IN ('nick','card')", args):
                names.setdefault(key, {})[kind] = value
            evidence = people_store.load(db, clause, args)
            rows = db.execute("SELECT member,MAX(seen),SUM(messages),SUM(replies) FROM activity" + clause
                              + " GROUP BY member ORDER BY MAX(seen) DESC", args).fetchall()
        activity = {key: (seen, count, replies) for key, seen, count, replies in rows}
        people = []
        for key in activity.keys() | evidence.keys():
            details = evidence.get(key, ())
            values = names.get(key, {})
            sources = {}
            for item in details:
                values.setdefault(item.kind, item.value)
                sources.setdefault(item.kind, item.at)
            seen, count, replies = activity.get(key, (0., 0, 0))
            people.append(Profile(key, values, max(seen, details[0].at if details else 0.),
                                  count, replies, sources, details))
        return sorted(people, key=lambda p: (-p.seen, p.member))

    def recall(self, bot: int, gid: int, members: Iterable[int], topic: str | None = None, *,
               extended: bool = False) -> dict[int, dict]:
        ids = {member_key(bot, gid, uid): uid for uid in members}
        profiles = {p.member: p for p in self.list(group_key(bot, gid), ids)}
        found, counts = {}, {}
        for index, (key, uid) in enumerate(ids.items()):
            if key not in profiles:
                continue
            info = profiles[key].for_model(topic, extended=extended, focus=index == 0, encoder=self._encoder)
            if not info:
                continue
            # Do not spend all three places on counters when another participant
            # has an actual match. Keep the focus first within each category.
            target = counts if info.keys() == {"近期接过对方的话"} else found
            target[uid] = info
            if len(found) == MAX_PROFILES:
                break
        return dict(list((found | counts).items())[:MAX_PROFILES])

    def revise(self, scope: str, member: str, item: Detail, correction: tuple[str, str] | None = None) -> bool:
        """Forget one fact or replace a preference without extending its lifetime."""
        if not self.path.is_file():
            return False
        with self._db() as db:
            if isinstance(item, MomentDetail):
                if correction:
                    raise ValueError("cannot edit public moments")
                return db.execute("DELETE FROM public_moments_v1 WHERE scope=? AND member=? AND token=? AND at=?",
                                  (scope, member, item.token, item.at)).rowcount == 1
            if correction is not None:
                kind, value = correction
                if (item.kind not in ("likes", "avoids") or kind not in ("likes", "avoids")
                        or not valid_correction(value)):
                    raise ValueError("invalid preference")
                if people_store.collides(db, scope, member, item, kind, value):
                    return False
            if not people_store.forget(db, scope, member, item):
                return False
            db.execute("DELETE FROM public_moments_v1 WHERE scope=? AND member=? AND at=?",
                       (scope, member, item.at))
            if correction is not None:
                if not people_store.record(db, scope, member, kind=kind, value=value, at=item.at,
                                            expires=item.expires, token="", source="local"):
                    raise ValueError("preference changed")
            # Invalidate observations that started before this correction.
            db.execute("UPDATE facts SET at=MAX(?,at) WHERE scope=? AND member=? AND kind='since'",
                       (time.time(), scope, member))
            return True

    def clear(self, scope: str, member: str | None = None):
        if not self.path.is_file():
            return
        with self._db() as db:
            clause, args = ("scope=? AND member=?", (scope, member)) if member else ("scope=?", (scope,))
            db.execute("DELETE FROM facts WHERE " + clause, args)
            db.execute("DELETE FROM activity WHERE " + clause, args)
            db.execute("DELETE FROM person_evidence_v2 WHERE " + clause, args)
            db.execute("DELETE FROM public_moments_v1 WHERE " + clause, args)
            community_store.erase_sources(db, scope, member)
