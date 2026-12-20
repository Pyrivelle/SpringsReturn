"""Compose optional capabilities without granting any transport access."""
from __future__ import annotations

from typing import TYPE_CHECKING
from ..agent_v2.character_skill_tool import CharacterSkillSession, with_character_skill
from ..agent_v2.runtime import AuthorizedToolRegistry
from ..agent_v2.skill_access import SkillPrincipal
from .decision import TurnPolicy

if TYPE_CHECKING:
    from ..memory.client import MemoryClient


def bind_turn_tools(base: AuthorizedToolRegistry, policy: TurnPolicy, *,
                    v3: bool, principal: SkillPrincipal | None,
                    memory_client: MemoryClient | None, capture_verified: bool,
                    character_session: CharacterSkillSession,
                    character_enabled: bool, system_prompt: str) -> AuthorizedToolRegistry:
    """Base already reflects host grants, including any billed search policy."""
    if not policy.allow_tools:
        return AuthorizedToolRegistry()
    if not v3:
        return base
    registry = base
    if (policy.scope == "private" and principal is not None and
            principal.scope == "private" and capture_verified and memory_client is not None):
        # The optional package must not be imported by an unprivileged text client.
        from ..agent_v2.memory_skill import create_turn_registry
        registry = create_turn_registry(base, memory_client=memory_client,
                                        principal=principal, memory_capture_verified=True)
    return with_character_skill(registry, system_prompt=system_prompt,
                                enabled=character_enabled, session=character_session)
