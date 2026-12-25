from zhuangfy.sdk import CommandResult, PluginContext, Request


class Ping:
    def register(self, ctx: PluginContext) -> None:
        ctx.commands.register("ping", self.ping)

    async def start(self):
        pass

    async def ping(self, request: Request) -> CommandResult:
        return CommandResult(text="pong")

    async def stop(self):
        pass


def create_plugin():
    return Ping()
