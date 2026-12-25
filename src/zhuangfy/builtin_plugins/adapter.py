"""Lifecycle for built-in adapters whose resources belong to a single invocation."""
from collections.abc import Awaitable, Callable

from ..sdk import BuiltinContext


class AdapterPlugin:
    def __init__(self, name: str, handler: Callable[[object], Awaitable[None]]):
        self.name, self.handler = name, handler

    def register(self, ctx: BuiltinContext):
        ctx.adapters.register(self.name, self.handler)

    async def start(self):
        # Deliberately leave devices and sockets closed until a local invocation.
        pass

    async def stop(self):
        # The plugin manager cancels and joins in-flight handlers before this hook.
        pass
