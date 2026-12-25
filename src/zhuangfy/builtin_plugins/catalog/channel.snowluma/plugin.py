"""An explicitly started OneBot bridge. It cannot create desktop messages."""
from dataclasses import replace

from zhuangfy.application.adapters import BridgeRequest
from zhuangfy.builtin_plugins.adapter import AdapterPlugin
from zhuangfy.sdk import Denied

_updated = None


def stage_reload(bundle):
    global _updated
    _updated = bundle("zhuangfy.channels.qq", ("images", "participation", "onebot", "profile_evidence",
                      "profiles", "discussion", "shared", "reply_formatter", "direct"))


async def connect(request):
    if not isinstance(request, BridgeRequest):
        raise Denied()
    from zhuangfy.channels.qq.direct import run_bridge
    from zhuangfy.llm.direct import review_public
    run = _updated.direct.run_bridge if _updated else run_bridge
    await run(replace(request, review_public=review_public), request.status, request.notify)


def create_plugin():
    return AdapterPlugin("onebot", connect)
