"""Example read tool. No filesystem, model or network dependencies."""
from zhuangfy.sdk import CommandResult, model_tool


class Stats:
    def register(self, ctx):
        ctx.tools.register("text_stats", self.count)

    @model_tool("统计给定短文本的字符数。用户明确问字数时，将需要统计的原文放到 query。")
    async def count(self, request):
        text = request.arguments["query"]
        compact = sum(not c.isspace() for c in text)
        return CommandResult(f"共 {len(text)} 个字符，去掉空白后 {compact} 个。")

    async def start(self):
        pass

    async def stop(self):
        pass


def create_plugin():
    return Stats()
