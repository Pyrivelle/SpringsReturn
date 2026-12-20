"""SpringsReturn compatibility facade and relationship extension."""
import json
from spring_memory.coordinator import MemoryCore as StandaloneMemoryCore
from zhuangfy.relationship import RelationshipCore, RelationshipEvolution, RelationshipCandidate

class MemoryCore(StandaloneMemoryCore):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.relationship = RelationshipCore(self.database, self.identities)
        self.relationship_evolution = RelationshipEvolution(self.relationship)

    def _erase_extensions(self, db, person_id):
        db.execute("DELETE FROM relationship_profiles WHERE person_id=?", (person_id,))

    def relationship_snapshot(self, *, identity: dict) -> dict:
        """Private, verified client lookup. Unenrolled accounts get no relationship."""
        person = self._person(identity)
        self.identities.require_consent(person, "timeline")
        snap = self.relationship.snapshot(
            agent_id=self.agent_id, identity=self._identity(identity))
        if snap is None:
            return {"enabled": False, "tier": "unassigned", "hint": ""}
        # Never expose event text or untrusted memory content through the prompt.
        return {"enabled": True, "tier": snap.tier, "version": snap.version,
                "auto_growth": snap.auto_growth, "frozen": snap.frozen,
                "hint": snap.prompt_hint()}

    def relationship_apply(self, *, identity: dict, source_entry_id: str,
                           event_kind: str, confidence: float, evidence_quote: str,
                           expected_version: int) -> dict:
        """Candidate-only client submission; deterministic server adjudication."""
        candidate = RelationshipCandidate.parse(
            json.dumps({"event_kind": event_kind, "confidence": confidence,
                                     "evidence_quote": evidence_quote}),
            source_entry_id)
        snap = self.relationship_evolution.apply(
            agent_id=self.agent_id, identity=self._identity(identity),
            candidate=candidate, expected_version=expected_version)
        return {"version": snap.version, "tier": snap.tier}

    def admin_relationship_get(self, *, identity: dict) -> dict:
        """Trusted administrator can inspect disabled profiles as well."""
        import dataclasses
        ident = self._identity(identity)
        with self.database.connection() as db:
            person_id = self.relationship._identity(db, ident)
            row = db.execute("SELECT * FROM relationship_profiles WHERE agent_id=? AND person_id=?",
                             (self.agent_id, person_id)).fetchone()
            if row is None:
                return {"enrolled": False}
            snap = self.relationship._snapshot(row)
            return {"enrolled": True, "enabled": bool(row["enabled"]),
                    "profile": dataclasses.asdict(snap)}

    def admin_relationship_events(self, *, identity: dict, limit: int = 30) -> dict:
        import dataclasses
        ident = self._identity(identity)
        # All audit entries are identity and agent scoped; no private message body.
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Invalid limit")
        with self.database.connection() as db:
            person_id = self.relationship._identity(db, ident)
            items = db.execute("""
                SELECT event_id,kind,source_entry_id,dimension,old_value,new_value,
                       occurred_at,detail FROM relationship_events
                WHERE agent_id=? AND person_id=?
                ORDER BY occurred_at DESC,event_id DESC LIMIT ?
            """, (self.agent_id, person_id, limit)).fetchall()
            return {"events": [dict(x) for x in items]}

    def admin_relationship_erase(self, *, identity: dict) -> dict:
        return {"erased": self.relationship.erase(
            agent_id=self.agent_id, identity=self._identity(identity))}

    def admin_relationship_enroll(self, *, identity: dict, initial_tier: str = "L0",
                                  allow_affection: bool = False) -> dict:
        import dataclasses
        snap = self.relationship.enroll(agent_id=self.agent_id,
                                        identity=self._identity(identity),
                                        initial_tier=initial_tier,
                                        allow_affection=allow_affection)
        return dataclasses.asdict(snap)

    def admin_relationship_correct(self, *, identity: dict, expected_version: int,
                                   changes: dict) -> dict:
        import dataclasses
        if not isinstance(changes, dict):
            raise ValueError("Invalid relationship changes")
        allowed = {"familiarity","trust","closeness","tier_ceiling","allow_affection",
                   "avoid_nicknames","tone","bond_style","bond_stage","auto_growth","frozen","enabled",
                   "lock_familiarity","lock_trust","lock_closeness"}
        if not changes or set(changes) - allowed:
            raise ValueError("Unknown relationship correction")
        snap = self.relationship.correct(agent_id=self.agent_id,
                  identity=self._identity(identity), expected_version=expected_version,
                  **changes)
        return dataclasses.asdict(snap)
