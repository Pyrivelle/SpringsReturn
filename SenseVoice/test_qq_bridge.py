"""Offline OneBot event, rate-limit, and WebSocket exchange checks."""

import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import unquote, urlparse
from unittest.mock import AsyncMock, Mock, patch

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

import qq_bridge
import activity_log
from llm import LlmSettings
from qq_bridge import (Conversation, Incoming, QqBridge, QqSettings, ReplyLimiter,
                       parse_message, spoken_reply, starting_relationship_tier)
from turn_planner import PlannerSettings, TurnPlan
from zhuangfy.channels.qq.images import ImageReference, _allowed_url, _encode_jpeg



class QqMemoryCaptureTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_private_text_event_has_its_own_memory_receipt(self):
        # Calls the same function scheduled by accept() before debounce.
        bridge = object.__new__(QqBridge)
        bridge.memory_client = Mock()
        bridge.memory_client.onboard_qq.return_value = {
            "created": True, "timeline_consent": True,
            "curation_consent": False,
        }
        bridge.memory_client.receive.side_effect = [
            {"conversation_id": "conv", "entry_id": "entry-1"},
            {"conversation_id": "conv", "entry_id": "entry-2"},
        ]
        bridge._memory_onboarded_accounts = set()
        bridge._memory_timeline_accounts = set()
        bridge._memory_capture_locks = {}
        one = Incoming("private", 42, None, "m1", "第一句话", nickname="梨愿")
        two = Incoming("private", 42, None, "m2", "第二句话", nickname="梨愿")
        first, second = await asyncio.gather(
            bridge._capture_private_message(one, bot_id=88),
            bridge._capture_private_message(two, bot_id=88),
        )
        self.assertEqual(first["entry_id"], "entry-1")
        self.assertEqual(second["entry_id"], "entry-2")
        self.assertEqual(bridge.memory_client.onboard_qq.call_count, 1)
        self.assertEqual([c.kwargs["message_id"] for c in
                          bridge.memory_client.receive.call_args_list],
                         ["m1", "m2"])

    async def test_unconsented_private_member_is_created_but_not_captured(self):
        bridge = object.__new__(QqBridge)
        bridge.memory_client = Mock()
        bridge.memory_client.onboard_qq.return_value = {
            "created": True, "timeline_consent": False,
            "curation_consent": False,
        }
        bridge._memory_onboarded_accounts = set()
        bridge._memory_timeline_accounts = set()
        bridge._memory_capture_locks = {}
        msg = Incoming("private", 42, None, "m3", "不能存储", nickname="梨愿")
        self.assertIsNone(await bridge._capture_private_message(msg, bot_id=88))
        bridge.memory_client.receive.assert_not_called()



