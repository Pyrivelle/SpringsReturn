"""Per-owner staging, activation and reverse-order teardown."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
import importlib.util
import inspect
from pathlib import Path
import sys
from uuid import uuid4

from zhuangfy.sdk import Data, Denied, Plugin
from .catalog import Config, Component, Invalid, Item, PERMISSION, discover, read_manifest, require
from .sources import Sources


@dataclass(frozen=True, slots=True)
class _Register:
    register: Callable


@dataclass(frozen=True, slots=True)
class _Context:
    settings: Data
    commands: _Register
    events: _Register
    engines: _Register
    tools: _Register
    spawn: Callable
    count: Callable


@dataclass(frozen=True, slots=True)
class _BuiltinContext(_Context):
    adapters: _Register


@dataclass(slots=True)
class _Owner:
    item: Item
    module_name: str = field(default_factory=lambda: "_springs_plugin_" + uuid4().hex)
    components: dict[Component, Callable] = field(default_factory=dict)
    tasks: set[asyncio.Task] = field(default_factory=set)
    instance: Plugin | None = None
    violation: bool = False
    sources: Sources | None = None

    def _register(self, kind, name, handler):
        key = kind, name
        if (self.item.state != "registering" or key not in self.item.manifest.components
                or PERMISSION[kind] not in self.item.rule.grants or key in self.components
                or not inspect.iscoroutinefunction(handler)):
            self.violation = True
            raise Denied()
        self.components[key] = handler

    def _spawn(self, work):
        if not inspect.iscoroutine(work):
            raise TypeError("expected a coroutine")
        if (self.item.state not in {"starting", "running"}
                or "task.spawn" not in self.item.manifest.permissions):
            work.close()
            self.violation = True
            raise Denied()
        task = asyncio.create_task(work, name=f"extension:{self.item.id}")
        self.tasks.add(task)
        task.add_done_callback(self._reap)

    def _reap(self, task):
        self.tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            self.item.errors += 1

    def _count(self):
        if self.item.state == "running":
            self.item.count += 1

    def context(self):
        def port(kind):
            return _Register(lambda name, handler: self._register(kind, name, handler))

        args = (self.item.rule.settings, port("command"), port("event"),
                port("behavior"), port("tool"), self._spawn, self._count)
        if self.item.source == "builtin" and "adapter.register" in self.item.manifest.permissions:
            return _BuiltinContext(*args, port("adapter"))
        return _Context(*args)

    def load(self, *, update: bool = False):
        item = self.item
        # Recheck the directory and declaration immediately before trusted import.
        require(item.manifest == read_manifest(item.folder), "manifest_changed")
        if item.source == "external":
            require(str(item.folder.resolve(strict=True)) == item.rule.trusted_source,
                    "untrusted_source")
        path = item.folder / "plugin.py"
        spec = importlib.util.spec_from_file_location(
            self.module_name, path, submodule_search_locations=[str(item.folder)])
        module = importlib.util.module_from_spec(spec)
        # Unique package names support relative imports without adding sys.path entries.
        sys.modules[self.module_name] = module
        self.sources = Sources(self.module_name)
        if update:
            self.sources.attach()
        exec(compile(path.read_bytes(), str(path), "exec", dont_inherit=True), module.__dict__)
        if update and item.source == "builtin" and hasattr(module, "stage_reload"):
            module.stage_reload(self.sources.bundle)
        factory = getattr(module, "create_plugin", None)
        require(inspect.isfunction(factory) and not inspect.iscoroutinefunction(factory),
                "invalid_factory")
        instance = factory()
        if inspect.iscoroutine(instance):
            instance.close()
            raise Invalid("invalid_factory")
        require(inspect.iscoroutinefunction(getattr(instance, "start", None))
                and inspect.iscoroutinefunction(getattr(instance, "stop", None)),
                "invalid_lifecycle")
        self.instance = instance
        register = getattr(instance, "register", None)
        require(callable(register) and not inspect.iscoroutinefunction(register),
                "invalid_registration")
        item.mark("registering")
        result = register(self.context())
        if inspect.iscoroutine(result):
            result.close()
        require(result is None and not self.violation
                and self.components.keys() == set(item.manifest.components), "registration_mismatch")

    async def release(self, timeout: float):
        self.item.mark("stopping")
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        try:
            if self.instance is not None:
                async with asyncio.timeout(timeout):
                    await self.instance.stop()
        except (Exception, asyncio.CancelledError):
            self.item.errors += 1
            self.item.mark("stopped", "stop_failed")
        else:
            self.item.mark("stopped")
        finally:
            self.components.clear()
            self.instance = None
            if self.sources:
                self.sources.close()


@dataclass(frozen=True, slots=True)
class Binding:
    item: Item
    callback: Callable


class PluginManager:
    def __init__(self, config: Config, *, builtins: bool, extensions: Path | None,
                 timeout: float):
        self.config = config
        self.timeout = timeout
        self._roots = dict(builtins=builtins, extensions=extensions)
        self.items, self._order = discover(config, builtins=builtins, extensions=extensions)
        self._owners: dict[str, _Owner] = {}
        self.registry: dict[Component, Binding] = {}

    @property
    def task_count(self):
        return sum(len(owner.tasks) for owner in self._owners.values())

    async def run_adapter(self, plugin_id: str, name: str, request: object):
        binding = self.registry.get(("adapter", name))
        owner = self._owners.get(plugin_id)
        if (not binding or not owner or binding.item is not owner.item
                or binding.item.source != "builtin" or binding.item.state != "running"
                or "adapter.register" not in binding.item.rule.grants):
            raise Denied()
        task = asyncio.create_task(binding.callback(request), name=f"adapter:{plugin_id}")
        owner.tasks.add(task)
        task.add_done_callback(owner._reap)
        await task

    async def _activate(self, item: Item, *, update: bool = False) -> _Owner | None:
        owner = _Owner(item)
        item.mark("loading")
        try:
            owner.load(update=update)
            item.mark("starting")
            async with asyncio.timeout(self.timeout):
                await owner.instance.start()
            require(not owner.violation, "registration_mismatch")
        except (Exception, asyncio.CancelledError) as exc:
            reason = {"loading": "load_failed", "registering": "register_failed",
                      "starting": "start_failed"}[item.state]
            if isinstance(exc, TimeoutError):
                reason = "start_timeout"
            elif isinstance(exc, Denied):
                reason = "activation_denied" if item.state == "starting" else "registration_denied"
            await owner.release(self.timeout)
            item.mark("failed", reason)
            if isinstance(exc, asyncio.CancelledError) and asyncio.current_task().cancelling():
                raise
            return None
        return owner

    def _publish(self, owner: _Owner):
        item = owner.item
        self._owners[item.id] = owner
        item.mark("running")
        self.registry.update({key: Binding(item, fn) for key, fn in owner.components.items()})

    async def reload(self, plugin_id: str, idle: Callable[[], bool]) -> str:
        """Stage under a new name. An in-flight turn always keeps its original bindings."""
        old = self._owners.get(plugin_id)
        if not old or old.item.state != "running":
            return "not_running"
        original = old.item.manifest
        if ("task.spawn" in original.permissions or original.requires or
                any(plugin_id in o.item.manifest.requires for o in self._owners.values())):
            return "restart_required"
        if old.tasks or not idle():
            return "busy"
        _, order = discover(self.config, **self._roots)
        candidate = next((item for item in order if item.id == plugin_id), None)
        if (not candidate or candidate.folder != old.item.folder or candidate.source != old.item.source
                or candidate.rule != old.item.rule
                or candidate.manifest.permissions != original.permissions
                or candidate.manifest.requires != original.requires
                or set(candidate.manifest.components) != set(original.components)):
            return "contract_changed"
        staged = await self._activate(candidate, update=True)
        if not staged:
            return candidate.reason
        if old.tasks or not idle():
            await staged.release(self.timeout)
            return "busy"
        # No await between the final idle check and publication. Registry keys,
        # grants and adapter signatures are invariant across the swap.
        candidate.count, candidate.errors = old.item.count, old.item.errors
        self.items[self.items.index(old.item)] = candidate
        self._order[self._order.index(old.item)] = candidate
        self._publish(staged)
        await old.release(self.timeout)
        return "updated" if not old.item.reason else "updated_stop_failed"

    async def start(self):
        for item in self._order:
            manifest = item.manifest
            if any(dep not in self._owners for dep in manifest.requires):
                item.mark("blocked", "dependency_failed")
                continue
            if self.registry.keys() & set(manifest.components):
                item.mark("blocked", "component_conflict")
                continue
            if owner := await self._activate(item):
                self._publish(owner)

    async def close(self):
        for owner in reversed(self._owners.values()):
            for key in owner.components:
                self.registry.pop(key, None)
            await owner.release(self.timeout)
        self._owners.clear()

    def status(self) -> list[dict]:
        return [item.public() for item in self.items]
