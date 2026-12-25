"""Copy this directory as a unit. No private host imports."""
from zhuangfy.sdk import CommandResult, PluginContext, Request


class Hello:
    def register(self, ctx: PluginContext):
        self.greeting = ctx.settings.get("greeting", "hello")
        ctx.commands.register("hello", self.hello)

    async def start(self):
        pass

    async def hello(self, request: Request) -> CommandResult:
        return CommandResult(text=self.greeting)

    async def stop(self):
        pass


def create_plugin():
    return Hello()
