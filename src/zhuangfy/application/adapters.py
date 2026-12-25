"""Private application-side requests for trusted, built-in device adapters."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from ..core.transcript import Transcript
    from ..observability.group_preview import LiveViews
    from .direct import OwnerLink


SNOWLUMA = "channel.snowluma"
INPUT = "voice.sensevoice"
OUTPUT = "voice.tts"
COMMUNITY = "group.context"
FOLLOWUP = "memory.followup"
OPTIONAL = {SNOWLUMA: "SnowLuma · QQ", INPUT: "SenseVoice · 语音输入", OUTPUT: "语音输出",
            COMMUNITY: "群聊记忆与表情", FOLLOWUP: "未完事项跟进"}


@dataclass(slots=True, repr=False)
class FollowupRequest:
    room: str
    turn: str
    book: object
    hint: str = ""


@dataclass(frozen=True, slots=True)
class ActiveGroup:
    """Only a status snapshot crosses from the adapter to the desktop."""
    mode: str
    context_size: int
    buffered: int
    features: frozenset[str] = frozenset()
    profile_scope: str = field(default="", repr=False)
    attention: tuple[float, int] = (0., 0)
    proactive: tuple[float, ...] = field(default=(), repr=False)
    responses: tuple[float, ...] = field(default=(), repr=False)


@dataclass(frozen=True, slots=True, repr=False)
class BridgeRequest:
    owner: OwnerLink | None
    store: Transcript
    qq_room: Callable
    serialized: Callable
    changed: Callable[[str], None]
    qq: Callable
    synthesize_qq: Callable[[str], Awaitable[bytes]] | None
    status: Callable[[str], None]
    notify: Callable[[str], None]
    bind_copy: Callable[[Callable[[str], Awaitable[bool]] | None], None]
    active_groups: dict[int, ActiveGroup] = field(default_factory=dict)
    review_public: Callable | None = None
    bind_public: Callable | None = None
    bind_idle: Callable | None = None
    community: Callable | None = None
    views: LiveViews | None = None


@dataclass(frozen=True, slots=True, repr=False)
class Capture:
    mode: Literal["record", "continuous", "file"]
    language: str
    device: int | None
    emit: Callable[[str, str], None]
    stop: Event
    file: Path | None = None


@dataclass(frozen=True, slots=True, repr=False)
class DeviceList:
    receive: Callable[[list], None]


@dataclass(frozen=True, slots=True, repr=False)
class Play:
    text: str
    system: bool
    emit: Callable[[str, str], None]
    stop: Event


@dataclass(frozen=True, slots=True, repr=False)
class RecordMessage:
    text: str = field(repr=False)
    receive: Callable[[bytes], None]
