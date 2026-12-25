"""One public discussion. Transport addresses and image locations stay in the QQ adapter."""
from __future__ import annotations

from dataclasses import dataclass, field
from threading import Event

from .community import GroupContext, Hints, Proposal

# Optional, public decision labels. Free-form model reasoning is never requested or retained.
LISTENING_REASONS = {
    "unfinished": "对方可能还没说完",
    "listening": "想再听听这个话题的后续",
    "others": "群友正在彼此交流，暂时不插话",
    "nothing_new": "暂时没有新的内容可补充",
    "recent": "刚接过话，先让群友聊",
    "unclear": "上下文还不够明确",
    "closed": "这段话题已经收尾",
    "sensitive": "话题不适合公开接话",
}


@dataclass(frozen=True, slots=True, repr=False)
class Discussion:
    # Serialized once to keep all row indexes stable across the two requests.
    content: str
    position: int
    speakers: tuple[bool, ...]  # True for rows sent by a member, False for our own.
    own_texts: tuple[str, ...] = ()
    photo: bytes | None = None
    photo_row: int = 0
    planner: bool = False
    can_revisit: bool = False
    recent_replies: int = 0
    evidence_groups: tuple[tuple[int, ...], ...] = ()
    profile_topics: bool = False
    attention: bool = False
    shared: bool = False
    features: frozenset[str] = frozenset()
    hints: Hints = field(default_factory=Hints)

    @property
    def profile_rows(self) -> tuple[int, ...]:
        return tuple(row for group in self.evidence_groups for row in group)

    def member(self, target: int) -> bool:
        return type(target) is int and 0 < target <= len(self.speakers) and self.speakers[target - 1]


@dataclass(frozen=True, slots=True, repr=False)
class ProfileClaim:
    """Untrusted proposal. Only the host can resolve a row to an actual sender."""
    row: int
    kind: str
    value: str
    quote: str
    context: int = 0


@dataclass(frozen=True, slots=True, repr=False)
class Exchange:
    """Short subject and optional aspect from one public, addressed message."""
    row: int
    topic: str
    aspect: str = ""


@dataclass(frozen=True, slots=True)
class Choice:
    action: str = "stop"
    target: int = 0
    quote: bool | None = None
    follow: bool = False
    seconds: int = 0
    intent: str = field(default="", repr=False)
    visual: str = field(default="", repr=False)
    related: tuple[int, ...] = ()
    claims: tuple[ProfileClaim, ...] = field(default=(), repr=False)
    exchange: Exchange | None = field(default=None, repr=False)
    moment: Exchange | None = field(default=None, repr=False)
    proposals: tuple[Proposal, ...] = field(default=(), repr=False)
    sticker: int = 0
    reason: str = ""
    focus: tuple[int, ...] = ()


@dataclass(slots=True, repr=False)
class GroupTurn:
    scene: Discussion
    choice: Choice = field(default_factory=Choice)
    cancelled: Event = field(default_factory=Event)
    planned: bool = False
    point: str = ""
    delivered: str = ""
    # Only the local trace ID and finite status codes leave the turn, never prompts or reasoning.
    trace_id: str = ""
    issue: str = ""
    image_seen: bool = False
    wrote_reply: bool = False
    asked_planner: bool = False
    responded: bool = False
    community: GroupContext | None = None
