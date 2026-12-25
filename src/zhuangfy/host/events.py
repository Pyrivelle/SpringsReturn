"""Trusted session bindings never travel inside message text or extension data."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from types import MappingProxyType
from uuid import uuid4

from zhuangfy.sdk import Data, Event

MAX_BYTES = 16_384
_RESERVED = frozenset({
    "event_id", "kind", "source", "session_id", "trace_id", "user_id", "identity",
    "principal", "person_id", "scope", "target", "permissions", "grants", "verified",
    "receipt", "delivery", "delivered", "ticket", "ack", "authorized", "role",
})


def freeze(data: Data, *, limit: int = MAX_BYTES):
    """Take a bounded, deeply immutable snapshot of plain JSON data."""
    budget = limit

    def copy(item, depth):
        nonlocal budget
        budget -= 1
        if depth > 12 or budget < 0:
            raise ValueError("data limits exceeded")
        if type(item) is dict:
            result = {}
            for k, value in item.items():
                if type(k) is not str:
                    raise ValueError("expected string keys")
                result[copy(k, depth+1)] = copy(value, depth+1)
            return MappingProxyType(result)
        if type(item) is list:
            return tuple(copy(value, depth+1) for value in item)
        if type(item) is str:
            budget -= len(item)
        elif type(item) is int:
            if item.bit_length() > 256:
                raise ValueError("integer out of range")
        elif type(item) is float and math.isfinite(item):
            pass
        elif item is not None and type(item) is not bool:
            raise ValueError("invalid JSON value")
        if budget < 0:
            raise ValueError("data limits exceeded")
        return item

    if type(data) is not dict:
        raise ValueError("expected a JSON object")
    result = copy(data, 0)
    if len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()) > limit:
        raise ValueError("data limits exceeded")
    return result


def valid_id(value) -> bool:
    return (type(value) is str and 0 < len(value) <= 128
            and value.isprintable() and value.strip() == value)


@dataclass(frozen=True, slots=True, repr=False)
class Session:
    source: str
    session_id: str
    scope: str
    identity: str | None
    target: str

    def __post_init__(self):
        if (self.scope not in ("private", "group")
                or not all(map(valid_id, (self.source, self.session_id, self.target)))
                or self.identity is not None and not valid_id(self.identity)):
            raise ValueError("invalid session binding")


@dataclass(frozen=True, slots=True)
class Envelope:
    event: Event
    session: Session


def issue(session: Session, kind: str, payload: Data) -> Event:
    if not valid_id(kind):
        raise ValueError("invalid event kind")
    snapshot = freeze(payload)
    if _RESERVED.intersection(snapshot):
        raise ValueError("reserved envelope fields")
    if kind == "message" and (type(snapshot.get("text")) is not str
                              or not snapshot["text"].strip()):
        raise ValueError("message text required")
    return Event(uuid4().hex, kind, session.source, session.session_id, uuid4().hex, snapshot)
