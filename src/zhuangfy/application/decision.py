"""Single entry for planning, including the no-tools fast path."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Awaitable, Callable, Literal

from ..agent_v2.planner import PlanDecision, choose_action
from ..agent_v2.runtime import AgentCycleEngine, AuthorizedToolRegistry, CycleResult, ToolReceipt


@dataclass(frozen=True, slots=True)
class TurnPolicy:
    scope: Literal["private", "group"]
    allow_silence: bool = False
    allow_wait: bool = False
    allow_tools: bool = False
    max_rounds: int = 4
    max_tools: int = 2
    total_timeout: float = 90.0

    def __post_init__(self):
        if self.scope not in ("private", "group"):
            raise ValueError("Unsupported conversation scope")


async def decide_turn(
    plan: Callable[[tuple[ToolReceipt, ...]], Awaitable[PlanDecision]],
    registry: AuthorizedToolRegistry,
    policy: TurnPolicy,
    on_event: Callable[[str, int, str], None] | None = None,
) -> CycleResult:
    # Preserve error propagation in the single-shot path. In particular the
    # QQ group host can abstain on failure instead of generating a fallback.
    if not policy.allow_tools or not registry.public_names(scope=policy.scope):
        proposal = await plan(())
        action = choose_action(proposal, allow_silence=policy.allow_silence,
                               already_waited=not policy.allow_wait)
        return CycleResult(proposal, action, (), 1)
    engine = AgentCycleEngine(max_rounds=policy.max_rounds, max_tools=policy.max_tools,
                              total_timeout=policy.total_timeout)
    return await engine.run(
        plan, scope=policy.scope, registry=registry, allow_tools=True,
        allow_mutation=False, allow_silence=policy.allow_silence,
        already_waited=not policy.allow_wait, on_event=on_event)
