"""Process-local diagnostics only. Conversation text belongs to Transcript."""
from __future__ import annotations

from collections import deque
from datetime import datetime
import re
import threading

_EVENTS: deque[dict] = deque(maxlen=800)
_REVISION = 0
_LOCK = threading.Lock()
_SECRET = re.compile(
    r"(?i)(Bearer\s+)[^\s]+|(sk-[A-Za-z0-9_-]{8,})|"
    r"((?:[A-Z_]*API_KEY|ACCESS_TOKEN|TOKEN|PASSWORD|密码|密钥)\s*[:=]\s*)[^\s,，;；]+"
)


def redact(value: object) -> str:
    return _SECRET.sub(lambda m: (m[1] or m[3] or "") + "[已隐藏]", str(value))


def log_event(source: str, phase: str, detail: object = "", *, failed_turn: str = "", **_ignored) -> None:
    global _REVISION
    if phase in {"系统提示词", "输入原句", "推理内容", "规划结果"}:
        return
    entry = dict(time=datetime.now().strftime("%H:%M:%S.%f")[:-3],
                 source=redact(source)[:40], phase=redact(phase)[:40],
                 detail=" ".join(redact(detail).split())[:240])
    if failed_turn:
        entry["failed_turn"] = failed_turn
    with _LOCK:
        _REVISION += 1
        _EVENTS.append(entry)


def reply_failure(turn: str) -> str:
    """A safe failure summary for this run only, never added to model history."""
    with _LOCK:
        return next((event["detail"] for event in reversed(_EVENTS)
                     if event.get("failed_turn") == turn and event["phase"] in {"图片回复失败", "文字回复失败"}), "")


image_failure = reply_failure  # Existing image-only viewers.


def session_snapshot() -> tuple[int, list[dict]]:
    with _LOCK:
        return _REVISION, list(_EVENTS)


def format_event(event: dict) -> str:
    return "{time}  [{source}]  {phase}  {detail}".format(**event).rstrip()
