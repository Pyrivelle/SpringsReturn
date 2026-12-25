"""Command > single selected engine. Notifications never supply a main reply."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from uuid import uuid4

from zhuangfy.sdk import (Busy, CommandResult, Denied, EngineResult, ModelTool, Outcome, Request,
                          Status, Ticket)
from .events import Envelope, Session, freeze
from .plugins.manager import Binding, PluginManager

type Policy = Callable[[Session, str, str, str], bool]


@dataclass(frozen=True, slots=True)
class _Port:
    call: Callable
    definitions: tuple[ModelTool, ...] = ()


class Router:
    def __init__(self, plugins: PluginManager, policy: Policy | None, observer_timeout: float):
        self.plugins = plugins
        self.policy = policy
        self.observer_timeout = observer_timeout
        self._keys: dict[Session, str] = {}
        self._pending: dict[Session, tuple[EngineResult, Binding]] = {}
        self._tickets: dict[Ticket, Session] = {}
        self._accepting = True

    @property
    def pending(self):
        return len(self._pending)

    def _allow(self, session: Session, binding: Binding, kind: str, name: str) -> bool:
        item = binding.item
        rule = item.rule
        if not (self._accepting and item.state == "running" and rule.enabled
                and session.source in rule.sources and session.scope in rule.scopes
                and (not rule.require_identity or session.identity is not None)):
            return False
        if self.policy is None:
            return True
        try:
            return self.policy(session, item.id, kind, name) is True
        except Exception:
            return False

    async def _observe(self, envelope: Envelope):
        for (kind, name), binding in self.plugins.registry.items():
            if kind != "event" or not self._allow(envelope.session, binding, kind, name):
                continue
            try:
                async with asyncio.timeout(self.observer_timeout):
                    await binding.callback(envelope.event)
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                binding.item.errors += 1
            except Exception:
                binding.item.errors += 1

    async def _invoke(self, envelope, binding, kind, component, arguments):
        session = envelope.session
        if not self._allow(session, binding, kind, component):
            raise Denied()
        owner = asyncio.current_task()
        open_call = True

        def exposed(name, service):
            # A trusted built-in engine needs a separate exact host grant per tool.
            # Unannotated components remain private to their original SDK callers.
            if (kind != "behavior" or binding.item.source != "builtin"
                    or "tool.model" not in binding.item.manifest.permissions
                    or "tool.call." + name not in binding.item.rule.grants
                    or not self.plugins.config.tools_enabled or session.identity is None
                    or not self._allow(session, binding, "call", name)
                    or not self._allow(session, service, "tool", name)):
                return None
            desc = getattr(service.callback, "__model_description__", None)
            if type(desc) is str and 1 <= len(desc) <= 400 and name.isascii() and len(name) <= 64 and "." not in name:
                return ModelTool(name, desc)
            return None

        definitions = tuple(spec for (k, name), service in self.plugins.registry.items()
                            if k == "tool" and (spec := exposed(name, service)))

        async def call(name, arguments):
            grant = "tool.call." + name if type(name) is str else ""
            if (not open_call or asyncio.current_task() is not owner or kind == "tool"
                    or not self.plugins.config.tools_enabled or session.identity is None
                    or not grant
                    or not self._allow(session, binding, kind, component)
                    or not self._allow(session, binding, "call", name)):
                raise Denied()
            service = self.plugins.registry.get(("tool", name))
            if not service:
                raise Denied()
            if grant not in binding.item.manifest.permissions:
                if (not exposed(name, service) or type(arguments) is not dict
                        or set(arguments) != {"query"} or type(arguments["query"]) is not str
                        or not 1 <= len(arguments["query"].strip()) <= 256):
                    raise Denied()
            result = await self._invoke(envelope, service, "tool", name, freeze(arguments))
            if type(result) is not CommandResult or type(result.text) is not str:
                raise TypeError("invalid tool result")
            return result

        key = ""
        if kind == "behavior":
            key = self._keys.setdefault(session, uuid4().hex)
        try:
            return await binding.callback(Request(envelope.event, session.scope, key,
                                                  _Port(call, definitions), arguments))
        finally:
            open_call = False

    async def dispatch(self, envelope: Envelope) -> Outcome:
        event, session = envelope.event, envelope.session
        await self._observe(envelope)
        if event.kind != "message":
            return Outcome(Status.UNHANDLED)
        text = event.payload["text"]
        token = text.split(maxsplit=1)[0]
        registry = self.plugins.registry
        if token.startswith("/"):
            name = token[1:]
            command = registry.get(("command", name))
            if command:
                result = await self._invoke(envelope, command, "command", name, freeze({}))
                if type(result) is not CommandResult or type(result.text) is not str:
                    raise TypeError("invalid command result")
                return Outcome(Status.HANDLED, result.text, "command")
        config = self.plugins.config
        if config.ambiguous:
            return Outcome(Status.DENIED, reason="ambiguous_engine")
        for (kind, name), engine in registry.items():
            if kind == "behavior" and engine.item.id == config.engine:
                if session in self._pending:
                    raise Busy()
                draft = await self._invoke(envelope, engine, kind, name, freeze({}))
                if type(draft) is not EngineResult:
                    raise TypeError("invalid engine result")
                if draft.action in ("wait", "stop") and draft.finish is None:
                    return Outcome(Status.HANDLED, action=draft.action)
                if (draft.action != "reply" or type(draft.text) is not str or not draft.text.strip()
                        or not callable(draft.finish) or asyncio.iscoroutinefunction(draft.finish)):
                    raise TypeError("invalid draft")
                ticket = Ticket(event.event_id, session.target)
                self._pending[session] = draft, engine
                self._tickets[ticket] = session
                return Outcome(Status.HANDLED, draft.text, "reply", ticket=ticket)
        return Outcome(Status.UNHANDLED)

    def finish(self, ticket: Ticket, *, target: str, accepted: bool) -> bool:
        """One-use, object-identity receipt. Never expose a finish method to plugins."""
        session = self._tickets.get(ticket) if type(ticket) is Ticket else None
        if session is None or target != session.target or type(accepted) is not bool:
            return False
        del self._tickets[ticket]
        draft, engine = self._pending.pop(session)
        try:
            result = draft.finish(accepted)
            if asyncio.iscoroutine(result):
                result.close()
            if result is accepted:
                return accepted
        except (Exception, asyncio.CancelledError):
            pass
        # A bad plugin must not crash the transport or make a ticket reusable.
        engine.item.errors += 1
        return False

    def stop_accepting(self):
        self._accepting = False

    def abandon(self, result: Outcome):
        if result.ticket is not None:
            self.finish(result.ticket, target=result.ticket.target, accepted=False)

    def discard(self):
        for ticket in list(self._tickets):
            self.finish(ticket, target=ticket.target, accepted=False)
        self._keys.clear()
