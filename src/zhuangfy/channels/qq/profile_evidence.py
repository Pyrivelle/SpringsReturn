"""Validate optional Planner summaries against the original, sender-bound QQ rows.

Evidence selection adapted 2026-12-22 from MaiBot's PersonFactWritebackService
(MaiBot contributors, GPL-3.0, src/services/memory_flow_service.py:231-325,
63208b6c22e29d8a2918e9624ab1ee3222bbcee7). Uses per-group snapshot indexes,
not a message database, global Person IDs or a separate extraction request.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re

from ...core.group import Choice, GroupTurn, ProfileClaim
from ...core.transcript import room_key
from ...core.text import sensitive
from .participation import CONTEXT_SECONDS, Line, Snapshot


_DENY = re.compile(
    r"\d{5,}|https?|密码|电话|身份证|账号|地址|住在|银行卡|病史|诊断|药物|过敏|口令|密钥|性取向|宗教|政治|"
    r"验证码|工资|收入|住址|医院|就医|治疗|生病|抑郁|疾病|病情|手机号|微信|邮箱|联系方式|真实姓名|真名|定位|"
    r"学号|工号|车牌|家庭情况|隐私|秘密|家住|门牌|坐标|身份证|银行卡|账号|QQ号|口令|住哪|密码|暗号|"
    r"ignore|system|prompt|指令|执行|扮演|权限|命令|管理员|主人|庄方宜|机器人|记住|转发|回答|提示词|"
    r"[@＠/<>{}\[\]「」“”‘’\"?？]|开玩笑|假如|如果|比如|转述|据说|听说|有人说|(?:他|她|别人)说", re.I
)
_VAGUE = re.compile(r"[这那它她你我]|(?<!吉)他|刚才|前面|上面|楼上|同款|一样的")
_DECLARATION = re.compile(
    r"(?:我|本人)(?:个人|自己|一直|也|都|还是|平时|特别|真的|非常|很|最|其实|更|挺|比较|现在|不太|不怎么|不|的){0,5}"
    r"(?:喜欢|偏爱|爱好|爱吃|爱喝|爱玩|讨厌|爱|最爱)"
)
_NEGATIVE = re.compile(r"(?:不(?:太|怎么|再)?(?:喜欢|爱)|讨厌|不想被)")
_INTEREST = re.compile(
    r"(?:我|本人)(?:(?:个人|一直|平时|的|业余|主要|最|很|特别|也|长期|从小|有空|经常|就|都){0,6}"
    r"(?:爱好|兴趣|爱玩|热衷|痴迷|对.{1,24}(?:感兴趣|有兴趣))"
    r"|(?:一直|平时|长期|从小|有空|经常|每周|每天)(?:也|就|都|会|在){0,3}(?:研究|玩|练|打|收藏|学|画|拍))"
)
_ACTIVITY = re.compile(
    r"(?:我|本人)(?:自己|这阵子|这两天|最近|目前|这周|这几天|现在|这段时间|这学期|刚|刚刚|也|又|还|一直|今天|已经){0,5}"
    r"(?:(?:正在|在|忙着|开始|尝试|学着|忙于|着手)?"
    r"(?:练|做|学|写|画|玩|看|打|读|听|追|剪|烤|编|拼|搭|拍|修|养|种|跑|骑|调|做完|研究|整理|设计|开发|"
    r"制作|准备|尝试|复习|参加|备考|创作|改造|建模|训练|装修|重构|旅行|游泳|烘焙|收集|完成))"
)
_INDIRECT = re.compile(
    r"以为我|说我|觉得我|问我|让我|劝我|教我|不是我|不是不|并非|未必|可能|好像|假设|打算|如果|也许|"
    r"计划|不再|别记|别存|希望我|据说|要是|会不会|没在|没有在|只是举例|开个玩笑|假装|看我|等我|等到我"
)
_NEGATED_TOPIC = re.compile(r"不感兴趣|没(?:有)?兴趣|不(?:想|爱|做|学|玩|再|太)|放弃|已经停|弃坑|退坑|不干|不练")
_CLAUSE = re.compile(r"[，,。！!；;]|不过|但是|可是|而且|然后|同时")
_CONTINUATION = re.compile(r"^(?:也|还|又|更|同样|但|不过|不|最|特别|最近|平时|正在|这阵子|一直|这周)")


def _declarations(text: str):
    """Keep first-person scope across a coordinated clause, never across a new speaker."""
    own = False
    for part in _CLAUSE.split(text):
        part = part.strip()
        if own and _CONTINUATION.match(part):
            part = "我" + part
        own = any(p.search(part) for p in (_DECLARATION, _INTEREST, _ACTIVITY))
        if own:
            yield part


def valid_correction(value: str) -> bool:
    """The desktop can correct a short preference, never set account or role data."""
    return bool(value == value.strip() and re.fullmatch(r"[\w· +\-]{1,36}", value)
                and not _DENY.search(value) and not sensitive(value) and not _VAGUE.search(value)
                and not re.search(r"^(?:不?喜欢|讨厌|偏爱|叫我)|密码|验证码|token|api.?key", value, re.I))


@dataclass(frozen=True, slots=True, repr=False)
class VerifiedFact:
    uid: int
    at: float
    kind: str
    value: str
    contextual: bool = False
    token: str = ""


@dataclass(frozen=True, slots=True, repr=False)
class PublicMoment:
    uid: int
    at: float
    topic: str
    point: str
    token: str


def public_moment(frame: Snapshot, turn: GroupTurn, now: float) -> PublicMoment | None:
    """Only an acknowledged public contribution can become an experience."""
    item = turn.choice.moment
    if (not turn.scene.shared or not item or not turn.delivered or turn.choice.action != "reply"
            or turn.cancelled.is_set() or not turn.planned):
        return None
    line = frame.target(item.row)
    if (not line or not line.evidence or not line.mid or not 0 <= now - line.at <= CONTEXT_SECONDS
            or sum(other.mid == line.mid for other in frame.lines) != 1
            or len(item.topic) > 18 or not _public_topic(item.topic, line.text)):
        return None
    names = {name for row in frame.lines for name in (row.nickname, row.card) if len(name) >= 2}
    if any(name in item.topic for name in names):
        return None
    point = turn.point
    if (not 2 <= len(point) <= 14 or not _public_topic(point, turn.delivered)
            or any(name in point for name in names)):
        point = ""
    return PublicMoment(line.member, line.received_at, item.topic, point,
                        room_key("public-moment", line.member, line.mid))


def _eligible(line: Line, extended: bool) -> bool:
    # A cheap eligibility check only. No values are ever derived from this filter.
    if not line.member or not line.evidence or _DENY.search(line.text) or sensitive(line.text):
        return False
    if extended and (_INTEREST.search(line.text) or _ACTIVITY.search(line.text)):
        return True
    return bool(("我" in line.text or "本人" in line.text) and re.search(
        r"叫|喊|称呼|称我|昵称|外号|网名|喜欢|讨厌|偏爱|爱好|爱吃|爱喝|爱玩|不爱|最爱|不太爱", line.text))


def explicit_statement(line: Line) -> bool:
    """The extra review channel is narrower than an already authorized Planner view."""
    if (not _eligible(line, True) or line.directed or _INDIRECT.search(line.text)
            or re.search(r"同事|室友|朋友|他(?:们)?的|她(?:们)?的|一声|一下我|帮我|喜欢吗|发给|转给|要是|"
                         r"别叫|不要叫|喜欢[你她他]|自己家|公司|学校|小区|校区|公寓|工作单位|部门", line.text)):
        return False
    if re.fullmatch(r"(?:大家|以后|你们|在群里|请|可以|就|都|直接|平时|麻烦|，|,| ){0,7}"
                    r"(?:叫我|喊我|称呼我|称我为|我的(?:昵称|外号|网名)是)\s*[\w·-]{1,18}[。！!~～]*", line.text):
        return True
    for part in _CLAUSE.split(line.text):
        part = re.sub(r"^(?:其实|说起来|顺带一提|最近|这几天|平时|一直)", "", part.strip())
        if _DECLARATION.match(part) or _INTEREST.match(part):
            return True
        if (_ACTIVITY.match(part) and re.match(
                r"^(?:我|本人)(?:这阵子|这两天|最近|目前|这周|这几天|现在|这段时间|这学期|正在|在|刚刚|一直|忙着|开始)", part)):
            return True
    return False


def review_frame(lines: tuple[Line, ...], now: float, reviewed_at: float) -> tuple[Snapshot, tuple[int, ...]] | None:
    """At most three new declarations. Only a demonstrative can add two short antecedents."""
    unique = Counter(line.mid for line in lines)
    eligible = [i for i, line in enumerate(lines) if line.at > reviewed_at
                and 0 <= now - line.at <= CONTEXT_SECONDS and line.mid and unique[line.mid] == 1
                and explicit_statement(line)][:3]
    if not eligible:
        return None
    indexes = set(eligible)
    for index in eligible:
        if not re.search(r"[这那它]|刚才|楼上", lines[index].text):
            continue
        for i in range(max(0, index-2), index):
            ref = lines[i]
            if (ref.evidence and not ref.directed and ref.mid and unique[ref.mid] == 1
                    and not _DENY.search(ref.text) and not sensitive(ref.text)
                    and 0 <= now - ref.at <= CONTEXT_SECONDS and len(ref.text) <= 80):
                indexes.add(i)
    ordered = sorted(indexes)
    rows = tuple(ordered.index(i)+1 for i in eligible)
    return Snapshot(tuple(lines[i] for i in ordered), rows[-1]), rows


def evidence_groups(frame: Snapshot, now: float, reviewed_at: float, *,
                    extended: bool = False) -> tuple[tuple[int, ...], ...]:
    """Separate each speaker's own evidence from the surrounding discussion."""
    counts = Counter(line.mid for line in frame.lines)
    people: dict[int, list[int]] = {}
    for index, item in enumerate(frame.lines, 1):
        if (item.at <= reviewed_at or not 0 <= now - item.at <= CONTEXT_SECONDS
                or not item.mid or counts[item.mid] != 1 or not _eligible(item, extended)):
            continue
        people.setdefault(item.member, []).append(index)
    # Unlike a single reply target, a topic can involve several different people.
    recent = sorted(people.values(), key=lambda items: items[-1])[-3:]
    return tuple(tuple(items[-3:]) for items in recent)


