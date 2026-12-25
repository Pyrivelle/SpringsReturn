"""Pure local checks and lexical matching shared by otherwise isolated stores."""
from __future__ import annotations

import re

_EN = re.compile(r"[a-z0-9][a-z0-9+._-]*|[\u3400-\u9fff]+")
_FILLER = re.compile(r"你还记得|能告诉我|你记得|记得吗|我之前|上次|上回|我们|以前|说过|请问|什么|怎么|哪个|一下|那个|时候|是不是|我(?:不|很|最)?喜欢|我觉得|我希望|我想要|能不能|已经完成")
_COMMON = {"功能", "这个", "一个", "一只", "可以", "现在", "需要", "事情", "已经", "还是", "自己", "最近"}

# Never deliberately archive credentials, private media or deletion requests.
_SENSITIVE = re.compile(
    r"(?i)sk-[a-z0-9_-]{10,}|api[ _-]?key|password|bearer\s+|密钥|密码|验证码|私钥|"
    r"access[_ -]?token|(?:别|不要|不用)(?:再)?(?:记住|记录|保存|记下|记了|记到|记在|记我|记这)|"
    r"忘掉|忘记这|不要存|不留记录|别存|不要写进记忆|不要加入记忆|do not (?:remember|save)|don't (?:remember|save)")


def sensitive(text: str) -> bool:
    return bool(_SENSITIVE.search(text))


def terms(text: str) -> set[str]:
    out = set()
    for token in _EN.findall(_FILLER.sub(" ", text.casefold())):
        if token.isascii():
            if len(token) >= 2:
                out.add(token)
        else:
            out.update(part for i in range(len(token)-1)
                       if (part := token[i:i+2]) not in _COMMON and "的" not in part)
    return out


def lexical(query: str, content: str) -> float:
    q = terms(query)
    if not q:
        return 0.
    d = terms(content)
    common = q & d
    if not common:
        return 0.
    if len(q) <= 2 and q <= d:
        return .94
    if len(common) >= 3:
        # A continuous topic name stays significant even in a long update.
        haystack = _FILLER.sub(" ", content.casefold())
        if any(token[i:i+4] in haystack for token in _EN.findall(_FILLER.sub(" ", query.casefold()))
               if not token.isascii() for i in range(len(token)-3)):
            return .85
    special = any(word.isascii() and (len(word) >= 3 or word.isalpha()) for word in common)
    return min(.95, len(common) / min(len(q), 6) * .76 + (.32 if special else .05))
