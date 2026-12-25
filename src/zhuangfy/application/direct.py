"""Trusted desktop and QQ inputs share one runtime. Delivery stays with the sender."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import json
from pathlib import Path

from ..core.group import GroupTurn
from ..core.transcript import Transcript, room_key
from ..host import Host
from ..host.events import MAX_BYTES
from ..observability.group_preview import LiveViews
from ..sdk import Status
from .adapters import ActiveGroup, BridgeRequest, COMMUNITY, INPUT, OPTIONAL, OUTPUT, RecordMessage, SNOWLUMA
from .extensions import Extensions, MEMORY
from .adapters import FOLLOWUP, FollowupRequest
from .group_turn import bind as bind_group_turn, bind_shared


@dataclass(frozen=True, slots=True, repr=False)
class OwnerLink:
    bot: int
    user: int

    def __post_init__(self):
        if (any(type(v) is not int or v < 1 for v in (self.bot, self.user))
                or self.bot == self.user):
            raise ValueError("invalid account binding")

    @classmethod
    def load(cls, path: Path) -> OwnerLink | None:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if (not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1):
            raise ValueError("invalid local binding")
        return cls(data.get("bot_id"), data.get("owner_qq"))

    @property
    def primary(self) -> str:
        return room_key("bound-private", self.bot, self.user)


@dataclass(frozen=True, slots=True, repr=False)
class Address:
    """Constructed by the authenticated OneBot connection, never by a message sender."""
    bot: int
    user: int
    group: int | None = None

    def __post_init__(self):
        ids = (self.bot, self.user) if self.group is None else (self.bot, self.user, self.group)
        if any(type(i) is not int or i <= 0 for i in ids) or self.user == self.bot:
            raise ValueError("invalid address")

    @property
    def scope(self) -> str:
        return "group" if self.group else "private"

    @property
    def target(self) -> str:
        return room_key("qq", self.bot, self.group, self.user)


@dataclass(frozen=True, slots=True)
class Draft:
    turn: str
    room: str
    source: str
    answer: str = field(repr=False)


type Deliver = Callable[[Draft], Awaitable[bool | None]]
type Picture = bytes | Callable[[], Awaitable[bytes]] | None


def valid_text(text: str) -> bool:
    # Also account for characters which expand during the SDK's JSON snapshot.
    return (bool(text.strip()) and len(text.encode("utf-8")) <= 15_000
            and len(json.dumps({"text": text}, ensure_ascii=False).encode("utf-8")) <= MAX_BYTES)


def _group_payload(text: str, cue: str, context: str, after: int = 0) -> dict:
    """Fit the exact JSON byte budget without dropping a speaker or clipping the current turn."""
    payload = {"text": text, "group_cue": cue, "group_context": context}
    if after:
        payload["group_after"] = after

    def fits():
        return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()) <= MAX_BYTES

    if fits():
        return payload
    lines = context.splitlines()
    low, high, best = 1, max(map(len, lines), default=0), ""
    while low <= high:
        width = (low + high) // 2
        payload["group_context"] = "\n".join(
            line if len(line) <= width else line[:width - 1] + "…" for line in lines)
        if fits():
            best = payload["group_context"]
            low = width + 1
        else:
            high = width - 1
    payload["group_context"] = best
    if not best:
        payload.pop("group_after", None)
    return payload


class DirectRuntime:
    def __init__(self, store: Transcript, owner: OwnerLink | None = None,
                 changed: Callable[[str], None] = lambda room: None):
        self.store = store
        self.owner = owner
        self.primary = owner.primary if owner else room_key("desktop")
        self.changed = changed
        self._locks: dict[str, asyncio.Lock] = {}
        self._counts: dict[str, int] = {}
        disabled = store.options().get("disabled_adapters", [])
        adapters = {name: {"enabled": name not in disabled, "trusted_source": "builtin",
                           "grants": ["adapter.register"]} for name in OPTIONAL}
        self.available: frozenset[str] = frozenset()
        self.copy_to_owner: Callable[[str], Awaitable[bool]] | None = None
        self._shared: Callable[[str], Awaitable[str]] | None = None
        self._bridge_idle: Callable[[], bool] | None = None
        self.active_groups: dict[int, ActiveGroup] = {}
        self.group_views = LiveViews()
        self.extensions = ext = Extensions(self.primary, store.path.resolve()).bind(store)
        grants = ["behavior.register", "tool.model", "tool.call.memory_context"]
        grants.extend("tool.call." + k for k in ext.calls if k != "memory_context")
        self.host = Host({"engine": "direct.chat", "tools_enabled": bool(ext.calls), "plugins": {
            **adapters, **ext.plugins,
            "direct.chat": {"enabled": True, "trusted_source": "builtin",
                            "grants": grants, "sources": ["desktop", "voice", "qq"],
                            "scopes": ["private", "group"], "require_identity": True,
                            "settings": {"database": str(store.path.resolve()), "primary": self.primary,
                                         "bound_owner": owner is not None, "memory": MEMORY in ext.plugins}},
        }}, builtins=True, timeout=180, extensions=ext.root, policy=ext.allow)

    async def start(self) -> None:
        self.store.recover()
        await self.host.start()
        self.available = frozenset(item["id"] for item in self.host.status()["plugins"]
                                   if item["state"] == "running")
        if "direct.chat" not in self.available:
            await self.host.close()
            raise RuntimeError("无法启动直聊插件")

    async def close(self) -> None:
        await self.host.close()
        self.available = frozenset()

    async def reload_plugin(self, plugin: str) -> str:
        if plugin not in self.available:
            return "not_running"
        if plugin == MEMORY or (plugin in OPTIONAL and plugin in self.store.options().get("disabled_adapters", [])):
            return "restart_required"
        if self._counts:
            return "busy"
        if plugin in self.extensions.plugins and not self.extensions.unchanged():
            return "contract_changed"
        return await self.host.reload_plugin(plugin)

    def bridge_can_pause(self) -> bool:
        return bool(not self._counts and self._bridge_idle and self._bridge_idle())

    async def synthesize_qq(self, text: str) -> bytes:
        audio = []
        await self.host.run_adapter(OUTPUT, "speak", RecordMessage(text, audio.append))
        if not audio or not audio[0]:
            raise ValueError("未生成语音")
        return audio[0]

    async def bridge(self, status, notify) -> None:
        def bind(callback):
            self.copy_to_owner = callback

        def bind_public(callback):
            self._shared = callback

        def bind_idle(callback):
            self._bridge_idle = callback

        async def community(operation):
            await self.host.run_adapter(COMMUNITY, "community", operation)

        request = BridgeRequest(self.owner, self.store, self.qq_room, self.serialized,
                                self.changed, self.qq, self.synthesize_qq if OUTPUT in self.available
                                else None, status, notify, bind, self.active_groups,
                                bind_public=bind_public, bind_idle=bind_idle, views=self.group_views,
                                community=community if COMMUNITY in self.available else None)
        try:
            await self.host.run_adapter(SNOWLUMA, "onebot", request)
        finally:
            self._shared = None
            self._bridge_idle = None
            self.active_groups.clear()
            self.group_views.clear()

    def qq_room(self, address: Address) -> str:
        if (self.owner and address.group is None and address.bot == self.owner.bot
                and address.user == self.owner.user):
            return self.primary
        return address.target

    @asynccontextmanager
    async def serialized(self, room: str):
        # The Host serializes one transport binding. Keep this thread locked
        # across transports and until actual display or the final OneBot ACK.
        if sum(self._counts.values()) >= 64:
            raise OverflowError("对话队列已满")
        lock = self._locks.setdefault(room, asyncio.Lock())
        self._counts[room] = self._counts.get(room, 0) + 1
        try:
            async with lock:
                yield
        finally:
            self._counts[room] -= 1
            if not self._counts[room]:
                del self._counts[room], self._locks[room]

    async def desktop(self, room: str, text: str, deliver: Deliver, *,
                      voice: bool = False, image: bytes | None = None) -> Status:
        if voice and INPUT not in self.available:
            return Status.DENIED
        if room != self.primary and not self.store.is_local(room):
            return Status.DENIED
        return await self._submit(room, "voice" if voice else "desktop", text, deliver,
                                  target="desktop", image=image)

    async def qq(self, address: Address, message_id: str, text: str, deliver: Deliver, *,
                 image: Picture = None, group_cue: str = "", group_context: str | None = None,
                 group_after: int = 0, group_turn: GroupTurn | None = None) -> Status:
        if SNOWLUMA not in self.available or not message_id or len(message_id) > 96:
            return Status.DENIED
        if (type(group_after) is not int or group_after < 0 or
                (group_after and (not group_cue or group_after > len((group_context or "").splitlines())))):
            return Status.DENIED
        if (group_cue or group_context is not None) and (
                not address.group or (group_cue and image is not None) or text.strip().startswith("/")):
            return Status.DENIED
        if group_turn is not None and (not address.group or image is not None or not group_cue
                                       or group_turn.cancelled.is_set()
                                       or not group_turn.scene.member(group_turn.scene.position)):
            return Status.DENIED
        if group_cue in ("at", "revisit", "watch") and group_turn is None:
            return Status.DENIED
        origin = (room_key("qq-review", address.target, message_id) if group_cue == "revisit"
                  else room_key(address.target, message_id))
        return await self._submit(self.qq_room(address), "qq", text, deliver,
                                  target=address.target, scope=address.scope, image=image,
                                  group_cue=group_cue, group_context=group_context, group_after=group_after,
                                  origin=origin, group_turn=group_turn)

    async def _submit(self, room: str, source: str, text: str, deliver: Deliver, *,
                      target: str, scope: str = "private", image: Picture = None,
                      origin: str | None = None, group_cue: str = "", group_context: str | None = None,
                      group_after: int = 0, group_turn: GroupTurn | None = None) -> Status:
        text = text.strip()
        if not valid_text(text):
            return Status.DENIED
        async with self.serialized(room):
            if source != "qq" and room != self.primary and not self.store.is_local(room):
                return Status.DENIED
            if callable(image):
                if origin and self.store.received(origin):
                    return Status.UNHANDLED
                image = await image()
            payload = {"text": text}
            if group_cue or group_context is not None:
                payload = _group_payload(text, group_cue, group_context or "", group_after)
            event = self.host.event(source=source, session_id=room, identity=room,
                                    scope=scope, target=target, payload=payload)
            turn = event.event_id
            shared = ""
            lookup = self._shared
            if (lookup and self.owner and scope == "private" and room == self.primary
                    and source in ("desktop", "qq") and not image and not text.startswith("/")
                    and not (origin and self.store.received(origin))):
                try:
                    async with asyncio.timeout(2.5):
                        summary = await lookup(text)
                    if self._shared is lookup and isinstance(summary, str) and len(summary) <= 1600:
                        shared = summary
                except Exception:
                    # A disconnected bridge or busy profile DB must not break personal chat.
                    shared = ""
            if not self.store.begin(turn, room, source, text, origin=origin, image=image,
                                    scope="private_shared_v1" if shared else scope):
                return Status.UNHANDLED  # duplicate transport message
            if group_turn is not None:
                group_turn.trace_id = turn
            ticket = None
            aborted = False
            try:
                self.changed(room)
                care = ""
                if (scope == "private" and room == self.primary and source in ("desktop", "qq")
                        and not image and not shared and not text.startswith("/") and len(text) <= 50
                        and {MEMORY, FOLLOWUP} <= self.available and self.extensions.enabled()):
                    request = FollowupRequest(room, turn, self.extensions.book)
                    try:
                        await self.host.run_adapter(FOLLOWUP, "followup", request)
                        if self.extensions.enabled():
                            care = request.hint
                    except Exception as exc:
                        from ..observability.activity_log import log_event
                        log_event("记忆", "跳过未完事项", type(exc).__name__)
                with bind_group_turn(event, group_turn), bind_shared(event, shared, care):
                    result = await self.host.submit(event)
                if group_turn is not None and result.status != Status.HANDLED:
                    group_turn.cancelled.set()
                if group_cue and result.status == Status.HANDLED and result.action == "wait":
                    return Status.UNHANDLED
                if result.status != Status.HANDLED or result.ticket is None:
                    return result.status if result.status != Status.HANDLED else Status.FAILED
                ticket = result.ticket
                accepted = await deliver(Draft(turn, room, source, result.text))
                # None is a withdrawn, optional group draft before any send.
                if group_cue and accepted is None:
                    self.store.quiet_group(turn)
                    return Status.UNHANDLED
                confirmed = self.host.finish(ticket, target=target, accepted=accepted is True)
                ticket = None
                return Status.HANDLED if confirmed else Status.FAILED
            except asyncio.CancelledError:
                aborted = True
                raise
            finally:
                if aborted:
                    self.store.fail(turn, cancelled=True)
                if ticket is not None:
                    self.host.finish(ticket, target=target, accepted=False)
                if not aborted:
                    self.store.fail(turn)
                self.changed(room)
