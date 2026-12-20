"""Core contracts, without a window, credentials or a network."""
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from zhuangfy.agent_v2.planner import PlanDecision, plan_turn_v3
from zhuangfy.agent_v2.runtime import ToolBinding
from zhuangfy.agent_v2.tools import build_builtin_registry
from zhuangfy.agent_v2.scheduled_tasks import ScheduledIntent, ScheduledTaskStore
from zhuangfy.application.decision import TurnPolicy, decide_turn
from zhuangfy.application.delivery import DeliveryProgress, DeliveryReceipt, commit_reply
from zhuangfy.application.scheduler import DueScheduler
from zhuangfy.application.session import TextSession
from zhuangfy.application.turn import TurnInput, TurnContext, TurnCoordinator, reply_guidance


class TurnTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_and_host_action_are_distinct(self):
        for requested, wait, silent, expected in (
            ("wait", False, False, "reply"), ("wait", True, False, "wait"),
            ("stop", False, True, "stop"), ("stop", False, False, "reply"),
            ("tool", False, False, "reply"),
        ):
            with self.subTest(requested=requested, expected=expected):
                planner = AsyncMock(return_value=PlanDecision(action=requested))
                policy = TurnPolicy("private", allow_wait=wait, allow_silence=silent)
                result = await decide_turn(planner, build_builtin_registry(), policy)
                self.assertEqual(result.plan.action, requested)
                self.assertEqual(result.action, expected)
                planner.assert_awaited_once_with(())
                if expected == "reply":
                    self.assertEqual(reply_guidance(result).action, "reply")
                else:
                    with self.assertRaises(ValueError):
                        reply_guidance(result)

    async def test_no_tool_group_failure_propagates_to_host(self):
        with self.assertRaises(TimeoutError):
            await decide_turn(AsyncMock(side_effect=TimeoutError),
                              build_builtin_registry(), TurnPolicy("group"))

    async def test_scope_and_discovery_restrict_actual_executor(self):
        source = build_builtin_registry()
        handler = AsyncMock(return_value="unexpected")
        source.register(ToolBinding("private.read", handler, visibility="deferred",
                                    discovery_terms=("query",)))
        source.register(ToolBinding("device.write", handler, mutating=True))
        for scope, message in (("group", "query"), ("private", "hello")):
            policy = TurnPolicy(scope, allow_tools=True)
            turn = TurnCoordinator(TurnInput.capture("t", message, []), TurnContext("chat"))
            tools = turn.select_tools(source, policy, discover=True)
            self.assertEqual(tools.public_names(scope=scope), ("calculator.evaluate", "clock.utc_now"))
            result = await decide_turn(
                AsyncMock(return_value=PlanDecision(action="tool", tool_name="private.read")),
                tools, policy)
            self.assertEqual(result.reason, "tool_denied")
        handler.assert_not_called()
        self.assertTrue(source.available("private.read", scope="private"))

    async def test_cancellation_never_calls_reply(self):
        called = asyncio.Event()

        async def plan(_):
            called.set()
            await asyncio.Event().wait()
        task = asyncio.create_task(decide_turn(plan, build_builtin_registry(),
                                                TurnPolicy("private", allow_tools=True)))
        await called.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    async def test_headless_real_v3_and_feedback(self):
        from zhuangfy.llm.providers import LlmSettings
        def stage(stage, settings, key, history, message, **opts):
            self.assertEqual(stage, "planner")
            use_tool = not opts["context_notes"]
            if not use_tool:
                self.assertIn("计算结果：4", opts["context_notes"])
            raw = json.dumps(dict(schema_version=3, action="tool" if use_tool else "reply",
                confidence=.95, intent="math", tone="natural", attention="", reply_style="normal",
                delivery="text", wait_seconds=0, tool_name="calculator.evaluate" if use_tool else "",
                tool_arguments_json='{"expression":"2+2"}' if use_tool else "{}", selection_reason=""))
            self.assertTrue(opts["response_validator"](raw))
            return raw
        invoke = Mock(return_value="4")
        session = TextSession(LlmSettings(), "", planner=plan_turn_v3, invoke=invoke)
        with patch("zhuangfy.llm.routes.invoke_stage", side_effect=stage) as model:
            draft = await session.prepare("2+2")
        self.assertEqual(model.call_count, 2)
        self.assertIn("计算结果：4", invoke.call_args.kwargs["tool_context"])
        self.assertEqual(draft.text, "4")

    async def test_two_hosts_have_separate_history_and_ack(self):
        def session():
            return TextSession(SimpleNamespace(system_prompt="local"), "",
                               planner=Mock(return_value=PlanDecision()), invoke=Mock(return_value="ok"))
        a, b = session(), session()
        first, second = await asyncio.gather(a.prepare("a"), b.prepare("b"))
        with self.assertRaises(RuntimeError):
            await a.prepare("retry")
        with self.assertRaises(ValueError):
            b.finish(DeliveryReceipt(first.turn_id, a.session_id, 1, 1, "accepted"))
        ack = DeliveryReceipt(first.turn_id, a.session_id, 1, 1, "accepted")
        self.assertTrue(a.finish(ack))
        self.assertFalse(a.finish(ack))
        self.assertFalse(b.finish(DeliveryReceipt(second.turn_id, b.session_id, 0, 1, "uncertain")))
        await asyncio.gather(a.prepare("next"), b.prepare("next"))
        self.assertEqual(a._invoke.call_args.args[3], [{"role": "user", "content": "a"},
                                                       {"role": "assistant", "content": "ok"}])
        self.assertEqual(b._invoke.call_args.args[3], [])

    async def test_history_snapshot_survives_provider_mutation(self):
        initial = [{"role": "user", "content": "a"}]
        req = TurnInput.capture("t", "next", initial)
        initial.clear()
        req.messages()[0]["content"] = "mutated"
        self.assertEqual(req.messages()[0]["content"], "a")


