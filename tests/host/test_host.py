"""Empty-host and dispatcher contracts run with only the standard library."""
import asyncio
import dataclasses
import json
from pathlib import Path
import subprocess
import sys
import unittest

from zhuangfy.host import Host
from zhuangfy.sdk import Outcome, Status


def msg(host, text="text", sid="s", **binding):
    return host.event(source="test", session_id=sid, payload={"text": text}, **binding)


class Empty(unittest.IsolatedAsyncioTestCase):
    def test_no_business_import_or_filesystem_scan(self):
        code = """
import asyncio, sys
# Windows asyncio creates its own wakeup socket pair during loop construction.
runner = asyncio.Runner()
runner.get_loop()
def audit(event, args):
    if event == 'import' and args[0].split('.')[0] in {'PySide6','PyQt6','SenseVoice','spring_memory','qq_bridge','dashboard','numpy','sherpa_onnx'}:
        raise AssertionError(args[0])
    if event in ('socket.connect', 'socket.getaddrinfo'):
        raise AssertionError(event)
    if event == 'import' and args[0].startswith('zhuangfy.') and args[0].split('.')[1] not in ('host','sdk'):
        raise AssertionError(args[0])
sys.addaudithook(audit)
sys.path.insert(0, sys.argv[1])
import zhuangfy.sdk
from zhuangfy.host import Host
async def check():
    h = Host()
    await h.start()
    assert (await h.submit(h.event(source='a',session_id='b',payload={'text':'ok'}))).status=='unhandled'
    await h.close()
    assert h.status()['tasks']==0
    assert not [t for t in asyncio.all_tasks() if t != asyncio.current_task()]
with runner:
    runner.run(check())
assert all(n.split('.')[1] in ('host','sdk') for n in sys.modules if n.startswith('zhuangfy.'))
"""
        result = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", code,
                                 str(Path(__file__).resolve().parents[2]/"src")],
                                capture_output=True, timeout=10, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_invalid_limits(self):
        for params in (dict(concurrency=0), dict(capacity=-1), dict(timeout=float("nan"))):
            with self.assertRaises(ValueError):
                Host(**params)

    async def test_binding_not_derived_from_payload(self):
        host = Host()
        await host.start()
        self.addAsyncCleanup(host.close)
        for field in ("identity", "target", "permissions", "scope", "delivery", "receipt", "trace_id"):
            with self.assertRaises(ValueError):
                host.event(source="a", session_id="s", payload={"text": "hi", field: True})
        for value in ("大" * 6000, "", float("inf"), {"text": "spoof"}):
            with self.assertRaises(ValueError):
                msg(host, value)
        original = {"text": "one", "other": [{"n": 3}]}
        event = host.event(source="test", session_id="a", payload=original)
        original["other"][0]["n"] = 2
        self.assertEqual(event.payload["other"][0]["n"], 3)
        with self.assertRaises(TypeError):
            event.payload["other"][0]["n"] = 0
        self.assertEqual((await host.submit(dataclasses.replace(event, source="owner"))).status, "denied")
        self.assertEqual((await host.submit(event)).status, "unhandled")
        self.assertEqual((await host.submit(event)).status, "denied")

    async def test_disabled_sessions_restart_and_foreign_events(self):
        a, b = Host(), Host()
        await asyncio.gather(a.start(), b.start())
        event = msg(a)
        self.assertEqual((await b.submit(event)).status, Status.DENIED)
        await asyncio.gather(a.close(), a.close(), b.close())
        self.assertEqual((await a.submit(event)).status, Status.CANCELLED)
        await a.start()
        await a.start()
        self.assertEqual((await a.submit(event)).status, Status.DENIED)
        await a.close()
        self.assertEqual(a.status()["tasks"], 0)


class Dispatcher(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enter = asyncio.Event()
        self.release = asyncio.Event()
        self.seen = []

        async def handle(envelope):
            text = envelope.event.payload["text"]
            self.seen.append(text)
            if text in ("wait", "timeout"):
                self.enter.set()
                await self.release.wait()
            if text == "crash":
                raise ValueError("private text")
            if text == "cancel":
                raise asyncio.CancelledError()
            return Outcome(Status.HANDLED, text=text)

        self.h = Host(capacity=2, concurrency=2, timeout=3)
        self.h._handle = handle
        await self.h.start()
        self.addAsyncCleanup(self.h.close)

    def send(self, text, session="private sid"):
        return asyncio.create_task(self.h.submit(msg(self.h, text, session)))

    async def block(self):
        first = self.send("wait")
        await asyncio.wait_for(self.enter.wait(), 1)
        return first

    async def test_fifo_fairness_and_real_queue_limit(self):
        first = await self.block()
        second, third = self.send("second"), self.send("third")
        self.assertEqual((await self.send("fourth")).status, "busy")
        self.assertEqual((await self.send("other", "another")).text, "other")
        status = self.h.status()
        self.assertEqual((status["queue_depth"], status["tasks"]), (2, 1))
        self.assertNotIn("private sid", json.dumps(status))
        self.release.set()
        await asyncio.wait_for(asyncio.gather(first, second, third), 2)
        self.assertEqual(self.seen, ["wait", "other", "second", "third"])
        self.assertEqual(self.h.status()["tasks"], 0)

    async def test_parallel_limit_and_cancel_waiting(self):
        first = await self.block()
        second = self.send("wait", "other")
        third = self.send("cancelled", "third")
        await asyncio.sleep(0)
        self.assertEqual(self.h.status()["active_sessions"], 2)
        self.assertEqual(self.h.status()["queue_depth"], 1)
        third.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await third
        self.release.set()
        await asyncio.gather(first, second)
        self.assertNotIn("cancelled", self.seen)
        self.assertEqual(self.h.status()["queue_depth"], 0)

    async def test_errors_and_timeouts_release_slot(self):
        host = Host(capacity=0, concurrency=1, timeout=0.04)
        host._handle = self.h._handle
        await host.start()
        self.addAsyncCleanup(host.close)
        for text, status in (("crash", "failed"), ("timeout", "failed"), ("cancel", "cancelled")):
            actual = await asyncio.wait_for(host.submit(msg(host, text)), 1)
            self.assertEqual(actual.status, status)
            self.assertNotIn("private text", repr(actual))
            self.assertEqual((await host.submit(msg(host, "ok"))).text, "ok")
        self.assertEqual(host.status()["tasks"], 0)

    async def test_cancel_submitter_releases_next(self):
        first = await self.block()
        other = self.send("next")
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        self.assertEqual((await asyncio.wait_for(other, 1)).text, "next")

    async def test_stop_cancels_pending_and_active(self):
        first = await self.block()
        second = self.send("second")
        await asyncio.sleep(0)
        await asyncio.wait_for(self.h.close(), 1)
        self.assertEqual([o.status for o in await asyncio.gather(first, second)], ["cancelled"]*2)
        self.assertEqual((self.h.status()["tasks"], self.h.status()["queue_depth"]), (0, 0))
