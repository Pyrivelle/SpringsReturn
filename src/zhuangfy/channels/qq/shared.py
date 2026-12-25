"""One-way recall from currently verified shared groups into the bound owner's main chat."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import json
import re

from ...core.text import sensitive
from ...core.experience import interval, reflection
from ...people.recall import reference
from .profile_evidence import valid_correction
from .profiles import GroupProfiles, group_key, member_key

_ASK = re.compile(r"[？?]|什么|哪些|哪种|叫啥|是谁|啥|怎么样|怎么称呼|告诉我|还记得|知道吗|说说|聊聊|介绍一下|吗[。！! ]*$")
_KIND = {
    "alias": re.compile("称呼|昵称|叫|是谁|名字|外号"),
    "likes": re.compile("爱吃|爱喝|爱玩|喜欢|喜好|口味|偏好|最爱|爱好|兴趣|讨厌|不爱"),
    "activity": re.compile("近况|最近|这阵子|这几天|在忙|在做|在练|在学|怎么样"),
}
_ALL = re.compile("说说|介绍一下|还记得|了解|知道|怎么样|是谁|聊聊")
_WHEN = re.compile("刚才|刚刚|刚聊|之前|还记得|记不记得|上次|上回|前面|先前|那天|昨晚|昨天|聊过|说过")
_OWN = re.compile("我和你|你和我|我跟你|你跟我|咱俩|我俩|你回我|我问你|你对我")
_ROOM = re.compile(r"群聊|群友|群中|群内|群里|群上|[0-9]群|那个群|这个群|在群|同一个群|咱们群|我们群")
_NUM = re.compile(r"(?<!\d)(\d{4,12})(?:群|号群)|群(?:号|聊)?[ \-]*(\d{4,12})(?!\d)")


def _kinds(text: str) -> set[str]:
    if not _ASK.search(text):
        return set()
    requested = {key for key, pattern in _KIND.items() if pattern.search(text)}
    if "likes" in requested:
        requested.update(("avoids", "interest"))
    if not requested and _ALL.search(text):
        requested.update(("alias", "likes", "avoids", "interest", "activity"))
    return requested


def relevant_groups(text: str, groups: tuple[int, ...]) -> tuple[int, ...]:
    """Do not query QQ for routine chat. A room number narrows but never authorizes access."""
    if not text or len(text) > 320 or sensitive(text) or not groups:
        return ()
    explicit = {a or b for a, b in _NUM.findall(text)}
    if explicit:
        matches = tuple(gid for gid in groups if str(gid) in explicit or str(gid)[-4:] in explicit)
        return matches if len(matches) == 1 else ()
    if _ROOM.search(text) or _WHEN.search(text) or _kinds(text) or reflection(text):
        return groups
    return ()


def _named(text: str, name: str) -> bool:
    if not 2 <= len(name) <= 24 or not valid_correction(name):
        return False
    if name in {"大家", "群里", "群友", "庄方宜", "小庄", "方宜", "最近", "什么", "喜欢", "知道", "之前"}:
        return False
    return bool(re.search(r"(?<![a-z0-9_])" + re.escape(name)
                          + r"(?=$|[\s，,。?？!！、：:的嘛吗呢啊呀]|都|爱|喜欢|最|不|还|平时|一般|这|上次|上回|刚|说|提|在|叫|有|是|怎么|这个|之前|最近|昨天|想|会|讨厌)", text, re.I))


def _on_date(text: str, stamp: float) -> bool:
    day = datetime.fromtimestamp(stamp).date()
    if reflection(text):
        start, end = interval(text)
        return start <= day <= end
    for words, offset in ((("今天", "今日", "今晚"), 0), (("昨天", "昨晚", "昨日"), 1), (("前天",), 2)):
        if any(w in text for w in words):
            return day == date.today() - timedelta(days=offset)
    return True


def recall(book: GroupProfiles, bot: int, owner: int, groups: tuple[int, ...], text: str) -> str:
    """The caller has already verified the bot and owner in every supplied group."""
    if not bot or not owner or bot == owner or not book.path.is_file():
        return ""
    personal = reflection(text)
    kinds = set() if personal else _kinds(text)
    matches, public = [], []
    for index, gid in enumerate(groups, 1):
        scope, self_key = group_key(bot, gid), member_key(bot, gid, owner)
        if kinds:
            for person in book.list(scope):
                names = (person.facts.get(field, "") for field in ("alias", "card", "nick"))
                name = next((s for s in names if _named(text, s)), "")
                if not name or person.member == self_key:
                    continue
                details = tuple(d for d in person.details if d.kind in kinds and valid_correction(d.value))
                matches.append((name, reference(details, None)))
        for member, at, topic, point in book.moments(scope):
            if not _on_date(text, at) or not valid_correction(topic):
                continue
            if _OWN.search(text) and member != self_key:
                continue
            if not (personal or _ROOM.search(text) or _NUM.search(text) or topic.casefold() in text.casefold()):
                continue
            item = {"群内话题": topic, "时间": datetime.fromtimestamp(at).strftime("%m-%d %H:%M")}
            if len(groups) > 1:
                item["本次群序号"] = index
            if point and valid_correction(point):
                item["庄方宜回应要点"] = point
            if member == self_key:
                item["话题来自当前对话者"] = True
            public.append((topic.casefold() in text.casefold(), at, item))
    if matches:
        if len(matches) != 1:
            data = {"说明": "有多个相符的群友或群，请先核对群和群名片，不要合并。"}
        else:
            name, fields = matches[0]
            data = {"明确问及的群友": name, "其本人公开提过": fields or "没有相符记录"}
    elif public and (not kinds or re.search(r"聊|话题|说过|发言|你回|你说|你觉得|讨论", text)):
        public.sort(key=lambda item: item[:2], reverse=True)
        data = {"你确实参与过的公开讨论": [row[2] for row in public[:4]]}
    else:
        return ""
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))
