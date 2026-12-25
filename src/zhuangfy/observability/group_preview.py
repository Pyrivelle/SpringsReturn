"""Short-lived, read-only display of the public lines in a completed model request."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import json
import re
from threading import Lock
import time

from .activity_log import redact

MAX_AGE = 2 * 3600
MAX_TURNS = 96
_PRIVATE = re.compile(r"https?://\S+|[\w.+-]+@[\w.-]+\.\w+|[A-Za-z0-9_=-]{26,}|\d{5,}"
                      r"|(?:验证码|口令|密码|密钥|token|api[_ -]?key)\s*[是为:：=]?\s*\S+", re.I)


def _safe(value: str, limit: int) -> str:
    text = _PRIVATE.sub("〔隐藏〕", redact(" ".join(value.split())))
    text = "".join(c for c in text if c.isprintable())
    return text[:limit] + ("…" if len(text) > limit else "")


@dataclass(frozen=True, slots=True, repr=False)
class LinePreview:
    row: int
    at: str
    author: str
    text: str
    reference: str = ""


def excerpts(scene) -> tuple[LinePreview, ...]:
    """Use the actual serialized snapshot, never the live deque, identities, profile fields or pictures."""
    content = json.loads(scene.content)
    lines, peers = content["发言"], content.get("群友", {})
    if not 0 < len(lines) == len(scene.speakers) <= 31:
        return ()
    result = []
    labels = {}
    for i, line in enumerate(lines, 1):
        who = line["发言人"]
        if not scene.speakers[i-1]:
            author = "庄方宜"
        else:
            peer = peers.get(who, {})
            fallback = labels.setdefault(who, "群友" + str(len(labels) + 1))
            author = _safe(peer.get("本群名片") or peer.get("昵称") or "", 18) or fallback
        ref = line.get("引用")
        reference = f"引用 #{ref}" if type(ref) is int else "引用段外消息" if ref else ""
        if line.get("先前图片摘要"):
            reference += " 已附先前图片摘要"
        result.append(LinePreview(i, _safe(line.get("时间", ""), 8), author,
                                  _safe(line["正文"], 180) or "〔无文字〕", reference.strip()))
    return tuple(result)


class LiveViews:
    """Owned by one application instance. Nothing here is serialized or used for model history."""
    def __init__(self):
        self._lock = Lock()
        self._turns = OrderedDict()
        self._cleared = 0.

    def _prune(self):
        oldest = time.monotonic() - MAX_AGE
        while self._turns and (len(self._turns) > MAX_TURNS or next(iter(self._turns.values()))[0] <= oldest):
            self._turns.popitem(last=False)

    def capture(self, scope, turn_id, scene, started):
        if not scope or not turn_id:
            return
        try:
            lines = excerpts(scene)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return
        with self._lock:
            if lines and started > self._cleared:
                self._turns[turn_id] = time.monotonic(), scope, lines
                self._prune()

    def get(self, scope, turn_id):
        with self._lock:
            self._prune()
            entry = self._turns.get(turn_id)
            return entry[2] if entry and scope == entry[1] else ()

    def clear(self, scope=None):
        with self._lock:
            self._cleared = time.monotonic()
            for key in tuple(self._turns):
                if scope is None or self._turns[key][1] == scope:
                    del self._turns[key]
