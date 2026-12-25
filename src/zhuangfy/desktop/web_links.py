"""Render only provider-confirmed citations. Preserve ordinary text literally."""
from __future__ import annotations

from html import escape
import re
from urllib.parse import urlsplit

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices

from ..core.web import WebUse, public_url


def answer_html(text: str, web: WebUse) -> str:
    links = {url: (i, title) for i, (url, title) in enumerate(web.citations, 1) if public_url(url)}
    if not links:
        return escape(text).replace("\n", "<br>")
    pattern = "|".join(re.escape(url) for url in sorted(links, key=len, reverse=True))
    parts = []
    last = 0
    for match in re.finditer(pattern, text):
        url = match.group()
        index, title = links[url]
        parts.append(escape(text[last:match.start()]))
        host = urlsplit(url).hostname.removeprefix("www.")
        parts.append(f'<a style="color:#3755b8;font-weight:600;text-decoration:underline" '
                     f'href="{escape(url)}" title="{escape(title or url)}">[{index}&nbsp;·&nbsp;{escape(host)}]</a>')
        last = match.end()
    parts.append(escape(text[last:]))
    return "".join(parts).replace("\n", "<br>")


def open_citation(link: QUrl, urls) -> bool:
    if link.isValid() and link.scheme() == "https":
        for url in urls:
            if public_url(url) and link == QUrl(url):
                return QDesktopServices.openUrl(link)
    return False
