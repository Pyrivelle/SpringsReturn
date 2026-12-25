"""Ephemeral inputs for the trusted direct engine, keyed by the actual issued event.

Do not put QQ metadata or images on the SDK event bus, in a private session,
or in the transcript. Never use a sender-supplied key to look up a discussion.
"""
from __future__ import annotations

from contextlib import contextmanager
from threading import Lock

from ..core.group import GroupTurn
from ..sdk import Event


_active: dict[Event, GroupTurn] = {}
_shared: dict[Event, str] = {}
_followup: dict[Event, str] = {}
_lock = Lock()


@contextmanager
def bind(event: Event, turn: GroupTurn | None):
    if turn is None:
        yield
        return
    if event.source != "qq":
        raise ValueError("invalid group source")
    with _lock:
        _active[event] = turn
    try:
        yield
    except BaseException:
        turn.cancelled.set()
        raise
    finally:
        with _lock:
            _active.pop(event, None)


def for_event(event: Event) -> GroupTurn | None:
    with _lock:
        return _active.get(event)


@contextmanager
def bind_shared(event: Event, summary: str, followup: str = ""):
    """A private one-turn attachment, never part of the public SDK payload."""
    if not summary and not followup:
        yield
        return
    with _lock:
        if summary:
            _shared[event] = summary
        elif followup:
            _followup[event] = followup
    try:
        yield
    finally:
        with _lock:
            _shared.pop(event, None)
            _followup.pop(event, None)


def followup_for(event: Event) -> str:
    with _lock:
        return _followup.get(event, "")


def shared_for(event: Event) -> str:
    with _lock:
        return _shared.get(event, "")
