"""SpringsReturn plugin API v1. Importing this module never touches the filesystem."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, Protocol


SDK_VERSION = 1
type Data = Mapping[str, Any]


class Denied(Exception):
    """The host did not authorize this operation."""


class Busy(Exception):
    """A session already has an unresolved operation."""


class Status(StrEnum):
    HANDLED = "handled"
    UNHANDLED = "unhandled"
    DENIED = "denied"
    BUSY = "busy"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True, eq=False, weakref_slot=True)
class Event:
    """A read-only observation. Only the ingress which minted it can submit it."""
    event_id: str
    kind: str
    source: str
    session_id: str
    trace_id: str
    payload: Data = field(repr=False)


@dataclass(frozen=True, slots=True)
class CommandResult:
    text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class EngineResult:
    """Only the trusted entry point can settle a draft, using its opaque ticket."""
    action: Literal["reply", "wait", "stop"]
    text: str = field(default="", repr=False)
    finish: Callable[[bool], bool] | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True, eq=False)
class Ticket:
    event_id: str
    target: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Outcome:
    status: Status
    text: str = field(default="", repr=False)
    action: str = ""
    reason: str = ""
    ticket: Ticket | None = field(default=None, repr=False)


class ToolPort(Protocol):
    @property
    def definitions(self) -> tuple[ModelTool, ...]: ...

    async def call(self, name: str, arguments: dict[str, Any]) -> CommandResult: ...


@dataclass(frozen=True, slots=True)
class Request:
    event: Event
    scope: str
    session_key: str = field(repr=False)
    tools: ToolPort
    arguments: Data = field(repr=False)


type Command = Callable[[Request], Awaitable[CommandResult]]
type EventHandler = Callable[[Event], Awaitable[None]]
type BehaviorEngine = Callable[[Request], Awaitable[EngineResult]]
type Tool = Callable[[Request], Awaitable[CommandResult]]
type Adapter = Callable[[object], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class ModelTool:
    """A single, bounded text argument. The host owns the name and the caller identity."""
    name: str
    description: str

    def schema(self) -> dict:
        return {"name": self.name, "description": self.description,
                "parameters": {"type": "object", "properties": {"query": {"type": "string"}},
                               "required": ["query"], "additionalProperties": False}}


def model_tool(description: str):
    """Opt a read-only SDK handler into discovery. This decorator grants no access."""
    if type(description) is not str or not 1 <= len(description.strip()) <= 400:
        raise ValueError("invalid tool description")

    def mark(handler):
        handler.__model_description__ = description.strip()
        return handler
    return mark


class Register[T](Protocol):
    def register(self, name: str, handler: T) -> None: ...


class PluginContext(Protocol):
    settings: Data
    commands: Register[Command]
    events: Register[EventHandler]
    engines: Register[BehaviorEngine]
    tools: Register[Tool]

    def spawn(self, work: Coroutine[Any, Any, Any]) -> None: ...
    def count(self) -> None: ...


class BuiltinContext(PluginContext, Protocol):
    """Local device and transport adapters can only be called by trusted application code."""
    adapters: Register[Adapter]


class Plugin(Protocol):
    def register(self, ctx: PluginContext) -> None: ...
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
