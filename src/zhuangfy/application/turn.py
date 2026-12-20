"""One bounded turn. Adapters supply identity-scoped tools and handle delivery."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from typing import Callable

from ..agent_v2.discovery import SkillDiscovery
from ..agent_v2.planner import PlanDecision
from ..agent_v2.runtime import AuthorizedToolRegistry, CycleResult
from ..persona.knowledge_v1 import knowledge_context, retrieve_character_knowledge
from ..persona.turn_brief import build_turn_brief
from .decision import TurnPolicy, decide_turn


@dataclass(frozen=True, slots=True)
class TurnInput:
    turn_id: str
    message: str
    history: tuple[tuple[str, str], ...]

    @classmethod
    def capture(cls, turn_id, message, history):
        if not turn_id:
            raise ValueError("Missing turn ID")
        return cls(turn_id, message, tuple((row["role"], row["content"]) for row in history))

    def messages(self):
        return [{"role": role, "content": content} for role, content in self.history]


@dataclass(frozen=True, slots=True)
class TurnContext:
    channel: str
    tier: str = "unassigned"
    relationship_hint: str = ""
    visual: str = ""
    group: str = ""
    relationship_enabled: bool = False
    character_enabled: bool = False


class TurnCoordinator:
    """A per-turn snapshot shared by planning and generation, never a global user."""
    def __init__(self, request: TurnInput, context: TurnContext):
        self.request = request
        self.context = context

    def select_tools(self, registry, policy, *, discover):
        if not policy.allow_tools:
            return AuthorizedToolRegistry()
        names = (SkillDiscovery(registry).select(self.request.message, scope=policy.scope).names
                 if discover else registry.public_names(scope=policy.scope))
        # Bind exactly the visible subset. Keep the host registry immutable.
        selected = AuthorizedToolRegistry()
        bindings = {item.name: item for item in registry.discovery_bindings(scope=policy.scope)}
        if names:
            selected.register_many([bindings[name] for name in names[:12]])
        return selected

    async def decide(self, planner, settings, key, registry, policy: TurnPolicy, *,
                     skill_context: Callable[[], str] = str, trusted_notes="",
                     allow_voice=False, delivery_note="", participation_note="",
                     on_event=None) -> CycleResult:
        request, context = self.request, self.context
        names = registry.public_names(scope=policy.scope) if policy.allow_tools else ()

        async def plan(receipts):
            return await asyncio.to_thread(
                planner, settings, key, request.messages(), request.message,
                allow_voice=allow_voice, visual_context=context.visual,
                delivery_note=delivery_note, group_participation_note=participation_note,
                trace_id=request.turn_id, group_context=context.group,
                tool_feedback="\n".join(item.as_context() for item in receipts)[:1200],
                skill_context=skill_context(), available_tools=names,
                tool_catalog=registry.prompt_catalog(scope=policy.scope, names=names),
                character_core_v2=context.character_enabled, character_channel=context.channel,
                relationship_behavior_r1=context.relationship_enabled,
                relationship_tier=context.tier, relationship_hint=context.relationship_hint,
                trusted_context_notes=trusted_notes)

        return await decide_turn(plan, registry, policy, on_event)

    def brief(self, prompt, *, plan_text, scene, emotion, extras=()):
        c = self.context
        return build_turn_brief(
            prompt, self.request.message, channel=c.channel, tier=c.tier,
            relationship_hint=c.relationship_hint, plan_text=plan_text,
            scene_text=scene, emotion_text=emotion, extras=extras,
            r1_enabled=c.relationship_enabled)

    def generate(self, invoke, settings, key, *, brief, notes="", skill="", feedback="",
                 memories=None, desktop=False, include_lore=False, on_lore_error=None):
        """Return a draft, with no session commits, delivery or memory writes."""
        request, context = self.request, self.context
        if include_lore:
            try:
                found = retrieve_character_knowledge(settings.system_prompt, request.message,
                                                     enabled=True)
                if found:
                    lore = knowledge_context(found)
                    if len(notes) + len(lore) + 1 > 2600:
                        lore = knowledge_context(found[:1])
                    if len(notes) + len(lore) + 1 <= 2600:
                        notes += "\n" + lore
            except (OSError, ValueError, TypeError) as error:
                if on_lore_error:
                    on_lore_error(type(error).__name__)
        options = {}
        if desktop:
            options.update(desktop_reply=True, memories=memories or [])
        if context.group:
            options["group_context"] = context.group
        return invoke("reply", settings, key, request.messages(), request.message,
                      trace_id=request.turn_id, emotion_context=brief, context_notes=notes,
                      skill_context=skill, tool_context=feedback, visual_context=context.visual,
                      **options)


def reply_guidance(result: CycleResult) -> PlanDecision:
    """Keep the original decision for auditing, strip unexecuted instructions."""
    if result.action != "reply":
        raise ValueError("A deferred or silent turn has no reply guidance")
    if result.plan.action == "reply":
        return result.plan
    return replace(result.plan, action="reply", tool_name="", tool_arguments=None, wait_seconds=0)
