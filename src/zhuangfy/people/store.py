"""Public fact ledger, using the transaction and scope supplied by the room owner.

Version 2 is an additive table in the profile file. Version 1 account metadata
and counters retain their layout. Read verified v1 facts in place, never import
the old regex results. No text from the surrounding discussion is stored.
"""
from __future__ import annotations

from collections import defaultdict
import sqlite3

from .recall import DAY, KINDS, RECENT_DAYS, STABLE, STABLE_DAYS, Detail, slot_for


SCHEMA = 2
MAX_SUPPORT = 8
_LEGACY = {"verified." + kind: kind for kind in ("alias", "likes", "avoids")}


def prepare(db: sqlite3.Connection, now: float) -> None:
    db.execute("CREATE TABLE IF NOT EXISTS person_evidence_v2("
               "scope TEXT NOT NULL,member TEXT NOT NULL,slot TEXT NOT NULL,"
               "kind TEXT NOT NULL,value TEXT NOT NULL,at REAL NOT NULL,expires REAL NOT NULL,"
               "source TEXT NOT NULL,token TEXT NOT NULL,"
               "PRIMARY KEY(scope,member,slot,at)) WITHOUT ROWID")
    db.execute("CREATE INDEX IF NOT EXISTS person_expiry_v2 ON person_evidence_v2(expires)")
    db.execute("DELETE FROM person_evidence_v2 WHERE expires<=?", (now,))


def _old(db, clause, args):
    for member, key, value, at in db.execute(
            "SELECT member,kind,value,at FROM facts" + clause + " AND kind LIKE 'verified.%'", args):
        if key in _LEGACY:
            yield member, _LEGACY[key], value, at


def retention(db: sqlite3.Connection, scope: str, *, long_term: bool, now: float) -> None:
    """Adjust live statements only. Never reset their timestamps or scan chat history."""
    if long_term:
        for member, kind, value, at in list(_old(db, " WHERE scope=?", (scope,))):
            key = (scope, member, slot_for(kind, value))
            existing = db.execute("SELECT 1 FROM person_evidence_v2 WHERE scope=? AND member=? AND slot=?",
                                  key).fetchone()
            if not existing:
                db.execute("INSERT INTO person_evidence_v2 VALUES(?,?,?,?,?,?,?,?,?)",
                           (*key, kind, value, at, at + STABLE_DAYS * DAY, "legacy", ""))
            db.execute("DELETE FROM facts WHERE scope=? AND member=? AND kind=? AND at=?",
                       (scope, member, "verified." + kind, at))
    ttl = (STABLE_DAYS if long_term else RECENT_DAYS) * DAY
    placeholders = ",".join("?" for _ in STABLE)
    db.execute(f"UPDATE person_evidence_v2 SET expires=at+? WHERE scope=? AND kind IN ({placeholders}) "
               "AND expires<>at+?", (ttl, scope, *sorted(STABLE), ttl))
    db.execute("DELETE FROM person_evidence_v2 WHERE scope=? AND expires<=?", (scope, now))


def load(db: sqlite3.Connection, clause: str, args: list) -> dict[str, tuple[Detail, ...]]:
    groups = defaultdict(list)
    for member, kind, value, at in _old(db, clause, args):
        groups[member, slot_for(kind, value)].append((kind, value, at, at + RECENT_DAYS*DAY, "legacy"))
    for member, slot, kind, value, at, expires, source in db.execute(
            "SELECT member,slot,kind,value,at,expires,source FROM person_evidence_v2" + clause, args):
        if kind in KINDS and slot == slot_for(kind, value):
            groups[member, slot].append((kind, value, at, expires, source))
    people = defaultdict(list)
    for (member, _), rows in groups.items():
        rows.sort(key=lambda r: r[2], reverse=True)
        kind, value, at, expires, source = rows[0]
        times = tuple(r[2] for r in rows if r[0] == kind)
        people[member].append(Detail(kind, value, at, expires, source, times))
    return {member: tuple(sorted(items, key=lambda i: i.at, reverse=True)) for member, items in people.items()}


def record(db: sqlite3.Connection, scope: str, member: str, *, kind: str, value: str,
           at: float, expires: float, token: str, source: str) -> bool:
    slot = slot_for(kind, value)
    key = (scope, member, slot)
    current = db.execute("SELECT kind,at FROM person_evidence_v2 WHERE scope=? AND member=? AND slot=? "
                         "ORDER BY at DESC LIMIT 1", key).fetchone()
    if current and at <= current[1]:
        return False
    if token and db.execute("SELECT 1 FROM person_evidence_v2 WHERE scope=? AND member=? AND slot=? "
                            "AND token=?", (*key, token)).fetchone():
        return False
    old = [(k, v, stamp) for _, k, v, stamp in _old(db, " WHERE scope=? AND member=?", key[:2])
           if slot_for(k, v) == slot]
    if any(stamp >= at for _, _, stamp in old):
        return False
    for k, v, stamp in old:
        # Retain the earlier confirmation only when it supports the same fact.
        if k == kind and (k != "alias" or v == value):
            db.execute("INSERT OR IGNORE INTO person_evidence_v2 VALUES(?,?,?,?,?,?,?,?,?)",
                       (*key, k, v, stamp, stamp + RECENT_DAYS * DAY, "legacy", ""))
        db.execute("DELETE FROM facts WHERE scope=? AND member=? AND kind=? AND at=?",
                   (scope, member, "verified." + k, stamp))
    # A changed name or reversed preference removes the previous evidence too,
    # so it cannot reappear later when today's projection expires.
    db.execute("DELETE FROM person_evidence_v2 WHERE scope=? AND member=? AND slot=? "
               "AND (kind<>? OR (kind='alias' AND value<>?))", (*key, kind, value))
    db.execute("INSERT INTO person_evidence_v2 VALUES(?,?,?,?,?,?,?,?,?)",
               (*key, kind, value, at, expires, source, token))
    db.execute("DELETE FROM person_evidence_v2 WHERE scope=? AND member=? AND slot=? AND at IN ("
               "SELECT at FROM person_evidence_v2 WHERE scope=? AND member=? AND slot=? "
               "ORDER BY at DESC LIMIT -1 OFFSET ?)", (*key, *key, MAX_SUPPORT))
    return True


def collides(db: sqlite3.Connection, scope: str, member: str, item: Detail, kind: str, value: str) -> bool:
    destination = slot_for(kind, value)
    if destination == item.slot:
        return False
    rows = load(db, " WHERE scope=? AND member=?", [scope, member]).get(member, ())
    return any(row.slot == destination for row in rows)


def forget(db: sqlite3.Connection, scope: str, member: str, item: Detail) -> bool:
    """Use the viewed revision, never a row number from the desktop table."""
    key = (scope, member)
    rows = load(db, " WHERE scope=? AND member=?", list(key)).get(member, ())
    if item not in rows:
        return False
    db.execute("DELETE FROM person_evidence_v2 WHERE scope=? AND member=? AND slot=?", (*key, item.slot))
    for _, kind, value, at in list(_old(db, " WHERE scope=? AND member=?", key)):
        if slot_for(kind, value) == item.slot:
            db.execute("DELETE FROM facts WHERE scope=? AND member=? AND kind=? AND at=?",
                       (*key, "verified." + kind, at))
    return True
