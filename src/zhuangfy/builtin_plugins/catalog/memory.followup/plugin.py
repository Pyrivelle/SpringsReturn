"""No background activity or message dispatch. The owner must have started a text turn."""
from zhuangfy.application.adapters import FollowupRequest
from zhuangfy.application.background import local_io
from zhuangfy.builtin_plugins.adapter import AdapterPlugin
from zhuangfy.sdk import Denied

_updated = None


def stage_reload(bundle):
    global _updated
    _updated = bundle("zhuangfy.memory", ("followup",))


async def check(request):
    if not isinstance(request, FollowupRequest) or request.book.room != request.room:
        raise Denied()
    from zhuangfy.memory import followup
    choose = _updated.followup.choose if _updated else followup.choose
    request.hint = await local_io(choose, request.book, request.turn)


def create_plugin():
    return AdapterPlugin("followup", check)
