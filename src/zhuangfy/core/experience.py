"""Recognize requests about the character's actual interactions, without reading any store."""
from __future__ import annotations

from datetime import date, timedelta
import re

_DAY = re.compile(r"今天|今日|今晚|这一天|昨天|昨日|昨晚|前天|最近|这几天")
_ASK = re.compile(r"(?:你|小庄|庄方宜|咱们|我们).{0,8}(?:过得|过的|都聊|聊过|都干|都做|在忙|经历|有啥|发生|"
                  r"有什么(?:好玩|有趣|趣事|新鲜)|说了什么|聊了|干了|做了|都在忙|印象最深|都在聊)|"
                  r"(?:过得|过的)(?:怎么|如何|还好|好吗)|有什么(?:趣事|有趣的事|新鲜事)")


def reflection(text: str) -> bool:
    return bool(len(text) <= 64 and _DAY.search(text) and _ASK.search(text)
                and not re.search(r"帮我|别人的|[他她]们|我今天过|不要|不想|你觉得我|她今天|他今天", text))


def interval(text: str) -> tuple[date, date]:
    today = date.today()
    for words, offset in ((("前天",), 2), (("昨天", "昨日", "昨晚"), 1),
                          (("今天", "今日", "今晚", "这一天"), 0)):
        if any(w in text for w in words):
            return today - timedelta(days=offset), today - timedelta(days=offset)
    return today - timedelta(days=6), today
