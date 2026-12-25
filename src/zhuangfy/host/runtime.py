from __future__ import annotations

import asyncio
import math
from pathlib import Path
from weakref import WeakKeyDictionary

from zhuangfy.sdk import Data, Denied, Event, Outcome, Status, Ticket
from .events import Envelope, Session, issue
from .plugins.catalog import Config
from .plugins.manager import PluginManager
from .queue import SessionQueue
from .router import Policy, Router


class Host:
    """One trusted ingress. The plugin API does not include this object."""

    def __init__(self, config: dict | None = None, *, builtins: bool = False,
                 extensions: Path | None = None, policy: Policy | None = None,
                 concurrency: int = 4, capacity: int = 64, timeout: float = 90,
                 lifecycle_timeout: float = 5, observer_timeout: float = 0.5):
        if (type(concurrency) is not int or concurrency < 1
                or type(capacity) is not int or capacity < 0
                or any(type(t) not in (float, int) or not math.isfinite(t) or t <= 0
                       for t in (timeout, lifecycle_timeout, observer_timeout))):
            raise ValueError("invalid host limits")
        self._limits = dict(concurrency=concurrency, capacity=capacity, timeout=timeout)
        self._state = "stopped"
        self._issued: WeakKeyDictionary[Event, Session] = WeakKeyDictionary()
        self._queue: SessionQueue | None = None
        self._lifecycle = asyncio.Lock()
        self._closing: asyncio.Task | None = None
        self._config = config if config is not None else {}
        self._discovery = dict(builtins=builtins, extensions=extensions, timeout=lifecycle_timeout)
        self._policy = policy
        self._observer_timeout = observer_timeout
        self._plugins: PluginManager | None = None
        self._router: Router | None = None

    def inspect(self) -> list[dict]:
        """Static inventory, even when called on an already running host."""
        return PluginManager(Config.parse(self._config), **self._discovery).status()

    async def start(self) -> None:
        async with self._lifecycle:
            if self._state == "running":
                return
            if self._closing:
                await asyncio.shield(self._closing)
            self._plugins = PluginManager(Config.parse(self._config), **self._discovery)
            self._router = Router(self._plugins, self._policy, self._observer_timeout)
            self._state = "starting"
            try:
                await self._plugins.start()
            except BaseException:
                await self._plugins.close()
                self._state = "stopped"
                raise
            self._queue = SessionQueue(self._handle, abandon=self._router.abandon, **self._limits)
            self._state = "running"

    def event(self, *, source: str, session_id: str, payload: Data,
              kind: str = "message", scope: str = "private",
              identity: str | None = None, target: str | None = None) -> Event:
        """For trusted transports only. Identity must already be verified."""
        if self._state != "running":
            raise RuntimeError("host not running")
        session = Session(source, session_id, scope, identity,
                          session_id if target is None else target)
        event = issue(session, kind, payload)
        self._issued[event] = session
        return event

    async def submit(self, event: Event) -> Outcome:
        if self._state != "running":
            return Outcome(Status.CANCELLED, reason="closed")
        session = self._issued.pop(event, None) if type(event) is Event else None
        if session is None:
            return Outcome(Status.DENIED, reason="unbound_event")
        return await self._queue.submit(Envelope(event, session))

    async def _handle(self, envelope: Envelope) -> Outcome:
        return await self._router.dispatch(envelope)

    def finish(self, ticket: Ticket, *, target: str, accepted: bool) -> bool:
        """Called by the trusted transport after output, never by message handlers."""
        return (self._state == "running"
                and self._router.finish(ticket, target=target, accepted=accepted))

    async def run_adapter(self, plugin_id: str, name: str, request: object) -> None:
        """Local invocation only. No message, tool or SDK port can dispatch these."""
        if self._state != "running":
            raise Denied()
        await self._plugins.run_adapter(plugin_id, name, request)

    async def reload_plugin(self, plugin_id: str) -> str:
        """Local operator action. Never expose this capability to the event or model tool API."""
        async with self._lifecycle:
            if self._state != "running":
                return "not_running"
            try:
                if Config.parse(self._config) != self._plugins.config:
                    return "contract_changed"
            except (TypeError, ValueError):
                return "contract_changed"
            def idle():
                return not (self._queue.active or self._queue.waiting or self._router.pending)
            return await self._plugins.reload(plugin_id, idle)

    def status(self) -> dict:
        queue = self._queue
        active = len(queue.active) if queue else 0
        return {
            "state": self._state, "plugins": self._plugins.status() if self._plugins else [],
            "pending": self._router.pending if self._router else 0,
            "queue_depth": len(queue.waiting) if queue else 0,
            "active_sessions": active,
            "tasks": active + (self._plugins.task_count if self._plugins else 0),
        }

    async def close(self) -> None:
        async with self._lifecycle:
            if self._state == "stopped":
                return
            if self._state != "closing":
                self._state = "closing"
                self._issued.clear()
                self._router.stop_accepting()
                self._closing = asyncio.create_task(self._shutdown(), name="host.shutdown")
            await asyncio.shield(self._closing)

    async def _shutdown(self):
        try:
            await self._queue.close()
            self._router.discard()
            await self._plugins.close()
        finally:
            self._state = "stopped"
            self._closing = None