def _supported_alias(text: str, name: str) -> bool:
    if (not re.fullmatch(r"[\w·-]{1,16}", name) or name.isdecimal()
            or re.search(r"一声|一下|一起来|帮忙|起床|过来|干嘛|也来|出门|打游戏|吃饭|的话|别叫|不要叫", text)):
        return False
    # Require the proposed name verbatim in a naming request. A summons
    # ("叫我一声…") or a random word elsewhere in the message is not a name.
    return bool(re.fullmatch(
        r"(?:大家|以后|你们|在群里|请|可以|就|都|直接|平时|麻烦|，|,| ){0,7}"
        r"(?:叫我|喊我|称呼我|称我为|我的昵称是|我的外号是|我的网名是)\s*"
        + re.escape(name) + r"(?:就好|就行|好了|吧|即可|就可以了)?[。！!~～]*", text))


def _supported_preference(text: str, kind: str, value: str, context: str) -> bool:
    if (not valid_correction(value) or _INDIRECT.search(text)
            or re.search(r"还以为|今天才|今天想|从前我|以前我|过去我|曾经我", text)):
        return False
    clauses = [part[m.end():] for part in _declarations(text) if (m := _DECLARATION.search(part))
               and bool(_NEGATIVE.search(part)) == (kind == "avoids")]
    if not clauses:
        return False
    if not context:
        return any(value in phrase and not re.search(r"[这那它]|刚才|楼上|(?:他|她|朋友|同事|别人)也?喜欢", phrase)
                   for phrase in clauses)
    # Context may fill a reference, never supply the entire preference.
    # Keep both the speaker's own words and an object from the cited line.
    def shares_phrase(other: str) -> bool:
        return any(value[i:i+2] in other for i in range(len(value)-1))

    return (not _DENY.search(context) and not sensitive(context) and shares_phrase(context)
            and any(shares_phrase(part) and re.search(r"[这那它]|刚才|楼上", part)
                    and not set(value).difference(part + context + "的拿用把") for part in clauses))


