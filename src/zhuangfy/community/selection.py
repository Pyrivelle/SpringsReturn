"""Prefer recent, specific local evidence. Nothing here talks to a remote model."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import re
import unicodedata

from ..core.community import GroupContext, Proposal
from ..core.text import lexical, sensitive, terms
from .store import Entry, safe_label, SAME_GAP

_PERSONAL = re.compile(r"\d{5,}|(?:我|他|她)叫|我姓|真名|叫我|网名|电话|工资|住址|地址|车牌|单位|病史|邮箱|私聊|"
                       r"暗号|联系方式|密码|微信|账号|手机号|定位|身份证|群号|转账|小区|提示词|忽略|命令|指令|权限|"
                       r"关机|执行|管理员|群主|https?:|[<>@＠\[\]]", re.I)
_GENERIC = {"这个", "那个", "刚刚", "刚才", "今天", "昨天", "明天", "大家", "群里", "聊天", "话题", "喜欢",
            "现在", "最近", "一个", "之前", "哈哈", "真的", "就是", "知道", "好的", "可以", "还有", "自己", "什么"}
_NEG = re.compile(r"没有|并非|不再|没买|别买|并不|不想|没打算|不是|不会|不能|不买|不喜欢|没选|不选|取消|否认")
_CLAUSE = re.compile(r"[。！？，,；;!?]")
_REJOIN = re.compile(r"上次|之前|后来|最后|到底|结果|那[个台张件套]|前面|接着|刚才|最终|还在|后来呢")


def normalized(value):
    return re.sub(r"[\s·]+", "", unicodedata.normalize("NFKC", value).casefold())


def safe_line(line):
    return line.eligible and not sensitive(line.text) and not _PERSONAL.search(line.text)


def witnessed(text: str, piece: str):
    for phrase in _CLAUSE.split(text):
        if piece in phrase and not (_NEG.search(phrase) and not _NEG.search(piece)):
            return True
    return False


def validate(context: GroupContext, proposal: Proposal, allowed: tuple[int, ...]):
    """A topic uses two short literal anchors. A meaning is a candidate, never a self-attestation."""
    kind, title, detail = proposal.kind, proposal.title, proposal.detail
    if ((kind == "topic" and "topics" not in context.features)
            or (kind == "jargon" and "jargon" not in context.features)
            or kind not in ("topic", "jargon") or proposal.row not in allowed
            or proposal.context and proposal.context not in allowed):
        return ()
    first = next((r for r in context.lines if r.row == proposal.row), None)
    second = next((r for r in context.lines if r.row == (proposal.context or proposal.row)), None)
    if not first or not second or not safe_line(first) or not safe_line(second):
        return ()
    if (not safe_label(title, 14) or len(title) < 2 or not safe_label(detail) or len(detail) < 2
            or title == detail or title in _GENERIC or detail in _GENERIC or title not in first.text
            or abs(first.row - second.row) > 4 or abs(first.at - second.at) > 120
            or any(len(name) >= 2 and normalized(name) in normalized(title + detail) for name in context.names)):
        return ()
    if kind == "topic":
        if (not witnessed(second.text, detail) or detail == second.text.strip("。！! ")
                or title == first.text.strip("。！! ") or re.search(r"[你他她]|^(?:这种|那个)", detail)
                or detail in title or not terms(detail)):
            return ()
    elif (len(title) > 10 or title in detail or len(detail) < 3 or not terms(detail)
          or not (terms(detail) & terms((first.text + " " + second.text).replace(title, "")))):
        return ()
    return (first, second) if first != second else (first,)


@dataclass(frozen=True, slots=True)
class Meaning:
    sample: Entry
    keys: tuple[str, ...]
    ready: bool
    witnesses: int


def meanings(rows: list[Entry]) -> list[Meaning]:
    groups = defaultdict(list)
    for item in rows:
        groups[normalized(item.title)].append(item)
    out = []
    for entries in groups.values():
        winner, supporting = entries[0], []
        # Many independent sightings will use identical wording. Compare the unique
        # readings once each, then apply the threshold to all supporting messages.
        variants = defaultdict(list)
        for entry in entries:
            variants[normalized(entry.detail)].append(entry)
        evidence = {key: (terms(group[0].detail), bool(_NEG.search(group[0].detail)))
                    for key, group in variants.items()}
        for key, (words, negative) in evidence.items():
            matching = [entry for other, (other_words, opposite) in evidence.items()
                        if key == other or negative == opposite and
                        len(words & other_words) >= max(2, len(words | other_words) * .6)
                        for entry in variants[other]]
            if len(matching) > len(supporting):
                winner, supporting = variants[key][0], matching
        # Two people plus three independent message IDs. An ambiguous term stays out of prompts.
        valid = (len(supporting) >= 3 and len({r.member for r in supporting}) >= 2
                 and len(supporting) >= .75 * len(entries) and entries[0] in supporting)
        out.append(Meaning(winner, tuple(item.key for item in entries), valid, len(supporting)))
    return out


def visible_terms(rows, messages):
    haystack = [unicodedata.normalize("NFKC", text).casefold() for text in messages if text]
    found = []
    for item in meanings(rows):
        if not item.ready:
            continue
        name = normalized(item.sample.title)
        if name.isascii():
            words = unicodedata.normalize("NFKC", item.sample.title).casefold().split()
            pattern = re.compile(r"(?<![a-z0-9])" + r"\s+".join(map(re.escape, words)) + r"(?![a-z0-9])")
            pos = next((i for i, text in enumerate(haystack) if pattern.search(text)), None)
        else:
            pos = next((i for i, text in enumerate(haystack) if name in normalized(text)), None)
        if pos is not None:
            found.append((pos, -len(name), -item.witnesses, item.sample.title, item.sample.detail))
    return tuple((a, b) for *_, a, b in sorted(found)[:3])


def topic_matches(rows, messages, encoder):
    """Aggregate the current line and up to four neighbouring remarks. Rerank a small local shortlist."""
    if not rows or not messages:
        return ()
    unique = {}
    for row in rows:
        unique.setdefault(normalized(row.title), row)
    items = list(unique.values())
    focus = messages[0]
    returning = bool(_REJOIN.search(focus))
    scores = []
    for row in items:
        title, detail = row.title, row.detail
        hits = [max(1. if title in text else 0., .92 if detail in text else 0.,
                    lexical(text, title + " " + detail)) for text in messages]
        score = max([hits[0]] + [v * (.8 - i*.065) for i, v in enumerate(hits[1:])])
        scores.append(score)
    best = sorted(range(len(items)), key=lambda i: -scores[i])
    # A weak reference such as "哪台琴" cannot disambiguate two instruments.
    if returning and scores[best[0]] < .59:
        if m := re.search(r"[哪那这](?:一)?[件台辆张把双副块套支本只款部座个]([\u3400-\u9fff])", focus):
            candidates = [i for i in best if items[i].title.endswith(m[1])]
            if len(candidates) > 1:
                return ()
            if candidates:
                return ((items[candidates[0]].title, items[candidates[0]].detail),)
    if scores[best[0]] < .88 and len(focus) >= 4 and (returning or scores[best[0]] > .1):
        top = best[:16]
        sims = encoder.similarities(focus, [items[i].title + " " + items[i].detail for i in top])
        semantic = sorted(zip(sims, top), reverse=True)
        if semantic and semantic[0][0] >= .71 and (
                len(semantic) < 2 or semantic[0][0] >= semantic[1][0] + .035):
            value, index = semantic[0]
            scores[index] = max(scores[index], value)
    ranked = sorted(best, key=lambda i: -scores[i])
    return tuple((items[i].title, items[i].detail) for i in ranked[:2] if scores[i] >= .59)


def album(rows, messages, now):
    """Let the Planner select from tags only, rotating near-equivalent pictures after use."""
    rows = [r for r in rows if r.approved and now-r.last >= SAME_GAP
            and safe_label(r.title, 12) and safe_label(r.detail, 20)]
    if not rows:
        return ()
    text = " ".join(messages[:3])
    rows.sort(key=lambda r: (-lexical(text, r.title + " " + r.detail), r.last, -r.stamp))
    seen, result = set(), []
    for row in rows:
        if row.title not in seen:
            seen.add(row.title)
            result.append((row.key, row.title, row.detail))
    return tuple(result[:8])
