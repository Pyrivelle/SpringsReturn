"""Local group memory. No model account, message dispatch, or active connection."""
from zhuangfy.application.background import local_io
from zhuangfy.builtin_plugins.adapter import AdapterPlugin
from zhuangfy.core.community import CommunityRequest
from zhuangfy.sdk import Denied


class ContextPlugin(AdapterPlugin):
    def __init__(self):
        super().__init__("community", self.run)
        self.service = None

    async def run(self, request):
        if not isinstance(request, CommunityRequest):
            raise Denied()
        if self.service is None:
            from zhuangfy.community.service import Service
            self.service = (_updated.service.Service if _updated else Service)()
        await local_io(self.service.handle, request)


_updated = None


def stage_reload(bundle):
    global _updated
    _updated = bundle("zhuangfy.community", ("store", "selection", "service"))


def create_plugin():
    return ContextPlugin()