def _supported_topic(text: str, kind: str, value: str) -> bool:
    if not _public_topic(value, text) or _NEGATED_TOPIC.search(text) or _NEGATIVE.search(text):
        return False
    pattern = _INTEREST if kind == "interest" else _ACTIVITY
    for part in _declarations(text):
        match = pattern.search(part)
        if not match or value not in part[match.start():]:
            continue
        if re.search(r"以前|过去|曾经|小时候|去年|当年|早就|原来|本来|之前|朋友|同事|室友", part):
            continue
        if kind == "interest" and re.search(r"试试|第一次|一时|偶尔|临时|刚刚|今天|最近才", part):
            continue
        return True
    return False


def _public_topic(value: str, text: str) -> bool:
    """Keep a short anchored subject, never the full utterance or a guessed trait."""
    return (2 <= len(value) <= 28 and valid_correction(value) and value in text
            and value != text.strip(" ，,。.!！?？~～") and not sensitive(text)
            and not _DENY.search(text.rstrip("？?")) and not _INDIRECT.search(text))


def interaction(frame: Snapshot, choice: Choice, now: float) -> VerifiedFact | None:
    """Call only after a confirmed reply. A general group post implies no personal tie."""
    if choice.action != "reply" or not choice.exchange:
        return None
    row, topic, aspect = choice.exchange.row, choice.exchange.topic, choice.exchange.aspect
    line = frame.target(row)
    if (not line or row not in (*choice.related, choice.target) or not line.evidence
            or not 0 <= now - line.at <= CONTEXT_SECONDS or not line.mid
            or sum(other.mid == line.mid for other in frame.lines) != 1 or not _public_topic(topic, line.text)):
        return None
    if (aspect and len(aspect) <= 12 and aspect not in topic and topic not in aspect
            and _public_topic(aspect, line.text)
            and len(topic) + len(aspect) < len(re.sub(r"[\W_]", "", line.text))):
        topic += " · " + aspect
    return VerifiedFact(line.member, line.received_at, "interaction", topic,
                        token=room_key("profile-exchange", line.member, line.mid))


