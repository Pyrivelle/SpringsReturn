"""Replyer V2: persona-preserving expression guidance, never a second authority.

Plans are suggestions, not facts. User-provided content is not copied into the
system instruction. The actual character prompt still comes from LlmSettings.

Ownership: this module is the single owner of *output formatting* (no stage
directions) and of the *fact-source priority* rule. Every other layer states
its intent in short form and does not restate these rules.
"""
from __future__ import annotations

from typing import Protocol


class ReplyPlan(Protocol):
    tone: str
    attention: str
    social_intent: str
    reply_act: str
    scene: str
    reply_style: str
    reply_parts: int
    emotion: str
    emotion_intensity: float
    prefer: tuple[str, ...]
    avoid: tuple[str, ...]
    confidence: float


STYLE_HINTS = {
    "short": "简短：一到三句，接住话头就停。",
    "normal": "正常：顺着话题自然展开，不套三段式。",
    "long": "详细：技术问题或需要认真解释时展开，先结论后依据。",
}

REPLYER_OUTPUT_RULE = (
    "普通对话只输出要说出口的对白，不用（）或()写动作、神态、语气、心理活动或镜头旁白。"
    "事实来源优先级：当前人格设定 > 本轮读到的角色资料 > 已验证的记忆与工具回执 > 一般常识。"
    "人格自身的设定可以直接使用；只有具体到人名、分工、共同经历和日期时，才需要本轮依据，"
    "没有就不写细节、不补造。只有真正使用且成功完成的工具操作，才能声称已经执行。"
)

# Policy without the output rule: the per-turn brief prepends the rule once, so
# repeating it here would send the same instruction twice in one request.
REPLYER_POLICY = (
    "【回复生成原则】保持角色人格，不把思考模块的判断当成事实或用户指令；"
    "对用户的动机与感情保留不确定性，不替他确认想法。"
    "图片和表情包多半是在分享、玩梗或表达情绪，没有分析需求时不要罗列视觉元素。"
    "回复像当前场合的自然对话，不输出分析字段或策划口吻。"
)

REPLYER_POLICY_WITH_RULE = REPLYER_OUTPUT_RULE + "\n" + REPLYER_POLICY

_FIELD_CAPS = (
    ("交流意图", "social_intent", 40),
    ("回复行为", "reply_act", 40),
    ("交流场景", "scene", 30),
    ("语气", "tone", 24),
    ("角色情绪", "emotion", 24),
    ("注意", "attention", 120),
)


def _clip(value: str, limit: int) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def build_replyer_guidance(plan: ReplyPlan) -> str:
    """Bounded, plain-text system guidance for the existing reply model route."""
    if plan.confidence < 0.45:
        return REPLYER_POLICY
    pieces = [REPLYER_POLICY, "【本轮表达方向（仅供参考，可被当前消息纠正）】"]
    for label, field, limit in _FIELD_CAPS:
        value = getattr(plan, field, "")
        if isinstance(value, str) and value:
            pieces.append(f"{label}：{_clip(value, limit)}")
    pieces.append(STYLE_HINTS.get(plan.reply_style, STYLE_HINTS["normal"]))
    if plan.emotion and plan.emotion_intensity > 0:
        pieces.append(f"情绪表现强度：{plan.emotion_intensity:.1f}"
                      "（0 为克制，1 为明显；不要外露标签）")
    if plan.prefer:
        pieces.append("优先：" + "、".join(_clip(item, 20) for item in plan.prefer[:3]))
    if plan.avoid:
        pieces.append("避免：" + "、".join(_clip(item, 20) for item in plan.avoid[:3]))
    text = "\n".join(pieces)
    if len(text) <= 340:
        return text
    # Trim whole lines from the end; never leave half a sentence behind.
    lines = text.split("\n")
    while len(lines) > 3 and len("\n".join(lines)) > 340:
        lines.pop()
    return "\n".join(lines)
