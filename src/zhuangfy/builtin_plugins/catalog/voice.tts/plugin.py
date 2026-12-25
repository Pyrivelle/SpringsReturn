"""Synthesis and playback are distinct operations. QQ never activates the speakers."""
from zhuangfy.application.adapters import Play, RecordMessage
from zhuangfy.application.background import run_blocking
from zhuangfy.builtin_plugins.adapter import AdapterPlugin
from zhuangfy.sdk import Denied

_updated = None


def stage_reload(bundle):
    global _updated
    _updated = bundle("zhuangfy.speech", ("playback",), ("interaction", "synthesis"))


async def speak(request):
    if isinstance(request, RecordMessage):
        from zhuangfy.channels.qq.onebot import synthesize_qq_voice
        request.receive(await run_blocking(synthesize_qq_voice, request.text))
        return
    if not isinstance(request, Play):
        raise Denied()
    try:
        from zhuangfy.speech import playback
        from zhuangfy.speech.gpt_sovits import load_settings
        if _updated:
            playback = _updated.playback
        settings = load_settings()
        if request.system or settings.engine != "gpt_sovits":
            request.emit("system", request.text)
        else:
            await run_blocking(playback.speak, settings, request.text, request.stop, request.emit)
    finally:
        request.stop.set()


def create_plugin():
    return AdapterPlugin("speak", speak)
