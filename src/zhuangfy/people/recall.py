"""Local public facts. The caller supplies an authenticated, room-scoped subject.

No access to the owner's Book, conversation history, network or model clients.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import time
import unicodedata

from ..core.text import lexical, sensitive, terms


KINDS = {"alias": "本人称呼", "likes": "喜欢", "avoids": "不喜欢", "interest": "长期兴趣",
         "activity": "提过在做", "interaction": "近期聊过"}
EXTRA_KINDS = frozenset({"interest", "activity", "interaction"})
STABLE = frozenset({"alias", "likes", "avoids", "interest"})
STABLE_DAYS = 180
MAX_PROFILES = 3
MAX_DETAILS = 3
RECENT_DAYS = 30
DAY = 86400
_ASKS = (
    (r"我(?:平时|一般|最|不|都|比较|最不|通常){0,3}(?:喜欢|爱|讨厌|偏爱)(?:什么|啥|哪些|哪种)"
     r"|我的(?:喜好|偏好|口味)", {"likes", "avoids"}),
    (r"我的(?:兴趣|爱好)|我(?:有|对)(?:哪些|什么|啥).{0,4}兴趣", {"interest", "likes"}),
    (r"我(?:最近|这阵子|之前|这几天|上次)(?:都|正)?在?(?:忙|做|学|练)(?:些|点)?(?:什么|啥|哪)", {"activity"}),
    (r"我(?:们|和你|跟你)(?:上次|之前|上回|最近)(?:都|一起)?聊(?:了|过|的)?(?:什么|啥|哪)"
     r"|(?:上次|之前|上回)我(?:们|和你|跟你)聊", {"interaction"}),
)


def _requested(query: str) -> set[str]:
    """Only the focus speaker's own question can widen their topic search."""
    current = query.partition("\n")[0]
    if re.search(r"群友|所有人|大家|每个人|他人|别人|转述|他说|她说|[“「\"『]", current):
        return set()
    return {kind for pattern, kinds in _ASKS if re.search(pattern, current) for kind in kinds}


def slot_for(kind: str, value: str) -> str:
    """There is one preferred name, but a separate polarity per subject."""
    if kind not in KINDS:
        raise ValueError("unsupported person fact")
    if kind == "alias":
        return "alias"
    normalized = unicodedata.normalize("NFKC", " ".join(value.split())).casefold()
    return ("preference" if kind in STABLE else kind) + ":" + normalized


@dataclass(frozen=True, slots=True, repr=False)
class Detail:
    kind: str
    value: str
    at: float
    expires: float
    source: str
    times: tuple[float, ...]

    @property
    def slot(self) -> str:
        return slot_for(self.kind, self.value)

    @property
    def label(self) -> str:
        return KINDS[self.kind]


def _semantic(details, text, encoder):
    """Only an already resolved speaker's own current topic may add one high-confidence result."""
    query = text.partition("\n")[0].strip(" ，,。!！?？")
    if (not encoder or not 2 <= len(query) <= 72 or sensitive(query) or not terms(query)
            or re.search(r"群友|别人|大家|所有人|他人|转述|他说|她说|[“「\"『]", query)):
        return None
    candidates = [item for item in details if item.kind in ("likes", "avoids", "interest", "activity")][:12]
    if not candidates:
        return None
    scores = encoder.similarities(query, [item.value for item in candidates])
    best = sorted(zip(scores, candidates), key=lambda pair: pair[0], reverse=True)
    if not best or best[0][0] < .74 or (len(best) > 1 and best[0][0] - best[1][0] < .045):
        return None
    return best[0][1]


def select(details: tuple[Detail, ...], topic: str | None, *, limit: int = MAX_DETAILS,
           focus: bool = True, encoder=None) -> list[Detail]:
    """Rank only a known participant's own facts, keeping unrelated ones off the prompt."""
    if limit <= 0:
        return []
    query = (topic or "").casefold()
    asked = _requested(query) if focus else set()
    ranked = []
    for item in details:
        if item.kind == "alias":
            score = 2.
        else:
            score = 1. if item.value.casefold() in query else lexical(query, item.value)
            if item.kind in asked:
                score += .85
            if topic is not None and score <= 0:
                continue
        ranked.append((score, min(len(item.times), 3), item.at, item))
    if (focus and query and encoder and not asked and len(ranked) < limit
            and not any(item.kind != "alias" for _, _, _, item in ranked)):
        if item := _semantic(details, query, encoder):
            ranked.append((.4, len(item.times), item.at, item))
    ranked.sort(key=lambda x: x[:3], reverse=True)
    return [row[-1] for row in ranked[:limit]]


def reference(details: tuple[Detail, ...], topic: str | None, *, focus: bool = True, encoder=None) -> dict[str, str]:
    fields: dict[str, list[str]] = {}
    for item in select(details, topic, focus=focus, encoder=encoder):
        value = item.value
        if item.kind not in STABLE:
            value += time.strftime("（%m-%d）", time.localtime(item.at))
        fields.setdefault(item.label, []).append(value)
    return {label: "、".join(values) for label, values in fields.items()}
