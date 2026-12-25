"""On-demand local transcription. The microphone is never opened by a chat event."""
from zhuangfy.application.adapters import Capture, DeviceList
from zhuangfy.application.background import run_blocking
from zhuangfy.builtin_plugins.adapter import AdapterPlugin
from zhuangfy.sdk import Denied

_updated = None


def stage_reload(bundle):
    global _updated
    _updated = bundle("zhuangfy.speech", ("capture",), ("sensevoice", "vad"))


async def listen(request):
    from zhuangfy.speech import capture
    if _updated:
        capture = _updated.capture
    if isinstance(request, DeviceList):
        request.receive(await run_blocking(capture.input_devices))
        return
    if not isinstance(request, Capture):
        raise Denied()
    try:
        if request.mode == "file" and request.file is not None:
            text = await run_blocking(capture.transcribe, request.file, request.language)
            if not request.stop.is_set():
                request.emit("final", text)
        elif request.mode in ("record", "continuous"):
            await run_blocking(capture.capture, request.stop, continuous=request.mode == "continuous",
                               language=request.language, device=request.device, emit=request.emit)
        else:
            raise Denied()
    finally:
        request.stop.set()


def create_plugin():
    return AdapterPlugin("listen", listen)
