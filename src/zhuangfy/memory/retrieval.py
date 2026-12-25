"""Conservative local shortlist and an optional deliberate search of primary turns."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re
import time

from ..core.text import lexical, terms
from ..core.experience import interval, reflection
from .store import Book, KINDS, Note, explicit, sensitive
from .vectors import Encoder
from .wording import wording

_FOLLOW = re.compile(r"^(?:那|这个|刚才|还是|接着|继续|然后|之前|具体|后来|上回|上次|它|那个|接下来)"
                     r"(?:个|事|件|呢|么|后来|具体|做|说|方案|到底|要|当时|该|怎样|怎么样|怎么|实现|办|的|了|[，。！？?、,\s])*$")
_NAME = re.compile(r"称呼|叫我|我叫什么|我的名字|我是谁|我的昵称")
_SMALL = re.compile(r"^(?:哦|嗯|好|好的|知道了|行|明白|好吧|谢谢|哈哈|你好|在吗|晚安|早上好|OK|ok)[呀啊呢吧哦啦哈。！？!~～\s]*$")
_PERSONAL = re.compile(r"[给替帮为]我|我.{0,12}(?:[？?吗呢]|如何|什么|哪些|哪个|怎样)|咱|帮忙|适合|推荐|偏好|习惯|上次|记得")


def rank(query: str, notes: list[Note], encoder: Encoder | None, *, limit=3) -> list[Note]:
    if not notes or not query.strip() or _SMALL.fullmatch(query):
        return []
    # Always consider lexical matches across the entire store, including old corrections.
    labels = [lexical(query, n.slot+" "+n.cues) for n in notes]
    words = [max(lexical(query, n.body), label) for n, label in zip(notes, labels)]
    docs = [s for n in notes for s in (n.body, n.cues or n.body)]
    dense = encoder.scores(query, docs) if encoder else [0.] * len(docs)
    strengths = [max(dense[i:i+2]) for i in range(0, len(dense), 2)]
    runner_up = sorted(strengths, reverse=True)[1] if len(notes) > 1 else 0.
    scored = []
    for i, n in enumerate(notes):
        if not n.active or n.kind not in KINDS:
            continue
        meaning = strengths[i]
        word = words[i]
        name = n.slot == "称呼" and _NAME.search(query)
        # The raw scores are retained. A vector rank of 1 is insufficient by itself.
        # A clear semantic lead can connect a personal request to a preference
        # even if the stored phrasing differs. A lone generic bigram is weak.
        distinct = (_PERSONAL.search(query) and meaning >= .59 and meaning - runner_up >= .08)
        overlap = meaning >= .54 and (labels[i] >= .17 or word >= .36)
        if not name and word < .55 and meaning < .64 and not (distinct or overlap):
            continue
        score = 2. if name else max(word, meaning) + min(word, meaning)*.32
        scored.append((score, n.created, n))
    ranked, seen = [], set()
    for _, _, note in sorted(scored, key=lambda v: v[:2], reverse=True):
        key = note.slot or note.body
        if key in seen:
            continue
        seen.add(key)
        ranked.append(note)
        if len(ranked) == limit:
            break
    return ranked


def render(note: Note, name: str = "") -> str:
    source = {"legacy": "旧版已确认", "explicit": "本人原话",
              "dream": "整理摘要"}.get(note.origin, "本地")
    if note.edited:
        source = "本人修订"
    date = datetime.fromtimestamp(note.created).strftime("%Y-%m-%d")
    end = datetime.fromtimestamp(note.expires).strftime(" 至 %Y-%m-%d") if note.expires else ""
    body = " ".join(wording(note, name).split())
    return f"{date}{end} · {KINDS[note.kind]} · {source}　{body}"


@dataclass(frozen=True, repr=False)
class Result:
    items: tuple[str, ...]
    method: str
    ms: int


class Retrieval:
    def __init__(self, book: Book, encoder: Encoder | None):
        self.book, self.encoder = book, encoder
        self.revision = -1

    def search(self, query: str, *, manual=False, name="") -> Result:
        started = time.monotonic()
        policy = self.book.policy()
        empty = Result((), "跳过", 0)
        if self.revision != policy.revision:
            if self.encoder:
                self.encoder.clear()
            self.revision = policy.revision
        if (not policy.enabled or not query.strip() or _SMALL.fullmatch(query.strip())
                or sensitive(query) or (not manual and explicit(query))):
            return empty
        self.book.collect()
        notes = self.book.notes()
        query = query.strip()[:512]
        if name and query.startswith(name):
            # The speaker is shared by every note. Search for the topic, not
            # the account label, so a name alone cannot match every record.
            query = query[len(name):].lstrip(" 的，,：:")
        follow = bool(_FOLLOW.fullmatch(query))
        # Complete new questions, especially a topic change, stand on their own.
        if follow:
            previous = self.book.history(limit=1)
            if previous:
                query = previous[0].question[:270] + " " + query
        looking_back = not manual and reflection(query)
        if looking_back:
            start, end = interval(query)
            picks = [n for n in notes if n.kind in ("experience","episode") and n.origin == "dream"
                     and n.sources and start <= datetime.fromtimestamp(n.created).date() <= end][:3]
        else:
            picks = rank(query, notes, self.encoder, limit=4 if manual else 3)
        if follow and not picks:
            picks = [n for n in notes if n.kind == "topic"][:1]
        items = [render(n, name) for n in picks]
        if manual:
            # Include exact user and assistant sides together only on deliberate lookup.
            used = {seq for n in picks for seq in n.sources}
            matched = [(lexical(query, p.question + " " + p.answer), p)
                       for p in self.book.history(limit=800) if p.seq not in used]
            for score, pair in sorted(matched, key=lambda item: -item[0])[:2]:
                if score < .50:
                    break
                when = datetime.fromtimestamp(pair.created).strftime("%Y-%m-%d")
                items.append(f"{when} · 历史原文节选　{name or '对方'}：{pair.question[:170]}　已送达回复：{pair.answer[:170]}")
        if self.book.policy().revision != policy.revision:
            return empty
        method = "本地语义+文字" if self.encoder and not self.encoder.failed and notes else "本地文字"
        if looking_back:
            method = "已确认经历"
        included = []
        for item in items:
            if sum(len(s)+1 for s in included) + len(item) <= 1450:
                included.append(item)
        return Result(tuple(included), method, int(1000*(time.monotonic()-started)))
