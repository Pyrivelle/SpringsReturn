"""Deterministic group decisions. No QQ credentials, clocks, or external inference."""
import json
import time
import unittest
from unittest.mock import patch

from zhuangfy.application.direct import _group_payload
from zhuangfy.channels.qq.direct import admitted
from zhuangfy.channels.qq.onebot import Incoming, QqSettings, ReplyLimiter
from zhuangfy.channels.qq.participation import GroupWindow, PACES
from zhuangfy.host.events import freeze
from zhuangfy.llm.group import decode, selection


def incoming(mid, text="大家想聊哪部电影", user=202, **kwargs):
    return Incoming("group", user, 404, str(mid), text, directed=False, **kwargs)


def event(body, **fields):
    return dict({"message_type": "group", "post_type": "message", "self_id": 101,
                 "group_id": 404, "message_id": 42, "user_id": 202, "message": body}, **fields)


class GroupParticipation(unittest.TestCase):
    def setUp(self):
        self.settings = QqSettings.from_dict({
            "allowed_group_ids": [404, 405], "group_participation": {"404": "balanced"},
        })
        self.window = GroupWindow(PACES["balanced"])
        self.limits = ReplyLimiter(self.settings)
        self.draw = self.enterContext(patch("zhuangfy.channels.qq.participation.random.random", return_value=0))

    def test_old_profile_and_new_groups_require_a_real_mention(self):
        old = QqSettings.from_dict({
            "allowed_group_ids": [404], "passive_group_ids": [404], "group_reply_frequency": 1,
        })
        self.assertIsNone(admitted(event("庄方宜在吗"), 101, old))
        self.assertTrue(admitted(event("[CQ:at,qq=101]你好"), 101, old).directed)
        self.assertIsNone(admitted(event("庄方宜在吗", group_id=405), 101, self.settings))
        self.assertTrue(admitted(event("有人知道吗"), 101, self.settings))
        for modes in (True, [], {"405": "balanced"}, {"404": True}, {"0404": "quiet"}, {"404": "oops"}):
            with self.subTest(modes=modes), self.assertRaises(ValueError):
                QqSettings.from_dict({"allowed_group_ids": [404], "group_participation": modes})

    def test_no_ambient_media_other_targets_unauthenticated_or_stale_events(self):
        for fields in (dict(self_id=909), dict(user_id=101), dict(group_id=900), dict(message_id=True),
                       dict(user_id=202.0), dict(sender={"user_id": 888}), dict(sub_type="anonymous"),
                       dict(anonymous={"name": "x"}), dict(sub_type="notice"), dict(time=time.time()-120),
                       dict(time=time.time()+3600), dict(sub_type="unknown")):
            self.assertIsNone(admitted(event("群里在说什么", **fields), 101, self.settings))
        for body in ("[CQ:at,qq=303]庄方宜", "[CQ:at,qq=all]说句话", "[CQ:face,id=1]文字",
                     "[CQ:image,file=x]文字", "[CQ:record,file=x]文字", "[CQ:reply,id=]文字"):
            self.assertIsNone(admitted(event(body), 101, self.settings))
        for kind in ("at", "record", "video", "file", "face", "image", "unknown"):
            body = [{"type": "text", "data": {"text": "庄方宜"}},
                    {"type": kind, "data": {"qq": "all", "file": "x"}}]
            self.assertIsNone(admitted(event(body), 101, self.settings))
        for text in ("/retry", "/skill wuling", "#命令", "@朋友 你好", "哈啊哈", "👍", "嗯。"):
            self.assertFalse(self.window.push(incoming(1, text), 10))
        self.assertIsNone(self.window.pending)
        self.draw.assert_not_called()

    def test_context_size_is_whitelist_scoped_and_never_implicitly_enabled(self):
        for settings in ([], 30, {"405": 30}, {"404": True}, {"404": 0}, {"404": 31},
                         {"404": "30"}, {"0404": 4}, {"404": 1.0}, {"404": -1}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                QqSettings.from_dict({"allowed_group_ids": [404], "group_context_messages": settings})
        cfg = QqSettings.from_dict({"allowed_group_ids": [404, 405], "group_context_messages": {"404": 30}})
        self.assertEqual(cfg.context_size(404), 30)
        self.assertEqual(cfg.group_mode(404), "mention")
        self.assertEqual(cfg.context_size(405), 0)
        self.assertIsNone(admitted(event("新话题", group_id=405), 101, cfg))
        self.assertFalse(admitted(event("新话题"), 101, cfg).directed)

    def test_new_ring_keeps_thirty_preceding_turns_across_quiet_periods(self):
        w = GroupWindow(PACES["balanced"], 30)
        for i in range(35):
            # Each observation is still in the ring even though it missed the sample.
            self.draw.return_value = .99
            self.assertTrue(w.push(incoming(i, f"发言{i:02d}", user=202 + i % 2), i * 20))
            self.assertIsNone(w.select(i * 20 + 7, self.limits))
        self.assertEqual(w.buffered, 30)
        self.draw.return_value = 0.
        question = incoming(35, "现在要接话吗")
        w.push(question, 960)
        batch = w.select(963, self.limits)
        context = w.context(question, 963, batch.previous)
        self.assertEqual([line.split("　")[-1] for line in context.splitlines()],
                         [f"发言{i:02d}" for i in range(5, 35)])
        self.assertNotIn(question.text, context)
        w.confirmed("reply", "收到的回复", 965)
        self.assertFalse(w.push(incoming(36, "已经过期的引用", reply_to="reply"), 1200))
        self.assertIn("庄方宜　收到的回复", w.context(incoming(37), 1200))
        self.assertNotIn("收到的回复", self.window.context(incoming(38), 1200))

    def test_mention_only_ring_keeps_quiet_acknowledgements_without_waking(self):
        w = GroupWindow(None, 30)
        for text, mid in (("请问庄方宜", 1), ("收到", 2), ("重复消息", 2), ("嗯", 3)):
            self.assertFalse(w.push(incoming(mid, text), mid))
        for blocked in (incoming(4, "/retry"), incoming(5, "[图片]", plain=False),
                        incoming(6, "回复他人", reply_to="someone")):
            self.assertFalse(w.push(blocked, 5))
        self.assertFalse(w.pending)
        self.assertEqual(w.buffered, 3)
        self.assertEqual(len(w.context(incoming(10), 800).splitlines()), 3)
        self.assertFalse(w.select(900, self.limits))
        self.draw.assert_not_called()

    def test_long_unicode_and_json_escaping_fit_the_host_without_losing_a_line(self):
        question = "🌸" * 1500
        original = "\n".join(f"群友{i}　" + '星🌛"\\' * 42 for i in range(30))
        payload = freeze(_group_payload(question, "chat", original))
        self.assertEqual(payload["text"], question)
        lines = payload["group_context"].splitlines()
        self.assertEqual(len(lines), 30)
        self.assertTrue(all(line.startswith(f"群友{i}　") for i, line in enumerate(lines)))
        self.assertTrue(all(line.endswith("…") for line in lines))
        short = "本条发言者　星星\n庄方宜　晚安"
        self.assertEqual(_group_payload("好", "name", short)["group_context"], short)

    def test_natural_batching_and_exact_probability_boundary(self):
        w = self.window
        self.assertTrue(w.push(incoming(1), 0))
        self.assertEqual(w.pending.due, 2.5)
        self.assertTrue(w.push(incoming(2), 1))
        self.assertEqual(w.pending.due, 3.5)
        self.assertFalse(w.push(incoming(2), 2))
        self.assertTrue(w.push(incoming(3, user=303), 2.1))
        self.assertEqual(w.pending.due, 3.1)
        self.assertIsNone(w.select(3, self.limits))
        self.draw.assert_not_called()
        self.draw.return_value = .25
        self.assertIsNone(w.select(3.1, self.limits))
        self.assertIsNone(w.select(7, self.limits))
        self.draw.assert_called_once()
        w.push(incoming(4, "有人有建议吗"), 8)
        self.assertEqual(w.pending.due, 14)
        self.draw.return_value = .249999
        self.assertEqual(w.select(14, self.limits).message.message_id, "4")
        self.assertEqual(self.draw.call_count, 2)
        self.assertAlmostEqual(PACES["quiet"].probability, .09)
        self.assertAlmostEqual(PACES["lively"].probability, .49)
        self.assertIsNone(w.select(600, self.limits))

    def test_maximum_wait_and_priority_with_split_name(self):
        w = self.window
        for i in range(10):
            w.push(incoming(i), i)
        self.assertEqual(w.pending.due, 10)
        self.assertEqual(w.select(10, self.limits).count, 10)
        self.draw.reset_mock()
        w.push(incoming(11, "庄方宜，"), 30)
        w.push(incoming(12, "有什么推荐吗"), 31)
        w.push(incoming(13, "另一位群友在聊天", 303), 31.5)
        self.assertEqual(w.pending.due, 32)
        batch = w.select(32, self.limits)
        self.assertEqual((batch.cue, batch.message.message_id), ("name", "12"))
        self.draw.assert_not_called()
        self.assertTrue(w.push(incoming(14), 40))
        w.mention(Incoming("group", 202, 404, "15", "问你"), 41)
        self.assertIsNone(w.pending)
        self.assertIsNone(w.select(100, self.limits))

    def test_ephemeral_quote_and_speaker_labels_are_local(self):
        w = self.window
        q = incoming(2, "还有呢", reply_to="900")
        self.assertFalse(w.push(q, 1))
        w.confirmed("900", "刚看完。", 2)
        other = GroupWindow(PACES["balanced"])
        self.assertFalse(other.push(q, 3))
        w.push(incoming(3, "刚才聊到哪了", 303, nickname="private-nickname"), 3)
        w.push(incoming(4, "昨天的电影", 202), 3.1)
        self.assertTrue(w.push(q, 3.2))
        self.assertEqual(w.select(6, self.limits).cue, "quote")
        self.draw.assert_not_called()
        ctx = w.context(q, 6)
        self.assertIn("庄方宜　刚看完。", ctx)
        self.assertIn("本条发言者　昨天的电影", ctx)
        self.assertIn("群友1　刚才聊到哪了", ctx)
        for fragment in ("202", "303", "900", "private-nickname", "还有呢"):
            self.assertNotIn(fragment, ctx)
        self.assertEqual(w.context(q, 185), "")
        self.assertFalse(w.push(incoming(6, reply_to="900"), 185))

    def test_window_includes_later_answers_and_acknowledgements_in_order(self):
        from zhuangfy.llm.group import discussion

        w = GroupWindow(PACES["balanced"], 30)
        for i in range(30):
            w.push(incoming(i, f"发言{i:02d}", user=303), i)
        self.assertTrue(w.push(incoming(30, "方宜，怎么冻结表头？"), 30))
        self.assertTrue(w.push(incoming(31, "点视图，冻结首行。", user=303), 30.15))
        self.assertFalse(w.push(incoming(32, "谢谢"), 30.4))
        batch = w.select(32.2, self.limits)
        context, after = w.observation(batch, 32.2)
        self.assertEqual(after, 2)
        pos = len(context.splitlines()) + 1 - after
        rows = json.loads(discussion(context, batch.message.text, pos))
        self.assertEqual(len(rows), 31)
        self.assertEqual(rows[0][2], "发言02")
        self.assertEqual([item[2] for item in rows[-3:]], ["方宜，怎么冻结表头？", "点视图，冻结首行。", "谢谢"])
        self.assertEqual(rows[-3][1], rows[-1][1])
        self.assertNotEqual(rows[-2][1], rows[-1][1])
        self.assertNotIn("本条发言者", str(rows))
        with self.assertRaises(ValueError):
            selection('{"speak":true,"target":2,"text":"别回自己"}', "庄方宜　看过了", 1)
        self.assertEqual(selection('{"speak":true,"target":1,"text":"看过了"}', "庄方宜　看过了", 1), ("", 0))

    def test_spacing_reserves_room_for_direct_questions_and_shares_hourly_cap(self):
        w = self.window
        for i in range(6):
            self.limits.mark_sent(incoming(i), i * 100)
        w.push(incoming(7), 700)
        self.assertIsNone(w.select(703, self.limits))
        self.draw.assert_not_called()
        w.push(incoming(8, "小庄，你觉得呢"), 704)
        self.assertTrue(w.select(706, self.limits))
        for i in range(2):
            self.limits.mark_sent(incoming(9 + i, user=303), 710 + i * 20)
        w.push(incoming(12, "方宜，有空吗"), 780)
        self.assertIsNone(w.select(782, self.limits))
        self.assertTrue(self.limits.check(incoming(13), 800)[1])
        self.assertFalse(self.limits.check(Incoming("group", 202, 405, "13", "问"), 800)[1])
        self.assertFalse(self.limits.check(incoming(14), 3600)[1])

    def test_view_gap_reply_gap_and_expired_batches(self):
        w = self.window
        w.push(incoming(1), 0)
        batch = w.select(3, self.limits)
        self.assertIsNotNone(batch)
        w.push(incoming(2), 4)
        self.assertIsNone(w.select(10, self.limits))
        self.limits.mark_sent(batch.message, 12)
        w.push(incoming(3), 40)
        self.assertIsNone(w.select(43, self.limits))
        w.push(incoming(4), 105)
        self.assertIsNotNone(w.select(108, self.limits))
        w.push(incoming(5), 160)
        self.assertIsNone(w.select(206, self.limits))
        self.assertEqual(self.draw.call_count, 2)

    def test_declining_often_still_bounds_model_cost(self):
        for i in range(20):
            t = i * 185
            self.window.push(incoming(i), t)
            self.assertIsNotNone(self.window.select(t + 3, self.limits))
        self.window.push(incoming(20), 3550)
        self.assertIsNone(self.window.select(3553, self.limits))
        for i in range(5):
            t = 3555 + i * 9
            self.window.push(incoming(21+i, "小庄，你来吗"), t)
            self.assertEqual(bool(self.window.select(t + 2, self.limits)), i < 4)
        self.assertEqual(self.draw.call_count, 20)
        self.window.push(incoming(100), 3700)
        self.assertIsNone(self.window.select(3703, self.limits))
        self.window.push(incoming(101), 7300)
        self.assertIsNotNone(self.window.select(7303, self.limits))

    def test_busy_hour_does_not_spend_the_entire_budget_at_the_start(self):
        stamps = []
        for t in range(0, 3600, 10):
            msg = incoming(t)
            self.window.push(msg, t)
            at = self.window.pending.due
            if self.window.select(at, self.limits):
                self.limits.mark_sent(msg, at)
                stamps.append(at)
        self.assertEqual(len(stamps), 6)
        self.assertGreaterEqual(stamps[-1] - stamps[0], 48 * 60)
        self.assertTrue(all(b - a >= 90 for a, b in zip(stamps, stamps[1:])))

    def test_restore_monotonic_time_after_restart_never_restores_text(self):
        msg = incoming(1, "这句话不会保存到限频配置")
        self.window.push(msg, 20)
        self.window.select(23, self.limits)
        self.limits.mark_sent(msg, 25.)
        data = self.limits.snapshot(404, now=26., wall=5001.)
        self.assertEqual(data, {"sent": [5000.], "views": [4998.]})
        restored = ReplyLimiter(self.settings)
        restored.restore(404, data, now=1., wall=5006.)
        self.assertEqual(restored.check(msg, 1.), (6, False))
        self.assertEqual(list(restored.view_hours[404]), [-7.])
        expired = ReplyLimiter(self.settings)
        expired.restore(404, data, now=0., wall=8600.)
        self.assertEqual(expired.check(msg, 0.), (0, False))
        self.assertFalse(expired.view_hours[404])

    def test_only_unambiguous_short_replies_are_sendable(self):
        self.assertEqual(decode('{"speak":true,"target":1,"text":" 好呀。 "}'), "好呀。")
        self.assertEqual(selection('{"speak":true,"text":"果然都是雨天。"}', "", 1), ("果然都是雨天。", 0))
        self.assertEqual(decode('{"speak":false}'), "")
        for raw in ('{"speak":false,"text":"算了"}', '{"speak":true,"speak":false}',
                    '{"speak":true,"target":null,"text":"无效"}', '{"speak":1,"target":1,"text":"混淆"}', '直接说话', '[]',
                    '{"speak":true,"target":1,"text":"[CQ:at,qq=all]"}',
                    '{"speak":true,"target":1,"text":"  "}', json.dumps({"speak": True, "target": 1, "text": "x" * 241}),
                    '{"speak":true,"target":1,"text":"\\u0000"}', '{"speak":true,"target":1,"text":"ok","tool":"x"}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                decode(raw)