class QqParsingTests(unittest.TestCase):
    def test_search_grant_comes_from_local_file_unless_process_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env.local").write_text(
                "ZHUANGFY_WEB_SEARCH_ALLOWED_QQ=88:42\n", encoding="utf-8")
            with patch.object(qq_bridge, "ROOT", root), patch.dict(os.environ, {}, clear=True):
                self.assertEqual(qq_bridge.load_search_allowed_qq(), "88:42")
                os.environ["ZHUANGFY_WEB_SEARCH_ALLOWED_QQ"] = "99:77"
                self.assertEqual(qq_bridge.load_search_allowed_qq(), "99:77")

    def test_initial_l0_is_private_only_and_requires_allowlist(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "qq_settings.json"
            path.write_text(json.dumps({"allowed_private_ids": [42],
                                        "initial_l0_private_ids": [42]}), encoding="utf-8")
            settings = QqSettings.load(path)
            self.assertEqual(starting_relationship_tier(settings, "private", 42), "L0")
            self.assertEqual(starting_relationship_tier(settings, "group", 42), "unassigned")
            self.assertEqual(starting_relationship_tier(settings, "private", 43), "L0")
            path.write_text(json.dumps({"allowed_private_ids": [42],
                                        "initial_l0_private_ids": [43]}), encoding="utf-8")
            with self.assertRaises(ValueError):
                QqSettings.load(path)

    def test_spoken_reply_removes_only_leading_stage_directions(self):
        self.assertEqual(spoken_reply("发语音了，轻声清楚的说，晚安，早点休息。"), "晚安，早点休息。")
        self.assertEqual(spoken_reply("（轻声说）晚安，今天辛苦了。"), "晚安，今天辛苦了。")
        self.assertEqual(spoken_reply("我发语音了这件事，你不用担心。"), "我发语音了这件事，你不用担心。")
        self.assertEqual(spoken_reply("晚安，轻声说也没关系。"), "晚安，轻声说也没关系。")

    def setUp(self):
        self.settings = QqSettings(allowed_private_ids=frozenset({42}),
                                   allowed_group_ids=frozenset({9}))

    def test_open_private_access_is_explicit_and_preserves_qq_nickname(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "qq_settings.json"
            path.write_text(json.dumps({"allowed_private_ids": [],
                                        "allow_all_private": True}), encoding="utf-8")
            settings = QqSettings.load(path)
        private = {"post_type": "message", "message_type": "private",
                   "user_id": 42, "message_id": 123,
                   "sender": {"nickname": "梨愿"},
                   "message": [{"type": "text", "data": {"text": "你好"}}]}
        incoming = parse_message(private, 88, settings)
        self.assertIsNotNone(incoming)
        self.assertEqual(incoming.nickname, "梨愿")
        self.assertEqual(incoming.user_id, 42)
        self.assertIsNone(parse_message({**private, "user_id": 88}, 88, settings))
        self.assertIsNone(parse_message({**private, "message_type": "group",
                                         "group_id": 7}, 88, settings))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "qq_settings.json"
            path.write_text(json.dumps({"allow_all_private": "yes"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                QqSettings.load(path)

    def test_private_allowlist_and_group_mention(self):
        private = {"post_type": "message", "message_type": "private", "user_id": 42,
                   "message_id": 1, "message": [{"type": "text", "data": {"text": "你好"}}]}
        self.assertEqual(parse_message(private, 88, self.settings).text, "你好")
        self.assertIsNone(parse_message({**private, "user_id": 43}, 88, self.settings))
        self.assertIsNone(parse_message({**private, "user_id": 88}, 88, self.settings))
        group = {**private, "message_type": "group", "group_id": 9,
                 "message": [{"type": "at", "data": {"qq": "88"}},
                             {"type": "text", "data": {"text": " 帮我看看"}}]}
        self.assertEqual(parse_message(group, 88, self.settings).text, "帮我看看")
        self.assertIsNone(parse_message({**group, "group_id": 10}, 88, self.settings))
        self.assertFalse(parse_message({**group, "message": "没有艾特"}, 88,
                                       self.settings).directed)
        self.assertEqual(parse_message({**group, "message": "[CQ:at,qq=88] 你好"}, 88, self.settings).text, "你好")

    def test_group_card_precedes_nickname_and_qq_id_remains_visible(self):
        group = {"post_type": "message", "message_type": "group",
                 "group_id": 9, "user_id": 42, "message_id": 12,
                 "sender": {"card": "阿蓝", "nickname": "旧昵称"},
                 "message": "晚上看电影"}
        incoming = parse_message(group, 88, self.settings)
        self.assertEqual(incoming.nickname, "阿蓝")
        self.assertEqual(qq_bridge.group_speaker(incoming), "群友[阿蓝（QQ 42）]")
        self.assertEqual(qq_bridge.group_message_line(
            qq_bridge.Incoming("group", 42, 9, "12", "第一句\n第二句", nickname="阿蓝")),
            "群友[阿蓝（QQ 42）]：第一句 ↵ 第二句")
        self.assertEqual(parse_message({**group, "sender": {"card": "",
                          "nickname": "旧昵称"}}, 88, self.settings).nickname, "旧昵称")

    def test_focus_groups_must_be_explicitly_allowlisted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "qq_settings.json"
            base = {"allowed_private_ids": [42], "allowed_group_ids": [9]}
            valid = {**base, "focus_mode": "active", "focus_groups": [
                {"id": "friends", "sessions": ["private:42", "group:9"]}
            ]}
            path.write_text(json.dumps(valid), encoding="utf-8")
            cfg = QqSettings.load(path)
            self.assertEqual(cfg.focus_mode, "active")
            self.assertEqual(cfg.focus_groups[0][1], ("private:42", "group:9"))
            for bad in (
                {**base, "focus_mode": "invalid"},
                {**base, "focus_groups": [{"id": "x", "sessions": ["private:43"]}]},
                {**base, "focus_groups": [{"id": "x", "sessions": ["group:99"]}]},
                {**base, "focus_groups": [{"id": "x", "sessions": ["group:9"]},
                                           {"id": "y", "sessions": ["group:9"]}]},
            ):
                path.write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaises(ValueError):
                    QqSettings.load(path)

    def test_focus_checkpoint_must_be_opted_in_and_account_scoped(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "qq_settings.json"
            allow = {"allowed_private_ids": [42], "focus_mode": "active",
                     "focus_groups": [{"id": "test", "sessions": ["private:42"]}],
                     "focus_checkpoint_enabled": True,
                     "focus_checkpoint_account": "bot_1234"}
            path.write_text(json.dumps(allow), encoding="utf-8")
            settings = QqSettings.load(path)
            self.assertTrue(settings.focus_checkpoint_enabled)
            self.assertEqual(settings.focus_checkpoint_account, "bot_1234")
            for invalid in (
                {**allow, "focus_checkpoint_account": ""},
                {**allow, "focus_mode": "shadow"},
                {**allow, "focus_checkpoint_account": "../../bad"},
                {**allow, "focus_checkpoint_enabled": "true"},
            ):
                path.write_text(json.dumps(invalid), encoding="utf-8")
                with self.assertRaises(ValueError):
                    QqSettings.load(path)

    def test_passive_group_requires_explicit_allowlist(self):
        settings = QqSettings(allowed_group_ids=frozenset({9}),
                              passive_group_ids=frozenset({9}))
        group = {"post_type": "message", "message_type": "group",
                 "group_id": 9, "user_id": 43, "message_id": 1,
                 "message": [{"type": "text", "data": {"text": "下午好"}}]}
        parsed = parse_message(group, 88, settings)
        self.assertIsNotNone(parsed)
        self.assertFalse(parsed.directed)
        self.assertFalse(parse_message(group, 88, self.settings).directed)
        self.assertIsNone(parse_message({**group, "group_id": 10}, 88, settings))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "qq_settings.json"
            for values in ({"allowed_group_ids": [9], "passive_group_ids": [10]},
                           {"group_reply_frequency": 1.5},
                           {"group_reply_frequency": "NaN"}):
                path.write_text(json.dumps(values), encoding="utf-8")
                with self.assertRaises(ValueError):
                    QqSettings.load(path)

    def test_qq_bridge_loads_only_explicitly_enabled_local_skill(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / "skills" / "demo_skill"
            folder.mkdir(parents=True)
            (folder / "skill.json").write_text(json.dumps({
                "id":"demo_skill", "name":"Test skill", "version":"1.0.0",
                "description":"offline", "entry":"skill.py", "api_version":1
            }), encoding="utf-8")
            (folder / "skill.py").write_text(
                "from zhuangfy.agent_v2.runtime import ToolBinding\n"
                "async def call(args): return 'ok'\n"
                "def setup(context):\n"
                " return [ToolBinding('demo_skill.read',call,"
                "frozenset({'private','group'}),description='read-only',"
                "parameters={'type':'object','properties':{},"
                "'additionalProperties':False})]\n",
                encoding="utf-8")
            config = root / "skills_settings.json"
            config.write_text(json.dumps({"skills":{"demo_skill":{
                "enabled":True,"scopes":["private"],"allow_mutation":False}}}),
                encoding="utf-8")
            flags = PlannerSettings(agent_v2_enabled=True, agent_v2_tools_enabled=True)
            with patch.object(qq_bridge, "ROOT", root), \
                 patch.object(qq_bridge, "SKILLS_ROOT", root / "skills"), \
                 patch.object(qq_bridge.PlannerSettings, "load", return_value=flags):
                bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42})))
                self.assertIn("demo_skill.read",
                              bridge.tool_registry.public_names(scope="private"))
                self.assertNotIn("demo_skill.read",
                                 bridge.tool_registry.public_names(scope="group"))
                self.assertTrue(bridge.skill_manager.statuses[0].loaded)
                config.write_text(json.dumps({"skills":{"demo_skill":{
                    "enabled":False,"scopes":["private"],"allow_mutation":False}}}),
                    encoding="utf-8")
                restarted = QqBridge(QqSettings(allowed_private_ids=frozenset({42})))
                self.assertNotIn("demo_skill.read",
                                 restarted.tool_registry.public_names(scope="private"))

    def test_optional_agent_v2_debounce_setting(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "qq_settings.json"
            path.write_text(json.dumps({"message_debounce_mode": "natural"}), encoding="utf-8")
            self.assertEqual(QqSettings.load(path).message_debounce_mode, "natural")
            path.write_text(json.dumps({"message_debounce_mode": "unknown"}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "message_debounce_mode"):
                QqSettings.load(path)

    def test_agent_v2_debounce_is_opt_in(self):
        from zhuangfy.agent_v2 import MessageDebouncer
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings()):
            legacy = QqBridge(QqSettings(allowed_private_ids=frozenset({42})))
            enabled = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                           message_debounce_mode="natural"))
        self.assertEqual(legacy.settings.message_debounce_mode, "off")
        self.assertEqual(enabled.settings.message_debounce_mode, "natural")

    def test_planner_continuation_wait_limit_accepts_thirty_seconds(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cognition_settings.json"
            path.write_text('{"agent_v2_wait_max_seconds":30}', encoding="utf-8")
            self.assertEqual(PlannerSettings.load(path).agent_v2_wait_max_seconds, 30)
            path.write_text('{"agent_v2_wait_max_seconds":31}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "1–30 秒"):
                PlannerSettings.load(path)

    def test_rate_limit_is_per_private_chat_and_per_group(self):
        settings = QqSettings(private_cooldown_seconds=5, group_cooldown_seconds=12,
                              private_max_replies_per_hour=2, group_max_replies_per_hour=1)
        limiter = ReplyLimiter(settings)
        owner = Incoming("private", 42, None, "1", "你好")
        other = Incoming("private", 43, None, "2", "你好")
        group_a = Incoming("group", 42, 9, "3", "你好", directed=False)
        group_b = Incoming("group", 43, 9, "4", "你好", directed=False)
        limiter.mark_sent(owner, 100)
        self.assertEqual(limiter.check(owner, 101), (4, False))
        self.assertEqual(limiter.check(other, 101), (0, False))
        limiter.mark_sent(owner, 105)
        self.assertEqual(limiter.check(owner, 110), (0, True))
        self.assertEqual(limiter.check(owner, 3701), (0, False))
        limiter.mark_sent(group_a, 100)
        self.assertEqual(limiter.check(group_b, 120), (0, True))
        self.assertEqual(limiter.check(Incoming("group", 43, 9, "5", "@我", directed=True),
                                       120), (0, False))

    def test_private_and_mentioned_group_images_enter_vision_flow(self):
        picture = {"type": "image", "data": {"file": "cache-key", "url": "https://gchat.qpic.cn/picture"}}
        event = {"post_type": "message", "message_type": "private", "user_id": 42,
                 "message_id": 5, "message": [picture]}
        incoming = parse_message(event, 88, self.settings)
        self.assertEqual(incoming.text, qq_bridge.IMAGE_ONLY_PROMPT)
        self.assertEqual(incoming.image, ImageReference("cache-key", "https://gchat.qpic.cn/picture"))
        self.assertEqual(incoming.image_count, 1)
        group = {**event, "message_type": "group", "group_id": 9,
                 "message": [{"type": "at", "data": {"qq": "88"}}, picture]}
        self.assertIsNotNone(parse_message(group, 88, self.settings))
        self.assertFalse(parse_message({**group, "message": [picture]}, 88,
                                       self.settings).directed)
        self.assertEqual(parse_message({**group, "message": [{"type": "forward",
                                                               "data": {"id": "f-1"}}]},
                                       88, self.settings).text, "[消息类型:forward]")
        long_group = parse_message({**group, "message": [{"type": "text",
                                                           "data": {"text": "长" * 2000}}]},
                                   88, self.settings)
        self.assertEqual(len(long_group.text), 1500)
        self.assertEqual(len(long_group.archive_text), 2000)
        self.assertIsNone(parse_message({**event, "user_id": 43}, 88, self.settings))
        cq = {**event, "message": "看看这个[CQ:image,file=cache-key,url=https://gchat.qpic.cn/picture]"}
        self.assertEqual(parse_message(cq, 88, self.settings).image.file, "cache-key")
        self.assertEqual(parse_message({**event, "message": [picture, picture]}, 88, self.settings).image_count, 2)

    def test_qq_image_download_host_is_restricted(self):
        self.assertTrue(_allowed_url("https://multimedia.nt.qq.com.cn/image"))
        self.assertTrue(_allowed_url("http://gchat.qpic.cn/gchatpic_new/image"))
        self.assertFalse(_allowed_url("http://127.0.0.1/admin"))
        self.assertFalse(_allowed_url("https://qpic.cn.evil.example/image"))
        self.assertFalse(_allowed_url("file:///C:/secret"))

    def test_png_is_converted_to_bounded_jpeg_for_vision(self):
        from PySide6.QtCore import QBuffer, QIODevice
        from PySide6.QtGui import QImage
        picture = QImage(32, 24, QImage.Format.Format_ARGB32)
        picture.fill(0x00FFFFFF)
        source = QBuffer()
        source.open(QIODevice.OpenModeFlag.WriteOnly)
        self.assertTrue(picture.save(source, "PNG"))
        encoded = _encode_jpeg(bytes(source.data()))
        self.assertTrue(encoded.startswith(b"\xff\xd8"))
        self.assertLess(len(encoded), 2_500_000)
        with self.assertRaisesRegex(ValueError, "尺寸无效"):
            _encode_jpeg(b"not an image")

    def test_settings_reject_remote_endpoint_and_non_finite_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "qq_settings.json"
            path.write_text(json.dumps({"ws_url": "ws://example.com:3001/"}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "本机"):
                QqSettings.load(path)
            path.write_text(json.dumps({"quiet_seconds": "NaN"}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "quiet_seconds"):
                QqSettings.load(path)
            path.write_text(json.dumps({"private_voice_enabled": "yes"}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "语音回复开关"):
                QqSettings.load(path)
            path.write_text(json.dumps({"group_voice_enabled": 1}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "语音回复开关"):
                QqSettings.load(path)
            path.write_text(json.dumps({"voice_private_ids": [42],
                                        "voice_group_ids": [9]}), encoding="utf-8")
            self.assertTrue(QqSettings.load(path).private_voice_enabled)
            self.assertTrue(QqSettings.load(path).group_voice_enabled)
            path.write_text(json.dumps({"private_max_reply_parts": 4}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "private_max_reply_parts"):
                QqSettings.load(path)
            path.write_text(json.dumps({"private_max_reply_parts": 1}), encoding="utf-8")
            self.assertEqual(QqSettings.load(path).private_max_reply_parts, 1)

    def test_explicit_private_context_opt_in_is_scoped(self):
        from dialogue_context import DialogueContext
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            (directory / "cognition_settings.json").write_text(
                json.dumps({"enabled": False, "persist_private_ids": [42]}),
                encoding="utf-8",
            )
            settings = QqSettings(allowed_private_ids=frozenset({42}),
                                  allowed_group_ids=frozenset({9}))
            with patch.object(qq_bridge, "ROOT", directory):
                bridge = QqBridge(settings)
                self.assertIsNotNone(bridge.context_store)
                context = DialogueContext()
                context.commit("Qt Bug 报错", "我们一起看看")
                bridge.context_store.save("private:0:42", context)
                other = QqBridge(settings)
                self.assertEqual(other.context_store.load("private:0:42").events[0].topic,
                                 "编程或调试")
                self.assertFalse(other.context_store.load("private:0:43").events)
                self.assertFalse(other.context_store.load("group:9:42").events)

    def test_daily_checkin_uses_only_opted_in_recipient_history(self):
        from dialogue_context import DialogueContext
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "cognition_settings.json").write_text(
                json.dumps({"persist_private_ids": [42, 43]}), encoding="utf-8")
            with patch.object(qq_bridge, "ROOT", root):
                bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42, 43})))
                bridge.bot_id = 88
                owner = DialogueContext()
                owner.commit("我的话题", "收到")
                other = DialogueContext()
                other.commit("其他人的秘密", "收到")
                bridge.context_store.save("bot:88:private:0:42", owner)
                bridge.context_store.save("bot:88:private:0:43", other)
                self.assertEqual(bridge._checkin_history(42), owner.history)
                self.assertNotIn("其他人的秘密", str(bridge._checkin_history(42)))
                self.assertEqual(bridge._checkin_history(44), [])

    def test_unapproved_private_persistence_id_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            (directory / "cognition_settings.json").write_text(
                json.dumps({"persist_private_ids": [43]}), encoding="utf-8"
            )
            with patch.object(qq_bridge, "ROOT", directory):
                with self.assertRaisesRegex(ValueError, "私聊白名单"):
                    QqBridge(QqSettings(allowed_private_ids=frozenset({42})))

    def test_member_memory_requires_whitelisted_private_user(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "cognition_settings.json").write_text(
                json.dumps({"memory_private_ids": [43]}), encoding="utf-8"
            )
            with patch.object(qq_bridge, "ROOT", root):
                with self.assertRaisesRegex(ValueError, "私聊白名单"):
                    QqBridge(QqSettings(allowed_private_ids=frozenset({42})))

    def test_second_bridge_instance_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(qq_bridge, "LOCK_FILE", Path(directory) / "bridge.lock"):
                with qq_bridge.single_instance():
                    with self.assertRaisesRegex(SystemExit, "已经运行"):
                        with qq_bridge.single_instance():
                            pass
                with qq_bridge.single_instance():
                    pass


class QqGroupAdmissionTests(unittest.IsolatedAsyncioTestCase):
    """A name match earns a look, not a reply; ambient needs an explicit opt-in."""

    def bridge(self, **overrides):
        values = dict(allowed_group_ids=frozenset({9}),
                      passive_group_ids=frozenset({9}),
                      group_trigger_keywords=("庄方宜", "小庄"),
                      group_ambient_ids=frozenset({9}),
                      group_inertia_seconds=180,
                      quiet_seconds=0, group_cooldown_seconds=0)
        values.update(overrides)
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True)):
            bridge = QqBridge(QqSettings(**values))
        bridge.bot_id = 88
        return bridge

    @staticmethod
    def event(mid, text, reply=None):
        segments = []
        if reply:
            segments.append({"type": "reply", "data": {"id": reply}})
        segments.append({"type": "text", "data": {"text": text}})
        return {"post_type": "message", "message_type": "group", "group_id": 9,
                "user_id": 42, "message_id": mid, "message": segments}

    async def test_keyword_mention_reaches_planner_without_forcing_a_reply(self):
        bridge = self.bridge()
        queued = []
        async def fake_process(state):
            queued.append(state.group_queue[-1])
        bridge.process = fake_process
        self.assertTrue(bridge.accept(self.event("m1", "庄方宜最近在忙什么？")))
        await asyncio.sleep(0)
        self.assertEqual(len(queued), 1)
        # Still undirected: the Planner decides whether she was being called.
        self.assertFalse(queued[0].directed)

    async def test_plain_statement_is_observed_only(self):
        bridge = self.bridge()
        bridge.process = AsyncMock()
        self.assertTrue(bridge.accept(self.event("m2", "今天天气不错")))
        self.assertFalse(bridge.conversations["bot:88:group:9"].group_queue)
        bridge.process.assert_not_awaited()

    async def test_ambient_question_is_a_candidate(self):
        bridge = self.bridge()
        queued = []
        async def fake_process(state):
            queued.append(state.group_queue[-1])
        bridge.process = fake_process
        self.assertTrue(bridge.accept(self.event("m3", "这个方案可行吗？")))
        await asyncio.sleep(0)
        self.assertEqual(len(queued), 1)

    async def test_ambient_requires_explicit_group_opt_in(self):
        bridge = self.bridge(group_ambient_ids=frozenset())
        bridge.process = AsyncMock()
        self.assertTrue(bridge.accept(self.event("m4", "这个方案可行吗？")))
        self.assertFalse(bridge.conversations["bot:88:group:9"].group_queue)

    async def test_conversation_inertia_makes_a_statement_a_candidate(self):
        bridge = self.bridge()
        queued = []
        async def fake_process(state):
            queued.append(state.group_queue[-1])
        bridge.process = fake_process
        # A plain statement arrives first, creating the conversation state.
        bridge.accept(self.event("m5", "今天天气不错"))
        state = bridge.conversations["bot:88:group:9"]
        state.group_activity.append((time.monotonic(), True))  # the bot just spoke
        self.assertTrue(bridge.accept(self.event("m6", "嗯，那就这样吧")))
        await asyncio.sleep(0)
        self.assertEqual(len(queued), 1)

    async def test_replying_to_the_bot_is_a_hard_call(self):
        bridge = self.bridge()
        bridge.bot_message_ids.append("77")
        queued = []
        async def fake_process(state):
            queued.append(state.group_queue[-1])
        bridge.process = fake_process
        self.assertTrue(bridge.accept(self.event("m7", "那怎么办", reply="77")))
        await asyncio.sleep(0)
        self.assertTrue(queued[0].directed)

    def test_parse_message_records_the_quoted_id(self):
        settings = QqSettings(allowed_group_ids=frozenset({9}))
        incoming = qq_bridge.parse_message(self.event("m8", "那这个呢", reply="55"), 88, settings)
        self.assertIsNotNone(incoming)
        self.assertEqual(incoming.reply_to, "55")
        self.assertFalse(incoming.directed)


class QqSocketTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Simulated QQ accounts must never enter the user's durable chat stream.
        self.journal_patch = patch.object(activity_log, "_CHAT_JOURNAL", None)
        self.journal_patch.start()
        self.project_data = tempfile.TemporaryDirectory()
        self.project_data_patch = patch.object(
            qq_bridge, "PROJECT_DATA", Path(self.project_data.name))
        self.project_data_patch.start()

    def tearDown(self):
        self.project_data_patch.stop()
        self.project_data.cleanup()
        self.journal_patch.stop()

    async def test_snowluma_image_action_refreshes_download_url(self):
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings()):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42})))
        bridge.action = AsyncMock(return_value={"url": "https://gchat.qpic.cn/new-picture"})
        with patch.object(qq_bridge, "image_data_url", return_value="data:image/jpeg;base64,dGVzdA==") as fetch:
            result = await bridge._image_data_url(ImageReference("cache-key", "https://gchat.qpic.cn/old"))
        self.assertEqual(result, "data:image/jpeg;base64,dGVzdA==")
        bridge.action.assert_awaited_once_with("get_image", {"file": "cache-key"})
        fetch.assert_called_once_with("https://gchat.qpic.cn/new-picture")

    async def test_image_runs_vision_then_reply_with_visual_context(self):
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings()):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         private_cooldown_seconds=0, quiet_seconds=0))
        image = ImageReference("cache-key", "https://gchat.qpic.cn/picture")
        incoming = Incoming("private", 42, None, "image-1", "这是什么？", image, 1)
        state = Conversation(incoming, pending=[incoming.text], pending_images=[image])
        bridge.send_reply = AsyncMock(return_value=True)
        bridge._image_data_url = AsyncMock(return_value="data:image/jpeg;base64,dGVzdA==")
        calls = []

        def fake_stage(stage, _settings, _key, _history, _text, **kwargs):
            calls.append((stage, kwargs))
            return "图中是一只猫" if stage == "vision" else "这是一只猫。"

        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "can_attempt_stage", return_value=True), \
             patch.object(qq_bridge, "invoke_stage", side_effect=fake_stage):
            await bridge.process(state)
        self.assertEqual([item[0] for item in calls], ["vision", "reply"])
        self.assertIn("data:image/jpeg", calls[0][1]["image_data_url"])
        self.assertEqual(calls[1][1]["visual_context"], "图中是一只猫")
        self.assertEqual(bridge.send_reply.await_args.args[1], "这是一只猫。")
        self.assertEqual(state.context.history[-1]["content"], "这是一只猫。")

    async def test_image_only_is_treated_as_a_shared_picture(self):
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings()):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         private_cooldown_seconds=0, quiet_seconds=0))
        image = ImageReference("cache-key", "https://gchat.qpic.cn/picture")
        incoming = Incoming("private", 42, None, "image-2", qq_bridge.IMAGE_ONLY_PROMPT, image, 1)
        state = Conversation(incoming, pending=[incoming.text], pending_images=[image])
        bridge.send_reply = AsyncMock(return_value=True)
        bridge._image_data_url = AsyncMock(return_value="data:image/jpeg;base64,dGVzdA==")
        calls = []

        def fake_stage(stage, _settings, _key, _history, user_text, **kwargs):
            calls.append((stage, user_text, kwargs))
            return "粉色背景、玫瑰和爱心营造出轻快的亲近感" if stage == "vision" else "这朵玫瑰像是特意留给人的。"

        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "can_attempt_stage", return_value=True), \
             patch.object(qq_bridge, "invoke_stage", side_effect=fake_stage):
            await bridge.process(state)
        self.assertEqual(calls[0][1], qq_bridge.IMAGE_ONLY_PROMPT)
        self.assertIn("第三人称资料", calls[0][2]["system_prompt"])
        self.assertIn("不要假定图片人物就是用户",
                      calls[0][2]["system_prompt"])
        self.assertIn("对方只是分享图片", calls[1][2]["emotion_context"])
        self.assertIn("不罗列物件", calls[1][2]["emotion_context"])
        self.assertEqual(bridge.send_reply.await_args.args[1], "这朵玫瑰像是特意留给人的。")

    async def test_image_failure_retries_same_image(self):
        from model_routes import ModelRoutesFailed
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings()):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         private_cooldown_seconds=0, quiet_seconds=0))
        image = ImageReference("cache-key", "https://gchat.qpic.cn/picture")
        incoming = Incoming("private", 42, None, "image-1", "这是什么？", image, 1)
        state = Conversation(incoming, pending=[incoming.text], pending_images=[image])
        bridge.send_reply = AsyncMock(return_value=True)
        bridge._image_data_url = AsyncMock(return_value="data:image/jpeg;base64,dGVzdA==")
        outputs = [ModelRoutesFailed("vision", [("vision_1", "网络错误")]),
                   "图中是一只猫", "这是一只猫。"]
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "can_attempt_stage", return_value=True), \
             patch.object(qq_bridge, "invoke_stage", side_effect=outputs):
            await bridge.process(state)
            self.assertEqual(state.last_failed_image, image)
            bridge.send_reply.assert_not_awaited()
            state.incoming = Incoming("private", 42, None, "retry-1", "/retry")
            state.pending = ["/retry"]
            await bridge.process(state)
        self.assertIsNone(state.last_failed_image)
        bridge.send_reply.assert_awaited_once()
        self.assertEqual(bridge.send_reply.await_args.args[1], "这是一只猫。")
        self.assertEqual(bridge._image_data_url.await_count, 2)

    async def test_planner_voice_choice_routes_only_short_private_reply(self):
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings(enabled=True)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         private_cooldown_seconds=0, quiet_seconds=0))
        bridge.send_reply = AsyncMock(return_value=True)
        state = Conversation(Incoming("private", 42, None, "1", "说给我听"), pending=["说给我听"])
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn", return_value=TurnPlan(confidence=0.9, delivery="voice")), \
             patch.object(qq_bridge, "invoke_stage", return_value="发语音了，轻声清楚的说，好好休息，晚安。"):
            await bridge.process(state)
        bridge.send_reply.assert_awaited_once()
        self.assertEqual(bridge.send_reply.await_args.args[1], "好好休息，晚安。")
        self.assertTrue(bridge.send_reply.await_args.kwargs["voice"])
        self.assertEqual(state.context.history[-1]["content"], "好好休息，晚安。")

    async def test_text_request_blocks_planner_voice_at_high_confidence(self):
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings(enabled=True)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         private_cooldown_seconds=0, quiet_seconds=0))
        bridge.send_reply = AsyncMock(return_value=True)
        state = Conversation(Incoming("private", 42, None, "v1", "别发语音，用文字说"),
                             pending=["别发语音，用文字说"])
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn",
                          return_value=TurnPlan(confidence=0.99, delivery="voice")), \
             patch.object(qq_bridge, "invoke_stage", return_value="好，用文字。"):
            await bridge.process(state)
        bridge.send_reply.assert_awaited_once()
        self.assertFalse(bridge.send_reply.await_args.kwargs.get("voice", False))

    async def test_planner_owns_delivery_switch_trusts_the_planner(self):
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(enabled=True,
                                                       planner_owns_delivery=True)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         private_cooldown_seconds=0, quiet_seconds=0))
        bridge.send_reply = AsyncMock(return_value=True)
        state = Conversation(Incoming("private", 42, None, "o1", "别发语音，用文字说"),
                             pending=["别发语音，用文字说"])
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn",
                          return_value=TurnPlan(confidence=0.9, delivery="voice")), \
             patch.object(qq_bridge, "invoke_stage", return_value="晚安。"):
            await bridge.process(state)
        bridge.send_reply.assert_awaited_once()
        self.assertTrue(bridge.send_reply.await_args.kwargs.get("voice", False))

    async def test_one_off_voice_request_does_not_stick_to_later_turns(self):
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings(enabled=True)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         private_cooldown_seconds=0, quiet_seconds=0))
        bridge.send_reply = AsyncMock(return_value=True)
        state = Conversation(Incoming("private", 42, None, "v2", "今天有点累"),
                             pending=["今天有点累"])
        state.context.history.extend([
            {"role": "user", "content": "用语音说"},
            {"role": "assistant", "content": "好。"},
        ])
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn",
                          return_value=TurnPlan(confidence=0.9, delivery="text")), \
             patch.object(qq_bridge, "invoke_stage", return_value="那就早点休息。"):
            await bridge.process(state)
        bridge.send_reply.assert_awaited_once()
        self.assertFalse(bridge.send_reply.await_args.kwargs.get("voice", False))

    async def test_standing_mode_survives_without_planner_voice(self):
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings(enabled=True)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         private_cooldown_seconds=0, quiet_seconds=0))
        bridge.send_reply = AsyncMock(return_value=True)
        state = Conversation(Incoming("private", 42, None, "v3", "晚安"),
                             pending=["晚安"])
        state.context.history.extend([
            {"role": "user", "content": "以后都用语音吧"},
            {"role": "assistant", "content": "好。"},
        ])
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn",
                          return_value=TurnPlan(confidence=0.9, delivery="text")), \
             patch.object(qq_bridge, "invoke_stage", return_value="晚安，早点睡。"):
            await bridge.process(state)
        bridge.send_reply.assert_awaited_once()
        self.assertTrue(bridge.send_reply.await_args.kwargs["voice"])

    async def test_failed_generation_can_be_retried_without_reentering_text(self):
        from model_routes import ModelRoutesFailed
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings()):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         private_cooldown_seconds=0, quiet_seconds=0))
        incoming = Incoming("private", 42, None, "a1", "原始问题")
        state = Conversation(incoming, pending=["原始问题"])
        bridge.send_reply = AsyncMock(return_value=True)
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "can_attempt_stage", return_value=True), \
             patch.object(qq_bridge, "invoke_stage", side_effect=[
                 ModelRoutesFailed("reply", [("reply_1", "网络错误")]), "备用模型恢复了",
             ]) as model:
            await bridge.process(state)
            self.assertEqual(state.last_failed_generation, "原始问题")
            self.assertFalse(state.context.history)
            bridge.send_reply.assert_not_awaited()
            state.incoming = Incoming("private", 42, None, "a2", "/retry")
            state.pending = ["/retry"]
            await bridge.process(state)
            self.assertEqual(state.last_failed_generation, "")
            self.assertEqual(state.context.history[-2]["content"], "原始问题")
            self.assertEqual(state.context.history[-1]["content"], "备用模型恢复了")
            self.assertEqual(model.call_count, 2)
        self.assertEqual(bridge.send_reply.await_count, 1)

    async def test_stage_direction_is_removed_before_snowluma_and_memory(self):
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings()):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         private_cooldown_seconds=0, quiet_seconds=0))
        incoming = Incoming("private", 42, None, "m1", "你在做什么")
        state = Conversation(incoming, pending=[incoming.text])
        bridge.send_reply = AsyncMock(return_value=True)
        original = "（语气平稳，带点询问）  \n你自己在写哪些方向的东西？"
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "invoke_stage", return_value=original):
            await bridge.process(state)
        self.assertEqual(bridge.send_reply.await_args.args[1], "你自己在写哪些方向的东西？")
        self.assertEqual(state.context.history[-1]["content"], "你自己在写哪些方向的东西？")

    async def test_two_private_bubbles_commit_once_and_stay_in_order(self):
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings()):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         private_cooldown_seconds=0, quiet_seconds=0))
        incoming = Incoming("private", 42, None, "m2", "最近如何")
        state = Conversation(incoming, pending=[incoming.text])
        bridge.send_reply = AsyncMock(return_value=True)
        response = ("每天上班之后也要留一点时间给自己，备考和写程序都需要慢慢来。"
                    "也不一定今天就能把所有事情解决。" * 2
                    + "\n\n" + "把自己的工具放到 GitHub 上，让别人有机会看到你的想法。"
                    "这样认识志同道合的人，或许会更自然。" * 2)
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "invoke_stage", return_value=response) as model:
            await bridge.process(state)
        self.assertEqual(model.call_count, 1)
        self.assertEqual(bridge.send_reply.await_count, 2)
        parts = [call.args[1] for call in bridge.send_reply.await_args_list]
        self.assertIn("上班", parts[0])
        self.assertIn("GitHub", parts[1])
        self.assertEqual(len(state.context.history), 2)
        self.assertEqual(state.context.history[-1]["content"], "\n\n".join(parts))
        self.assertFalse(bridge.limiter.sent_hours[incoming.scope])  # send_reply was mocked

    async def test_failed_second_bubble_is_saved_and_continue_skips_first(self):
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings()):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         private_cooldown_seconds=0, quiet_seconds=0))
        incoming = Incoming("private", 42, None, "m3", "谈谈我的项目")
        state = Conversation(incoming, pending=[incoming.text])
        bridge.send_reply = AsyncMock(side_effect=[True, False, True])
        response = ("写个人项目需要慢慢积累，能坚持写下来已经很不容易。" * 2 +
                    "\n\n" + "找到兴趣相同的人，也可以从公开一些工具开始。" * 4)
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "invoke_stage", return_value=response) as model:
            await bridge.process(state)
            self.assertEqual(len(state.partial_replies), 1)
            self.assertEqual(state.partial_replies[0].delivered, 1)
            self.assertFalse(state.context.history)
            state.pending = ["/continue"]
            state.incoming = Incoming("private", 42, None, "m4", "/continue")
            await bridge.process(state)
        self.assertEqual(model.call_count, 1)
        self.assertEqual(bridge.send_reply.await_count, 3)
        self.assertEqual(bridge.send_reply.await_args_list[1].args[1],
                         bridge.send_reply.await_args_list[2].args[1])
        self.assertNotEqual(bridge.send_reply.await_args_list[0].args[1],
                            bridge.send_reply.await_args_list[2].args[1])
        self.assertTrue(bridge.send_reply.await_args_list[2].kwargs["continuation"])
        self.assertFalse(state.partial_replies)
        self.assertEqual(len(state.context.history), 2)
        self.assertEqual(state.context.history[0]["content"], incoming.text)

    async def test_nonkeyword_group_message_is_stored_without_calling_llm(self):
        # Non-triggering group messages are retained for the next candidate turn.
        base = QqSettings(allowed_group_ids=frozenset({9}),
                          passive_group_ids=frozenset({9}),
                          group_reply_frequency=0.0, quiet_seconds=0,
                          group_cooldown_seconds=0)
        message = {"post_type": "message", "message_type": "group",
                   "group_id": 9, "user_id": 42, "message_id": 501,
                   "message": [{"type": "text", "data": {"text": "你们好"}}]}
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings()):
            legacy = QqBridge(base)
        legacy.bot_id = 88
        self.assertFalse(legacy.accept(message))
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True)):
            bridge = QqBridge(base)
        bridge.bot_id = 88
        bridge.send_reply = AsyncMock(return_value=True)
        with patch.object(qq_bridge, "plan_turn_v2") as planner:
            self.assertTrue(bridge.accept(message))
            state = bridge.conversations["bot:88:group:9"]
            self.assertIsNone(state.task)
        planner.assert_not_called()
        bridge.send_reply.assert_not_awaited()
        self.assertTrue(state.group_recent)
        self.assertFalse(state.context.history)
        # Different senders must share one group conversation identity.
        self.assertTrue(bridge.accept({**message, "user_id": 43, "message_id": 502}))
        self.assertIsNone(state.task)
        self.assertEqual(len(bridge.conversations), 1)

    async def test_group_member_is_captured_without_triggering_reply(self):
        settings = QqSettings(allowed_group_ids=frozenset({9}))
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True)):
            bridge = QqBridge(settings)
        bridge.bot_id = 88
        bridge.memory_client = Mock()
        bridge.memory_client.onboard_qq_group_member.return_value = {
            "created": True, "timeline_consent": True, "curation_consent": False}
        bridge.memory_client.receive.return_value = {"conversation_id": "g", "entry_id": "e"}
        event = {"post_type": "message", "message_type": "group",
                 "group_id": 9, "user_id": 42, "message_id": 901,
                 "sender": {"card": "阿蓝"},
                 "message": [{"type": "text", "data": {"text": "今天聊电影"}}]}
        self.assertTrue(bridge.accept(event))
        try:
            for _ in range(100):
                if bridge.memory_client.receive.called:
                    break
                await asyncio.sleep(.01)
            bridge.memory_client.receive.assert_called_once()
            claim = bridge.memory_client.receive.call_args.args[0]
            self.assertEqual((claim.platform, claim.channel_account_id,
                              claim.external_user_id), ("qq_group", "88:9", "42"))
            self.assertEqual(bridge.memory_client.receive.call_args.kwargs["chat_id"],
                             "group:9:member:42")
            self.assertEqual(bridge.group_timeline.members(bot_id=88, group_id=9)[0]["nickname"],
                             "阿蓝")
            self.assertIsNone(bridge.conversations["bot:88:group:9"].task)
        finally:
            bridge._group_capture_task.cancel()
            await asyncio.gather(bridge._group_capture_task, return_exceptions=True)

    async def test_opted_in_passive_group_can_generate_one_reply(self):
        from zhuangfy.agent_v2.planner import PlanDecision
        settings = QqSettings(allowed_group_ids=frozenset({9}),
                              passive_group_ids=frozenset({9}),
                              group_reply_frequency=1.0,
                              quiet_seconds=0, group_cooldown_seconds=0)
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True)):
            bridge = QqBridge(settings)
        bridge.bot_id = 88
        bridge.send_reply = AsyncMock(return_value=True)
        event = {"post_type":"message", "message_type":"group",
                 "group_id":9, "user_id":42, "message_id":601,
                 "message":[{"type":"text","data":{"text":"小庄，大家觉得这个技术怎么样？"}}]}
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn_v2", return_value=PlanDecision(
                 action="reply", confidence=.98)), \
             patch.object(qq_bridge, "invoke_stage", return_value="我觉得值得试试。") as model:
            self.assertTrue(bridge.accept(event))
            state = bridge.conversations["bot:88:group:9"]
            await asyncio.wait_for(state.task, timeout=3)
        bridge.send_reply.assert_awaited_once()
        context = model.call_args.kwargs["emotion_context"]
        self.assertTrue(context.startswith("【本轮表达简报】"))
        self.assertIn("普通对话只输出要说出口的对白", context)
        self.assertIn("不用（）或()写动作", context)
        self.assertEqual(len(state.context.history), 2)
        self.assertEqual(bridge.group_timeline.recent(bot_id=88, group_id=9)[-1]["content"],
                         "我觉得值得试试。")
        self.assertTrue(any(is_bot for _, is_bot in state.group_activity))

    async def test_v2_multi_round_tools_feed_receipt_to_replyer(self):
        from zhuangfy.agent_v2.planner import PlanDecision
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True,
                                                       agent_v2_tools_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         quiet_seconds=0, private_cooldown_seconds=0))
        incoming = Incoming("private", 42, None, "calc-1", "十加十五是多少？")
        state = Conversation(incoming, pending=[incoming.text])
        bridge.send_reply = AsyncMock(return_value=True)
        requests = []
        def planner(*args, **kwargs):
            requests.append(kwargs)
            if not kwargs.get("tool_feedback"):
                return PlanDecision(action="tool", confidence=.96,
                                    tool_name="calculator.evaluate",
                                    tool_arguments={"expression":"10+15"})
            return PlanDecision(action="reply", confidence=.96,
                                social_intent="计算并回答")
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn_v2", side_effect=planner), \
             patch.object(qq_bridge, "invoke_stage", return_value="结果是 25。") as reply_model:
            await bridge.process(state)
        self.assertEqual(len(requests), 2)
        self.assertIn("calculator.evaluate", requests[0]["available_tools"])
        self.assertIn("expression", requests[0]["tool_catalog"])
        self.assertIn("25", requests[1]["tool_feedback"])
        self.assertIn("25", reply_model.call_args.kwargs["tool_context"])
        bridge.send_reply.assert_awaited_once()
        self.assertEqual(state.context.history[-1]["content"], "结果是 25。")

    async def test_v3_calls_memory_only_when_planner_chooses(self):
        from zhuangfy.agent_v2.planner import PlanDecision
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(
                              agent_v2_enabled=True, agent_v2_tools_enabled=True,
                              agent_v3_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         quiet_seconds=0, private_cooldown_seconds=0))
        bridge.bot_id = 88
        incoming = Incoming("private", 42, None, "mem-001",
                            "方宜，还记得之前的 OSG 项目吗？")
        state = Conversation(incoming, pending=[incoming.text],
                             pending_event_ids=["mem-001"])
        captured = asyncio.get_running_loop().create_future()
        captured.set_result({"entry_id": "entry-001", "conversation_id": "conv-001"})
        bridge._memory_capture_tasks[(88, 42, "mem-001")] = captured
        bridge.memory_client = Mock()
        bridge.memory_client.task_recall.return_value = {"tasks": [{
            "task_id": "goal-osg",
            "origin": {"excerpt": "我们讨论过 OSG 港口性能优化"},
            "reported_progress": {"state": "active", "status_basis": "user_report"},
            "history": [],
        }]}
        bridge.send_reply = AsyncMock(return_value=True)
        decisions = []
        def planner(*args, **kwargs):
            decisions.append(kwargs)
            if not kwargs.get("tool_feedback"):
                return PlanDecision(action="tool", confidence=.98,
                                    tool_name="task_memory.search",
                                    tool_arguments={"query": "OSG 港口优化"})
            return PlanDecision(action="reply", confidence=.95,
                                social_intent="回忆曾经讨论的项目")
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn_v3", side_effect=planner), \
             patch.object(qq_bridge, "invoke_stage", return_value="当然记得，我们之前讨论过港口优化。"):
            await bridge.process(state)
        self.assertEqual(len(decisions), 2)
        self.assertIn("task_memory.search", decisions[0]["available_tools"])
        self.assertIn("query", decisions[0]["tool_catalog"])
        self.assertIn("OSG 港口性能优化", decisions[1]["tool_feedback"])
        self.assertEqual(bridge.memory_client.task_recall.call_count, 1)
        passed_identity = bridge.memory_client.task_recall.call_args.args[0]
        self.assertEqual(passed_identity.channel_account_id, "88")
        self.assertEqual(passed_identity.external_user_id, "42")
        # The V3 Skill is the only trigger. No eager recall of older memories.
        bridge.memory_client.recall.assert_not_called()
        self.assertIn("用户报告", decisions[1]["tool_feedback"])
        bridge.send_reply.assert_awaited_once()

    async def test_v3_social_reply_does_not_search_memory(self):
        from zhuangfy.agent_v2.planner import PlanDecision
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(
                              agent_v2_enabled=True, agent_v2_tools_enabled=True,
                              agent_v3_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         quiet_seconds=0, private_cooldown_seconds=0))
        bridge.bot_id = 88
        incoming = Incoming("private", 42, None, "mem-002", "今天心情不错。")
        state = Conversation(incoming, pending=[incoming.text],
                             pending_event_ids=["mem-002"])
        capture = asyncio.get_running_loop().create_future()
        capture.set_result({"entry_id": "entry-002", "conversation_id": "conv-002"})
        bridge._memory_capture_tasks[(88, 42, "mem-002")] = capture
        bridge.memory_client = Mock()
        bridge.send_reply = AsyncMock(return_value=True)
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn_v3", return_value=PlanDecision(
                 action="reply", confidence=.98, social_intent="开心分享")), \
             patch.object(qq_bridge, "invoke_stage", return_value="听起来今天挺愉快呀。"):
            await bridge.process(state)
        bridge.memory_client.task_recall.assert_not_called()
        bridge.memory_client.recall.assert_not_called()
        bridge.send_reply.assert_awaited_once()

    async def test_v3_web_search_respects_exact_qq_grant(self):
        from zhuangfy.agent_v2.planner import PlanDecision
        from zhuangfy.agent_v2.runtime import ToolBinding
        from zhuangfy.agent_v2.tools import build_builtin_registry
        for grant in ("88:42", "88:43", ""):
            with self.subTest(grant=grant):
                with patch.object(qq_bridge.PlannerSettings, "load",
                                  return_value=PlannerSettings(
                                      agent_v2_enabled=True, agent_v2_tools_enabled=True,
                                      agent_v3_enabled=True)), \
                     patch.object(qq_bridge, "build_skill_runtime",
                                  return_value=(build_builtin_registry(), Mock(statuses=[]))):
                    bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                                 quiet_seconds=0,
                                                 private_cooldown_seconds=0))
                bridge.bot_id = 88
                requested = []
                async def fake_search(args):
                    requested.append(args)
                    return "公开来源 https://example.org/knowledge — 最新结果"
                bridge.tool_registry.register(ToolBinding(
                    "web_search.search", fake_search,
                    scopes=frozenset({"private"}), mutating=False,
                    visibility="deferred", discovery_terms=("联网", "搜索"),
                    description="查询公开搜索结果",
                    parameters={"type":"object","properties":{
                        "query":{"type":"string","maxLength":220}},
                        "required":["query"],"additionalProperties":False}))
                current = Incoming("private", 42, None, "search-req",
                                   "方宜，联网搜索一下 OSG 最近的发布")
                state = Conversation(current, pending=[current.text])
                bridge.send_reply = AsyncMock(return_value=True)
                decisions = []
                def planner(*args, **kwargs):
                    decisions.append(kwargs)
                    if not kwargs.get("tool_feedback"):
                        return PlanDecision(action="tool", confidence=.98,
                                            tool_name="web_search.search",
                                            tool_arguments={"query":"OSG latest release"})
                    return PlanDecision(action="reply", confidence=.98,
                                        social_intent="使用搜索来源回答")
                with patch.dict(os.environ, {
                    "ZHUANGFY_WEB_SEARCH_ALLOWED_QQ": grant,
                }), patch.object(qq_bridge, "load_settings",
                                 return_value=LlmSettings()), \
                     patch.object(qq_bridge, "load_key", return_value="test-key"), \
                     patch.object(qq_bridge, "plan_turn_v3", side_effect=planner), \
                     patch.object(qq_bridge, "invoke_stage",
                                  return_value="根据来源，最近有一些 OSG 更新。"), \
                     patch.object(qq_bridge, "log_event") as activity:
                    await bridge.process(state)
                search_events = [call.args[2] for call in activity.call_args_list
                                 if call.args[:2] == ("QQ", "搜索结果")]
                if grant == "88:42":
                    self.assertEqual(requested, [{"query": "OSG latest release"}])
                    self.assertEqual(len(search_events), 1)
                    self.assertIn("https://example.org/knowledge", search_events[0])
                    self.assertIn("web_search.search", decisions[0]["available_tools"])
                    self.assertIn("https://example.org/knowledge",
                                  decisions[1]["tool_feedback"])
                else:
                    self.assertEqual(requested, [])
                    self.assertEqual(search_events, [])
                    self.assertNotIn("web_search.search", decisions[0]["available_tools"])
                bridge.send_reply.assert_awaited_once()

    async def test_v3_web_search_plain_chat_is_not_invoked(self):
        from zhuangfy.agent_v2.planner import PlanDecision
        from zhuangfy.agent_v2.runtime import ToolBinding
        from zhuangfy.agent_v2.tools import build_builtin_registry
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(
                              agent_v2_enabled=True, agent_v2_tools_enabled=True,
                              agent_v3_enabled=True)), \
             patch.object(qq_bridge, "build_skill_runtime",
                          return_value=(build_builtin_registry(), Mock(statuses=[]))):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         quiet_seconds=0, private_cooldown_seconds=0))
        bridge.bot_id = 88
        called = []
        async def fake_search(args):
            called.append(args)
            return "searched"
        bridge.tool_registry.register(ToolBinding(
            "web_search.search", fake_search,
            scopes=frozenset({"private"}), visibility="deferred",
            discovery_terms=("搜索", "最新"), description="公开检索",
            parameters={"type":"object","properties":{"query":{"type":"string"}}}))
        current = Incoming("private", 42, None, "chat", "今天有点累。")
        state = Conversation(current, pending=[current.text])
        bridge.send_reply = AsyncMock(return_value=True)
        with patch.dict(os.environ, {"ZHUANGFY_WEB_SEARCH_ALLOWED_QQ":"88:42"}), \
             patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn_v3", return_value=PlanDecision(
                 action="reply", confidence=.98, social_intent="轻松聊天")), \
             patch.object(qq_bridge, "invoke_stage", return_value="今天辛苦了。"):
            await bridge.process(state)
        self.assertEqual(called, [])
        bridge.send_reply.assert_awaited_once()

    async def test_v2_disabled_tools_never_execute_device_actions(self):
        from zhuangfy.agent_v2.planner import PlanDecision
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True,
                                                       agent_v2_tools_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         quiet_seconds=0, private_cooldown_seconds=0))
        incoming = Incoming("private", 42, None, "device-1", "打开我的灯")
        state = Conversation(incoming, pending=[incoming.text])
        bridge.send_reply = AsyncMock(return_value=True)
        bridge.tool_registry.invoke = AsyncMock()
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn_v2", return_value=PlanDecision(
                 action="tool", confidence=.96, tool_name="mijia.turn_on",
                 tool_arguments={"device":"lamp"})), \
             patch.object(qq_bridge, "invoke_stage", return_value="还没有接入控制台灯的工具。"):
            await bridge.process(state)
        bridge.tool_registry.invoke.assert_not_awaited()
        bridge.send_reply.assert_awaited_once()

    async def test_qq_focus_shadow_observes_real_reply_without_sharing_history(self):
        from zhuangfy.agent_v2.planner import PlanDecision
        settings = QqSettings(allowed_private_ids=frozenset({42}),
                              quiet_seconds=0, private_cooldown_seconds=0,
                              focus_mode="shadow",
                              focus_groups=(("test", ("private:42",)),))
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True)):
            bridge = QqBridge(settings)
        incoming = Incoming("private", 42, None, "focus-msg", "你好")
        state = Conversation(incoming, pending=["你好"])
        bridge.send_reply = AsyncMock(return_value=True)
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn_v2",
                          return_value=PlanDecision(action="reply", confidence=.99)), \
             patch.object(qq_bridge, "invoke_stage", return_value="你好呀。"):
            await bridge.process(state)
        self.assertEqual(len(bridge.focus_runtime.decisions), 1)
        self.assertTrue(bridge.focus_runtime.decisions[0].admitted)
        self.assertEqual(len(state.context.history), 2)
        self.assertFalse(bridge.focus_runtime.snapshot()["test"]["pending_sessions"])

    async def test_agent_v2_planner_wait_then_reply_once(self):
        from zhuangfy.agent_v2.planner import PlanDecision
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True,
                                                       agent_v2_wait_max_seconds=1)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         quiet_seconds=0, private_cooldown_seconds=0))
        incoming = Incoming("private", 42, None, "v2-1", "还有一句")
        state = Conversation(incoming, pending=["还有一句"])
        bridge.send_reply = AsyncMock(return_value=True)
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn_v2", return_value=PlanDecision(
                 action="wait", confidence=0.9, wait_seconds=1)) as planner, \
             patch.object(qq_bridge, "invoke_stage", return_value="嗯，我听着。") as model:
            await bridge.process(state)
        self.assertEqual(planner.call_count, 2)
        self.assertEqual(model.call_count, 1)
        bridge.send_reply.assert_awaited_once()
        self.assertFalse(state.pending)
        self.assertEqual(state.planner_waits, 0)

    async def test_explicit_delayed_reply_keeps_original_and_later_context(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(qq_bridge, "PROJECT_DATA", Path(directory)), \
             patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True,
                                                       scheduled_tasks_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         quiet_seconds=0, private_cooldown_seconds=0))
            bridge.bot_id = 88
            bridge.send_reply = AsyncMock(return_value=True)
            event = {"post_type": "message", "message_type": "private",
                     "user_id": 42, "message_id": 1,
                     "message": [{"type": "text", "data": {
                         "text": "1秒后再回复之前的OSG问题"}}]}
            self.assertTrue(bridge.accept(event))
            state = bridge.conversations["bot:88:private:0:42"]
            await asyncio.wait_for(state.task, timeout=2)
            task = bridge.scheduled_store.get_by_source(88, 42, "1", "deferred_reply")
            self.assertIsNotNone(task)
            self.assertEqual(state.planner_waits, 0)
            bridge.send_reply.assert_awaited_once()
            self.assertIn("1 秒后再回复", bridge.send_reply.call_args.args[1])

    async def test_one_minute_request_schedules_sixty_seconds_not_short_wait_cap(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(qq_bridge, "PROJECT_DATA", Path(directory)), \
             patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True,
                                                       scheduled_tasks_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         quiet_seconds=0, private_cooldown_seconds=0))
            bridge.bot_id = 88
            bridge.send_reply = AsyncMock(return_value=True)
            prior = Conversation(Incoming("private", 42, None, "older", ""))
            prior.context.history = [{"role": "user", "content": "今天有点忙"}]
            bridge.conversations["bot:88:private:0:42"] = prior
            event = {"post_type": "message", "message_type": "private",
                     "user_id": 42, "message_id": 3,
                     "message": [{"type": "text", "data": {
                         "text": "一分钟后提醒我喝水"}}]}
            self.assertTrue(bridge.accept(event))
            state = bridge.conversations["bot:88:private:0:42"]
            await asyncio.wait_for(state.task, timeout=2)
            task = bridge.scheduled_store.get_by_source(88, 42, "3", "reminder")
            self.assertIsNotNone(task)
            self.assertEqual(task.content, "喝水")
            self.assertEqual(task.creation_context(), [
                {"role": "user", "content": "今天有点忙"},
                {"role": "user", "content": "一分钟后提醒我喝水"}])
            self.assertGreater(task.due_at - qq_bridge.time.time(), 58)
            self.assertEqual(state.planner_waits, 0)
            bridge.send_reply.assert_awaited_once()
            self.assertIn("60 秒后提醒你：喝水", bridge.send_reply.call_args.args[1])

    async def test_reminder_due_sends_task_text_only_after_onebot_ack(self):
        from zhuangfy.agent_v2.scheduled_tasks import parse_scheduled_intent
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(qq_bridge, "PROJECT_DATA", Path(directory)), \
             patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True,
                                                       scheduled_tasks_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42})))
            bridge.bot_id = 88
            task = bridge.scheduled_store.schedule(
                bot_id=88, user_id=42, source_message_id="m1", source_turn_id="t1",
                intent=parse_scheduled_intent("一秒后提醒我喝水"), received_at=100,
                context=[{"role": "user", "content": "今天很忙"}])
            bridge.action = AsyncMock(return_value={"message_id": 123})
            state = Conversation(Incoming("private", 42, None, "m1", ""))
            state.context.history = [{"role": "user", "content": "刚做完实验"}]
            bridge.conversations["bot:88:private:0:42"] = state
            from zhuangfy.agent_v2.scheduled_generation import generate_due_reply
            with patch("model_routes.invoke_stage",
                              return_value="先喝点水吧，实验可以稍等一会儿。") as model:
                prepared = generate_due_reply(task, bridge._scheduled_recent_history(42),
                                              LlmSettings(), "test-key")
            self.assertTrue(bridge.scheduled_store.prepare(task.id, prepared))
            await bridge._deliver_scheduled(bridge.scheduled_store.ready(88)[0])
            self.assertEqual(model.call_count, 1)
            self.assertEqual(model.call_args.args[3], [
                {"role": "user", "content": "刚做完实验"}])
            self.assertIn("今天很忙", model.call_args.kwargs["context_notes"])
            self.assertIn("喝水", model.call_args.args[4])
            bridge.action.assert_awaited_once_with(
                "send_private_msg", {"user_id": 42,
                                     "message": "先喝点水吧，实验可以稍等一会儿。",
                                     "auto_escape": True})
            self.assertEqual(bridge.scheduled_store.get_by_source(
                88, 42, "m1", "reminder").status, "delivered")
            self.assertEqual(state.context.history[-1], {
                "role": "assistant", "content": "先喝点水吧，实验可以稍等一会儿。"})

    async def test_scheduled_recent_context_uses_live_private_history_without_disk_opt_in(self):
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42})))
        bridge.bot_id = 88
        current = Incoming("private", 42, None, "m1", "晚点提醒我")
        state = Conversation(current)
        state.context.history = [{"role": "user", "content": "刚做完实验"}]
        bridge.conversations["bot:88:private:0:42"] = state
        self.assertEqual(bridge._scheduled_recent_history(42), [
            {"role": "user", "content": "刚做完实验"}])

    async def test_reminder_ambiguous_ack_is_not_retried(self):
        from zhuangfy.agent_v2.scheduled_tasks import parse_scheduled_intent
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(qq_bridge, "PROJECT_DATA", Path(directory)), \
             patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True,
                                                       scheduled_tasks_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42})))
            bridge.bot_id = 88
            task = bridge.scheduled_store.schedule(
                bot_id=88, user_id=42, source_message_id="m1", source_turn_id="t1",
                intent=parse_scheduled_intent("一秒后提醒我喝水"), received_at=100)
            bridge.action = AsyncMock(side_effect=TimeoutError())
            bridge.scheduled_store.prepare(task.id, "该喝水了。")
            ready = bridge.scheduled_store.ready(88)[0]
            await bridge._deliver_scheduled(ready)
            await bridge._deliver_scheduled(ready)
            self.assertEqual(bridge.action.await_count, 1)
            self.assertEqual(bridge.scheduled_store.get_by_source(
                88, 42, "m1", "reminder").status, "uncertain")

    async def test_reminder_model_failure_does_not_send_template(self):
        from zhuangfy.agent_v2.scheduled_tasks import parse_scheduled_intent
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(qq_bridge, "PROJECT_DATA", Path(directory)), \
             patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True,
                                                       scheduled_tasks_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42})))
            bridge.bot_id = 88
            task = bridge.scheduled_store.schedule(
                bot_id=88, user_id=42, source_message_id="m1", source_turn_id="t1",
                intent=parse_scheduled_intent("一秒后提醒我喝水"), received_at=100)
            bridge.action = AsyncMock(return_value={"message_id": 123})
            from zhuangfy.agent_v2.scheduled_generation import generate_due_reply
            with patch("model_routes.invoke_stage", side_effect=RuntimeError("model down")):
                with self.assertRaises(RuntimeError):
                    generate_due_reply(task, [], LlmSettings(), "test-key")
            bridge.scheduled_store.generation_failed(task.id, error_kind="RuntimeError")
            bridge.action.assert_not_awaited()
            stored = bridge.scheduled_store.get_by_source(88, 42, "m1", "reminder")
            self.assertEqual(stored.status, "pending")
            self.assertEqual(stored.generation_failures, 1)

    async def test_deferred_reply_generates_at_due_time(self):
        from zhuangfy.agent_v2.scheduled_tasks import parse_scheduled_intent
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(qq_bridge, "PROJECT_DATA", Path(directory)), \
             patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True,
                                                       scheduled_tasks_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42})))
            bridge.bot_id = 88
            task = bridge.scheduled_store.schedule(
                bot_id=88, user_id=42, source_message_id="m1", source_turn_id="t1",
                intent=parse_scheduled_intent("一秒后再回复刚才的OSG问题"), received_at=100)
            bridge.action = AsyncMock(return_value={"message_id": 123})
            from zhuangfy.agent_v2.scheduled_generation import generate_due_reply
            with patch("model_routes.invoke_stage", return_value="先测加载基线。") as model:
                prepared = generate_due_reply(task, [], LlmSettings(), "test-key")
            bridge.scheduled_store.prepare(task.id, prepared)
            await bridge._deliver_scheduled(bridge.scheduled_store.ready(88)[0])
            self.assertEqual(model.call_count, 1)
            bridge.action.assert_awaited_once_with(
                "send_private_msg", {"user_id": 42, "message": "先测加载基线。",
                                     "auto_escape": True})
            self.assertEqual(bridge.scheduled_store.get_by_source(
                88, 42, "m1", "deferred_reply").status, "delivered")

    async def test_planner_can_choose_thirty_second_continuation_wait(self):
        from zhuangfy.agent_v2.planner import PlanDecision
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True,
                                                       agent_v3_enabled=True,
                                                       agent_v2_wait_max_seconds=30)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         quiet_seconds=0, private_cooldown_seconds=0))
        bridge.bot_id = 88
        event = {"post_type": "message", "message_type": "private",
                 "user_id": 42, "message_id": 4,
                 "message": [{"type": "text", "data": {"text": "等等，我还没说完"}}]}
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn_v3", return_value=PlanDecision(
                 action="wait", confidence=.9, wait_seconds=30)), \
             patch.object(qq_bridge, "invoke_stage") as reply_model:
            self.assertTrue(bridge.accept(event))
            state = bridge.conversations["bot:88:private:0:42"]
            for _ in range(100):
                if state.planner_waits:
                    break
                await asyncio.sleep(.01)
            self.assertEqual(state.waited_seconds, 30)
            self.assertGreater(state.resume_after - qq_bridge.time.monotonic(), 29)
            self.assertEqual(state.planner_waits, 1)
            reply_model.assert_not_called()
            state.task.cancel()
            await asyncio.gather(state.task, return_exceptions=True)

    async def test_group_planner_can_stop_even_when_old_silence_flag_is_off(self):
        from zhuangfy.agent_v2.planner import PlanDecision
        for permitted in (False, True):
            with self.subTest(permitted=permitted):
                with patch.object(qq_bridge.PlannerSettings, "load",
                                  return_value=PlannerSettings(agent_v2_enabled=True,
                                                               agent_v2_allow_silence_group=permitted)):
                    bridge = QqBridge(QqSettings(allowed_group_ids=frozenset({9}),
                                                 group_cooldown_seconds=0, quiet_seconds=0))
                current = Incoming("group", 42, 9, "v2-g", "小庄，我也想听听",
                                   directed=False)
                state = Conversation(current, pending=[current.text])
                bridge.send_reply = AsyncMock(return_value=True)
                with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
                     patch.object(qq_bridge, "load_key", return_value="test-key"), \
                     patch.object(qq_bridge, "plan_turn_v2",
                                  return_value=PlanDecision(action="stop", confidence=0.95)), \
                     patch.object(qq_bridge, "invoke_stage", return_value="我也有想法。") as model:
                    await bridge.process(state)
                model.assert_not_called()
                bridge.send_reply.assert_not_awaited()

    async def test_group_planner_failure_stays_silent(self):
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_group_ids=frozenset({9}),
                                         group_cooldown_seconds=0, quiet_seconds=0))
        current = Incoming("group", 42, 9, "v2-error", "庄方宜在吗",
                           directed=False)
        state = Conversation(current, pending=[current.text])
        bridge.send_reply = AsyncMock(return_value=True)
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn_v2", side_effect=RuntimeError("offline")), \
             patch.object(qq_bridge, "invoke_stage") as model:
            await bridge.process(state)
        model.assert_not_called()
        bridge.send_reply.assert_not_awaited()

    async def test_two_group_mentions_keep_separate_senders_and_text(self):
        from zhuangfy.agent_v2.planner import PlanDecision
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_group_ids=frozenset({9}),
                                         group_cooldown_seconds=0, quiet_seconds=0))
        bridge.bot_id = 88
        bridge.send_reply = AsyncMock(return_value=True)
        def event(sender, number, content):
            return {"post_type": "message", "message_type": "group",
                    "group_id": 9, "user_id": sender, "message_id": number,
                    "message": [{"type": "at", "data": {"qq": "88"}},
                                {"type": "text", "data": {"text": content}}]}
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn_v2", return_value=PlanDecision(
                 action="reply", confidence=.98)) as planner, \
             patch.object(qq_bridge, "invoke_stage", return_value="收到。"):
            self.assertTrue(bridge.accept(event(42, 701, "第一个问题")))
            self.assertTrue(bridge.accept(event(43, 702, "第二个问题")))
            state = bridge.conversations["bot:88:group:9"]
            await asyncio.wait_for(state.task, timeout=3)
        self.assertEqual([call.args[0].user_id for call in
                          bridge.send_reply.await_args_list], [42, 43])
        self.assertEqual([call.args[3] for call in
                          planner.call_args_list], ["群友[42]：第一个问题", "群友[43]：第二个问题"])

    async def test_unmentioned_group_message_is_context_only(self):
        from zhuangfy.agent_v2.planner import PlanDecision
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_group_ids=frozenset({9}),
                                         group_cooldown_seconds=0, quiet_seconds=0))
        bridge.bot_id = 88
        bridge.send_reply = AsyncMock(return_value=True)
        def event(sender, number, content, mentioned=False):
            segments = ([{"type": "at", "data": {"qq": "88"}}] if mentioned else [])
            segments.append({"type": "text", "data": {"text": content}})
            return {"post_type": "message", "message_type": "group",
                    "group_id": 9, "user_id": sender, "message_id": number,
                    "sender": {"card": "阿蓝" if sender == 42 else "阿紫"},
                    "message": segments}
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn_v2", return_value=PlanDecision(
                 action="reply", confidence=.98)) as planner, \
             patch.object(qq_bridge, "invoke_stage", return_value="收到了。") as model:
            self.assertTrue(bridge.accept(event(42, 801, "明天讨论电影")))
            state = bridge.conversations["bot:88:group:9"]
            self.assertIsNone(state.task)
            planner.assert_not_called()
            model.assert_not_called()
            self.assertTrue(bridge.accept(event(43, 802, "刚才在聊什么？", mentioned=True)))
            await asyncio.wait_for(state.task, timeout=3)
        self.assertIn("阿蓝（QQ 42）", planner.call_args.kwargs["group_context"])
        self.assertIn("明天讨论电影", planner.call_args.kwargs["group_context"])
        self.assertIn("明天讨论电影", model.call_args.kwargs["group_context"])
        self.assertEqual(planner.call_args.args[3],
                         "群友[阿紫（QQ 43）]：刚才在聊什么？")
        bridge.send_reply.assert_awaited_once()

    async def test_group_reply_does_not_mention_sender(self):
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_group_ids=frozenset({9}),
                                         group_cooldown_seconds=0))
        bridge.action = AsyncMock(return_value={"message_id": 1})
        sent = await bridge.send_reply(Incoming("group", 42, 9, "reply-1", "你好"),
                                       "大家好")
        self.assertTrue(sent)
        bridge.action.assert_awaited_once_with("send_group_msg", {
            "group_id": 9, "message": "大家好", "auto_escape": True})

    async def test_group_voice_uses_record_for_directed_and_passive_replies(self):
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_group_ids=frozenset({9}),
                                         group_cooldown_seconds=0))
        paths = []
        async def fake_action(name, params, **kwargs):
            self.assertEqual(name, "send_group_msg")
            self.assertEqual(params["group_id"], 9)
            self.assertEqual(params["message"][0]["type"], "record")
            uri_path = unquote(urlparse(params["message"][0]["data"]["file"]).path)
            path = Path(uri_path.lstrip("/") if os.name == "nt" else uri_path)
            self.assertEqual(path.read_bytes(), b"RIFF1234WAVE")
            paths.append(path)
            return {"message_id": 1}
        bridge.action = fake_action
        with patch.object(qq_bridge, "synthesize_qq_voice", return_value=b"RIFF1234WAVE") as tts:
            self.assertTrue(await bridge.send_reply(
                Incoming("group", 42, 9, "g1", "用语音说", directed=True),
                "大家好", voice=True))
            self.assertTrue(await bridge.send_reply(
                Incoming("group", 42, 9, "g2", "普通群消息", directed=False),
                "文字回复", voice=True))
        self.assertEqual(tts.call_count, 2)
        self.assertFalse(paths[0].exists())

    async def test_group_voice_synthesis_failure_does_not_post_text(self):
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_group_ids=frozenset({9}),
                                         group_cooldown_seconds=0))
        bridge.action = AsyncMock(return_value={"message_id": 1})
        with patch.object(qq_bridge, "synthesize_qq_voice", side_effect=RuntimeError("offline")):
            self.assertFalse(await bridge.send_reply(
                Incoming("group", 42, 9, "g3", "用语音说", directed=True),
                "大家好", voice=True))
        bridge.action.assert_not_awaited()

    async def test_explicit_group_voice_request_reaches_delivery(self):
        from zhuangfy.agent_v2.planner import PlanDecision
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_group_ids=frozenset({9}),
                                         group_cooldown_seconds=0, quiet_seconds=0))
        current = Incoming("group", 42, 9, "group-voice", "用语音介绍一下自己")
        state = Conversation(current, pending=[qq_bridge.group_message_line(current)])
        bridge.send_reply = AsyncMock(return_value=True)
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn_v2", return_value=PlanDecision(
                 action="reply", confidence=.9)), \
             patch.object(qq_bridge, "invoke_stage", return_value="各位好，我是庄方宜。"):
            await bridge.process(state)
        self.assertTrue(bridge.send_reply.await_args.kwargs["voice"])

    async def test_planner_may_choose_group_voice_without_explicit_request(self):
        from zhuangfy.agent_v2.planner import PlanDecision
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_group_ids=frozenset({9}),
                                         group_cooldown_seconds=0, quiet_seconds=0))
        current = Incoming("group", 43, 9, "group-choice", "小庄，你好", directed=False)
        state = Conversation(current, pending=[qq_bridge.group_message_line(current)])
        bridge.send_reply = AsyncMock(return_value=True)
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn_v2", return_value=PlanDecision(
                 action="reply", confidence=.9, delivery="voice")), \
             patch.object(qq_bridge, "invoke_stage", return_value="你好，大家。"):
            await bridge.process(state)
        self.assertTrue(bridge.send_reply.await_args.kwargs["voice"])

    async def test_voice_is_available_to_other_admitted_private_account(self):
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings()):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42, 43}),
                                         private_cooldown_seconds=0))
        bridge.action = AsyncMock(return_value={"message_id": 1})
        with patch.object(qq_bridge, "synthesize_qq_voice", return_value=b"RIFF1234WAVE") as tts:
            self.assertTrue(await bridge.send_reply(
                Incoming("private", 43, None, "other-user", "用语音说"), "你好", voice=True))
        tts.assert_called_once_with("你好")
        self.assertEqual(bridge.action.await_args.args[0], "send_private_msg")
        self.assertEqual(bridge.action.await_args.args[1]["message"][0]["type"], "record")

    async def test_voice_channel_switches_disable_synthesis(self):
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings()):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({43}),
                                         allowed_group_ids=frozenset({9}),
                                         private_voice_enabled=False,
                                         group_voice_enabled=False,
                                         private_cooldown_seconds=0,
                                         group_cooldown_seconds=0))
        bridge.action = AsyncMock(return_value={"message_id": 1})
        with patch.object(qq_bridge, "synthesize_qq_voice") as tts:
            self.assertTrue(await bridge.send_reply(
                Incoming("private", 43, None, "disabled-p", "用语音说"), "文字", voice=True))
            self.assertTrue(await bridge.send_reply(
                Incoming("group", 43, 9, "disabled-g", "用语音说", directed=True),
                "文字", voice=True))
        tts.assert_not_called()
        self.assertTrue(all(isinstance(call.args[1]["message"], str)
                            for call in bridge.action.await_args_list))

    async def test_agent_v2_replyer_receives_social_intent(self):
        from zhuangfy.agent_v2.planner import PlanDecision
        with patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(agent_v2_enabled=True)):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         quiet_seconds=0, private_cooldown_seconds=0))
        current = Incoming("private", 42, None, "v2-affection", "好喜欢")
        state = Conversation(current, pending=[current.text])
        bridge.send_reply = AsyncMock(return_value=True)
        with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
             patch.object(qq_bridge, "load_key", return_value="test-key"), \
             patch.object(qq_bridge, "plan_turn_v2",
                          return_value=PlanDecision(
                              action="reply", confidence=0.9,
                              social_intent="对角色表达好感", reply_act="温柔接纳",
                              reply_style="short", avoid=("不要罗列图片",))), \
             patch.object(qq_bridge, "invoke_stage", return_value="我也很开心。") as model:
            await bridge.process(state)
        self.assertEqual(model.call_count, 1)
        self.assertIn("对角色表达好感", model.call_args.kwargs["emotion_context"])
        self.assertIn("不要罗列图片", model.call_args.kwargs["emotion_context"])
        bridge.send_reply.assert_awaited_once()

    async def test_continuation_bubble_is_one_logical_rate_limit_slot(self):
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings()):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         private_cooldown_seconds=0, quiet_seconds=0))
        incoming = Incoming("private", 42, None, "m5", "你好")
        bridge.action = AsyncMock(return_value={"message_id": 1})
        sent, uncertain = await bridge._send_reply_parts(incoming, ("第一段。", "第二段。"))
        self.assertEqual((sent, uncertain), (2, False))
        self.assertEqual(bridge.action.await_count, 2)
        self.assertEqual(len(bridge.limiter.sent_hours[incoming.scope]), 1)

    async def test_injected_synthesis_is_not_given_transport_or_identity(self):
        voice = Mock(return_value=b"RIFF1234WAVE")
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings()):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         private_cooldown_seconds=0), synthesize=voice)
        bridge.action = AsyncMock(return_value={"message_id": 1})
        incoming = Incoming("private", 42, None, "1", "voice")
        self.assertTrue(await bridge.send_reply(incoming, "hello", voice=True))
        voice.assert_called_once_with("hello")
        bridge.action.assert_awaited_once()
        self.assertEqual(bridge.action.await_args.args[1]["message"][0]["type"], "record")

    async def test_voice_reply_uses_record_segment_once_and_cleans_temporary_wav(self):
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings()):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         private_cooldown_seconds=0))
        incoming = Incoming("private", 42, None, "1", "给我听听")
        paths = []
        async def fake_action(name, params, **kwargs):
            self.assertEqual(name, "send_private_msg")
            self.assertEqual(params["message"][0]["type"], "record")
            url = params["message"][0]["data"]["file"]
            uri_path = unquote(urlparse(url).path)
            path = Path(uri_path.lstrip("/") if os.name == "nt" else uri_path)
            self.assertTrue(path.is_file())
            self.assertEqual(path.read_bytes(), b"RIFF1234WAVE")
            paths.append(path)
            return {"message_id": 1}
        bridge.action = fake_action
        with patch.object(qq_bridge, "synthesize_qq_voice", return_value=b"RIFF1234WAVE"):
            self.assertTrue(await bridge.send_reply(incoming, "你好", voice=True))
        self.assertEqual(len(paths), 1)
        self.assertFalse(paths[0].exists())

    async def test_voice_synthesis_failure_falls_back_to_single_text_reply(self):
        with patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings()):
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         private_cooldown_seconds=0))
        bridge.action = AsyncMock(return_value={"message_id": 1})
        with patch.object(qq_bridge, "synthesize_qq_voice", side_effect=RuntimeError("offline")):
            self.assertTrue(await bridge.send_reply(Incoming("private", 42, None, "1", "你好"),
                                                    "文字回退", voice=True))
        bridge.action.assert_awaited_once_with("send_private_msg", {
            "user_id": 42, "message": "文字回退", "auto_escape": True})

    async def test_private_forget_command_clears_both_scoped_stores(self):
        from dialogue_context import DialogueContext
        from member_memory import MemberKey
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "cognition_settings.json").write_text(
                json.dumps({"memory_private_ids": [42], "persist_private_ids": [42]}),
                encoding="utf-8")
            with patch.object(qq_bridge, "ROOT", root):
                bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                             private_cooldown_seconds=0, quiet_seconds=0))
                bridge.bot_id = 88
                identity = MemberKey(88, 42)
                bridge.member_store.apply(identity, [{"id": 2}],
                    {"profile_add": [{"text": "用户喜欢编程", "evidence": "我喜欢编程"}]})
                context = DialogueContext()
                context.commit("代码遇到问题", "我帮你看看")
                bridge.context_store.save("bot:88:private:0:42", context)
                incoming = Incoming("private", 42, None, "1", "/forget_me")
                state = Conversation(incoming, pending=["/forget_me"], context=context)
                bridge.send_reply = AsyncMock(return_value=True)
                await bridge.process(state)
                self.assertEqual(bridge.member_store.snapshot(identity), "")
                self.assertFalse(bridge.context_store.load("bot:88:private:0:42").history)
                self.assertFalse(state.context.history)
                bridge.send_reply.assert_awaited_once()

    async def test_private_reply_receives_only_its_own_member_profile(self):
        from member_memory import MemberKey
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "cognition_settings.json").write_text(
                json.dumps({"memory_private_ids": [42]}), encoding="utf-8")
            with patch.object(qq_bridge, "ROOT", root):
                bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                             private_cooldown_seconds=0, quiet_seconds=0))
                bridge.bot_id = 88
                bridge.member_store.apply(MemberKey(88, 42), [{"id": 1}], {
                    "profile_add": [{"text": "用户在学习 C++", "evidence": "我在学习 C++"}],
                })
                bridge.member_store.apply(MemberKey(89, 42), [{"id": 2}], {
                    "profile_add": [{"text": "另一个机器人账号的秘密", "evidence": "我的秘密"}],
                })
                seen = {}
                def fake_chat(_stage, _settings, _key, _history, _message, **kwargs):
                    seen["notes"] = kwargs.get("context_notes", "")
                    return "我们继续聊吧"
                incoming = Incoming("private", 42, None, "123", "你好")
                state = Conversation(incoming, pending=["你好"])
                bridge.send_reply = AsyncMock(return_value=True)
                with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
                     patch.object(qq_bridge, "load_key", return_value="test-key"), \
                     patch.object(qq_bridge, "invoke_stage", side_effect=fake_chat):
                    await bridge.process(state)
                self.assertIn("用户在学习 C++", seen["notes"])
                self.assertNotIn("另一个机器人账号的秘密", seen["notes"])
                bridge.send_reply.assert_awaited_once()

    async def test_lore_question_passes_skill_file_as_separate_reply_evidence(self):
        from zhuangfy.agent_v2.planner import PlanDecision
        from zhuangfy.agent_v2.character_skill_tool import TOOL_NAME
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(qq_bridge, "PROJECT_DATA", Path(directory)), \
             patch.object(qq_bridge.PlannerSettings, "load",
                          return_value=PlannerSettings(
                              agent_v2_enabled=True, agent_v3_enabled=True,
                              agent_v2_tools_enabled=True,
                              character_knowledge_v1_enabled=True)):
            root = Path(directory) / "character-skill"
            (root / "references" / "knowledge").mkdir(parents=True)
            (root / "SKILL.md").write_text(
                "---\nname: zhuang-fangyi-agent\n---\n", encoding="utf-8")
            (root / "references" / "knowledge" / "relationships.md").write_text(
                "# 人物关系\n## 弭弗\n- 护卫。\n", encoding="utf-8")
            bridge = QqBridge(QqSettings(allowed_private_ids=frozenset({42}),
                                         private_cooldown_seconds=0, quiet_seconds=0))
            bridge.bot_id = 88
            seen = {}
            def fake_chat(_stage, _settings, _key, _history, _message, **kwargs):
                seen.update(kwargs)
                return "弭弗在武陵负责护卫。"
            state = Conversation(Incoming("private", 42, None, "skill-test", "武陵共事的人？"),
                                 pending=["武陵共事的人？"])
            bridge.send_reply = AsyncMock(return_value=True)
            plans = [PlanDecision(action="tool", confidence=0.9,
                                  tool_name=TOOL_NAME,
                                  tool_arguments={"document": "relationships"}),
                     PlanDecision(action="reply", confidence=0.9)]
            with patch.object(qq_bridge, "load_settings",
                              return_value=LlmSettings(system_prompt="你是庄方宜。")), \
                 patch.object(qq_bridge, "load_key", return_value="test-key"), \
                 patch.object(qq_bridge, "invoke_stage", side_effect=fake_chat), \
                 patch.object(qq_bridge, "plan_turn_v3", side_effect=plans) as planner, \
                 patch("zhuangfy.persona.skill_reference.skill_root",
                       return_value=root):
                await bridge.process(state)
            self.assertEqual(planner.call_count, 2)
            self.assertIn("## 弭弗\n- 护卫。", seen["skill_context"])
            self.assertNotIn("## 弭弗", seen.get("context_notes", ""))
            bridge.send_reply.assert_awaited_once()

    async def test_mock_snowluma_receives_one_reply_and_ignores_duplicate(self):
        sent = asyncio.Event()
        actions = []

        async def fake_snowluma(ws):
            try:
                async for raw in ws:
                    request = json.loads(raw)
                    actions.append(request)
                    if request["action"] == "get_login_info":
                        await ws.send(json.dumps({"status": "ok", "retcode": 0,
                                                  "data": {"user_id": 88}, "echo": request["echo"]}))
                        event = {"post_type": "message", "message_type": "private",
                                 "user_id": 42, "message_id": 123,
                                 "message": [{"type": "text", "data": {"text": "你好"}}]}
                        await ws.send(json.dumps(event, ensure_ascii=False))
                        await ws.send(json.dumps(event, ensure_ascii=False))
                    elif request["action"] == "send_private_msg":
                        await ws.send(json.dumps({"status": "ok", "retcode": 0,
                                                  "data": {"message_id": 456}, "echo": request["echo"]}))
                        sent.set()
            except ConnectionClosed:
                pass

        async with serve(fake_snowluma, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            settings = QqSettings(ws_url=f"ws://127.0.0.1:{port}/",
                                  allowed_private_ids=frozenset({42}),
                                  private_cooldown_seconds=0, quiet_seconds=0)
            with patch.object(qq_bridge, "load_settings", return_value=LlmSettings()), \
                 patch.object(qq_bridge, "load_key", return_value="test-key"), \
                 patch.object(qq_bridge.PlannerSettings, "load", return_value=PlannerSettings()), \
                 patch.object(qq_bridge, "invoke_stage", return_value="你好，我是庄方宜"), \
                 patch.object(qq_bridge, "IDENTITY_FILE", Path(tempfile.gettempdir()) / "shimano-test-qq-identity.json"):
                bridge = QqBridge(settings)
                task = asyncio.create_task(bridge.run_forever())
                try:
                    await asyncio.wait_for(sent.wait(), timeout=5)
                    await asyncio.sleep(0.05)
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            self.assertEqual([item["action"] for item in actions],
                             ["get_login_info", "send_private_msg"])
            self.assertEqual(actions[1]["params"]["user_id"], 42)
            self.assertEqual(actions[1]["params"]["message"], "你好，我是庄方宜")


if __name__ == "__main__":
    unittest.main()
