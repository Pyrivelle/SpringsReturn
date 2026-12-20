"""Who decides whether a QQ reply is spoken or typed.

Three questions, three owners:

1. capability  - host: is voice delivery configured and possible right now?
2. instruction - user: did they ask for voice/text, this turn or as a mode?
3. suitability - host check on the generated text (length, code, links), plus
                 the Planner's own proposal when the user stayed silent.

The Planner never overrides an explicit instruction: it runs before the reply
exists, cannot judge the text it is about to produce, and knows nothing about
TTS success or the 160-character limit. Its `delivery` is a proposal, honored
only when the user has not said anything about the form this turn.

Group chats deliberately ignore history: a preference expressed by one member
must not change how the bot answers the next member.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal

Request = Literal["voice", "text", "none"]
Scope = Literal["turn", "mode"]

MAX_SPOKEN_CHARS = 160

# "不用语音" / "不发语音" / "别发语音" / "先别语音" / "停止语音".
# Checked before any positive pattern: "不用语音" also contains "用语音".
_NEGATED_VOICE = re.compile(
    r"(?:不要|不用|不需要|不必|不想|不再|不发|别|停止|停用|先别|先不用|"
    r"暂时不|暂时别|别再)"
    r"[^，。！？!?\n]{0,6}?语音")
# "用文字" / "只用文字" / "打字就行" / "换回文字".
_TEXT_REQUEST = re.compile(
    r"(?:用|发|改用|换成|改成|换回|只用|只要|还是用|还是发|打成|打)"
    r"[^，。！？!?\n]{0,6}?(?:文字|文本|字)")
# "用语音说" / "发条语音" / "来段语音" / "录一段语音" / "继续用语音".
# "听起来像语音" must not match, so the bare verb 来 needs a measure word.
_VOICE_REQUEST = re.compile(
    r"(?:用|发|改用|换成|改成|继续用|还是|直接|请用|录)"
    r"[^，。！？!?\n]{0,6}?语音"
    r"|来(?:一?段|一?条|一?个)?语音"
    r"|语音(?:回复|回答)我")
# "你能用语音吗" is a capability question, not a delivery order.
_CAPABILITY_QUESTION = re.compile(
    r"(?:能|会|可以|支持|允许|有没有|是不是|能不能|可不可以)"
    r"[^，。！？!?\n]{0,4}语音")
_IMPERATIVE = re.compile(r"(?:请|帮我|给我|发我|回我|这轮|这条|现在|马上|继续)")
# Standing instructions only: a one-off "用语音说" must not stick.
_MODE_MARKER = re.compile(r"(?:以后|之后|往后|接下来|一直|长期|换回|改成)")


@dataclass(frozen=True, slots=True)
class DeliveryPreference:
    request: Request = "none"
    scope: Scope = "turn"
    matched: str = ""


def classify_delivery(text: str) -> DeliveryPreference:
    """Parse one utterance into a delivery request. Never echoes the text."""
    if not isinstance(text, str):
        return DeliveryPreference()
    body = text.strip()
    if not body:
        return DeliveryPreference()
    scope: Scope = "mode" if _MODE_MARKER.search(body) else "turn"
    if _NEGATED_VOICE.search(body):
        return DeliveryPreference("text", scope, "negated_voice")
    if _TEXT_REQUEST.search(body):
        return DeliveryPreference("text", scope, "text_words")
    if _CAPABILITY_QUESTION.search(body) and not _IMPERATIVE.search(body):
        return DeliveryPreference()
    if _VOICE_REQUEST.search(body):
        return DeliveryPreference("voice", scope, "voice_words")
    return DeliveryPreference()


def mode_from_history(history: list[dict[str, str]], *,
                      enabled: bool = True, limit: int = 12) -> Request:
    """Latest standing instruction in this conversation, if any.

    Only mode-scoped requests count: "以后都用语音" persists, "用语音说" does
    not, and a turn-scoped request never resets an existing mode.
    """
    if not enabled:
        return "none"
    for entry in reversed(history[-limit:]):
        if not isinstance(entry, dict) or entry.get("role") != "user":
            continue
        preference = classify_delivery(str(entry.get("content", "")))
        if preference.request != "none" and preference.scope == "mode":
            return preference.request
    return "none"


def planner_may_voice(capability: bool, preference: DeliveryPreference,
                      mode: Request, *, owns: bool = False) -> bool:
    """What the Planner is allowed to propose this turn.

    An explicit text instruction disables voice entirely, so a Planner cannot
    quietly overrule the user. A voice instruction keeps the proposal open
    because the host forces voice afterwards anyway.

    `owns=True` runs the experiment where only channel capability constrains the
    Planner: it sees the user's stated preference as a hint, but decides alone.
    """
    if not capability:
        return False
    if owns:
        return True
    if preference.request == "text" or mode == "text":
        return False
    return True


def voice_friendly(text: str, *, limit: int = MAX_SPOKEN_CHARS) -> bool:
    """Can this exact text be read aloud without sounding wrong or breaking?"""
    if not isinstance(text, str):
        return False
    body = text.strip()
    if not body or len(body) > limit:
        return False
    if "```" in body or "`" in body:
        return False
    if "http://" in body or "https://" in body or "www." in body:
        return False
    return True


def resolve_voice(*, capability: bool, preference: DeliveryPreference,
                  mode: Request, plan_delivery: str = "text",
                  plan_confidence: float = 0.0, text: str = "",
                  limit: int = MAX_SPOKEN_CHARS,
                  owns: bool = False) -> tuple[bool, str]:
    """Final host decision. Returns (use_voice, reason) for logs and tests."""
    if not capability:
        return False, "channel_disabled"
    if owns:
        # Experiment: the Planner's proposal is the only opinion that counts,
        # apart from whether the text can actually be spoken.
        if plan_delivery == "voice" and plan_confidence >= 0.5:
            return ((True, "planner") if voice_friendly(text, limit=limit)
                    else (False, "voice_unfit"))
        return False, "planner_text"
    if preference.request == "text":
        return False, "user_text"
    if preference.request == "voice":
        return ((True, "user_voice") if voice_friendly(text, limit=limit)
                else (False, "voice_unfit"))
    if mode == "text":
        return False, "mode_text"
    if mode == "voice":
        return ((True, "mode_voice") if voice_friendly(text, limit=limit)
                else (False, "voice_unfit"))
    if plan_delivery == "voice" and plan_confidence >= 0.5:
        return ((True, "planner") if voice_friendly(text, limit=limit)
                else (False, "voice_unfit"))
    return False, "planner_text"


def planner_delivery_note(capability: bool, preference: DeliveryPreference,
                          mode: Request, *, owns: bool = False) -> str:
    """One-line host fact for the Planner prompt; empty when unconstrained."""
    if not capability:
        return "本渠道当前没有可用的语音投递，只能用文字。"
    if owns:
        # Experiment mode: state the user's wish as a fact, do not forbid.
        reference = {"text": "用户本轮说过想要文字。",
                     "voice": "用户本轮说过想要语音。"}.get(preference.request, "")
        if not reference and mode in ("text", "voice"):
            reference = f"用户此前说过以后都用{'文字' if mode == 'text' else '语音'}。"
        return (reference + "语音投递可用，由你判断；"
                "提到语音不等于本轮要用语音发送。")
    if preference.request == "text":
        return "用户本轮明确要求文字，禁止语音投递。"
    if preference.request == "voice":
        return "用户本轮明确要求语音投递。"
    if mode == "text":
        return "用户已要求以后都用文字。"
    if mode == "voice":
        return "用户已要求以后都用语音。"
    return "语音投递可用，是否使用由你判断；提到语音不等于本轮要用语音发送。"