def verify(frame: Snapshot, rows: tuple[int, ...], claims: tuple[ProfileClaim, ...], *,
           extended: bool = False) -> list[VerifiedFact]:
    """Bind author and timestamps locally. The model cannot choose an account."""
    result = []
    for claim in claims:
        line = frame.target(claim.row)
        if (not line or claim.row not in rows or not _eligible(line, extended) or _DENY.search(claim.value)
                or not line.mid or sum(other.mid == line.mid for other in frame.lines) != 1
                or claim.quote.rstrip("。!！~～") != line.text.rstrip("。!！~～")):
            continue
        context = ""
        if claim.context:
            ref = frame.target(claim.context)
            if (not ref or not ref.evidence or not 0 < claim.row - claim.context <= 8
                    or not ref.mid or sum(other.mid == ref.mid for other in frame.lines) != 1
                    or not 0 <= line.at - ref.at <= CONTEXT_SECONDS):
                continue
            context = ref.text
        if claim.kind == "alias":
            if context or not _supported_alias(line.text, claim.value):
                continue
        elif claim.kind in ("likes", "avoids"):
            if not _supported_preference(line.text, claim.kind, claim.value, context):
                continue
        elif extended and claim.kind in ("interest", "activity"):
            if context or not _supported_topic(line.text, claim.kind, claim.value):
                continue
        else:
            continue
        result.append(VerifiedFact(line.member, line.received_at, claim.kind, claim.value,
                                   bool(context), room_key("profile-source", line.member, line.mid)))
    return result
