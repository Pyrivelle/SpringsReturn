"""Compact native search receipts. No page bodies, tool payloads or reasoning."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import re
from urllib.parse import urlsplit


def public_url(value: object) -> str:
    """Only allow clickable public HTTPS links. Never fetch a supplied URL here."""
    if (not isinstance(value, str) or len(value) > 1024 or not value.startswith("https://")
            or any(not c.isprintable() or c.isspace() or c in '<>"\\' for c in value)):
        return ""
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").lower()
        if (parts.username is not None or parts.password is not None or parts.port not in (None, 443)
                or not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]*", host)
                or host.endswith((".localhost", ".local", ".internal", ".lan", ".home", ".test"))):
            return ""
        if re.search(r"(?:^|&)(?:key|api_key|token|access_token|password|signature)=", parts.query, re.I):
            return ""
    except ValueError:
        return ""
    return value


def sensitive(text: str) -> bool:
    return bool(re.search(
        r"(?i)(?:\b(?:sk-[\w-]{10,}|bearer\s+\S+|[a-z]+://[^/\s]*@)|\S+@\S+\.\S+|"
        r"(?<!\d)\d{9,}(?!\d)|(?:口令|密码|验证码|密钥|token|api[_ -]?key)\s*[:：=]\s*\S+)", text))


@dataclass(frozen=True, slots=True, repr=False)
class WebUse:
    searches: int = 0
    pages: int = 0
    queries: tuple[str, ...] = ()
    citations: tuple[tuple[str, str], ...] = ()  # HTTPS URL, title
    issue: str = ""

    @property
    def label(self) -> str:
        chunks = []
        if self.searches:
            chunks.append(f"联网搜索 {self.searches} 次")
        if self.pages:
            chunks.append(f"网页操作 {self.pages} 次")
        if self.citations:
            chunks.append(f"{len(self.citations)} 个来源")
        if self.issue:
            chunks.append("本轮搜索不可用" if self.issue == "unsupported" else "联网未完成")
        return " · ".join(chunks)

    def dump(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, separators=(",", ":")) if self.label else ""

    @classmethod
    def read(cls, raw: str) -> WebUse:
        if not raw or not isinstance(raw, str) or len(raw) > 32768:
            return cls()
        try:
            data = json.loads(raw)
            searches, pages = data["searches"], data["pages"]
            if (any(type(n) is not int or not 0 <= n <= 512 for n in (searches, pages))
                    or data["issue"] not in ("", "unsupported", "incomplete")):
                return cls()
            queries = tuple(q for q in data["queries"][:6] if isinstance(q, str)
                            and q.isprintable() and len(q) <= 128 and not sensitive(q))
            links = tuple((url, title) for url, title in data["citations"][:16]
                          if public_url(url) and isinstance(title, str) and len(title) <= 150)
            return cls(searches, pages, queries if searches else (), links if searches or pages else (), data["issue"])
        except (ValueError, TypeError, KeyError, RecursionError):
            return cls()
