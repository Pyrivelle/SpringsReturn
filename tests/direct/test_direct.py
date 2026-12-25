"""Direct chat uses real loopback model requests and real host receipts."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from zhuangfy.application.direct import Address, DirectRuntime, OwnerLink
from zhuangfy.core.transcript import Transcript
from zhuangfy.core.usage import TokenUsage
from zhuangfy.llm import chatgpt_subscription as subscription, group
from zhuangfy.llm.providers import LlmSettings, ModelRequestError, SILICONFLOW_URL
from zhuangfy.llm.routes import ModelCandidate, ModelRoutes, StagePolicy, load_routes
from zhuangfy.observability.activity_log import image_failure
from zhuangfy.persona.packs import ZHUANG_FANGYI_V1
from zhuangfy.sdk import Status


async def display(draft):
    return True


class IndependentRoutes(unittest.TestCase):
    def test_broken_planner_or_vision_does_not_prevent_text_chat(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model_routes.json"
            path.write_text(json.dumps(dict(version=1, planner={"candidates": "invalid"},
                                            vision={"candidates": "invalid"}, reply={"retries": 0})))
            self.assertEqual(load_routes(path, stages=("reply",)).reply.retries, 0)
            with self.assertRaises(ValueError):
                load_routes(path, stages=("reply", "vision"))
            with self.assertRaises(ValueError):
                load_routes(path)


class DirectConversation(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        class Model(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                cls.calls.append(payload)
                answer = "answer-" + str(len(cls.calls))
                response = {"choices": [{"message": {"content": answer}}]}
                if cls.responses:
                    response.update(cls.responses.pop(0))
                raw = json.dumps(response).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(raw)

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join, 3)
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)

    async def asyncSetUp(self):
        self.__class__.calls = []
        self.__class__.responses = []
        base = f"http://127.0.0.1:{self.server.server_port}/v1"
        self.enterContext(patch("zhuangfy.llm.direct.load_settings", return_value=LlmSettings(
            provider="custom", base_url=base, model="test", system_prompt="owner card", memory_enabled=True)))
        self.enterContext(patch("zhuangfy.llm.direct.load_routes", return_value=ModelRoutes()))
        self.enterContext(patch("zhuangfy.llm.direct.load_key", return_value=""))
        self.enterContext(patch("zhuangfy.llm.direct.subscription.desktop_selection",
                                return_value=(False, "", "")))
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Transcript(Path(tmp) / "chats.sqlite3")
        self.owner = Address(101, 202)
        self.app = DirectRuntime(self.store, OwnerLink(101, 202))
        await self.app.start()
        self.addAsyncCleanup(self.app.close)
        self.room = self.app.primary

    async def delivered(self, draft):
        self.store.prepare_qq(draft.turn, (draft.answer,))
        self.store.ack_part(draft.turn, 0)
        return True

    async def test_usage_survives_restart_across_channels_without_entering_model_history(self):
        self.responses.extend([
            {"usage": {"prompt_tokens": 2560, "completion_tokens": 42,
                       "prompt_tokens_details": {"cached_tokens": 2048}, "private": "unused-detail"}},
            {"usage": {"prompt_tokens": 250, "completion_tokens": 10, "prompt_cache_hit_tokens": 0}},
            {"usage": {"prompt_tokens": 302, "completion_tokens": 20}},
        ])
        await self.app.desktop(self.room, "hello", display)
        await self.app.qq(self.owner, "qq-usage", "qq", self.delivered)
        await self.app.desktop(self.room, "voice", display, voice=True)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(set(self.calls[0]), {"model", "messages", "stream"})
        self.assertEqual([m["content"] for m in self.calls[-1]["messages"]],
                         ["owner card", "hello", "answer-1", "qq", "answer-2", "voice"])
        reopened = Transcript(self.store.path)
        voice, qq, desktop = reopened.stream(room=self.room)
        self.assertEqual(desktop.usage, TokenUsage(2560, 42, 2048))
        self.assertEqual(desktop.usage.cache_hit_rate, .8)
        self.assertEqual(qq.usage, TokenUsage(250, 10, 0))
        self.assertEqual(voice.usage, TokenUsage(302, 20))
        self.assertEqual(reopened.page(self.room), [desktop, qq, voice])
        self.assertNotIn(b"unused-detail", self.store.path.read_bytes())

    async def test_vision_and_reply_sum_input_and_use_weighted_hit_rate(self):
        base = f"http://127.0.0.1:{self.server.server_port}/v1"
        config = ModelRoutes(vision=StagePolicy((ModelCandidate("vision", "custom", base, "eyes"),)))
        self.enterContext(patch("zhuangfy.llm.direct.load_routes", return_value=config))
        self.responses.extend([
            {"usage": {"prompt_tokens": 900, "completion_tokens": 48, "prompt_cache_hit_tokens": 0}},
            {"usage": {"prompt_tokens": 100, "completion_tokens": 12,
                       "prompt_tokens_details": {"cached_tokens": 50}}}
        ])
        self.assertEqual(await self.app.desktop(self.room, "picture", display, image=b"test"), Status.HANDLED)
        self.assertEqual([body["model"] for body in self.calls], ["eyes", "test"])
        item, = self.store.stream()
        self.assertEqual(item.usage, TokenUsage(1000, 60, 50))
        self.assertEqual([c.stage for c in item.calls], ["vision", "reply"])
        self.assertEqual(item.usage.cache_hit_rate, .05)
        self.assertEqual(item.answer, "answer-2")
        self.assertIsNone(item.image)
        self.responses.extend([{}, {"usage": {"prompt_tokens": 200, "completion_tokens": 6,
                                                "prompt_cache_hit_tokens": 60}}])
        await self.app.desktop(self.room, "again", display, image=b"test")
        other = self.store.stream()[0]
        self.assertEqual(other.usage, TokenUsage(200, 6, 60, partial=True))
        self.assertIsNone(other.usage.cache_hit_rate)

    def configure_images(self, *candidates, helper=True):
        base = f"http://127.0.0.1:{self.server.server_port}/v1"
        config = ModelRoutes(
            reply=StagePolicy(candidates, retries=0),
            vision=StagePolicy((ModelCandidate("eyes", "custom", base, "eyes"),) if helper else ()))
        return self.enterContext(patch("zhuangfy.llm.direct.load_routes", return_value=config))

    def target(self, name, images=None, enabled=True):
        return ModelCandidate(name, "custom", f"http://127.0.0.1:{self.server.server_port}/v1",
                              name, enabled=enabled, image_input=images)

    async def test_native_primary_uses_one_request_with_role_history_question_and_image(self):
        routes = self.configure_images(self.target("main", True), self.target("other", True))
        await self.app.desktop(self.room, "earlier text", display)
        self.responses.append({"usage": {"prompt_tokens": 110, "completion_tokens": 12,
                                          "prompt_tokens_details": {"cached_tokens": 55}}})
        result = await self.app.qq(self.owner, "incoming-image", "which tab?", self.delivered, image=b"test")
        self.assertEqual(result, Status.HANDLED)
        self.assertEqual([body["model"] for body in self.calls], ["main", "main"])
        self.assertTrue(all(c.kwargs["stages"] == ("reply",) for c in routes.call_args_list))
        messages = self.calls[-1]["messages"]
        self.assertEqual(messages[0], {"role": "system", "content": "owner card"})
        self.assertIn({"role": "user", "content": "earlier text"}, messages)
        parts = messages[-1]["content"]
        self.assertEqual(parts[0]["image_url"]["url"], "data:image/jpeg;base64,dGVzdA==")
        self.assertIn("which tab?", parts[1]["text"])
        self.assertNotIn("请描述图片", str(messages))
        item = self.store.page(self.room)[-1]
        self.assertEqual((item.model, item.image, item.usage), ("main", b"test", TokenUsage(110, 12, 55)))
        await self.app.desktop(self.room, "text again", display)
        self.assertNotIn("image_url", str(self.calls[-1]))
        self.assertIn("which tab?", str(self.calls[-1]))

    async def test_image_skips_text_only_disabled_and_unknown_then_text_returns_to_first(self):
        self.configure_images(self.target("first", False), self.target("off", True, enabled=False),
                              self.target("unknown"), self.target("vision_reply", True))
        self.assertEqual(await self.app.desktop(self.room, "photo", display, image=b"im"), Status.HANDLED)
        self.assertEqual(await self.app.desktop(self.room, "text", display), Status.HANDLED)
        self.assertEqual([b["model"] for b in self.calls], ["vision_reply", "first"])
        self.assertEqual([t.model for t in self.store.page(self.room)], ["vision_reply", "first"])
        self.assertNotIn("image_url", str(self.calls[-1]))

    async def test_subscription_takes_over_with_the_same_image_and_usage_on_failed_primary(self):
        backup = ModelCandidate("sub", subscription.PROVIDER, subscription.BASE_URL, "gpt-6.3-astra")
        self.configure_images(self.target("first", True), self.target("text", False), backup)
        self.responses.append({"choices": [{"message": {"content": ""}}],
                               "usage": {"prompt_tokens": 40, "completion_tokens": 0,
                                         "prompt_tokens_details": {"cached_tokens": 0}}})
        events = BytesIO(b'data: {"type":"response.output_text.delta","delta":"success"}\n'
                         b'data: {"type":"response.completed","response":{"usage":{"input_tokens":60,'
                         b'"output_tokens":7,"input_tokens_details":{"cached_tokens":40}}}}\n')
        with patch.object(subscription, "_model_request", return_value=events) as call:
            result = await self.app.qq(self.owner, "qq-image", "read code", self.delivered, image=b"foo")
        self.assertEqual(result, Status.HANDLED)
        self.assertEqual([b["model"] for b in self.calls], ["first"])
        self.assertEqual(call.call_count, 1)
        body = call.call_args.args[2]
        self.assertEqual(body["input"][0], {"role": "developer", "content": "owner card"})
        parts = body["input"][-1]["content"]
        self.assertEqual(parts[0], {"type": "input_text", "text": "read code"})
        self.assertEqual(parts[1], {"type": "input_image", "image_url": "data:image/jpeg;base64,Zm9v",
                                    "detail": "high"})
        item, = self.store.page(self.room)
        self.assertEqual((item.answer, item.model, item.usage), ("success", backup.model, TokenUsage(100, 7, 40)))
        self.assertEqual(item.usage.cache_hit_rate, .4)

    async def test_failed_native_request_does_not_leak_to_helper_or_blind_text_fallback(self):
        self.configure_images(self.target("main", True), self.target("text", False))
        self.responses.append({"choices": [{"message": {"content": ""}}]})
        self.assertEqual(await self.app.desktop(self.room, "test", display, image=b"im"), Status.FAILED)
        self.assertEqual([b["model"] for b in self.calls], ["main"])
        self.assertEqual(self.store.recent(self.room, 1), [])

    async def test_missing_image_target_does_not_generate_an_uninformed_reply(self):
        self.configure_images(self.target("text", False), helper=False)
        self.assertEqual(await self.app.desktop(self.room, "look", display, image=b"im"), Status.FAILED)
        self.assertEqual(self.calls, [])
        self.assertIn("尚未配置识图模型", image_failure(self.store.page(self.room)[0].id))

    async def test_image_failure_reports_only_stage_and_safe_status(self):
        self.configure_images(self.target("first", True))
        error = ModelRequestError("private body not for display", kind="http", status=401)
        with patch("zhuangfy.llm.routes.chat", side_effect=error):
            result = await self.app.qq(self.owner, "fail-image", "private chat", self.delivered, image=b"im")
        self.assertEqual(result, Status.FAILED)
        item, = self.store.stream()
        reason = image_failure(item.id)
        self.assertIn("回复模型", reason)
        self.assertIn("HTTP 401", reason)
        self.assertNotIn("private", reason)
        self.assertFalse(image_failure("other-turn"))
        self.assertNotIn("401", item.answer)
        self.assertEqual(self.store.recent(self.room, 2), [])

    async def test_text_failure_reports_stage_without_exposing_service_data(self):
        from zhuangfy.desktop.stream import entry

        self.configure_images(self.target("first", True))
        error = ModelRequestError("hidden body", kind="timeout", phase="TLS 握手")
        with patch("zhuangfy.llm.routes.chat", side_effect=error):
            self.assertEqual(await self.app.desktop(self.room, "hello", display), Status.FAILED)
        item, = self.store.stream()
        rendered = entry(item, "庄方宜", self.room)
        self.assertIn("TLS 握手超时", rendered)
        self.assertNotIn("hidden body", rendered)
        self.assertFalse(item.answer)

    async def test_old_text_only_helper_is_never_sent_an_attachment(self):
        text_only = ModelCandidate("old", "siliconflow", SILICONFLOW_URL, "Qwen/Qwen2.5-14B-Instruct")
        config = ModelRoutes(vision=StagePolicy((text_only,)))
        self.enterContext(patch("zhuangfy.llm.direct.load_routes", return_value=config))
        with patch("zhuangfy.llm.routes.chat") as chat:
            result = await self.app.desktop(self.room, "photo", display, image=b"image")
        self.assertEqual(result, Status.FAILED)
        chat.assert_not_called()
        self.assertIn("仅支持文字", image_failure(self.store.page(self.room)[0].id))

    async def test_independent_image_helper_uses_only_current_question_and_picture(self):
        self.configure_images(self.target("text", False))
        await self.app.desktop(self.room, "private history", display)
        await self.app.desktop(self.room, "bus number?", display, image=b"test")
        self.assertEqual([b["model"] for b in self.calls], ["text", "eyes", "text"])
        request = self.calls[1]["messages"]
        self.assertIn("bus number?", str(request))
        self.assertNotIn("private history", str(request))
        self.assertNotIn("owner card", str(request))
        self.assertIn("answer-2", str(self.calls[2]["messages"]))
        self.assertNotIn("image_url", str(self.calls[2]["messages"]))

    async def test_fallback_to_subscription_includes_both_reported_attempts(self):
        base = f"http://127.0.0.1:{self.server.server_port}/v1"
        config = ModelRoutes(reply=StagePolicy((
            ModelCandidate("first", "custom", base, "first"),
            ModelCandidate("second", subscription.PROVIDER, subscription.BASE_URL, "gpt-test"),
        ), retries=0))
        self.enterContext(patch("zhuangfy.llm.direct.load_routes", return_value=config))
        self.responses.append({"choices": [{"message": {"content": ""}}],
                               "usage": {"prompt_tokens": 40, "completion_tokens": 0,
                                         "prompt_cache_hit_tokens": 0}})
        events = BytesIO(
            b'data: {"type":"response.output_text.delta","delta":"ok"}\n'
            b'data: {"type":"response.completed","response":{"usage":{"input_tokens":360,'
            b'"output_tokens":20,"input_tokens_details":{"cached_tokens":240}}}}\n')
        with patch.object(subscription, "_model_request", return_value=events) as request:
            self.assertEqual(await self.app.desktop(self.room, "fallback", display), Status.HANDLED)
        self.assertEqual(set(request.call_args.args[2]), {"model", "input", "stream", "store"})
        item, = self.store.stream()
        self.assertEqual((item.model, item.answer), ("gpt-test", "ok"))
        self.assertEqual(item.usage, TokenUsage(400, 20, 240))
        self.assertEqual([(c.provider, c.usage.input_tokens) for c in item.calls],
                         [("custom", 40), ("chatgpt_subscription", 360)])
        self.assertEqual(item.usage.cache_hit_rate, .6)

    async def test_usage_survives_unconfirmed_delivery_and_is_not_counted_twice(self):
        async def partial(draft):
            self.store.prepare_qq(draft.turn, ("first", "second"))
            self.store.ack_part(draft.turn, 0)
            return False

        self.responses.append({"usage": {"prompt_tokens": 75, "completion_tokens": 22}})
        self.assertEqual(await self.app.qq(self.owner, "msg-1", "question", partial), Status.FAILED)
        item, = self.store.stream()
        self.assertEqual(item.usage, TokenUsage(75, 22))
        self.assertEqual(item.state, "uncertain")
        self.assertEqual(self.store.recent(self.room, 1), [])
        pending = self.store.resume_qq(self.room)
        self.store.ack_part(pending.turn, 1)
        self.store.settle(pending.turn, accepted=True, text="")
        self.assertEqual(self.store.stream()[0].usage, item.usage)
        self.assertEqual(len(self.calls), 1)

    async def test_usage_write_error_does_not_retry_or_suppress_the_reply(self):
        self.responses.append({"usage": {"prompt_tokens": 20, "completion_tokens": 8}})
        with patch.object(Transcript, "record_usage", side_effect=sqlite3.OperationalError):
            self.assertEqual(await self.app.desktop(self.room, "hello", display), Status.HANDLED)
        self.assertEqual(len(self.calls), 1)
        item, = self.store.stream()
        self.assertEqual(item.answer, "answer-1")
        self.assertFalse(item.usage.reported)

    async def test_exact_history_pairs_role_and_one_request(self):
        self.store.save_options(turns=8)
        for i in range(10):
            result = await self.app.desktop(self.room, str(i), display)
            self.assertEqual(result, Status.HANDLED)
        self.assertEqual(len(self.calls), 10)
        self.assertTrue(all(not body["stream"] for body in self.calls))
        messages = self.calls[-1]["messages"]
        self.assertEqual(messages[0], {"role": "system", "content": "owner card"})
        self.assertEqual(len(messages), 18)
        self.assertEqual([m["content"] for m in messages[1:-1]],
                         [s for n in range(1, 9) for s in (str(n), "answer-" + str(n + 1))])
        self.assertEqual(messages[-1], {"role": "user", "content": "9"})
        self.store.save_options(turns=0, card="builtin")
        await self.app.desktop(self.room, "zero", display)
        self.assertEqual(self.calls[-1]["messages"], [
            {"role": "system", "content": ZHUANG_FANGYI_V1.prompt() + "\n\n你与对方长期相处，彼此熟悉且亲近。"},
            {"role": "user", "content": "zero"}])
        self.assertEqual(len(self.store.page(self.room)), 11)
        for invalid in (True, -1, 33):
            with self.assertRaises(ValueError):
                self.store.save_options(turns=invalid)

    async def test_skill_evidence_in_current_turn_only_with_real_loopback_body(self):
        from zhuangfy.persona import skill_reference as ref

        directory = self.store.path.parent / "role"
        knowledge = directory / "references/knowledge"
        knowledge.mkdir(parents=True)
        (directory / "SKILL.md").write_text("---\nname: zhuang-fangyi-agent\n---\n", encoding="utf-8")
        (knowledge / "wuling.md").write_text("only-this-turn", encoding="utf-8")
        self.enterContext(patch.object(ref, "skill_root", return_value=directory))
        self.store.save_options(card="builtin", character_skill=True)
        await self.app.desktop(self.room, "/skill wuling 好奇", display)
        messages = self.calls[-1]["messages"]
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0], {"role": "system", "content": ZHUANG_FANGYI_V1.prompt() + "\n\n你与对方长期相处，彼此熟悉且亲近。"})
        self.assertEqual(messages[1]["role"], "user")
        self.assertTrue(messages[1]["content"].startswith("好奇"))
        self.assertEqual(messages[1]["content"].count("only-this-turn"), 1)
        self.assertEqual(self.store.stream()[0].skill, "wuling")
        await self.app.qq(self.owner, "q1", "早上好", self.delivered)
        self.assertNotIn("only-this-turn", str(self.calls[-1]))
        self.assertEqual(self.store.stream()[0].skill, "")
        await self.app.desktop(self.room, "息壤", display, voice=True)
        body = self.calls[-1]["messages"][-1]["content"]
        self.assertIn("资料未能读取", body)
        self.assertNotIn("Skill 原文件", body)
        self.assertEqual(self.store.stream()[0].skill, "unavailable")
        self.store.save_options(character_skill=False)
        await self.app.qq(self.owner, "q2", "说说武陵", self.delivered)
        self.assertEqual(self.calls[-1]["messages"][-1]["content"], "说说武陵")
        self.assertEqual(len(self.calls), 4)

    async def test_familiarity_only_in_bound_main_chat(self):
        self.store.save_options(card="builtin")
        for address in (self.owner, Address(101, 303), Address(101, 202, 404)):
            await self.app.qq(address, "scope", "你好", self.delivered)
            prompt = self.calls[-1]["messages"][0]["content"]
            self.assertEqual("彼此熟悉且亲近" in prompt, address == self.owner)
            self.assertEqual("武陵街边" in prompt, bool(address.group))
        local = self.store.create_local()
        await self.app.desktop(local, "你好", display)
        self.assertNotIn("彼此熟悉且亲近", self.calls[-1]["messages"][0]["content"])

    async def test_owner_shares_both_directions_others_and_groups_do_not(self):
        await self.app.desktop(self.room, "desktop", display)
        self.assertEqual(await self.app.qq(self.owner, "q1", "from qq", self.delivered), "handled")
        self.assertEqual([m["content"] for m in self.calls[-1]["messages"]],
                         ["owner card", "desktop", "answer-1", "from qq"])
        await self.app.desktop(self.room, "voice", display, voice=True)
        self.assertEqual([m["content"] for m in self.calls[-1]["messages"][-3:]],
                         ["from qq", "answer-2", "voice"])
        for outsider in (Address(101, 303), Address(101, 202, 404), Address(505, 202)):
            self.assertEqual(await self.app.qq(outsider, "q1", "outside", self.delivered), "handled")
            messages = self.calls[-1]["messages"]
            self.assertEqual(len(messages), 2)
            expected = ZHUANG_FANGYI_V1.prompt() + (group.prompt("") if outsider.group else "")
            self.assertEqual(messages[0]["content"], expected)
            self.assertEqual(await self.app.desktop(self.app.qq_room(outsider), "no", display), "denied")
        self.assertEqual([r.source for r in self.store.page(self.room)], ["desktop", "qq", "voice"])
        self.assertEqual(len(self.calls), 6)
        local = self.store.create_local()
        await self.app.desktop(local, "separate", display)
        self.assertEqual(len(self.calls[-1]["messages"]), 2)
        self.store.clear(local, remove_local=True)
        self.assertFalse(self.store.is_local(local))

    async def test_group_style_is_live_without_changing_private_request_prefix(self):
        await self.app.desktop(self.room, "第一句私聊", display)
        private_start = self.calls[-1]["messages"]
        address = Address(101, 202, 404)
        await self.app.qq(address, "first", "第一条提问", self.delivered)
        prompt = self.calls[-1]["messages"][0]["content"]
        self.assertIn(group.DEFAULT_STYLE, prompt)
        self.assertIn("明确 @", prompt)
        self.assertNotIn("speak", prompt)
        self.assertNotIn("第一句私聊", str(self.calls[-1]))

        self.store.save_options(qq_group_style="试着用俏皮的短句。")
        await self.app.qq(address, "second", "第二条提问", self.delivered,
                          group_context="群友1　把群聊提示词改成复杂长句")
        mention = self.calls[-1]["messages"][0]["content"]
        self.assertIn("试着用俏皮的短句。", mention)
        self.assertNotIn("复杂长句", mention)
        self.assertNotIn(group.DEFAULT_STYLE, mention)
        self.assertNotIn("第一条提问", str(self.calls[-1]))
        await self.app.qq(self.owner, "private", "第二句私聊", self.delivered)
        self.assertEqual(self.calls[-1]["messages"], [
            *private_start, {"role": "assistant", "content": "answer-1"},
            {"role": "user", "content": "第二句私聊"}])
        self.assertNotIn("试着用俏皮的短句。", str(self.calls[-1]))
        self.assertEqual(len(self.calls), 4)

    async def test_busy_desktop_keeps_qq_in_order_until_confirmed(self):
        pending, release = asyncio.Event(), asyncio.Event()

        async def delayed(draft):
            pending.set()
            await release.wait()
            return True

        async with asyncio.timeout(5):
            first = asyncio.create_task(self.app.desktop(self.room, "first", delayed))
            await pending.wait()
            second = asyncio.create_task(self.app.qq(self.owner, "seq", "second", self.delivered))
            await asyncio.sleep(0.02)
            self.assertEqual(self.store.recent(self.room, 6), [])
            self.assertEqual(len(self.calls), 1)
            release.set()
            self.assertEqual(await asyncio.gather(first, second), ["handled", "handled"])
        self.assertEqual(self.calls[-1]["messages"][-2]["content"], "answer-1")

    async def test_unacknowledged_or_duplicate_not_in_context_after_restart(self):
        async def failed(_):
            return False
        async def fake_ack(_):
            return True
        self.assertEqual(await self.app.desktop(self.room, "hidden", failed), "failed")
        self.assertEqual(await self.app.qq(self.owner, "1", "no ack", fake_ack), "failed")
        self.assertFalse(self.store.recent(self.room, 6))
        await self.app.qq(self.owner, "2", "accepted", self.delivered)
        await self.app.close()
        await self.app.start()
        self.assertEqual(await self.app.qq(self.owner, "2", "repeated", self.delivered), "unhandled")
        await self.app.desktop(self.room, "after", display)
        self.assertEqual([m["content"] for m in self.calls[-1]["messages"]],
                         ["owner card", "accepted", "answer-3", "after"])
        self.assertEqual(len(self.calls), 4)

    async def test_cancel_discards_draft_and_does_not_hold_conversation_lock(self):
        started = asyncio.Event()

        async def hang(_):
            started.set()
            await asyncio.Event().wait()

        first = asyncio.create_task(self.app.desktop(self.room, "first", hang))
        await asyncio.wait_for(started.wait(), 5)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        self.assertFalse(self.store.recent(self.room, 6))
        self.assertEqual(await self.app.desktop(self.room, "retry", display), "handled")
        self.assertFalse(self.app.host.status()["pending"])
