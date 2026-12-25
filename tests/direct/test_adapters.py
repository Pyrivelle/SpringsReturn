"""Adapter lifecycle, local speech protocol and physical device boundaries."""
from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave

from zhuangfy.application.adapters import INPUT, OUTPUT, OPTIONAL, Capture, DeviceList, Play
from zhuangfy.application.direct import Address, DirectRuntime
from zhuangfy.core.transcript import Transcript
from zhuangfy.host import Host
from zhuangfy.llm.direct import Completion
from zhuangfy.sdk import Denied, Status
from zhuangfy.speech import capture, playback
from zhuangfy.speech.gpt_sovits import SpeechSettings


def wav():
    dst = io.BytesIO()
    with wave.open(dst, "wb") as out:
        out.setnchannels(1)
        out.setframerate(16000)
        out.setsampwidth(2)
        out.writeframes(b"\x01\x00" * 2048)
    return dst.getvalue()


class TestAdapters(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Transcript(self.tmp / "direct.db")

    async def runtime(self, disabled=()):
        self.store.save_options(disabled_adapters=list(disabled))
        app = DirectRuntime(self.store)
        await app.start()
        self.addAsyncCleanup(app.close)
        return app

    async def test_no_devices_needed_when_optional_plugins_disabled(self):
        app = await self.runtime(OPTIONAL)
        self.assertEqual(app.available, {"direct.chat"})
        with self.assertRaises(Denied):
            await app.host.run_adapter(INPUT, "listen", DeviceList(lambda _: None))
        present = lambda _: asyncio.sleep(0, result=True)
        self.assertEqual(await app.desktop(app.primary, "voice", present, voice=True), Status.DENIED)
        self.assertEqual(await app.qq(Address(101, 202), "q", "qq", present), Status.DENIED)
        with patch("zhuangfy.llm.direct.respond", return_value=Completion("answer", "local")):
            result = await app.desktop(app.primary, "test", lambda _: asyncio.sleep(0, result=True))
            self.assertEqual(result, Status.HANDLED)
        self.assertEqual(self.store.recent(app.primary, 1)[-1]["content"], "answer")

    async def test_identity_of_plugin_and_explicit_request_required(self):
        app = await self.runtime()
        self.assertEqual(app.available, {*OPTIONAL, "direct.chat"})
        with self.assertRaises(Denied):
            await app.host.run_adapter(OUTPUT, "listen", DeviceList(lambda _: None))
        with self.assertRaises(Denied):
            await app.host.run_adapter(INPUT, "listen", {"mode": "continuous"})
        with patch.object(capture, "capture") as start, patch(
                "zhuangfy.llm.direct.respond", return_value=Completion("no", "test")):
            await app.desktop(app.primary, "/listen", lambda _: asyncio.sleep(0, result=True))
            start.assert_not_called()

    async def test_external_plugin_cannot_declare_adapter_even_with_grant(self):
        folder = self.tmp / "outside"
        folder.mkdir()
        manifest = {"manifest_version": 1, "sdk_version": 1, "id": "outside", "name": "test",
                    "version": "1", "entry": "plugin.py", "requires": [],
                    "permissions": ["adapter.register"], "components": [{"kind": "adapter", "name": "mic"}]}
        (folder / "plugin.json").write_text(json.dumps(manifest), encoding="utf8")
        (folder / "plugin.py").write_text("raise RuntimeError()", encoding="utf8")
        host = Host({"plugins": {"outside": {"enabled": True, "trusted_source": str(folder.resolve()),
                                              "grants": ["adapter.register"]}}}, extensions=self.tmp)
        await host.start()
        self.addAsyncCleanup(host.close)
        item = next(f for f in host.status()["plugins"] if f["id"] == "outside")
        self.assertEqual(item["reason"], "builtin_adapter_only")

    async def test_active_mic_cancelled_by_host_stop_and_restart(self):
        ready, stop = threading.Event(), threading.Event()
        def mic(event, **kw):
            ready.set()
            event.wait(timeout=4)
        app = await self.runtime()
        with patch.object(capture, "capture", side_effect=mic):
            task = asyncio.create_task(app.host.run_adapter(
                INPUT, "listen", Capture("continuous", "zh", None, lambda *_: None, stop)))
            async with asyncio.timeout(2):
                while not ready.is_set():
                    await asyncio.sleep(0.01)
            self.assertGreater(app.host.status()["tasks"], 0)
            await app.close()
            await asyncio.gather(task, return_exceptions=True)
            self.assertTrue(stop.is_set() and task.cancelled())
            self.assertEqual(app.host.status()["tasks"], 0)
            await app.start()
            self.assertIn(INPUT, app.available)

    async def test_gpt_sovits_loopback_to_pcm_stream_and_qq(self):
        requests, written, marks = [], [], []
        data = wav()
        reference = self.tmp / "reference.wav"
        reference.write_bytes(data)

        class Model(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, body))
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        class Speaker:
            def __init__(self, **options):
                self.options = options
            def __enter__(self):
                return self
            def write(self, frames):
                written.append(frames)
            def __exit__(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        settings = SpeechSettings("gpt_sovits", f"http://127.0.0.1:{server.server_port}",
                                  str(reference), "reference")
        app = await self.runtime()
        with patch("zhuangfy.speech.gpt_sovits.API_PORT", server.server_port), \
                patch("zhuangfy.speech.gpt_sovits.load_settings", return_value=settings), \
                patch("sounddevice.RawOutputStream", Speaker):
            await app.host.run_adapter(OUTPUT, "speak", Play("听听看。", False,
                                                             lambda k, v: marks.append(k), threading.Event()))
            self.assertEqual(marks, ["preparing", "playing", "done"])
            self.assertEqual(requests[0][0], "/tts")
            self.assertEqual(requests[0][1]["text"], "听听看。")
            self.assertEqual(await app.synthesize_qq("短回复。"), data)
        self.assertEqual(len(requests), 2)
        self.assertEqual(b"".join(written), b"\x01\x00" * 2048)

    async def test_audio_fallback_keeps_only_unplayed_chunks(self):
        sent, marks = [], []
        def generate(_, text):
            if sent:
                raise OSError()
            return wav()
        first, last = "甲" * 80 + "。", "乙" * 40 + "。"
        with patch("zhuangfy.speech.synthesis.synthesize_wav", side_effect=generate), \
             patch.object(playback, "play_wav", side_effect=lambda data, stop: sent.append(data)):
            playback.speak(SpeechSettings(), first + last, threading.Event(),
                           lambda k, v: marks.append((k, v)))
        self.assertEqual(len(sent), 1)
        self.assertEqual(marks[-1], ("fallback", last))

    async def test_device_enumeration_and_file_transcription_have_no_playback(self):
        app = await self.runtime()
        file = self.tmp / "demo.wav"
        file.write_bytes(wav())
        self.assertEqual(len(capture.read_samples(file)), 2048)
        received = []
        with patch.object(capture, "input_devices", return_value=[(2, "test")]), \
             patch.object(capture, "transcribe", return_value="test text"), patch.object(playback, "speak") as out:
            await app.host.run_adapter(INPUT, "listen", DeviceList(received.extend))
            await app.host.run_adapter(INPUT, "listen", Capture(
                "file", "auto", None, lambda k, v: received.append((k, v)), threading.Event(), file))
            self.assertEqual(received, [(2, "test"), ("final", "test text")])
            out.assert_not_called()

    async def test_gpu_service_error_is_sanitized(self):
        from urllib.error import HTTPError
        from zhuangfy.speech.synthesis import GPTSoVITS, SpeechDeviceError, synthesize_wav
        reference = self.tmp / "sample.wav"
        reference.write_bytes(wav())
        engine = GPTSoVITS(SpeechSettings("gpt_sovits", reference_audio=str(reference), reference_text="local"))
        failure = HTTPError("http://127.0.0.1:9880/tts", 400, "error", {},
                            io.BytesIO(b'{"Exception": "CUDA error: unknown error, private details"}'))
        with patch("urllib.request.urlopen", side_effect=failure), self.assertRaises(SpeechDeviceError) as info:
            synthesize_wav(engine, "test")
        self.assertNotIn("private", str(info.exception))