class ReceiptTests(unittest.TestCase):
    def test_partial_unknown_duplicate_and_stale(self):
        progress = DeliveryProgress("turn", "target", 3)
        self.assertFalse(progress.record(DeliveryReceipt("turn", "target", 2, 3, "uncertain")))
        self.assertFalse(progress.record(DeliveryReceipt("turn", "target", 1, 3, "rejected")))
        self.assertEqual(progress.confirmed, 2)
        self.assertTrue(progress.uncertain)
        with self.assertRaises(ValueError):
            progress.record(DeliveryReceipt("turn", "other", 3, 3, "accepted"))
        ack = DeliveryReceipt("turn", "target", 3, 3, "accepted")
        self.assertTrue(progress.record(ack))
        self.assertFalse(progress.record(ack))

    def test_no_memory_before_ui_acceptance(self):
        progress = DeliveryProgress("turn", "chat")
        client = Mock()
        ref = {"conversation_id": "conversation", "entry_id": "input"}
        with self.assertRaises(OSError):
            progress.display("turn", "chat", Mock(side_effect=OSError))
        self.assertIsNone(progress.accepted)
        with self.assertRaises(ValueError):
            commit_reply(client, "identity", ref, progress.accepted, "text")
        client.complete_reply.assert_not_called()
        render = Mock()
        self.assertFalse(progress.display("stale", "chat", render))
        self.assertTrue(progress.display("turn", "chat", render))
        self.assertFalse(progress.display("turn", "chat", render))
        render.assert_called_once()
        commit_reply(client, "identity", ref, progress.accepted, "text")
        client.complete_reply.assert_called_once_with(
            "identity", conversation_id="conversation", entry_id="input",
            reply_id="turn", content="text")

    def test_no_partial_success(self):
        with self.assertRaises(ValueError):
            DeliveryReceipt("t", "a", 1, 2, "accepted")

    def test_scheduler_continues_qq_when_desktop_busy(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ScheduledTaskStore(Path(directory) / "test.sqlite3")
            scheduler = DueScheduler(store)
            intent = ScheduledIntent("reminder", 60, "test")
            desktop = store.schedule_for_channel(
                channel="desktop", channel_account_id="local", external_user_id="local-id",
                conversation_ref="desktop:voice", source_message_id="1", source_turn_id="t1",
                received_at=0, intent=intent)
            qq = store.schedule(bot_id=1, user_id=2, source_message_id="2",
                                source_turn_id="t2", received_at=0, intent=intent)
            self.assertEqual(scheduler.next_task(61, desktop_user="local-id"), desktop)
            self.assertEqual(scheduler.next_task(61, desktop_user="local-id", desktop_busy=True), qq)
            self.assertEqual(scheduler.next_task(61, desktop_user="other"), qq)
            with self.assertRaises(ValueError):
                scheduler.queue_qq(desktop, "wrong")
            self.assertTrue(scheduler.queue_qq(qq, "ready"))
            self.assertFalse(scheduler.queue_qq(qq, "repeat"))
            self.assertEqual(store.get(qq.id).status, "ready")

    def test_standalone_core_without_site_packages(self):
        src = Path(__file__).resolve().parents[2] / "src"
        probe = """
import sys, asyncio, os
os.environ["ZHUANGFY_TEST_ISOLATION"] = "1"
sys.path.insert(0, sys.argv[1])
from zhuangfy.__main__ import check
from zhuangfy.llm.providers import LlmSettings
from zhuangfy.llm.routes import invoke_stage
assert LlmSettings().system_prompt
assert asyncio.run(check()) == 0
assert not ({"dashboard","chat_worker","model_routes","PySide6","spring_memory","sherpa_onnx"} & set(sys.modules))
"""
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-I", "-S", "-c", probe, str(src)],
                                    cwd=directory, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
