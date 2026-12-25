from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from zhuangfy.application.replay import CASES, replay, sample_model
from zhuangfy.core.transcript import Transcript, room_key
from zhuangfy.llm.group import DEFAULT_STYLE
from zhuangfy.observability.group_activity import Journal, Record, TTL


class GroupLabTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "test.db"
        self.journal = Journal(self.path)

    def test_counters_expiry_paging_and_no_raw_payload(self):
        scope, key = room_key("test"), "0" * 32
        with patch("zhuangfy.observability.group_activity.time.time", return_value=time.time()-TTL-1):
            self.journal.save(scope, key, Record("chat", "sample"))
        self.assertFalse(self.journal.read())
        with patch("zhuangfy.observability.group_activity.MAX_ROWS", 2):
            for cue in ("at", "watch", "name"):
                self.journal.save(scope, key, Record(cue, "delivered"))
        self.assertEqual([r.cue for *_, r in self.journal.read([key])], ["name", "watch"])
        self.assertFalse(self.journal.read(["a" * 32]))
        with self.assertRaises(ValueError):
            self.journal.save(scope, key, Record("not a message", "quiet"))
        with self.assertRaises(ValueError):
            self.journal.save(scope, "account", Record("name"))
        with self.assertRaises(ValueError):
            self.journal.save(scope, key, Record("quote", target="name"))
        self.journal.clear()
        self.assertFalse(self.journal.read())

    def test_listener_feedback_does_not_change_the_action_and_cannot_persist_raw_text(self):
        from zhuangfy.core.group import Discussion
        from zhuangfy.llm.group_planner import parse
        scene = Discussion("{}", 2, (True, True), planner=True, can_revisit=True, attention=True)
        decision, _ = parse('{"action":"watch","focus":[1,1,2],"reason":"listening"}', scene, "chat")
        self.assertEqual((decision.action, decision.reason, decision.focus), ("watch", "listening", (1,2)))
        bad, _ = parse('{"action":"wait","seconds":15,"focus":[1,true],"reason":"私聊原话"}', scene, "chat")
        self.assertEqual((bad.action, bad.reason, bad.focus), ("wait", "", ()))
        self.assertIn("计划 15 秒后", Record("chat", "quiet", "wait", waiting=15).feedback())
        self.assertIn("未提供具体原因", Record("chat", "quiet", "stop").feedback())
        for fields in ({"reason":"私聊原话"}, {"focus": [False]}, {"focus": [2]}):
            with self.assertRaises(ValueError):
                self.journal.save(room_key("scope"), "1"*32, Record("at", "quiet", "stop", **fields))

    def test_message_preview_is_bounded_redacted_and_expires(self):
        from zhuangfy.core.group import Discussion
        from zhuangfy.observability.group_preview import LiveViews, MAX_AGE
        scene = Discussion('{"发言":[{"发言人":"a","正文":"验证码 4431 访问 https://example.org"}],'
                           '"群友":{"a":{"昵称":"测试","本群公开记忆":"不应显示"}}}', 1, (True,))
        views = LiveViews()
        views.capture("a", "turn", scene, time.monotonic())
        line, = views.get("a", "turn")
        self.assertEqual(line.author, "测试")
        for raw in ("4431", "https:", "不应显示"):
            self.assertNotIn(raw, line.text)
        with patch("zhuangfy.observability.group_preview.time.monotonic", return_value=time.monotonic()+MAX_AGE+1):
            self.assertFalse(views.get("a", "turn"))
        self.assertFalse(self.journal.path.exists())

    @patch("zhuangfy.llm.direct.invoke_stage", side_effect=AssertionError("offline"))
    def test_offline_executes_two_stages_with_no_external_contact(self, invoke):
        for case in CASES:
            result = replay(case, DEFAULT_STYLE, case.plan, case.reply)
            self.assertEqual(len(result.prompts), 2 if case.reply else 1)
            self.assertIn(case.reply, result.summary)
            self.assertIn(DEFAULT_STYLE, result.prompts[0])
        self.assertIn("无效", replay(CASES[0], "放松", '{"action":"reply","target":999}', "稿件").summary)
        self.assertIn("重复", replay(CASES[1], "轻松", '{"action":"reply"}', "底片居然还在。").summary)
        self.assertIn("无效", replay(CASES[0], "放松", '{"action":"reply"}', "[CQ:at,qq=1]").summary)
        self.assertFalse(self.path.exists())
        invoke.assert_not_called()

    def test_explicit_sample_pins_one_candidate_and_never_reads_private_context(self):
        from zhuangfy.llm.providers import LlmSettings
        from zhuangfy.llm.routes import ModelCandidate, ModelRoutes, StagePolicy
        models = tuple(ModelCandidate(name, "custom", "http://127.0.0.1:8899/v1", name) for name in ("a", "b"))
        routes = ModelRoutes(reply=StagePolicy(candidates=models))
        with patch("zhuangfy.llm.direct.load_settings", return_value=LlmSettings(system_prompt="private persona")), \
                patch("zhuangfy.llm.direct.load_routes", return_value=routes), \
                patch("zhuangfy.llm.direct.invoke_stage", side_effect=[CASES[0].plan, CASES[0].reply]) as invoke:
            result = sample_model(CASES[0], "公开风格", "b")
            self.assertIn(CASES[0].reply, result.summary)
            self.assertEqual(invoke.call_count, 2)
            for call in invoke.call_args_list:
                self.assertEqual(call.kwargs["routes"].reply.candidates, (models[1],))
                self.assertEqual(call.kwargs["routes"].reply.retries, 0)
                self.assertNotIn("private persona", str(call))
                self.assertFalse(call.args[3])
                self.assertNotIn("tools", call.kwargs)

    def test_lab_dialog_uses_local_counters_and_comparison(self):
        from PySide6.QtWidgets import QApplication
        from zhuangfy.desktop.group_lab import GroupLab
        qt = QApplication.instance() or QApplication([])
        self.journal.save(room_key("test"), "", Record("name", "cooldown", merged=5))
        with patch("zhuangfy.llm.direct.invoke_stage", side_effect=AssertionError("no network")):
            panel = GroupLab(None, Transcript(self.path), {})
            self.assertIn("间隔保护", panel.body.toPlainText())
            panel.reasons.setCurrentIndex(panel.reasons.findData("sample"))
            self.assertNotIn("间隔保护", panel.body.toPlainText())
            self.assertIn(CASES[0].reply, panel.sides[0].output.toPlainText())
            self.assertNotIn(CASES[0].reply, panel.sides[1].output.toPlainText())
            panel.cases.setCurrentIndex(1)
            self.assertIn("继续听", panel.sides[0].output.toPlainText())
            panel.close()
            panel.deleteLater()
            qt.processEvents()
