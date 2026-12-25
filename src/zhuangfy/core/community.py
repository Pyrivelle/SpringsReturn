"""Typed per-group inputs and bounded model suggestions. Never carry protocol identifiers."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Literal


FEATURES = frozenset({"topics", "jargon", "stickers"})


@dataclass(frozen=True, slots=True, repr=False)
class Source:
    row: int
    member: str
    token: str
    at: float
    text: str
    eligible: bool = True


@dataclass(frozen=True, slots=True, repr=False)
class Proposal:
    kind: str
    row: int
    title: str
    detail: str
    context: int = 0


@dataclass(frozen=True, slots=True, repr=False)
class Hints:
    topics: tuple[tuple[str, str], ...] = ()
    jargon: tuple[tuple[str, str], ...] = ()
    # Never expose the opaque local file key or image bytes to the planner.
    stickers: tuple[tuple[str, str, str], ...] = ()
    rows: tuple[int, ...] = ()
    receive: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class GroupContext:
    scope: str
    features: frozenset[str]
    lines: tuple[Source, ...]
    focus: int
    names: tuple[str, ...] = ()
    sticker_row: int = 0


@dataclass(slots=True, repr=False)
class CommunityRequest:
    operation: Literal["lookup", "learn", "resolve", "ack"]
    database: Callable
    context: GroupContext
    hints: Hints = field(default_factory=Hints)
    proposals: tuple[Proposal, ...] = ()
    photo: bytes | None = None
    key: str = ""
    learned: int = 0
    collected: bool = False
    media: bytes | None = None
