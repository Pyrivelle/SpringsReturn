"""Resolve the speaker of a memory without changing the underlying evidence."""
from __future__ import annotations

import re

from .store import Note

PERSON = "[[person]]"
# Earlier importers wrote third-person descriptions beginning with 用户. Limit
# the compatibility rule to sentence subjects, never a free search/replace.
_SUBJECT = re.compile(
    r"(?:^|(?<=[。！？；，])|(?<=认为)|(?<=觉得)|(?<=发现)|(?<=提到)|(?<=表示)|(?<=告诉)|(?<=提醒))"
    r"用户(?!名|体验|界面|手册|协议|条款|隐私|数据|权限|设置|配置|管理|端|画像|账号|帐号|账户|登录|注册|认证|"
    r"数量|数目|群体|群组|反馈|需求|目录|信息|空间|文档|指南|中心|资料|行为|列表|服务|输入|消息|ID)"
    r"(?=[\u3400-\u9fff])")
_QUOTE = re.compile(r'“[^”]*”|「[^」]*」|『[^』]*』|《[^》]*》|"[^"]*"|`[^`]*`')


def _subjects(text: str, replacement: str) -> str:
    spans = [m.span() for m in _QUOTE.finditer(text)]
    return _SUBJECT.sub(lambda m: m[0] if any(a <= m.start() < b for a, b in spans) else replacement, text)


def verbatim(note: Note) -> bool:
    return not note.edited and (note.origin == "explicit" or
                                note.origin == "dream" and note.kind in {"fact", "decision", "preference"})


def template(note: Note) -> str:
    if verbatim(note) or note.edited:
        return note.body
    return _subjects(note.body, PERSON)


def wording(note: Note, name: str, *, editing=False) -> str:
    if verbatim(note):
        return f"{name}说「{note.body}」" if name and not editing else note.body
    return template(note).replace(PERSON, name or "用户")


def edited_text(note: Note, name: str, value: str) -> str:
    """Keep a pre-existing speaker reference when editing the rest of a sentence."""
    original = template(note)
    label = name or "用户"
    value = value.strip()
    if not verbatim(note) and original.startswith(PERSON) and value.startswith(label):
        return PERSON + value[len(label):]
    return value
