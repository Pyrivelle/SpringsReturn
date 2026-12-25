from zhuangfy.sdk import Event, PluginContext


class Counter:
    def register(self, ctx: PluginContext):
        self.ctx = ctx
        ctx.events.register("count", self.observe)

    async def start(self):
        pass

    async def observe(self, event: Event) -> None:
        if event.kind == "message":
            self.ctx.count()

    async def stop(self):
        pass


def create_plugin():
    return Counter()
