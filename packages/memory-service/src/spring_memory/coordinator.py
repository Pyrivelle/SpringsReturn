"""M4 service orchestration: one owner for Qdrant Local and curated SQLite.

Use this only behind a trusted loopback transport. Person IDs are always
derived by resolving a verified account identity, not accepted from chat text.
"""

from __future__ import annotations

import threading
import json
from pathlib import Path
from typing import Any

from .curator import MemoryCurator
from .admin_store import MemoryAdminStore
from .curator_store import CuratorStore
from .database import MemoryDatabase
from .identity import ChannelIdentity, IdentityProof, IdentityRepository
from .projector import CuratedIndexProjector
from .retrieval import HybridMemoryRetriever
from .history import HistoryIndex
from .timeline import TimelineRepository
from .task_links import TaskMemoryLinks
from .task_continuity import TaskContinuity
from .task_events import TaskEventStore
from .self_profile import SelfProfileStore
from .vector import EmbeddingProvider, QdrantLocalIndex, VectorIndex


class MemoryCore:
    def __init__(self, root: Path, *, embedding: EmbeddingProvider,
                 index: VectorIndex | None = None, curator_model=None,
                 agent_id: str = "zhuangfy-main",
                 auto_qq_timeline: bool = False) -> None:
        if type(auto_qq_timeline) is not bool:
            raise ValueError("auto_qq_timeline must be boolean")
        self.auto_qq_timeline = auto_qq_timeline
        self.agent_id = agent_id
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.database = MemoryDatabase(self.root / "memory.sqlite3")
        self.identities = IdentityRepository(self.database)
        self.self_profiles = SelfProfileStore(self.database)
        self.timeline = TimelineRepository(self.database, self.identities)
        self.task_links = TaskMemoryLinks(self.database, self.identities, self.timeline)
        self.curated = CuratorStore(self.database, self.identities, self.timeline)
        self.projector = CuratedIndexProjector(
            self.database, self.identities, self.curated, embedding,
            index if index is not None else QdrantLocalIndex(
                self.root / "qdrant", model_id=embedding.model_id, dimension=embedding.dimension),
        )
        self.retriever = HybridMemoryRetriever(self.projector, self.curated, self.identities)
        self.task_continuity = TaskContinuity(
            self.database, self.identities, self.timeline, self.task_links, self.retriever)
        self.task_events = TaskEventStore(
            self.database, self.identities, self.timeline, self.task_links)
        self.task_continuity.events = self.task_events
        self.admin = MemoryAdminStore(self.database, self.identities, self.curated)
        self.curator = MemoryCurator(self.curated, curator_model) if curator_model else None
        self._index_lock = threading.RLock()
        self.history = HistoryIndex(self.database, self.identities, embedding, self.projector.index)

    @staticmethod
    def _identity(data: dict) -> ChannelIdentity:
        if not isinstance(data, dict) or set(data) != {
                "platform", "channel_account_id", "external_user_id"}:
            raise ValueError("Channel identity requires exactly three fields")
        if not all(isinstance(v, str) and v.strip() for v in data.values()):
            raise ValueError("Channel identity fields must be nonempty strings")
        return ChannelIdentity(**data)

    def _person(self, claim: dict) -> str:
        person_id = self.identities.resolve(self._identity(claim))
        if person_id is None:
            raise PermissionError("Unknown or unverified identity")
        return person_id

    def resolve_identity(self, *, identity: dict) -> dict:
        """Expose only an already verified, Timeline-authorized PersonID."""
        person_id = self._person(identity)
        self.identities.require_consent(person_id, "timeline")
        return {"person_id": person_id}

    def onboard_qq(self, *, identity: dict, display_name: str) -> dict:
        """Trust-boundary call: only a QQ adapter with the client token may invoke.

        An explicit service policy may allow local Timeline retention for newly
        created QQ people. Curator permission always remains ungranted.
        """
        person, created = self.identities.ensure_qq_person(
            self._identity(identity), display_name,
            initial_timeline=self.auto_qq_timeline)
        return {
            "created": created,
            "person_id": person.person_id,
            "display_name": person.display_name,
            "timeline_consent": self.identities.has_consent(person.person_id, "timeline"),
            "curation_consent": self.identities.has_consent(person.person_id, "curation"),
        }

    def onboard_qq_group_member(self, *, identity: dict,
                               display_name: str) -> dict:
        """Provision a group-scoped member after an admitted OneBot event."""
        person, created = self.identities.ensure_qq_group_member(
            self._identity(identity), display_name)
        return {
            "created": created,
            "person_id": person.person_id,
            "display_name": person.display_name,
            "timeline_consent": self.identities.has_consent(person.person_id, "timeline"),
            "curation_consent": self.identities.has_consent(person.person_id, "curation"),
        }

    def admin_bind_goal_origin(self, *, identity: dict, task_id: str,
                               owner_scope: str, source_entry_id: str) -> dict:
        """An administrator has independently verified a GoalStore goal."""
        return self.task_links.bind_origin(
            agent_id=self.agent_id, identity=self._identity(identity),
            task_id=task_id, owner_scope=owner_scope,
            source_entry_id=source_entry_id)

    def task_recall(self, *, identity: dict, query: str, limit: int = 2,
                    exclude_entry_id: str = "") -> dict:
        """Recall source-labelled past discussions for relevant linked goals."""
        return self.task_continuity.recall(
            agent_id=self.agent_id, identity=self._identity(identity),
            query=query, limit=limit, exclude_entry_id=exclude_entry_id)

    def task_origin(self, *, identity: dict, task_id: str) -> dict:
        """Read only evidence for the authenticated QQ owner's goal."""
        return self.task_links.get_task(
            agent_id=self.agent_id, identity=self._identity(identity),
            task_id=task_id)

    def task_state(self, *, identity: dict, task_id: str, limit: int = 15) -> dict:
        """User-report-based state, independent of GoalStore execution status."""
        return self.task_events.snapshot(
            agent_id=self.agent_id, identity=self._identity(identity),
            task_id=task_id, limit=limit)

    def admin_task_event_review(self, *, identity: dict, event_id: str,
                                action: str) -> dict:
        return self.task_events.review(
            agent_id=self.agent_id, identity=self._identity(identity),
            event_id=event_id, action=action)

    def admin_task_event_correct(self, *, identity: dict, task_id: str,
                                 source_entry_id: str, supersedes_event_id: str,
                                 reported_state: str) -> dict:
        return self.task_events.correct(
            agent_id=self.agent_id, identity=self._identity(identity),
            task_id=task_id, source_entry_id=source_entry_id,
            supersedes_event_id=supersedes_event_id,
            reported_state=reported_state)

    def receive(self, *, identity: dict, chat_id: str, message_id: str, content: str) -> dict:
        ident = self._identity(identity)
        conv = self.timeline.open_private(
            agent_id=self.agent_id, identity=ident, external_conversation_id=chat_id)
        entry = self.timeline.receive(
            conversation_id=conv.conversation_id, identity=ident,
            source_message_id=message_id, content=content)
        # Auto-extract only source-bound, self-reported progress. Do not fail
        # an already-committed private Timeline write if extraction is broken.
        if ident.platform == "qq":
            try:
                self.task_events.observe(
                    agent_id=self.agent_id, identity=ident,
                    source_entry_id=entry.entry_id)
            except Exception:
                import logging
                logging.getLogger(__name__).warning(
                    "Task progress extraction skipped (Timeline persisted)",
                    exc_info=True)
        elif ident.platform == "qq_group":
            # Group members have no assistant reply of their own. A newly
            # approved Curator must still see burst/size thresholds promptly;
            # the service's daily scheduler handles quiet conversations.
            try:
                self.curated.schedule_if_ready(conversation_id=conv.conversation_id,
                                               person_id=self._person(identity))
            except PermissionError:
                pass
        return {"conversation_id": conv.conversation_id, "entry_id": entry.entry_id}


    def self_profile_snapshot(self, *, identity: dict) -> dict:
        """Only a verified identity can read its own user-authored summary."""
        person_id = self._person(identity)
        profile = self.self_profiles.get(person_id)
        return ({"enabled": True, "version": profile["version"],
                 "summary": profile["prompt_summary"]} if profile else
                {"enabled": False, "summary": ""})

    def admin_self_profile_get(self, *, person_id: str) -> dict:
        if self.identities.get_person(person_id) is None:
            raise ValueError("Unknown person")
        return self.self_profiles.get(person_id) or {"version": 0, "full_text": "", "prompt_summary": ""}

    def admin_self_profile_set(self, *, person_id: str, expected_version: int,
                               full_text: str, prompt_summary: str) -> dict:
        return self.self_profiles.set(person_id, expected_version=expected_version,
                                      full_text=full_text, prompt_summary=prompt_summary)







    def recall(self, *, identity: dict, query: str, limit: int = 5) -> dict:
        person_id = self._person(identity)
        with self._index_lock:
            hits = self.retriever.search(
                agent_id=self.agent_id, person_id=person_id, query=query, limit=limit)
        return {
            "memories": [{
                "memory_id": h.memory.memory_id,
                "content": h.memory.content,
                "kind": h.memory.kind,
                "event_state": h.memory.event_state,
                "source_entry_ids": list(h.memory.source_entry_ids),
                "score": h.rank_score,
            } for h in hits],
        }

    def query(self, *, identity: dict, query: str, limit: int = 5,
              sources: str = "all") -> dict:
        if sources not in {"all", "memories", "history"}:
            raise ValueError("Unknown query source")
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("Invalid query limit")
        if not isinstance(query, str) or not query.strip() or len(query)>2048:
            raise ValueError("Invalid query")
        person_id = self._person(identity)
        self.identities.require_consent(person_id, "timeline")
        with self._index_lock:
            results = []
            if sources != "memories":
                results.extend(self.history.search(agent_id=self.agent_id,
                    person_id=person_id, query=query, limit=limit))
            if sources != "history" and self.identities.has_consent(person_id, "curation"):
                for hit in self.retriever.search(agent_id=self.agent_id,
                        person_id=person_id, query=query, limit=limit):
                    m = hit.memory
                    results.append(dict(type="memory", memory_id=m.memory_id,
                        content=m.content, kind=m.kind, event_state=m.event_state,
                        source_entry_ids=list(m.source_entry_ids),
                        supersedes_memory_id=m.supersedes_memory_id,
                        score=hit.rank_score, retrieval_paths=list(hit.retrieval_paths)))
            self.identities.require_consent(person_id, "timeline")
            return {"api_version": 2, "results": sorted(results,
                    key=lambda item: -item["score"])[:limit]}

    def source(self, *, identity: dict, entry_id: str) -> dict:
        person_id = self._person(identity)
        self.identities.require_consent(person_id, "timeline")
        with self.database.connection() as db:
            row = db.execute("""SELECT e.* FROM timeline_entries e
                JOIN private_conversations c USING(conversation_id)
                WHERE e.entry_id=? AND c.agent_id=? AND c.person_id=?
                AND ((e.speaker_role='user' AND e.state='received')
                  OR (e.speaker_role='assistant' AND e.state='delivered'))""",
                (entry_id,self.agent_id,person_id)).fetchone()
            if row is None:
                raise PermissionError("Source unavailable")
            memories = [r[0] for r in db.execute("""SELECT m.memory_id FROM curated_evidence v
                JOIN curated_memories m USING(memory_id) WHERE v.entry_id=?
                AND m.agent_id=? AND m.person_id=? AND m.status='active'""",
                (entry_id,self.agent_id,person_id))] if self.identities.has_consent(person_id,"curation") else []
        return {"source":dict(row),"memory_ids":memories}

    def retry_index(self) -> dict:
        return {"requeued": self.history.retry()}

    def complete_reply(self, *, identity: dict, conversation_id: str,
                       entry_id: str, reply_id: str, content: str) -> dict:
        """Trusted transport MUST have confirmed delivery before invoking.

        If the caller crashes after generating a draft, a later retry with the
        same reply_id can commit delivery without creating duplicate entries.
        """
        ident = self._identity(identity)
        person_id = self._person(identity)
        self.identities.require_consent(person_id, "timeline")
        with self.database.connection() as db:
            conv = db.execute(
                """SELECT person_id, platform, channel_account_id
                   FROM private_conversations WHERE conversation_id=? AND agent_id=?""",
                (conversation_id, self.agent_id)).fetchone()
            if (not conv or conv["person_id"] != person_id
                    or conv["platform"] != ident.platform
                    or conv["channel_account_id"] != ident.channel_account_id):
                raise PermissionError("Conversation belongs to another channel identity")
        draft = self.timeline.generate_reply(
            conversation_id=conversation_id, in_reply_to=entry_id,
            source_message_id=reply_id, content=content)
        confirmed = self.timeline.set_reply_state(
            conversation_id=conversation_id, entry_id=draft.entry_id,
            new_state="delivered")
        # A lack of curation consent must never erase or prevent a valid
        # delivered reply already recorded to Timeline.
        try:
            job_id = self.curated.schedule_if_ready(conversation_id=conversation_id,
                                                    person_id=person_id)
        except PermissionError:
            job_id = None
        return {"entry_id": confirmed.entry_id, "state": confirmed.state,
                "reflection_job_id": job_id}

    def erase_self(self, *, identity: dict) -> dict:
        """Erase a person's new-core history and disable future retention.

        A unified Person can have several verified accounts: self-erasure
        necessarily affects all of that person's linked channels. Re-enable
        storage only after fresh, explicit administrator-reviewed consent.
        """
        person_id = self._person(identity)
        with self._index_lock:
            with self.database.write() as db:
                # Revoke both opt-ins in the SAME transaction as erasure. A
                # following QQ message must not silently recreate the memory.
                db.execute("""UPDATE memory_consents SET granted_at=NULL, revoked_at=strftime('%s','now')
                    WHERE person_id=? AND purpose IN ('timeline','curation')""", (person_id,))
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='adapter_events'").fetchone():
                    if db.execute("SELECT 1 FROM sqlite_master WHERE name='adapter_mutations'").fetchone():
                        db.execute("DELETE FROM adapter_mutations WHERE person_id=?", (person_id,))
                    db.execute("DELETE FROM adapter_events WHERE person_id=?", (person_id,))
                    db.execute("DELETE FROM explicit_memories WHERE person_id=?", (person_id,))
                    db.execute("DELETE FROM adapter_revisions WHERE person_id=?", (person_id,))
                    if db.execute("SELECT 1 FROM sqlite_master WHERE name='diary_entries'").fetchone():
                        db.execute("DELETE FROM diary_entries WHERE person_id=?", (person_id,))
                        db.execute("DELETE FROM diary_settings WHERE person_id=?", (person_id,))
                # FK cascade removes Timeline entries, reflection jobs,
                # evidence, curated memories, edited versions and links.
                db.execute("DELETE FROM private_conversations WHERE person_id=?", (person_id,))
                # Erase R1 relationship profile and audit events in the same transaction.
                self._erase_extensions(db, person_id)
                db.execute("DELETE FROM self_profiles WHERE person_id=?", (person_id,))
                # Also cover any old/orphan curated rows without conversations.
                db.execute("DELETE FROM curated_memories WHERE person_id=?", (person_id,))
                db.execute("DELETE FROM reflection_jobs WHERE person_id=?", (person_id,))
            status = self.projector.sync()
            history = self.history.sync()
        return {"erased": True, "retention_disabled": True,
                "index_repaired": status.failed == 0 and history["failed"] == 0}

    def project(self) -> dict:
        with self._index_lock:
            p = self.projector.sync()
            history = self.history.sync()
        return {"indexed": p.indexed, "removed": p.removed, "failed": p.failed + history["failed"], "history": history}

    def reflect_one(self) -> dict:
        if self.curator is None:
            raise RuntimeError("Curator model is not configured; remote LLM is opt-in")
        result = self.curator.process_next()
        if not result:
            self.project()
            return {"status": "idle"}
        if result.status == "done":
            self.curated.mark_indexing(result.job_id)
        sync = self.project()
        if result.status == "done":
            self.curated.mark_indexing(result.job_id, sync["failed"])
        return {"status": result.status, "job_id": result.job_id,
                "created": len(result.created_memory_ids), "index_failures": sync["failed"],
                "model_attempted": result.model_attempted,
                "error_type": result.error_type}

    def schedule_due_reflections(self) -> int:
        return self.curated.schedule_due()

    def list_people(self) -> list[dict]:
        """Administrator account roster with local-retention and Curator status.

        No raw transcript content or model prompts are returned by this view.
        """
        with self.database.connection() as db:
            people = [dict(row) for row in db.execute(
                "SELECT person_id,display_name,created_at FROM persons ORDER BY created_at,person_id").fetchall()]
            identities = db.execute(
                "SELECT person_id,platform,channel_account_id,external_user_id "
                "FROM identities ORDER BY platform,channel_account_id,external_user_id").fetchall()
            consents = db.execute(
                "SELECT person_id,purpose,granted_at,revoked_at FROM memory_consents").fetchall()
            transcripts = db.execute("""
                SELECT c.person_id, COUNT(*) AS message_count
                FROM timeline_entries e
                JOIN private_conversations c ON c.conversation_id=e.conversation_id
                WHERE e.speaker_role='user' AND e.state='received'
                GROUP BY c.person_id
            """).fetchall()
            backlog = db.execute("""
                WITH completed AS (
                    SELECT conversation_id, MAX(through_sequence) AS through_sequence
                    FROM reflection_jobs WHERE agent_id=? AND status='done'
                    GROUP BY conversation_id
                )
                SELECT c.person_id,
                       COUNT(*) AS source_message_count,
                       SUM(CASE WHEN e.sequence>COALESCE(d.through_sequence,0)
                                THEN 1 ELSE 0 END) AS unprocessed_count,
                       SUM(CASE WHEN e.sequence>COALESCE(d.through_sequence,0)
                                 AND NOT EXISTS (
                                   SELECT 1 FROM reflection_jobs j
                                   WHERE j.conversation_id=c.conversation_id
                                     AND j.agent_id=?
                                     AND j.status IN ('pending','running','failed')
                                     AND e.sequence>j.after_sequence
                                     AND e.sequence<=j.through_sequence)
                                THEN 1 ELSE 0 END) AS unscheduled_count
                FROM timeline_entries e
                JOIN private_conversations c ON c.conversation_id=e.conversation_id
                LEFT JOIN completed d ON d.conversation_id=c.conversation_id
                WHERE c.agent_id=? AND ((e.speaker_role='user' AND e.state='received')
                    OR (e.speaker_role='assistant' AND e.state='delivered'))
                GROUP BY c.person_id
            """, (self.agent_id, self.agent_id, self.agent_id)).fetchall()
            memories = db.execute("""
                SELECT person_id, COUNT(*) AS memory_count FROM curated_memories
                WHERE agent_id=? AND status='active' GROUP BY person_id
            """, (self.agent_id,)).fetchall()
            jobs = db.execute("""
                SELECT person_id, status, COUNT(*) AS total FROM reflection_jobs
                WHERE agent_id=? GROUP BY person_id,status
            """, (self.agent_id,)).fetchall()
        by_person = {person["person_id"]: person for person in people}
        for person in people:
            person["identities"] = []
            person["timeline_enabled"] = False
            person["curation_enabled"] = False
            person["timeline_revoked"] = False
            person["message_count"] = 0
            person["source_message_count"] = 0
            person["unprocessed_count"] = 0
            person["unscheduled_count"] = 0
            person["memory_count"] = 0
            person["jobs"] = {"pending": 0, "running": 0, "done": 0, "failed": 0}
        for item in identities:
            person = by_person.get(item["person_id"])
            if person is not None:
                person["identities"].append({
                    "platform": item["platform"],
                    "channel_account_id": item["channel_account_id"],
                    "external_user_id": item["external_user_id"],
                })
        for consent in consents:
            person = by_person.get(consent["person_id"])
            if person is not None:
                enabled = consent["granted_at"] is not None and consent["revoked_at"] is None
                person[consent["purpose"] + "_enabled"] = enabled
                if consent["purpose"] == "timeline":
                    person["timeline_revoked"] = consent["revoked_at"] is not None
        for row in transcripts:
            if row["person_id"] in by_person:
                by_person[row["person_id"]]["message_count"] = row["message_count"]
        for row in backlog:
            if row["person_id"] in by_person:
                for field in ("source_message_count", "unprocessed_count", "unscheduled_count"):
                    by_person[row["person_id"]][field] = int(row[field] or 0)
        for row in memories:
            if row["person_id"] in by_person:
                by_person[row["person_id"]]["memory_count"] = row["memory_count"]
        for row in jobs:
            if row["person_id"] in by_person:
                by_person[row["person_id"]]["jobs"][row["status"]] = row["total"]
        return people

    def admin_create_person(self, display_name: str) -> dict:
        p = self.identities.create_person(display_name)
        return {"person_id": p.person_id, "display_name": p.display_name}

    def admin_rename_person(self, *, person_id: str, display_name: str) -> dict:
        p = self.identities.rename_person(person_id, display_name)
        return {"person_id": p.person_id, "display_name": p.display_name}

    def admin_link(self, *, person_id: str, identity: dict,
                   verification_reference: str) -> dict:
        if not verification_reference.strip():
            raise ValueError("A verifiable approval reference is required")
        self.identities.link_verified(
            person_id, self._identity(identity),
            IdentityProof("trusted_admin", verification_reference))
        return {"linked": True}

    def admin_consent(self, *, person_id: str, purpose: str, granted: bool) -> dict:
        if type(granted) is not bool:
            raise ValueError("Consent must be explicit boolean")
        self.identities.set_consent(person_id, purpose, granted)
        return {"consent": self.identities.has_consent(person_id, purpose)}

    def list_memories(self, *, person_id: str) -> list[dict]:
        if self.identities.get_person(person_id) is None:
            raise ValueError("Unknown person")
        return [{
            "memory_id": m.memory_id, "content": m.content, "kind": m.kind,
            "event_state": m.event_state, "status": m.status,
            "source_entry_ids": list(m.source_entry_ids),
            "created_at": m.created_at, "supersedes_memory_id": m.supersedes_memory_id,
            "source_job_id": m.source_job_id,
        } for m in self.curated.current_memories(agent_id=self.agent_id, person_id=person_id)]

    def admin_evidence(self, *, person_id: str, memory_id: str) -> dict:
        return self.admin.evidence(agent_id=self.agent_id, person_id=person_id, memory_id=memory_id)

    def admin_correct(self, *, person_id: str, memory_id: str, new_content: str,
                      reason: str) -> dict:
        with self._index_lock:
            result = self.admin.correct(
                agent_id=self.agent_id, person_id=person_id, memory_id=memory_id,
                new_content=new_content, reason=reason)
            if result.get("changed"):
                result["index"] = self.project()
        return result

    def admin_forget_memory(self, *, person_id: str, memory_id: str) -> dict:
        with self._index_lock:
            result = self.admin.forget_memory(agent_id=self.agent_id,
                                             person_id=person_id, memory_id=memory_id)
            result["index"] = self.project()
        return result

    def admin_forget_person(self, *, person_id: str) -> dict:
        with self._index_lock:
            result = self.admin.forget_person(person_id=person_id)
            result["index"] = self.project()
        return result

    def admin_link_episodes(self, *, person_id: str, source_memory_id: str,
                            target_memory_id: str, relation: str) -> dict:
        return self.admin.link_episodes(
            agent_id=self.agent_id, person_id=person_id,
            source_memory_id=source_memory_id, target_memory_id=target_memory_id,
            relation=relation)

    def admin_list_jobs(self, *, person_id: str) -> dict:
        return {"jobs": self.admin.list_jobs(person_id=person_id)}

    def admin_job_details(self, *, person_id: str, job_id: str) -> dict:
        return self.admin.job_details(person_id=person_id, job_id=job_id)

    def admin_retry_job(self, *, person_id: str, job_id: str) -> dict:
        return self.admin.retry_job(person_id=person_id, job_id=job_id)

    def _erase_extensions(self, db, person_id: str) -> None:
        """Host hook, called inside the erasure transaction."""

    def close(self) -> None:
        with self._index_lock:
            self.projector.close()
