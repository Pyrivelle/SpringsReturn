"""R1-A relationship-aware behavior cues; no relationship inference or write access.

This layer guides *decisions and expression* using only an explicitly supplied
relationship tier. It has no authority to read memories, change permissions,
act on tools, write relationship scores, or send messages.

The string is deliberately split into named parts (facts / tier / channel /
strategy / formatting) so the per-turn expression brief can place each part
once, under its own heading, instead of prepending a second full block of rules
that duplicates the Replyer output rule. Planner-only use takes `planner_notes`,
which leaves out the formatting part it cannot act on.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal

from .character_core_v2 import is_zhuangfangyi_prompt

Tier = Literal["unassigned", "L0", "L1", "L2", "L3", "L4"]
Channel = Literal["chat", "qq_private", "qq_group", "initiative"]
STYLE = Literal["conversation", "technical_concise", "technical_detail", "creative"]

_TECH = re.compile(
    r"\b(?:qt|osg|c\+\+|python|dll|api|bug|grpc|dds|llm|shader|fps|gpu)\b|"
    r"代码|接口|编译|技术|架构|崩溃|性能|模型调用|算法|插件|测试|部署|怎么排查|如何实现",
    re.I)
_DETAIL = re.compile(
    r"详细(解释|分析|讲解|说明|对比)|一步一步|逐步|完整(教程|方案|实现)|展开(讲|分析)|"
    r"列出(所有|全部)|深入(分析|讨论)|给出(具体|完整)代码|示例代码", re.I)
_CREATIVE = re.compile(
    r"演绎(一段|一下|场景|对白)|角色扮演|写(一段|个)(剧情|小说|故事|剧本)|"
    r"用(旁白|剧本|小说)形式|加入(动作|心理)描写|描写(动作|神态)", re.I)
_NEGATE_CREATIVE = re.compile(
    r"不要.{0,12}(演绎|剧本|旁白|动作描写|角色扮演)|"
    r"不想.{0,12}(演绎|剧本|旁白)|"
    r"别.{0,12}(演绎|剧本|旁白)", re.I)
# A message can mention code *and* be about exhaustion. In that case the
# technical mode is the wrong frame: answer the person before the problem.
_DISTRESS = re.compile(
    r"好累|很累|累死|疲惫|撑不住|崩溃|难过|失望|焦虑|孤独|想哭|哭了|"
    r"难受|失败|自责|想死|不想活", re.I)

_FACTS = (
    "【R1-A 事实边界】只把本轮原话、可信记忆与真实工具回执当作事实；"
    "计划、推测、角色想象和行动请求都不是实际发生的事实。"
    "没有回执就不说已经发送、查过、设置好或记得某次；不知道就说不知道，"
    "或用假设语气，不补日期、地点、往事。"
    "分清讨论/设想与实际执行；工具、发送与沉默仍由宿主决定，不在这里增减权限。"
)
_TIER = {
    "unassigned": "没有已验证的关系等级：自然熟悉，不预设亲密、不提共同旧事。",
    "L0": "初识：友好自在，不突然宣称亲密或旧日共同经历。",
    "L1": "熟悉：可以轻松与适度关切，不预设私密约定。",
    "L2": "信任：可直接关心、表达观点；引用记忆仍要有证据。",
    "L3": "亲近：对方明确欢迎时可温柔、带一点私心；不可虚构共同经历。",
    "L4": "更亲近：可自然表达想念与偏爱，称呼随对方习惯；不必每轮暧昧，"
          "不宣称独占，不虚构共同经历，也不替对方做决定。",
}
_CHANNEL = {
    "chat": "单人实时聊天，回答应像正在交谈。",
    "qq_private": "QQ 私聊：少用结构套话和 Markdown 标题，聊天不必以追问收尾。",
    "qq_group": "公共群聊：保持公开场合的自然距离，少用 Markdown，不泄漏未提供给当前场合的私人事实。",
    "initiative": "已由宿主批准的主动交流候选：只决定表达，不宣布已投递，也不扩大联系权限。",
}


@dataclass(frozen=True, slots=True)
class R1Behavior:
    mode: STYLE
    tier: Tier
    guidance: str
    facts: str = ""
    tier_line: str = ""
    channel_line: str = ""
    strategy: str = ""
    formatting: str = ""

    @property
    def planner_notes(self) -> str:
        """Decision-facing subset: no surface-formatting rules for the Planner."""
        return "\n".join(part for part in (
            self.facts, self.tier_line, self.channel_line, self.strategy) if part)


def _trim_to_sentence(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    window = text[:limit]
    for separator in ("。", "；", "\n"):
        index = window.rfind(separator)
        if index >= limit // 2:
            return window[:index + 1].rstrip()
    return window.rstrip("，、 ")


def behavior_r1(system_prompt: str, user_text: str, *,
                channel: Channel = "chat", tier: Tier = "unassigned",
                enabled: bool = True) -> R1Behavior:
    """Build host-authored guidance, never echo arbitrary inbound instructions."""
    if not enabled or not is_zhuangfangyi_prompt(system_prompt):
        return R1Behavior("conversation", "unassigned", "")
    if channel not in _CHANNEL or tier not in _TIER:
        raise ValueError("Invalid R1 channel/tier")
    utterance = user_text[:1600] if isinstance(user_text, str) else ""
    formatting = ""
    if _CREATIVE.search(utterance) and not _NEGATE_CREATIVE.search(utterance):
        mode: STYLE = "creative"
        strategy = (
            "对方明确请求创作或演绎：此轮允许文学性旁白和虚构情节，"
            "但要说清是创作或设想，不能把虚构的场面当作现实已经发生的事。"
        )
    elif _DISTRESS.search(utterance):
        # Mentions of code or a bug do not turn a hard day into a ticket.
        mode = "conversation"
        strategy = (
            "对方在说自己的状态，不是要一份技术方案：先接住他说出的部分，"
            "再看他想不想处理具体问题；技术细节等他主动问，别急着给步骤。"
        )
    elif _TECH.search(utterance):
        if _DETAIL.search(utterance):
            mode = "technical_detail"
            strategy = (
                "对方明确要求深入技术说明：先给核心判断，再按问题复杂度有序展开原理、"
                "步骤及验证办法，不为凑篇幅重复套话。"
            )
        else:
            mode = "technical_concise"
            strategy = (
                "技术话题但没有明确要求长教程：先给直接结论，再给关键依据或至多几个"
                "优先检查点；不要默认展开完整教程；不要每段技术答复末尾惯性加‘你觉得呢’。"
            )
    else:
        mode = "conversation"
        strategy = (
            "普通聊天先回应具体内容，通常一到三句；没有新信息需要确认，"
            "就不必用反问句结尾，别把每次回应变成开放式客服追问。"
        )
    if mode != "creative":
        # Surface formatting has exactly one owner: the Replyer output rule.
        # This sentence only states the anti-theatre intent in a short form.
        formatting = (
            "这是实际沟通，不写括号动作、镜头或内心独白，也不为了显得生动而声称"
            "看到窗外、敲键盘或刚做完实验。"
        )
    tier_line = _TIER[tier]
    channel_line = _CHANNEL[channel]
    guidance = _trim_to_sentence("\n".join(
        part for part in (_FACTS, tier_line, channel_line, strategy, formatting) if part), 560)
    return R1Behavior(mode=mode, tier=tier, guidance=guidance, facts=_FACTS,
                      tier_line=tier_line, channel_line=channel_line,
                      strategy=strategy, formatting=formatting)


# Conservative display-only cleanup. Never rewrite actual claims or fabricate
# tool receipts. Original model text is retained in E1 captures for regression.
_LEADING_THINK_END = re.compile(r"^\s*</think>\s*", re.I)
_LEADING_STAGE = re.compile(
    r"^\s*[（(](?:看着|看向|望向|轻声|低声|柔声|微笑|轻笑|叹息|"
    r"靠在|坐在|起身|抬头|低头|愣|怔|一愣|无奈地笑|她(?:看|想|沉默|遵守|点头)|"
    r"他(?:看|想|沉默|点头))[^（）()\n]{0,110}[）)]\s*"
)


def tidy_r1_reply(system_prompt: str, user_text: str, response: str, *,
                  channel: Channel = "chat", enabled: bool = True) -> str:
    """Remove only unambiguous *leading* theatrical cues in real chat.

    Keep parenthetical technical data and all creative-mode narrative intact.
    A result that contains only stage cues becomes empty; caller may suppress
    sending rather than claim it was a real action.
    """
    if not isinstance(response, str):
        raise ValueError("R1 reply must be text")
    if not enabled:
        return response
    cue = behavior_r1(system_prompt, user_text, channel=channel)
    if not cue.guidance or cue.mode == "creative":
        return response
    cleaned = response
    for _ in range(4):
        before = cleaned
        cleaned = _LEADING_THINK_END.sub("", cleaned, count=1)
        cleaned = _LEADING_STAGE.sub("", cleaned, count=1)
        if cleaned == before:
            break
    return cleaned.strip() if cleaned != response else response
