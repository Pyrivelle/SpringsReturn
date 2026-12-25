"""Local name for one already bound main conversation. Never an identity credential."""
from __future__ import annotations

from dataclasses import dataclass, field
import unicodedata


def normalize_name(raw: str) -> str:
    if type(raw) is not str or any(unicodedata.category(c).startswith("C") for c in raw):
        raise ValueError("无效称呼")
    name = unicodedata.normalize("NFC", raw.strip())
    if name and (len(name) > 24 or not any(c.isalnum() for c in name)
                 or any(not (c.isalnum() or c in " ·・-_.’'" or unicodedata.category(c).startswith("M"))
                        for c in name)):
        raise ValueError("请填写 1–24 个字的姓名或昵称")
    return name


@dataclass(frozen=True, slots=True)
class Contact:
    name: str = field(default="", repr=False)
    in_chat: bool = False

    @staticmethod
    def key(primary: str) -> str:
        return "main_contact.v1." + primary

    @classmethod
    def read(cls, options: dict, primary: str):
        value = options.get(cls.key(primary))
        if not isinstance(value, dict):
            return cls()
        try:
            name = normalize_name(value.get("name", ""))
        except ValueError:
            return cls()
        return cls(name, bool(name) and value.get("in_chat") is True)

    def save(self, store, primary: str):
        name = normalize_name(self.name)
        store.save_options(**{self.key(primary): {"name": name, "in_chat": bool(name) and self.in_chat is True}})
