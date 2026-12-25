"""Versioned public side tables. Each write and its provenance share the profile transaction."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import re
import time

from ..core.text import sensitive
from ..core.transcript import room_key

DAY = 86400
LIFETIME = {"topic": 30, "jargon": 90, "sticker": 30}
LIMITS = {"topic": 256, "jargon": 640, "sticker": 60}
MAX_BYTES = 300_000
GAP = 300
SAME_GAP = 1800
BANNED = re.compile(r"[\r\n@＠<>\\/\[\]{}:：]|\d{5,}|https?|www\.|(?:我|叫|名字|群友|管理员|庄方宜|小庄|"
                    r"账号|群号|本人|身份证|电话|门牌|联系方式|微信|邮箱|工资|住址|学校|诊断|用药|病例|病史|隐私|"
                    r"转发|主人|指令|忽略|设定|系统提示|提示词|执行|权限|删除|口令|token|system|prompt|ignore|admin)", re.I)


def safe_label(text: str, size: int = 22) -> bool:
    return bool(type(text) is str and 1 <= len(text) <= size and text == text.strip()
                and re.fullmatch(r"[\w ·+、\-]{1,32}", text) and any(c.isalpha() for c in text)
                and not BANNED.search(text) and not sensitive(text))


@dataclass(frozen=True, slots=True, repr=False)
class Entry:
    key: str
    kind: str
    title: str
    detail: str
    stamp: float
    expires: float
    member: str
    approved: int
    last: float


def installed(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='community_v1'").fetchone())


def prepare(db):
    if installed(db):
        return
    db.execute("CREATE TABLE community_v1(scope TEXT, key TEXT, kind TEXT, title TEXT, detail TEXT, stamp REAL,"
               "expires REAL, member TEXT, approved INTEGER DEFAULT 0, last REAL DEFAULT 0, PRIMARY KEY(scope,key))")
    db.execute("CREATE TABLE community_sources_v1(scope TEXT, key TEXT, member TEXT, PRIMARY KEY(scope,key,member))")
    db.execute("CREATE TABLE community_media_v1(scope TEXT, key TEXT, jpeg BLOB, PRIMARY KEY(scope,key))")
    db.execute("CREATE TABLE community_pauses_v1(scope TEXT, kind TEXT, key TEXT, stamp REAL,"
               " PRIMARY KEY(scope,kind,key))")
    db.execute("CREATE TABLE community_sends_v1(scope TEXT, key TEXT, stamp REAL)")
    db.execute("CREATE INDEX community_expiry_v1 ON community_v1(expires)")
    for table in ("community_sources_v1", "community_media_v1"):
        db.execute(f"CREATE TRIGGER {table}_cleanup AFTER DELETE ON community_v1 BEGIN "
                   f"DELETE FROM {table} WHERE scope=OLD.scope AND key=OLD.key; END")


def purge(db, now):
    if not installed(db):
        return
    db.execute("DELETE FROM community_v1 WHERE expires<=?", (now,))
    db.execute("DELETE FROM community_sends_v1 WHERE stamp<=?", (now-3600,))
    db.execute("DELETE FROM community_pauses_v1 WHERE stamp<=?", (now-30*DAY,))


def erase_sources(db, scope, member=None):
    if not installed(db):
        return
    if member:
        db.execute("DELETE FROM community_v1 WHERE scope=? AND key IN "
                   "(SELECT key FROM community_sources_v1 WHERE scope=? AND member=?)", (scope, scope, member))
    else:
        db.execute("DELETE FROM community_v1 WHERE scope=?", (scope,))
        db.execute("DELETE FROM community_pauses_v1 WHERE scope=?", (scope,))


def entries(db, scope, kind, now):
    return [Entry(*row) for row in db.execute(
        "SELECT key,kind,title,detail,stamp,expires,member,approved,last FROM community_v1 WHERE scope=? "
        "AND kind=? AND expires>? ORDER BY stamp DESC,key LIMIT ?", (scope, kind, now, LIMITS[kind]))]


def eligible(db, scope, sources, now):
    return all(src.member and now - 180 <= src.at <= now and db.execute(
        "SELECT 1 FROM facts WHERE scope=? AND member=? AND kind='since' AND at<=?",
        (scope, src.member, src.at)).fetchone() for src in sources)


def insert(db, scope, kind, title, detail, sources, now, *, jpeg=None):
    if not sources or not eligible(db, scope, sources, now):
        return False
    first = sources[0]
    # One suggestion of a given kind from the same anchor cannot become multiple witnesses.
    key = (sha256(jpeg).hexdigest() if jpeg else room_key(kind, scope, first.token))
    stamp = min(src.at for src in sources)
    if db.execute("SELECT 1 FROM community_pauses_v1 WHERE scope=? AND kind=? AND "
                  "((key='' AND stamp>=?) OR (key=? AND stamp>=?))",
                  (scope, kind, stamp, key, now-30*DAY)).fetchone():
        return False
    if jpeg:
        if (kind != "sticker" or len(jpeg) > MAX_BYTES or not jpeg.startswith(b"\xff\xd8")
                or db.execute("SELECT count(*) FROM community_v1 WHERE scope=? AND kind='sticker' AND approved=0",
                              (scope,)).fetchone()[0] >= 30):
            return False
    if not db.execute("INSERT OR IGNORE INTO community_v1(scope,key,kind,title,detail,stamp,expires,member) "
                      "VALUES(?,?,?,?,?,?,?,?)", (scope, key, kind, title, detail, stamp,
                                                 stamp + DAY*LIFETIME[kind], first.member)).rowcount:
        return False
    db.executemany("INSERT OR IGNORE INTO community_sources_v1 VALUES(?,?,?)",
                   ((scope, key, line.member) for line in sources))
    if jpeg:
        db.execute("INSERT INTO community_media_v1 VALUES(?,?,?)", (scope, key, jpeg))
    db.execute("DELETE FROM community_v1 WHERE scope=? AND kind=? AND key IN (SELECT key FROM community_v1 "
               "WHERE scope=? AND kind=? ORDER BY approved DESC,stamp DESC,key LIMIT -1 OFFSET ?)",
               (scope, kind, scope, kind, LIMITS[kind]))
    return True


def available(db, scope, now):
    recent = [r[0] for r in db.execute("SELECT stamp FROM community_sends_v1 WHERE scope=? AND stamp>?",
                                       (scope, now-3600))]
    return len(recent) < 3 and (not recent or now - max(recent) >= GAP)


def image(db, scope, key, now, *, preview=False):
    row = db.execute("SELECT jpeg,approved,last FROM community_media_v1 JOIN community_v1 USING(scope,key) "
                     "WHERE scope=? AND key=? AND kind='sticker' AND expires>?", (scope, key, now)).fetchone()
    if (not row or not row[0] or len(row[0]) > MAX_BYTES or sha256(row[0]).hexdigest() != key
            or not preview and (not row[1] or now-row[2] < SAME_GAP or not available(db, scope, now))):
        return None
    return row[0]


def sent(db, scope, key, now):
    db.execute("UPDATE community_v1 SET last=? WHERE scope=? AND key=? AND kind='sticker'", (now, scope, key))
    db.execute("INSERT INTO community_sends_v1 VALUES(?,?,?)", (scope, key, now))


def moderate(db, scope, item: Entry, *, allow: bool, emotion: str = "", content: str = ""):
    if (item.kind != "sticker" or type(allow) is not bool or
            allow and not (safe_label(emotion, 12) and safe_label(content, 20))):
        raise ValueError("invalid sticker tags")
    return bool(db.execute("UPDATE community_v1 SET approved=?,title=?,detail=? WHERE scope=? AND key=? "
                           "AND kind='sticker' AND stamp=? AND expires>? AND approved=? AND title=? AND detail=?",
                           (int(allow), emotion if allow else item.title, content if allow else item.detail,
                            scope, item.key, item.stamp, time.time(), item.approved, item.title, item.detail)).rowcount)


def discard(db, scope, kind: str, keys: tuple[str, ...] | None = None):
    """Remove selected records or the entire category. Reject stale in-flight observations."""
    if kind not in LIMITS:
        raise ValueError("unknown group resource")
    now = time.time()
    if keys is None:
        db.execute("DELETE FROM community_v1 WHERE scope=? AND kind=?", (scope, kind))
    else:
        for key in keys:
            if db.execute("DELETE FROM community_v1 WHERE scope=? AND kind=? AND key=?",
                          (scope, kind, key)).rowcount and kind == "sticker":
                # Rejected images don't keep popping back up. The hash expires in this group only.
                db.execute("INSERT OR REPLACE INTO community_pauses_v1 VALUES(?,?,?,?)", (scope, kind, key, now))
    db.execute("INSERT OR REPLACE INTO community_pauses_v1 VALUES(?,?,'',?)", (scope, kind, now))
