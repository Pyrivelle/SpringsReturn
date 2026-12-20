"""One per-turn expression brief: the only thing the Replyer is told about style.

Why this module exists
----------------------
Four independent blocks used to be prepended/appended to the reply request
(`REPLYER_OUTPUT_RULE`, the relationship snapshot, the full R1 block, the
Planner guidance, the CCV2 scene). The model client caps that system message at
2,000 characters, and the assembly order put the two most specific blocks last,
so they were silently truncated away — the per-turn guidance never reached the
model.

Here the brief is assembled once, section by section, with a budget per section
and a total budget below the client cap. Every section is trimmed at a sentence
boundary; nothing is cut mid-sentence, and no rule is stated twice.

Ownership reminder: output formatting and the fact-source priority live in
`zhuangfy.agent_v2.replyer`; this module only places them.
"""
from __future__ import annotations

from .character_core_v2 import is_zhuangfangyi_prompt
from .relationship_behavior_r1 import behavior_r1
from zhuangfy.agent_v2.replyer import REPLYER_OUTPUT_RULE

TOTAL_BUDGET = 1980
CAP_RULE = 200
CAP_CHANNEL = 70
CAP_RELATION = 320
CAP_FACTS = 180
CAP_SCENE = 380
CAP_PLAN = 380
CAP_EMOTION = 190
CAP_EXTRAS = 220

_HEADER = "【本轮表达简报】以下是本轮风格与边界，按此回复即可，不要复述这些标签。"


def _trim_to_sentence(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    window = text[:limit]
    for separator in ("。", "；", "\n"):
        index = window.rfind(separator)
        if index >= limit // 3:
            return window[:index + 1].rstrip()
    # No sentence end inside the budget: mark the cut instead of leaving a
    # clause that reads as a complete instruction.
    return window.rstrip("，、 ") + "……"


def build_turn_brief(persona: str, user_text: str, *, channel: str = "chat",
                     tier: str = "unassigned", relationship_hint: str = "",
                     plan_text: str = "", scene_text: str = "",
                     emotion_text: str = "", extras: tuple[str, ...] = (),
                     r1_enabled: bool = True) -> str:
    """Return the bounded expression brief for one turn.

    `plan_text` is already-rendered Planner guidance and `scene_text` is the
    scene block chosen by the caller (CCV2, or the V1 fallback). All inputs come
    from the trusted host, never from the user's text.
    """
    if not isinstance(persona, str) or not persona.strip():
        raise ValueError("expression brief requires a persona")
    if not is_zhuangfangyi_prompt(persona):
        # Unrecognized (custom or foreign) persona: impose no Fangyi-specific
        # host policy, but keep the persona-agnostic formatting rule so a
        # locally edited persona does not silently lose the no-stage-direction
        # constraint.
        return REPLYER_OUTPUT_RULE
    cue = behavior_r1(persona, user_text, channel=channel, tier=tier,
                      enabled=r1_enabled)

    scene = scene_text

    rows: list[tuple[str, str, int]] = [
        ("输出", REPLYER_OUTPUT_RULE, CAP_RULE),
        ("场合", cue.channel_line, CAP_CHANNEL),
        ("关系", relationship_hint or cue.tier_line, CAP_RELATION),
        ("事实", cue.facts, CAP_FACTS),
        ("场景", scene, CAP_SCENE),
        ("策略", "\n".join(part for part in (cue.strategy, plan_text) if part), CAP_PLAN),
        ("情绪", emotion_text, CAP_EMOTION),
    ]
    for index, extra in enumerate(extras, 1):
        label = "备注" if index == 1 else f"备注{index}"
        rows.append((label, extra, CAP_EXTRAS))

    lines = [_HEADER]
    for label, value, cap in rows:
        value = _trim_to_sentence(str(value or ""), cap)
        if value:
            lines.append(f"{label}：{value}")
    text = "\n".join(lines)
    if len(text) <= TOTAL_BUDGET:
        return text
    # Last resort: drop whole trailing sections rather than half a sentence.
    while len(lines) > 2 and len("\n".join(lines)) > TOTAL_BUDGET:
        lines.pop()
    return _trim_to_sentence("\n".join(lines), TOTAL_BUDGET)
