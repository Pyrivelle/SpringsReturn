"""One-way, local-only transfer from the old Spring Memory database."""
from __future__ import annotations

from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3

from ..application.direct import OwnerLink
from ..paths import Paths
from .store import Book, KINDS


def legacy_database() -> Path | None:
    root = Paths.current().linked_directory("memory_service")
    if not root:
        return None
    path = root / "memory_core" / "memory.sqlite3"
    return path if path.is_file() else None


def import_pending(book: Book, owner: OwnerLink, source: Path) -> int:
    """Import only verified private memories with both current grants.

    Legacy keys are opaque local deduplication identifiers. The original source,
    profile, evidence quotes, raw timeline and embeddings are never copied.
    """
    if not owner or book.room != owner.primary or not book.policy().enabled:
        raise PermissionError("需要绑定主人的主会话并启用本地记忆")
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as old:
        old.execute("PRAGMA query_only=ON")
        old.execute("BEGIN")
        person = old.execute("""SELECT i.person_id FROM identities i
            WHERE platform='qq' AND channel_account_id=? AND external_user_id=?
            AND verified_at IS NOT NULL AND (SELECT count(DISTINCT purpose) FROM memory_consents c
              WHERE c.person_id=i.person_id AND purpose IN ('timeline','curation')
              AND revoked_at IS NULL AND granted_at IS NOT NULL)=2""",
            (str(owner.bot), str(owner.user))).fetchall()
        if len(person) != 1:
            raise PermissionError("旧库身份或授权不匹配")
        rows = old.execute("""SELECT m.memory_id,m.kind,m.content,m.created_at
            FROM curated_memories m JOIN private_conversations c
              ON c.conversation_id=m.conversation_id AND c.person_id=m.person_id AND c.agent_id=m.agent_id
            WHERE m.person_id=? AND m.agent_id='zhuangfy-main'
              AND c.platform='qq' AND c.channel_account_id=? AND c.external_conversation_id=?
              AND m.status='active' AND m.event_state!='outdated' ORDER BY m.created_at""",
            (person[0][0], str(owner.bot), "private:" + str(owner.user))).fetchall()
    added = 0
    with book.connect(write=True) as db:
        if not db.execute("SELECT 1 FROM policy WHERE room=? AND enabled=1", (book.room,)).fetchone():
            raise PermissionError("本地记忆已关闭")
        for key, kind, body, created in rows:
            digest = hashlib.sha256(f"spring/v1/{book.room}/{key}".encode()).hexdigest()
            if db.execute("SELECT 1 FROM notes WHERE legacy_key=?", (digest,)).fetchone():
                continue
            kind = {"semantic": "fact", "episodic": "episode", "procedural": "habit"}.get(kind, kind)
            if kind not in KINDS or not body.strip() or len(body) > 400:
                continue
            book.insert(db, kind=kind, body=body, origin="legacy", created=created,
                        state="pending", legacy_key=digest)
            added += 1
    return added
