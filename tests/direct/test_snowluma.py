"""Exercise the real WebSocket adapter against an isolated, local OneBot peer."""
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from websockets.asyncio.server import serve

from zhuangfy.application.direct import Address, DirectRuntime, OwnerLink
from zhuangfy.channels.qq import direct, onebot, participation
from zhuangfy.core.contact import Contact
from zhuangfy.core.transcript import Transcript
from zhuangfy.llm.direct import Completion, respond as generate
from zhuangfy.llm.providers import LlmSettings
from zhuangfy.llm.routes import ModelRoutes


def message(text="hello", mid=1, **fields):
    return {"post_type": "message", "message_type": "private", "self_id": 101, "user_id": 202,
            "message": text, "message_id": mid, **fields}


async def until(check):
    async with asyncio.timeout(4):
        while not check():
            await asyncio.sleep(0.01)


class SnowLuma(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, ZHUANGFY_DATA_DIR=str(self.tmp)))
        self.store = Transcript(self.tmp / "direct" / "chat.db")
        self.app = DirectRuntime(self.store, OwnerLink(101, 202))
        self.room = self.app.primary
        self.online, self.done = asyncio.Event(), asyncio.Event()
        self.actions, self.status, self.notices, self.calls = [], [], [], []
        self.fail_at, self.login = -1, 101
        self.login_name, self.own_info, self.lookups = "", {}, []
        self.early, self.answer = [], "收到"
        self.close_codes = []
        self.entry = None

        def respond(store, event, **kwargs):
            self.calls.append((event.payload["text"], kwargs["personal"], store.recent(event.session_id, 3)))
            return Completion(self.answer, "test")

        self.model = self.enterContext(patch("zhuangfy.llm.direct.respond", side_effect=respond))
        await self.app.start()
        self.addAsyncCleanup(self.app.close)
        server = await self.enterAsyncContext(serve(self.peer, "127.0.0.1", 0))
        self.settings = onebot.QqSettings(
            ws_url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/",
            allowed_private_ids=frozenset({202, 303}), allowed_group_ids=frozenset({404}),
            private_cooldown_seconds=0)
        self.config = self.enterContext(patch.object(onebot.QqSettings, "load", return_value=self.settings))
        self.enterContext(patch.object(onebot, "load_snowluma_token", return_value=""))
        self.enterContext(patch.object(direct.Connection, "_space", return_value=None))
        self.addAsyncCleanup(self.stop)

    async def peer(self, ws):
        self.ws = ws
        try:
            async for raw in ws:
                command = json.loads(raw)
                if command["action"] == "get_login_info":
                    for event in self.early:
                        await self.send(event)
                    data = {"user_id": self.login, "nickname": self.login_name}
                elif command["action"] == "get_group_member_info":
                    self.lookups.append(command["params"])
                    data = self.own_info(command["params"]) if callable(self.own_info) else self.own_info
                else:
                    self.actions.append(command)
                    data = {} if len(self.actions) == self.fail_at else {"message_id": len(self.actions)}
                await ws.send(json.dumps(dict(status="ok", retcode=0, echo=command["echo"], data=data)))
        finally:
            self.close_codes.append(ws.close_code)
            self.done.set()

    async def send(self, event):
        await self.ws.send(json.dumps(event))

    async def start(self, *, expect_online=True):
        def report(state):
            self.status.append(state)
            if state == "online":
                self.online.set()

        self.entry = asyncio.create_task(self.app.bridge(report, self.notices.append))
        await until(lambda: self.online.is_set() or self.entry.done())
        self.assertEqual(self.online.is_set(), expect_online, self.notices)

    async def stop(self):
        if self.entry is not None:
            self.entry.cancel()
            await asyncio.gather(self.entry, return_exceptions=True)

    async def test_owner_admission_replay_desktop_and_isolated_group(self):
        self.early = [message("early"), message("early"), message("spoof", 2, user_id=303,
                                                                    sender={"user_id": 202})]
        await self.start()
        for event in (message(mid=3, user_id=505), message(mid=4, self_id=999),
                      message(mid=5, sub_type="group"), message(mid=6, user_id=202.5),
                      message(mid=7, message_type="group", group_id=404)):
            await self.send(event)
        await until(lambda: self.store.recent(self.room, 1))
        await self.app.desktop(self.room, "desktop", lambda _: asyncio.sleep(0, result=True))
        await self.send(message("from QQ", 8))
        await self.send(message("other", 9, user_id=303))
        await self.send(message("[CQ:at,qq=101]group", 10, message_type="group", group_id=404))
        await until(lambda: len(self.actions) == 4 and len(self.store.recent(self.room, 4)) == 6)
        self.assertEqual(len(self.calls), 5)
        self.assertEqual({a[0] for a in self.calls}, {"early", "desktop", "from QQ", "group", "other"})
        self.assertEqual(next(a[2] for a in self.calls if a[0] == "from QQ")[-2]["content"], "desktop")
        for text, personal, history in self.calls:
            if text in ("group", "other"):
                self.assertFalse(personal)
                self.assertFalse(history)
        targets = [a["params"].get("group_id") or a["params"]["user_id"] for a in self.actions]
        self.assertCountEqual(targets, [202, 202, 303, 404])
        self.assertTrue(all(a["params"]["auto_escape"] for a in self.actions))
        self.store.clear(self.room)
        await self.send(message("early"))
        await self.send(message("after clear", 11))
        await until(lambda: len(self.actions) == 5)
        self.assertEqual(self.calls[-1][0], "after clear")

    def natural(self, *, delay=.05, draw=0):
        self.config.return_value = replace(self.settings, group_participation=((404, "balanced"),),
                                           allowed_group_ids=frozenset({404, 405}))
        self.enterContext(patch.multiple(participation, QUIET=delay, ACTIVE=delay, OTHER=delay,
                                         SAME=delay, CALLED=delay))
        self.enterContext(patch.object(participation.random, "random", return_value=draw))
        self.model.side_effect = generate
        self.enterContext(patch("zhuangfy.llm.direct.load_routes", return_value=ModelRoutes()))
        self.enterContext(patch("zhuangfy.llm.direct.load_settings", return_value=LlmSettings(
            "custom", "http://127.0.0.1:8999/v1", "fixture", "private card")))
        self.enterContext(patch("zhuangfy.llm.direct.load_key", return_value=""))
        self.stage = self.enterContext(patch("zhuangfy.llm.direct.invoke_stage",
                                            return_value='{"speak":true,"target":1,"text":"建议看看北边的星空。"}'))

    @staticmethod
    def group(text, mid, user=202, group=404, **extra):
        return message(text, mid, message_type="group", group_id=group, user_id=user, **extra)

    def enriched(self, *, delay=.06, extra=(), draw=0):
        self.natural(delay=delay, draw=draw)
        self.config.return_value = replace(self.config.return_value, group_cooldown_seconds=0,
                                           group_context_messages=((404, 30),),
                                           group_features=((404, ("planner", "names", "references", *extra)),))

    async def test_activity_tracks_skips_listening_and_missing_ack_without_text(self):
        from zhuangfy.observability.group_activity import Journal
        journal = Journal(self.store.path)
        self.enriched(draw=1, delay=.04)
        await self.start()
        await self.send(self.group("跳过这则样例", 1))
        await until(lambda: journal.read())
        self.assertEqual(journal.read()[0][-1].result, "sample")
        self.stage.side_effect = ['{"action":"stop","reason":"closed","focus":[1]}',
                                  '{"action":"reply"}', "发出但未确认"]
        await self.send(self.group("[CQ:at,qq=101]演示短句", 2))
        await until(lambda: len(journal.read()) == 2)
        _, scope, key, record = journal.read()[0]
        self.assertEqual((record.cue, record.result, record.action, record.writer), ("at", "quiet", "stop", 0))
        self.assertEqual(key, self.store.stream()[0].id)
        from zhuangfy.desktop.stream import entry
        self.assertEqual((record.position, record.focus, record.reason), (2, (1,), "closed"))
        self.assertFalse(self.app.group_views.get("wrong group", key))
        view = self.app.group_views.get(scope, key)
        rendered = entry(self.store.stream()[0], "庄方宜", self.room, None, record, view)
        for label in ("这段话题已经收尾", "展开本轮 2 条消息", "模型关注", "触发", "跳过这则样例", "演示短句"):
            self.assertIn(label, rendered)
        self.assertEqual(self.stage.call_count, 1)
        self.assertFalse(self.store.stream()[0].text)
        self.app.group_views.clear(scope)
        self.assertFalse(self.app.group_views.get(scope, key))
        self.fail_at = 1
        await self.send(self.group("[CQ:at,qq=101]再演示一次", 3))
        await until(lambda: len(journal.read()) == 3)
        record = journal.read()[0][-1]
        self.assertEqual((record.result, record.writer), ("uncertain", 1))
        for value in ("演示短句", "发出但未确认", "再演示一次", "跳过这则样例"):
            self.assertNotIn(value.encode(), journal.path.read_bytes())

    async def test_scoped_shared_public_recall_uses_acked_moments_and_live_membership(self):
        self.enriched(extra=("profiles", "profile_topics", "shared_public", "attention"))
        self.own_info = lambda params: dict(params)
        book = direct.GroupProfiles(self.store.path)
        scope = direct.group_key(101, 404)
        content = "我一直对星空摄影感兴趣。"
        def answer(*args, **kwargs):
            if not kwargs.get("public_discussion"):
                return "主会话回答"
            if "本次表达参考" in args[4]:
                return '{"text":"拍星空，试试长曝光吧。","point":"长曝光"}'
            return json.dumps({"action":"reply", "moment":{"row":1,"topic":"星空摄影"},
                               "profile":[{"kind":"interest","value":"星空摄影","row":1,"quote":content}]},
                              ensure_ascii=False)
        self.stage.side_effect = answer
        await self.start()
        await self.send(self.group(content, 99, user=303, sender={"nickname":"小清"}))
        await until(lambda: any("更新 1 项" in s for s in self.notices))
        self.assertEqual(self.actions[0]["params"]["message"], "拍星空，试试长曝光吧。")
        self.assertEqual(book.moments(scope)[0][2:], ("星空摄影", "长曝光"))
        self.assertNotIn("private card", self.stage.call_args_list[0].kwargs["system_prompt"])
        await self.app.desktop(self.room, "今天群里聊了什么？", lambda _: asyncio.sleep(0, result=True))
        args = self.stage.call_args.kwargs
        self.assertIn("长曝光", args["context_notes"])
        self.assertNotIn("小清", args["context_notes"])
        self.assertNotIn("tools", args)
        self.assertFalse(args["desktop_reply"])
        self.assertEqual(self.store.page(self.room)[-1].scope, "private_shared_v1")
        self.assertFalse(self.store.recent(self.room, 4))
        await self.send(message("小清有什么爱好？", 101))
        await until(lambda: len(self.actions) == 2)
        self.assertIn("星空摄影", self.stage.call_args.kwargs["context_notes"])
        self.assertNotIn("长曝光", self.stage.call_args.kwargs["context_notes"])
        self.assertTrue(all(q["no_cache"] for q in self.lookups))
        self.assertEqual({q["user_id"] for q in self.lookups}, {101,202})
        queries = len(self.lookups)
        await self.send(message("小清有什么爱好？", 102, user_id=303))
        await until(lambda: len(self.actions) == 3)
        self.assertNotIn("星空摄影", str(self.stage.call_args))
        self.assertEqual(len(self.lookups), queries)
        self.own_info = {"group_id":404, "user_id":101}
        await self.app.desktop(self.room, "今天群里聊了什么？", lambda _: asyncio.sleep(0, result=True))
        self.assertNotIn("长曝光", str(self.stage.call_args))
        self.assertNotIn("星空摄影", str(self.stage.call_args))
        record = book.inspect(scope)[0]
        moment = next(d for d in record.details if d.kind == "moment")
        self.assertTrue(book.revise(scope, record.member, moment))
        self.assertFalse(book.moments(scope))
        self.assertEqual(book.list(scope)[0].facts["interest"], "星空摄影")
        await self.stop()
        self.assertIsNone(self.app._shared)

    async def test_operator_qq_reload_reconnects_same_peer_and_keeps_engine(self):
        from types import SimpleNamespace
        from zhuangfy.desktop.controller import ChatWorker
        from zhuangfy.paths import Paths
        path = Paths.current().config_file("qq_settings.json")
        self.assertTrue(path.resolve().is_relative_to(self.tmp.resolve()))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(ws_url=self.settings.ws_url, allowed_group_ids=[404],
                                        allowed_private_ids=[202,303], private_cooldown_seconds=0)),
                        encoding="utf8")
        await self.start()
        await until(self.app.bridge_can_pause)
        manager = self.app.host._plugins
        original = manager._owners["channel.snowluma"]
        engine = manager._owners["direct.chat"]
        result = []
        self.assertEqual(await self.app.host.reload_plugin("channel.snowluma"), "busy")
        async def bridge():
            await self.app.bridge(self.status.append, self.notices.append)
        worker = SimpleNamespace(app=self.app, qq=self.entry, want_qq=True, _bridge=bridge,
                                 isInterruptionRequested=lambda: False,
                                 reloaded=SimpleNamespace(emit=lambda k, outcome: result.append(outcome)))
        await ChatWorker._reload(worker, "channel.snowluma")
        self.entry = worker.qq
        self.assertEqual(result, ["updated"])
        self.assertIsNot(manager._owners["channel.snowluma"], original)
        self.assertIs(manager._owners["direct.chat"], engine)
        await until(lambda: self.status.count("online") == 2)
        self.assertEqual(len(self.close_codes), 1)
        self.assertFalse(self.actions)
        await self.send(message("连接已恢复", 10))
        await until(lambda: len(self.actions) == 1)
        self.assertEqual(self.actions[0]["params"]["user_id"], 202)
        await until(self.app.bridge_can_pause)
        self.assertEqual(await self.app.reload_plugin("direct.chat"), "updated")
        self.assertTrue(self.app.bridge_can_pause())
        self.assertEqual(self.status.count("online"), 2)
        self.assertEqual(len(self.close_codes), 1)

    async def test_missed_declaration_review_is_text_only_and_never_sends(self):
        self.enriched(extra=("profiles", "profile_topics", "profile_review"), draw=1)
        self.enterContext(patch.object(direct, "REVIEW_DELAY", .25))
        self.stage.return_value = json.dumps({"action":"stop", "profile":[
            {"row":2, "kind":"likes", "value":"拿乌龙茶做奶茶",
             "quote":"我喜欢拿它做奶茶", "context":1}]}, ensure_ascii=False)
        await self.start()
        await self.send(self.group("电话是123456789", 21, user=303))
        await self.send(self.group("乌龙茶真香", 22, user=303))
        await self.send(self.group("我喜欢拿它做奶茶", 23, sender={"card":"别外发名片"}))
        await until(lambda: any("补充整理" in s for s in self.notices))
        self.assertTrue(any("更新 1 项" in s for s in self.notices), self.notices)
        self.assertFalse(self.actions)
        self.assertEqual(self.stage.call_count, 1)
        args = self.stage.call_args
        self.assertNotIn("123456789", args.args[4])
        self.assertNotIn("别外发名片", args.args[4])
        self.assertEqual(args.args[3], [])
        self.assertTrue(args.kwargs["public_discussion"])
        self.assertFalse(args.kwargs["routes"].reply.retries)
        self.assertFalse(self.store.stream())
        await self.send(self.group("我最近在练吉他", 24, user=303))
        await asyncio.sleep(.35)
        self.assertEqual(self.stage.call_count, 1)

    async def test_greetings_in_context_and_no_unsolicited_help_even_if_planned(self):
        self.enriched(extra=("attention",))
        self.stage.side_effect = [
            '{"action":"reply","purpose":"help","target":2,"after_reply":"continue"}',
            '{"action":"reply","purpose":"greet","target":3,"after_reply":"continue"}', "早呀。",
        ]
        await self.start()
        await self.send(self.group("大家早上好！", 11))
        await asyncio.sleep(.16)
        self.stage.assert_not_called()
        await self.send(self.group("这个软件的设置在哪里？", 12, user=303))
        await until(lambda: self.stage.call_count == 1 and self.app.bridge_can_pause())
        lines = json.loads(self.stage.call_args.args[4])["发言"]
        self.assertEqual([line["正文"] for line in lines], ["大家早上好！", "这个软件的设置在哪里？"])
        self.assertFalse(self.actions)
        await self.send(self.group("[CQ:at,qq=101]早呀", 13))
        await until(lambda: any(t.state == "delivered" for t in self.store.stream()))
        self.assertEqual(self.stage.call_count, 3)
        self.assertEqual([a["params"]["message"] for a in self.actions], ["早呀。"])
        self.assertFalse(any("群聊关注" in s for s in self.notices))

    async def test_watch_to_new_speaker_then_stop_without_silent_loop(self):
        self.enriched(extra=("attention",), draw=1)
        self.enterContext(patch.object(participation, "PRIORITY_GAP", 0))
        self.stage.side_effect = ['{"action":"watch"}', '{"action":"stop"}']
        await self.start()
        await self.send(self.group("小庄，来看流星", 11))
        await until(lambda: any("群聊关注" in s for s in self.notices))
        await self.send(self.group("那边还在下雨", 12, user=303))
        await until(lambda: self.stage.call_count == 2)
        self.assertIn("刚才对这个话题有兴趣", json.loads(self.stage.call_args.args[4])["本轮状态"]["触发"])
        await asyncio.sleep(.1)
        await self.send(self.group("天已经晴了", 13))
        await asyncio.sleep(.2)
        self.assertEqual(self.stage.call_count, 2)
        self.assertFalse(self.actions)

    async def test_direct_calls_and_confirmed_quotes_work_after_active_quota(self):
        self.enriched(extra=("attention",))
        self.enterContext(patch.object(participation, "PRIORITY_GAP", 0))
        self.config.return_value = replace(self.config.return_value, group_max_replies_per_hour=1)
        self.stage.side_effect = ['{"action":"reply"}', "风不小。", '{"action":"reply"}', "来啦。",
                                  '{"action":"reply"}', "伞在这里。", '{"action":"reply"}', "慢点。",
                                  '{"action":"reply"}', "没送出去。"]
        await self.start()
        for i, text in enumerate(("风真大", "小庄，你在吗", "[CQ:at,qq=101]伞呢", "[CQ:reply,id=3]谢谢提醒"), 1):
            await self.send(self.group(text, 100+i))
            await until(lambda: sum(t.state == "delivered" for t in self.store.stream()) == i)
        self.fail_at = 5
        await self.send(self.group("[CQ:at,qq=101]真的吗", 105))
        await until(lambda: len(self.actions) == 5)
        await self.send(self.group("天气晴朗", 106))
        await asyncio.sleep(.2)
        rates = next(v for k,v in self.store.options().items() if k.startswith("qq.rate."))
        self.assertEqual(len(rates["sent"]), 1)
        self.assertEqual(len(rates["responses"]), 3)
        self.assertEqual(len(rates["response_views"]), 4)
        self.assertEqual(self.stage.call_count, 10)

    async def test_speaker_arriving_during_an_at_can_be_the_following_topic_batch(self):
        self.enriched(extra=("attention",), draw=1)
        entered, release = threading.Event(), threading.Event()
        def decide(*args, **kwargs):
            if not entered.is_set():
                entered.set()
                release.wait(2)
                return '{"action":"watch"}'
            return '{"action":"stop"}'
        self.stage.side_effect = decide
        await self.start()
        try:
            await self.send(self.group("[CQ:at,qq=101]这片天空像不像海？", 81))
            await until(entered.is_set)
            await self.send(self.group("刚才云还更低", 82, user=303))
            await asyncio.sleep(.13)
            self.assertEqual(self.stage.call_count, 1)
        finally:
            release.set()
        await until(lambda: self.stage.call_count == 2)
        self.assertIn("刚才云还更低", self.stage.call_args.args[4])
        self.assertIn("刚才对这个话题有兴趣", json.loads(self.stage.call_args.args[4])["本轮状态"]["触发"])
        self.assertFalse(self.actions)

    async def test_conversation_without_questions_or_single_target(self):
        self.enriched(extra=("profiles",))
        self.stage.side_effect = ['{"action":"reply","related":[1,2],"intent":"一起调侃天气",'
                                  '"profile":[{"row":1,"kind":"likes","value":"下雨天","quote":"我喜欢下雨天。"}]}',
                                  "今天没带伞的，倒是都赶上了同一场雨。"]
        await self.start()
        await self.send(self.group("我喜欢下雨天。", 60, sender={"nickname":"星星", "card":"小星"}))
        await self.send(self.group("今天伞又落家里了", 61, user=303, sender={"nickname":"圆圆", "card":"小星"}))
        await until(lambda: self.actions)
        self.assertEqual(self.stage.call_count, 2)
        plan, reply = self.stage.call_args_list
        scene = json.loads(plan.args[4])
        self.assertNotEqual(*[row["发言人"] for row in scene["发言"]])
        self.assertIn("小星", plan.args[4])
        self.assertIn("圆圆", plan.args[4])
        self.assertNotIn('"喜欢":"下雨天"', plan.args[4])
        self.assertIn("本人原话按人分组", plan.kwargs["system_prompt"])
        self.assertIn([1], scene["画像证据"])
        self.assertNotIn("本人原话按人分组", reply.kwargs["system_prompt"])
        self.assertNotIn("private card", str(self.stage.call_args_list))
        self.assertIn("行动选择", plan.kwargs["system_prompt"])
        self.assertIn("不要重新规划", reply.kwargs["system_prompt"])
        self.assertEqual(self.actions[0]["params"]["message"], "今天没带伞的，倒是都赶上了同一场雨。")
        self.assertTrue(self.actions[0]["params"]["auto_escape"])
        await until(lambda: self.store.stream()[0].state == "delivered")
        self.assertFalse(self.store.stream()[0].text)
        self.assertFalse(self.store.recent(self.room, 1))

        self.stage.side_effect = ['{"action":"reply","target":4}', "这把伞倒是及时。"]
        await self.send(self.group("[CQ:at,qq=101]新买的伞到了", 62))
        await until(lambda: len(self.actions) == 2)
        for request in self.stage.call_args_list[2:]:
            self.assertIn('"喜欢":"下雨天"', request.args[4])
            self.assertNotIn("画像证据", json.loads(request.args[4]))
        self.assertEqual(self.stage.call_args_list[2].kwargs["system_prompt"], plan.kwargs["system_prompt"])
        self.assertEqual(self.stage.call_args_list[3].kwargs["system_prompt"], reply.kwargs["system_prompt"])

    async def test_group_quote_and_at_relation_binds_only_the_real_row(self):
        self.enriched()
        self.stage.side_effect = ['{"action":"reply","target":1,"quote":true,"intent":"接猫的梗"}',
                                  "看来猫也要上班。"]
        await self.start()
        await self.send(self.group("猫占了鼠标", 801, user=98765432))
        await self.send(self.group([{"type":"reply","data":{"id":"801"}},
                                    {"type":"at","data":{"qq":"98765432"}},
                                    {"type":"text","data":{"text":"工位给它吧"}}], 802))
        await self.send(self.group("晚饭吃什么", 803, user=303))
        await until(lambda: self.actions)
        payload = self.stage.call_args_list[0].args[4]
        rows = json.loads(payload)["发言"]
        self.assertEqual(rows[1]["引用"], 1)
        self.assertEqual(rows[1]["提及"], [rows[0]["发言人"]])
        self.assertNotIn("98765432", payload)
        self.assertEqual(self.actions[0]["params"], {"group_id":404, "message":[
            {"type":"reply","data":{"id":"801"}}, {"type":"text","data":{"text":"看来猫也要上班。"}}]})

    async def test_new_group_topic_has_no_implicit_last_sender(self):
        self.enriched()
        self.stage.side_effect = ['{"action":"reply"}', "要是伞也有召回键就好了。"]
        await self.start()
        await self.send(self.group("天气预报说晴天，结果雨下得好大", 444))
        await until(lambda: self.actions)
        self.assertEqual(self.stage.call_count, 2)
        self.assertEqual(self.actions[0]["params"]["message"], "要是伞也有召回键就好了。")
        self.assertIn("整段讨论", self.stage.call_args.kwargs["system_prompt"])

    async def test_sticker_seen_pending_approved_one_image_ack_and_cooldown(self):
        import base64
        from PySide6.QtCore import QBuffer, QIODevice
        from PySide6.QtGui import QImage
        from zhuangfy.community import store as library
        from zhuangfy.observability.group_activity import Journal
        journal = Journal(self.store.path)
        self.enriched(extra=("profiles","images","stickers","topics","jargon"))
        fixture = QImage(90, 90, QImage.Format_RGB32)
        fixture.fill(0xff5577bb)
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        self.assertTrue(fixture.save(buf, "JPEG"))
        self.enterContext(patch.object(direct.Connection, "_photo", return_value=bytes(buf.data())))
        book = direct.GroupProfiles(self.store.path)
        scope = direct.group_key(101,404)
        self.stage.side_effect = [
            '{"action":"stop","sticker_tags":{"emotion":"惊喜","content":"小狗捧花"}}',
            '{"action":"sticker","index":1}', '{"action":"sticker","index":1}', '{"action":"stop"}']
        await self.start()
        await self.send(self.group([{"type":"image","data":{"file":"album","sub_type":1}},
                                    {"type":"text","data":{"text":"今日份快乐"}}], 701))
        await until(lambda: journal.read())
        self.assertEqual(journal.read()[0][-1].pending, 1, self.notices)
        await self.send(self.group("先别着急", 702))
        await until(lambda: len(journal.read()) == 2)
        self.assertFalse(self.actions)
        self.assertNotIn("可用表情包", self.stage.call_args.args[4])
        with book.community_db() as db:
            item, = library.entries(db,scope,"sticker",direct.time.time())
            expected = library.image(db,scope,item.key,direct.time.time(),preview=True)
            self.assertTrue(library.moderate(db,scope,item,allow=True,emotion="惊喜",content="小狗捧花"))
        await until(self.app.bridge_can_pause)
        self.assertEqual(await self.app.reload_plugin("group.context"), "updated")
        await self.send(self.group("东西到了，开心", 703))
        await until(lambda: len(journal.read()) == 3)
        self.assertEqual(self.status.count("online"),1)
        self.assertEqual(len(self.actions),1, self.notices)
        self.assertEqual(self.actions[0]["action"],"send_group_msg")
        self.assertEqual(self.actions[0]["params"]["group_id"],404)
        image, = self.actions[0]["params"]["message"]
        self.assertEqual(image["type"],"image")
        self.assertEqual(base64.b64decode(image["data"]["file"].removeprefix("base64://")),expected)
        self.assertEqual(journal.read()[0][-1].sticker,1)
        self.assertIn("表情包", self.store.stream()[0].answer)
        self.assertNotIn(item.key, str(self.stage.call_args))
        await self.send(self.group("接着聊",704))
        await until(lambda: len(journal.read()) == 4)
        self.assertNotIn("可用表情包",self.stage.call_args.args[4])
        self.assertEqual(len(self.app.active_groups[404].proactive),1)
        self.assertEqual(len(self.actions),1)

    async def test_topics_and_jargon_across_bursts_no_extra_provider_or_cross_room_copy(self):
        from zhuangfy.observability.group_activity import Journal
        self.enriched(extra=("profiles", "topics", "jargon"))
        self.config.return_value = replace(self.config.return_value,group_context_messages=((404,2),))
        journal = Journal(self.store.path)
        def provider(*args,**kwargs):
            records = json.loads(args[4])["发言"]
            row = len(records)
            if "星云摄影" in records[-1]["正文"]:
                return '{"action":"stop","topics":[{"row":1,"title":"星云摄影","detail":"曝光十秒"}]}'
            if "看不到星星" in records[-1]["正文"]:
                return json.dumps({"action":"stop","jargon":[{"row":row,"title":"云开会","detail":"看不到星星"}]})
            return '{"action":"stop"}'
        self.stage.side_effect = provider
        await self.start()
        for i, text in enumerate(("星云摄影建议曝光十秒", "云开会就看不到星星", "云开会又看不到星星",
                                  "又是云开会，晚上看不到星星了", "云开会了，上次星云摄影咋拍的？"),1):
            await self.send(self.group(text, i+800, user=300+i))
            await until(lambda: len(journal.read()) == i)
        self.assertEqual(self.stage.call_count,5)
        last = json.loads(self.stage.call_args.args[4])
        self.assertEqual(last["本群曾聊过的话题"],[["星云摄影","曝光十秒"]])
        self.assertEqual(last["本群用语参考"],[["云开会","看不到星星"]])
        self.assertNotIn("曝光十秒", str(last["发言"]))
        self.assertEqual(journal.read()[0][-1].topics,1)
        self.assertEqual(journal.read()[0][-1].jargon,1)
        self.assertFalse(self.actions)

    async def test_group_photo_is_ephemeral_and_planner_sees_only_latest(self):
        self.enriched(extra=("images",))
        self.stage.side_effect = ['{"action":"reply","target":2,"visual":"小猫抱住鼠标"}', "大概是只电竞猫。"]
        photo = self.enterContext(patch.object(direct.Connection, "_photo", return_value=b"mock-jpeg"))
        await self.start()
        await self.send(self.group("[CQ:image,file=first.jpg]猫", 501))
        await self.send(self.group([{"type":"image","data":{"file":"second.jpg"}},
                                    {"type":"text","data":{"text":"我的工位"}}], 502))
        await until(lambda: self.actions)
        self.assertEqual(photo.await_count, 1)
        self.assertEqual(photo.await_args.args[0].file, "second.jpg")
        plan, reply = self.stage.call_args_list
        self.assertTrue(plan.kwargs["image_data_url"].startswith("data:image/jpeg;base64,"))
        self.assertIsNone(reply.kwargs["image_data_url"])
        self.assertIn("小猫抱住鼠标", reply.args[4])
        self.assertNotIn("second.jpg", plan.args[4])
        self.assertFalse(self.store.page(Address(101, 202, 404).target)[0].image)
        await until(lambda: self.store.stream()[0].state == "delivered")
        self.stage.side_effect = ['{"action":"stop"}']
        await self.send(self.group("工位都被占了", 503, user=303))
        await until(lambda: self.stage.call_count == 3)
        later = self.stage.call_args
        self.assertIsNone(later.kwargs["image_data_url"])
        self.assertEqual(photo.await_count, 1)
        self.assertEqual(json.loads(later.args[4])["发言"][1]["先前图片摘要"], "小猫抱住鼠标")
        self.assertNotIn("小猫抱住鼠标", str(self.store.stream()))

    async def test_real_own_login_and_group_card_only_elevate_the_correct_group(self):
        self.enriched(draw=.99)
        self.login_name = "晴团子"
        self.own_info = dict(group_id=404, user_id=101, card="本群小晴", nickname="晴子")
        self.enterContext(patch.object(participation, "PRIORITY_GAP", .02))
        self.stage.return_value = '{"action":"stop"}'
        await self.start()
        await until(lambda: self.lookups)
        self.assertEqual(self.lookups, [dict(group_id=404,user_id=101,no_cache=True)])
        await asyncio.sleep(.06)
        for i,name in enumerate(("晴团子","本群小晴","晴子"),1):
            await self.send(self.group(f"好像{name}也知道",1100+i))
            await until(lambda: self.stage.call_count == i)
            row = json.loads(self.stage.call_args.args[4])["发言"][-1]
            self.assertEqual(row["提到庄方宜的本群称呼"], name)
            self.assertNotIn("提及庄方宜",row)
        self.assertFalse(self.actions)

    async def test_unmatched_account_cannot_teach_a_name_from_someone_else(self):
        self.enriched(draw=.99)
        self.own_info = dict(group_id=404, user_id=303, card="误用名称")
        await self.start()
        await until(lambda: self.lookups)
        await asyncio.sleep(.06)
        await self.send(self.group("我觉得误用名称很好玩",1110,sender={"card":"误用名称"}))
        await asyncio.sleep(.20)
        self.assertFalse(self.stage.called)

    async def test_question_mark_does_not_override_explicit_wait(self):
        self.enriched(draw=.99)
        self.enterContext(patch.object(participation, "PRIORITY_GAP", .02))
        self.stage.side_effect = ['{"action":"reply","target":1,"after_reply":"wait"}', "难道不是吗？",
                                  '{"action":"reply","target":4,"after_reply":"wait"}', "还有这回事?"]
        await self.start()
        for i in (0,1):
            await self.send(self.group("[CQ:at,qq=101]天气不错",1200+2*i))
            await until(lambda: len(self.actions) == i+1 and self.store.stream()[0].state=="delivered")
            await self.send(self.group("我准备出门买点菜",1201+2*i))
            await asyncio.sleep(.21)
            self.assertEqual(self.stage.call_count, (i+1)*2)

    async def test_quiet_turn_learns_only_explicit_contextual_preference_and_no_extra_call(self):
        from zhuangfy.channels.qq.profiles import GroupProfiles
        self.enriched(extra=("profiles",))
        self.stage.side_effect = ['{"action":"stop","profile":['
                                  '{"row":2,"kind":"likes","value":"拿红烧肉的汁拌面","quote":"我喜欢拿那汁拌面","context":1},'
                                  '{"row":3,"kind":"alias","value":"一声我也来","quote":"叫我一声我也来"}]}']
        db = GroupProfiles(self.store.path)
        await self.start()
        await self.send(self.group("晚上吃红烧肉", 1300, 202))
        await self.send(self.group("我喜欢拿那汁拌面", 1301, 303))
        await self.send(self.group("叫我一声我也来", 1302, 202))
        await until(lambda: db.recall(101,404,{202,303}))
        self.assertEqual(db.recall(101,404,{202,303}), {303:{"喜欢":"拿红烧肉的汁拌面"}})
        self.assertEqual(self.stage.call_count,1)
        self.assertFalse(self.actions)
        self.assertFalse(db.recall(101,405,{303}))
        self.assertNotIn("红烧肉",str(self.notices))

    async def test_planner_stop_and_invalid_drafts_do_not_start_replyer(self):
        self.enriched()
        self.stage.side_effect = ['{"action":"stop"}', '{"action":"reply","text":"代写"}']
        await self.start()
        await self.send(self.group("看电影", 51))
        await until(lambda: self.store.stream() and self.store.stream()[0].state == "cancelled")
        await self.send(self.group("看月亮", 52))
        await until(lambda: len(self.store.stream()) == 2 and self.store.stream()[0].state == "cancelled")
        self.assertEqual(self.stage.call_count, 2)
        self.assertFalse(self.actions)

    async def test_silent_picture_can_supply_a_short_caption_to_the_next_turn(self):
        self.enriched(extra=("images",))
        self.stage.side_effect = ['{"action":"stop","visual":"一只灰猫缩在纸箱里"}', '{"action":"stop"}']
        photo = self.enterContext(patch.object(direct.Connection, "_photo", return_value=b"mock"))
        await self.start()
        await self.send(self.group("[CQ:image,file=grey.jpg]新买的猫窝", 1801))
        await until(lambda: self.store.stream() and self.store.stream()[0].state=="cancelled")
        await self.send(self.group("它偏偏不睡猫窝", 1802))
        await until(lambda: self.stage.call_count == 2)
        self.assertEqual(photo.await_count,1)
        self.assertIn("一只灰猫缩在纸箱里", self.stage.call_args.args[4])
        self.assertFalse(self.actions)

    async def test_acknowledged_reply_learns_an_activity_and_a_short_interaction_only_here(self):
        from zhuangfy.channels.qq.profiles import GroupProfiles, group_key
        self.enriched(extra=("profiles","profile_topics","profile_180d"))
        self.stage.side_effect = [
            '{"action":"reply","target":1,"exchange":{"row":1,"topic":"吉他"},"profile":['
            '{"row":1,"kind":"activity","value":"练习吉他","quote":"我最近在练习吉他"}]}',
            "先把节拍放慢，和弦就顺手多了。"]
        db = GroupProfiles(self.store.path)
        await self.start()
        await self.send(self.group("[CQ:at,qq=101]我最近在练习吉他", 1902))
        # The existing transport counter and the completed turn are separate async writers.
        await until(lambda: {"近期聊过","近期接过对方的话"} <=
                    db.recall(101,404,[202],extended=True).get(202,{}).keys())
        self.assertEqual(self.store.stream()[0].state, "delivered")
        self.assertEqual(self.stage.call_count,2)
        self.assertEqual(len(self.actions),1)
        who, = db.list(group_key(101,404))
        self.assertEqual(who.replies, 1)
        self.assertEqual({d.kind:(d.value,d.source,(d.expires-d.at)/86400) for d in who.details},
                         {"activity":("练习吉他","direct",30), "interaction":("吉他","exchange",30)})
        self.assertFalse(db.recall(101,405,[202],extended=True))
        self.assertFalse(db.recall(101,404,[203],extended=True))
        self.assertNotIn("练习吉他",str(db.recall(101,404,[202])))
        self.assertNotIn("我最近在练习吉他".encode(), db.path.read_bytes())
        self.assertNotIn("练习吉他",str(self.notices))

    async def test_return_after_45_days_only_brings_this_members_public_fact_to_both_stages(self):
        import time
        from zhuangfy.channels.qq.onebot import GROUP_FEATURES, Incoming
        from zhuangfy.channels.qq.profile_evidence import VerifiedFact
        from zhuangfy.channels.qq.profiles import GroupProfiles, Interaction, group_key
        self.enriched(extra=("profiles","profile_topics","profile_180d"))
        book = GroupProfiles(self.store.path)
        past = time.time() - 45 * 86400
        with patch("time.time", return_value=past):
            for gid, uid, item in ((404,202,"手冲咖啡"),(404,303,"烤面包"),(405,202,"冰淇淋")):
                msg = Incoming("group",uid,gid,str(uid),"旧发言",nickname="同名",received_at=past)
                book.add([Interaction.received(101,msg)])
                self.assertEqual(book.apply(101,gid,[
                    VerifiedFact(uid,past,"likes",item), VerifiedFact(uid,past,"activity","练吉他"),
                    VerifiedFact(uid,past,"interaction","乐谱")],features=GROUP_FEATURES),3)
        self.stage.side_effect = ['{"action":"reply","target":1}',"你提过喜欢手冲咖啡。"]
        await self.start()
        await self.send(self.group("[CQ:at,qq=101]还记得我喜欢什么吗？",1904,
                                   sender={"nickname":"改名以后"}))
        await until(lambda: self.store.stream() and self.store.stream()[0].state=="delivered")
        self.assertEqual(self.stage.call_count,2)
        for stage in self.stage.call_args_list:
            prompt = stage.args[4]
            self.assertIn('"本群公开记忆":{"喜欢":"手冲咖啡"}',prompt)
            self.assertIn("改名以后",prompt)
            for other in ("同名","烤面包","冰淇淋","练吉他","乐谱","旧发言"):
                self.assertNotIn(other,prompt)
        self.assertFalse(self.store.recent(self.room,1))
        self.assertEqual({d.value for p in book.list(group_key(101,404)) for d in p.details},
                         {"手冲咖啡","烤面包"})

    async def test_silent_planner_can_learn_interest_but_cannot_invent_an_exchange(self):
        from zhuangfy.channels.qq.profiles import GroupProfiles, group_key
        self.enriched(extra=("profiles","profile_topics","profile_180d"))
        self.stage.side_effect = [
            '{"action":"stop","exchange":{"row":1,"topic":"摄影"},"profile":['
            '{"row":1,"kind":"interest","value":"天文摄影","quote":"我一直对天文摄影感兴趣"}]}']
        db = GroupProfiles(self.store.path)
        await self.start()
        await self.send(self.group("我一直对天文摄影感兴趣", 1903))
        await until(lambda: db.recall(101,404,[202],extended=True))
        person, = db.list(group_key(101,404))
        detail, = person.details
        self.assertEqual((detail.kind,detail.value,detail.expires-detail.at),("interest","天文摄影",180*86400))
        self.assertEqual((person.replies,self.stage.call_count),(0,1))
        self.assertFalse(self.actions)

    async def test_unconfirmed_send_cannot_promote_model_claims(self):
        from zhuangfy.channels.qq.profiles import GroupProfiles
        self.enriched(extra=("profiles","profile_topics","profile_180d"))
        self.fail_at=1
        self.stage.side_effect=['{"action":"reply","target":1,"exchange":{"row":1,"topic":"画画"},"profile":['
                                '{"row":1,"kind":"likes","value":"画画","quote":"我喜欢画画"}]}', "画得开心呀。"]
        await self.start()
        await self.send(self.group("我喜欢画画",1803))
        await until(lambda: self.store.stream() and self.store.stream()[0].state=="uncertain")
        self.assertFalse(GroupProfiles(self.store.path).recall(101,404,{202},extended=True))

    async def test_multiple_direct_mentions_merge_with_the_following_text(self):
        self.enriched()
        self.stage.side_effect = ['{"action":"reply","target":2}', "东门见。"]
        await self.start()
        await self.send(self.group("[CQ:at,qq=101]几点出发", 51))
        await self.send(self.group("[CQ:at,qq=101]在哪见", 52))
        await self.send(self.group("我在东门等大家", 53, user=303))
        await until(lambda: self.actions)
        scene = json.loads(self.stage.call_args_list[0].args[4])
        self.assertEqual([r["正文"] for r in scene["发言"]], ["几点出发", "在哪见", "我在东门等大家"])
        self.assertEqual(self.stage.call_count, 2)
        self.assertEqual(len(self.actions), 1)

    async def test_explicit_wait_rechecks_once_then_records_only_the_real_reply(self):
        self.enriched(extra=("revisit",))
        self.enterContext(patch.multiple(participation, MIN_REVIEW=.06, MAX_REVIEW=.07, PRIORITY_GAP=.04))
        self.stage.side_effect = ['{"action":"wait","seconds":12}', '{"action":"reply","intent":"接梗"}',
                                  "锅还在，面先跑了。"]
        await self.start()
        await self.send(self.group("煮面煮到一半，猫把面叼走了", 701))
        await until(lambda: self.actions)
        await until(lambda: self.store.stream()[0].state == "delivered")
        self.assertEqual([s.state for s in self.store.stream()], ["delivered", "cancelled"])
        first, second = self.stage.call_args_list[:2]
        self.assertEqual(first.kwargs["system_prompt"], second.kwargs["system_prompt"])
        a, b = json.loads(first.args[4]), json.loads(second.args[4])
        self.assertIn("最后一次查看", b["本轮状态"]["触发"])
        self.assertTrue(a["本轮状态"]["可重看"])
        self.assertFalse(b["本轮状态"]["可重看"])
        self.assertEqual(a["发言"], b["发言"])
        await self.send(self.group("煮面煮到一半，猫把面叼走了", 701))
        await asyncio.sleep(.16)
        self.assertEqual((self.stage.call_count, len(self.actions)), (3, 1))

    async def test_wait_interrupted_by_a_real_new_message_then_disconnect(self):
        self.enriched(extra=("revisit",))
        self.enterContext(patch.multiple(participation, MIN_REVIEW=.18, MAX_REVIEW=.25, PRIORITY_GAP=.01))
        self.stage.return_value = '{"action":"wait","seconds":8}'
        await self.start()
        await self.send(self.group("先等等我这边", 804))
        await until(lambda: any("群聊等待" in note for note in self.notices))
        await self.send(self.group("我拿伞出门了", 805, 303))
        await until(lambda: sum("群聊等待" in n for n in self.notices) == 2)
        self.assertNotIn("最后一次查看", json.loads(self.stage.call_args.args[4])["本轮状态"]["触发"])
        self.assertIn("我拿伞出门了", self.stage.call_args.args[4])
        await self.stop()
        await asyncio.sleep(.32)
        self.assertEqual((self.stage.call_count, len(self.actions)), (2, 0))
        self.assertFalse(self.app.active_groups)

    async def test_multispeaker_followup_and_combined_usage(self):
        self.enriched()
        self.enterContext(patch.object(participation, "PRIORITY_GAP", .02))
        calls = iter(['{"action":"reply","related":[1,2],"after_reply":"continue"}',
                      "预算大概多少？", '{"action":"reply"}', "那这两台都够用。"])

        def respond(*args, **kwargs):
            kwargs["usage"].record({"input_tokens": 50, "output_tokens": 5, "cached_tokens": 20})
            return next(calls)

        self.stage.side_effect = respond
        await self.start()
        await self.send(self.group("想换台小主机", 705, 202))
        await self.send(self.group("昨天看中了两台", 706, 303))
        await until(lambda: self.actions and self.store.stream()[0].state == "delivered")
        with patch.object(participation.random, "random", return_value=.99):
            await self.send(self.group("五千左右吧", 707, 202))
            await until(lambda: len(self.actions) == 2 and self.store.stream()[0].state == "delivered")
        self.assertIn("刚聊过的群友", json.loads(self.stage.call_args_list[2].args[4])["本轮状态"]["触发"])
        self.assertIn("预算大概多少", self.stage.call_args_list[2].args[4])
        self.assertEqual(self.stage.call_count, 4)
        for row in self.store.stream():
            self.assertEqual((row.usage.input_tokens, row.usage.output_tokens, row.usage.cached_tokens), (100, 10, 40))

    async def test_member_can_erase_only_their_own_profile_without_public_output(self):
        from zhuangfy.channels.qq.profiles import GroupProfiles, group_key, member_key
        self.enriched(extra=("profiles",), draw=.99)
        await self.start()
        db = GroupProfiles(self.store.path)
        scope = group_key(101, 404)
        await self.send(self.group("叫我小风就好", 708, 202))
        await self.send(self.group("我喜欢咖啡", 709, 303))
        await until(lambda: len(db.list(scope)) == 2)
        await self.send(self.group("/删除群画像", 710, 202))
        await until(lambda: len(db.list(scope)) == 1)
        self.assertEqual(db.list(scope)[0].member, member_key(101, 404, 303))
        self.assertFalse(self.actions or self.stage.called)

    async def test_group_batch_against_real_adapter_and_host(self):
        self.natural()
        self.stage.return_value = '{"speak":true,"target":2,"text":"建议看看北边的星空。"}'
        self.store.save_options(qq_group_style="像朋友聊天，别列提纲。")
        Contact("示例称呼", True).save(self.store, self.room)
        self.early = [self.group("核验前的闲聊", 7)]
        await self.start()
        await self.send(self.group("未开启自然参与的群", 8, group=405))
        await self.send(self.group("白名单外", 9, group=406))
        await self.send(self.group("刚才在看星星", 10, user=303, sender={"card": "某张群名片"}))
        await self.send(self.group("刚才在看星星", 10, user=303))
        await self.send(self.group("还有哪里适合观星？请用语音回复我", 11))
        room = self.app.qq_room(Address(101, 202, 404))
        await until(lambda: self.store.recent(room, 1))
        self.assertEqual(self.stage.call_count, 1)
        args, kw = self.stage.call_args
        self.assertEqual((args[0], args[3]), ("reply", []))
        self.assertEqual(kw["group_context"], "群友1　刚才在看星星")
        self.assertIn("像朋友聊天，别列提纲。", kw["system_prompt"])
        self.assertIn("多人 QQ 群", kw["system_prompt"])
        self.assertIn('{"speak":false}', kw["system_prompt"])
        self.assertNotIn("tools", kw)
        self.assertNotIn("memory", kw)
        self.assertNotIn("context_notes", kw)
        for fragment in ("核验前", "示例称呼", "某张群名片", "白名单外", "未开启自然", "private card"):
            self.assertNotIn(fragment, str((args[3:], kw)))
        self.assertEqual(len(self.actions), 1)
        self.assertEqual(self.actions[0]["params"], {"message": "建议看看北边的星空。",
                                                     "group_id": 404, "auto_escape": True})
        self.assertEqual(len(self.store.stream()), 1)
        self.assertEqual(self.store.page(room)[0].answer, "建议看看北边的星空。")
        self.assertFalse(self.store.recent(self.room, 1))
        self.assertNotIn("观星", str(self.notices))
        self.assertTrue(any("合并 2 条" in n for n in self.notices))
        await self.send(self.group("方宜，继续说说", 12, user=303))
        await asyncio.sleep(.12)
        self.assertEqual(self.stage.call_count, 1)  # even a name obeys cooldown

    async def test_full_group_ring_and_current_turn_reach_the_model_once(self):
        self.natural(delay=.15)
        self.stage.return_value = '{"speak":true,"target":3,"text":"刚才说的那趟车，北门能上。"}'
        self.config.return_value = replace(self.config.return_value, group_context_messages=((404, 30),))
        await self.start()
        self.assertEqual(set(self.app.active_groups), {404, 405})
        self.assertEqual(self.app.active_groups[404].buffered, 0)
        self.assertEqual(self.app.active_groups[405].context_size, 0)
        for i in range(35):
            await self.send(self.group(f"话题{i:02}", i + 1, user=202 + i % 3))
        await self.send(self.group("仅限其他群", 36, group=405))
        await self.send(self.group("最后这句话", 37))
        await until(lambda: self.actions)
        self.assertEqual(self.stage.call_count, 1)
        args, kw = self.stage.call_args
        self.assertEqual(args[4], "最后这句话")
        self.assertEqual(kw["group_position"], 31)
        self.assertEqual(self.actions[0]["action"], "send_group_msg")
        self.assertEqual(self.actions[0]["params"], {"group_id": 404, "auto_escape": True,
                                                    "message": "刚才说的那趟车，北门能上。"})
        await until(lambda: self.store.stream()[0].state == "delivered")
        self.assertEqual(self.store.stream()[0].text, "")
        prior = kw["group_context"]
        self.assertEqual([s.split("　")[-1] for s in prior.splitlines()],
                         [f"话题{i:02}" for i in range(5, 35)])
        self.assertNotIn("最后这句话", prior)
        self.assertEqual(self.app.active_groups[404].buffered, 30)
        self.assertNotIn("话题", str(self.app.active_groups))
        self.assertFalse([t for t in self.store.stream() if t.text.startswith("话题")])
        await self.stop()
        self.assertFalse(self.app.active_groups)

    async def test_only_at_buffer_cannot_start_speech_and_clears_on_reconnect(self):
        self.natural(delay=.03)
        self.config.return_value = replace(self.config.return_value, group_context_messages=((405, 30),),
                                           group_cooldown_seconds=0)
        self.stage.return_value = "一起看看。"
        await self.start()
        for i in range(30):
            await self.send(self.group(f"方宜，片段{i:02}", 10 + i, user=303, group=405))
        await until(lambda: self.app.active_groups[405].buffered == 30)
        await asyncio.sleep(.07)
        self.assertFalse(self.stage.called or self.actions)
        await self.send(self.group("[CQ:at,qq=101]你觉得呢", 81, group=405))
        room = self.app.qq_room(Address(101, 202, 405))
        await until(lambda: self.store.recent(room, 1))
        prior = self.stage.call_args.kwargs["group_context"]
        self.assertEqual(len(prior.splitlines()), 30)
        self.assertIn("片段00", prior)
        self.assertIn("片段29", prior)
        self.assertNotIn("你觉得呢", prior)
        await self.send(self.group("[CQ:at,qq=101]再说一句", 82, group=405))
        await until(lambda: len(self.store.recent(room, 2)) == 4)
        args, kw = self.stage.call_args
        self.assertEqual(args[3], [])
        self.assertTrue(kw["group_context"].endswith("本条发言者　你觉得呢\n庄方宜　一起看看。"))
        self.assertEqual(kw["group_context"].count("一起看看。"), 1)
        self.assertNotIn("片段01", kw["group_context"])
        with patch.object(direct, "RECONNECT_DELAY", .01):
            await self.ws.close()
            await until(lambda: self.status.count("online") == 2)
        self.assertEqual(self.app.active_groups[405].buffered, 0)
        await self.send(self.group("[CQ:at,qq=101]新连接", 83, group=405))
        await until(lambda: len(self.actions) == 3)
        args, kw = self.stage.call_args
        self.assertEqual(args[3], [])
        self.assertFalse(kw.get("group_context"))

    async def test_group_image_mention_gets_text_buffer_without_media_history(self):
        self.natural(delay=.4)
        self.config.return_value = replace(self.config.return_value, group_context_messages=((404, 30),))
        self.stage.return_value = "看到了。"
        await self.start()
        await self.send(self.group("大家在讨论一张画", 11))
        image = {"type": "image", "data": {"url": "https://example.invalid/image"}}
        await self.send(self.group([image], 12))
        with patch.object(direct, "image_jpeg", return_value=b"test-image"):
            await self.send(self.group([{"type": "at", "data": {"qq": "101"}}, image], 13))
            await until(lambda: self.actions)
        self.assertEqual(self.stage.call_count, 1)
        self.assertIn("大家在讨论一张画", self.stage.call_args.kwargs["group_context"])
        self.assertNotIn("[图片]", self.stage.call_args.kwargs["group_context"])
        self.assertIn("image/jpeg", self.stage.call_args.kwargs["image_data_url"])

    async def test_real_mention_preempts_pending_natural_batch(self):
        self.natural(delay=.15)
        self.stage.return_value = "好，听见了。"
        await self.start()
        await self.send(self.group("有人在吗", 100))
        await self.send(self.group("[CQ:at,qq=101]你好", 101, user=303))
        await until(lambda: len(self.actions) == 1)
        await asyncio.sleep(.23)
        self.assertEqual(self.stage.call_count, 1)
        self.assertIn("有人在吗", self.stage.call_args.kwargs["group_context"])
        self.assertFalse(self.stage.call_args.kwargs.get("group_position"))
        self.assertNotIn("speak", self.stage.call_args.kwargs["system_prompt"])
        self.assertEqual(self.actions[0]["params"]["message"], "好，听见了。")

    async def test_real_mention_supersedes_an_inflight_optional_reply(self):
        self.natural()
        entered, release = threading.Event(), threading.Event()

        def respond(*args, **kwargs):
            if "speak" in kwargs["system_prompt"]:
                entered.set()
                release.wait(3)
                return '{"speak":true,"target":1,"text":"这句已经过时"}'
            return "回答直接提问。"

        self.stage.side_effect = respond
        await self.start()
        try:
            await self.send(self.group("大家觉得呢", 1))
            await until(entered.is_set)
            await self.send(self.group("[CQ:at,qq=101]你在吗", 2, user=303))
            await until(lambda: self.actions)
        finally:
            release.set()
        await until(lambda: any("过时" in n for n in self.notices))
        self.assertEqual([a["params"]["message"] for a in self.actions], ["回答直接提问。"])
        self.assertCountEqual([t.state for t in self.store.stream()], ["delivered", "cancelled"])
        self.assertFalse(self.store.recent(self.app.qq_room(Address(101, 202, 404)), 1))

    async def test_no_unconfirmed_or_replayed_group_output(self):
        self.natural(draw=.99)
        self.fail_at = 1
        await self.start()
        await self.send(self.group("庄方宜，你好", 100))
        await until(lambda: any(t.state == "uncertain" for t in self.store.stream()))
        self.assertEqual(self.stage.call_count, 1)  # name bypasses sampling
        self.assertFalse(self.store.recent(self.app.qq_room(Address(101, 202, 404)), 1))
        with patch.object(direct, "RECONNECT_DELAY", .01):
            await self.ws.close()
            await until(lambda: self.status.count("online") == 2)
            await self.send(self.group("庄方宜，你好", 100))
            await self.send(self.group("[CQ:reply,id=1]不是已确认引用", 101))
            await asyncio.sleep(.14)
        self.assertEqual(self.stage.call_count, 1)
        self.assertEqual(len(self.actions), 1)

    async def test_group_limit_survives_explicit_disconnect_and_new_bridge(self):
        self.natural()
        self.config.return_value = replace(self.config.return_value, group_max_replies_per_hour=1,
                                           group_cooldown_seconds=0)
        await self.start()
        await self.send(self.group("庄方宜你好", 91))
        await until(lambda: self.store.recent(self.app.qq_room(Address(101, 202, 404)), 1))
        await self.stop()
        self.online.clear()
        await self.start()
        await self.send(self.group("[CQ:at,qq=101]再说一句", 92, user=303))
        await until(lambda: any("已达到每小时回复上限" in n for n in self.notices))
        self.assertEqual(self.stage.call_count, 1)
        self.assertEqual(len(self.actions), 1)

    async def test_shutdown_cancels_debounce_window(self):
        self.natural(delay=.3)
        await self.start()
        await self.send(self.group("庄方宜在吗", 94))
        await asyncio.sleep(.04)
        await self.stop()
        await asyncio.sleep(.35)
        self.assertFalse(self.actions or self.stage.called or self.store.stream())

    async def test_partial_receipt_manual_continue_no_duplicate(self):
        first, second = "前一句。" * 18, "后一句。" * 18
        self.answer = first + "\n\n" + second
        self.fail_at = 2
        await self.start()
        await self.send(message())
        await until(lambda: self.store.last_qq(self.room) and self.store.last_qq(self.room)[0] == "uncertain")
        self.assertEqual(self.store.page(self.room)[0].confirmed, 1)
        self.assertFalse(self.store.recent(self.room, 1))
        await self.send(message("/continue", 2, user_id=303))
        await self.send(message("/continue", 3))
        await until(lambda: self.store.recent(self.room, 1))
        self.assertEqual([a["params"]["message"] for a in self.actions], [first, second, second])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.store.page(self.room)[0].answer, first + "\n" + second)

    async def test_no_delivery_or_history_before_verified_login(self):
        self.early = [message()]
        self.login = 999
        await self.start(expect_online=False)
        self.assertFalse(self.calls or self.actions or self.store.page(self.room))
        self.assertTrue(self.notices)
        self.assertEqual(self.status[-1], "off")

    async def test_owner_copy_requires_active_connection_and_bound_turn(self):
        await self.start()
        copy = self.app.copy_to_owner
        shown = lambda draft: asyncio.sleep(0, result=True)
        local = self.store.create_local()
        await self.app.desktop(local, "local only", shown)
        await self.app.desktop(self.room, "on desktop", shown)
        self.assertFalse(self.actions)
        self.assertFalse(await copy(self.store.page(local)[0].id))
        turn = self.store.page(self.room)[0].id
        self.assertTrue(await copy(turn))
        self.assertFalse(await copy(turn))
        self.assertEqual(len(self.actions), 1)
        self.assertEqual(self.actions[0]["params"]["user_id"], 202)
        self.assertIn("on desktop", self.actions[0]["params"]["message"])
        self.assertEqual(len(self.store.page(self.room)), 1)
        self.assertEqual(self.store.page(self.room)[0].copy_state, "delivered")
        await self.app.desktop(self.room, "unconfirmed", shown)
        self.fail_at = 2
        self.assertFalse(await copy(self.store.page(self.room)[-1].id))
        self.assertEqual(self.store.page(self.room)[-1].copy_state, "uncertain")
        self.assertEqual(len(self.store.recent(self.room, 2)), 4)
        await self.stop()
        self.assertIsNone(self.app.copy_to_owner)
        self.assertFalse(await copy(turn))

    async def test_lock_and_cleanup(self):
        with onebot.single_instance():
            await self.start(expect_online=False)
        self.assertTrue(self.notices)
        await self.start()
        await self.stop()
        with onebot.single_instance():
            self.assertEqual(self.status[-1], "off")
        await until(lambda: self.close_codes)
        self.assertEqual(self.close_codes[-1], 1000)

    async def test_reconnect_reverifies_and_does_not_redeliver(self):
        self.early = [message("before")]
        with patch.object(direct, "RECONNECT_DELAY", 0.01):
            await self.start()
            await until(lambda: self.store.recent(self.room, 1))
            await self.ws.close()
            await until(lambda: self.status.count("online") == 2)
            await self.send(message("after", 2))
            await until(lambda: len(self.store.recent(self.room, 2)) == 4)
            self.login = 999
            self.early = [message("wrong", 3)]
            await self.ws.close()
            await until(self.entry.done)
        self.assertEqual([x[0] for x in self.calls], ["before", "after"])
        self.assertEqual(len(self.actions), 2)
        self.assertEqual(self.status[-1], "off")

    async def test_explicit_voice_image_and_safe_fallback(self):
        await self.start()
        with patch.object(onebot, "synthesize_qq_voice", return_value=b"sample"):
            await self.send(message("请用语音回复我", 1))
            await until(lambda: len(self.store.recent(self.room, 2)) == 2)
            self.assertEqual(self.actions[0]["params"]["message"][0]["type"], "record")
        with patch.object(onebot, "synthesize_qq_voice", side_effect=ValueError):
            await self.send(message("请用语音回复我", 2))
            await until(lambda: len(self.store.recent(self.room, 2)) == 4)
            self.assertIsInstance(self.actions[1]["params"]["message"], str)
        with patch.object(direct, "image_jpeg", return_value=b"image"):
            await self.send(message([{"type": "image", "data": {"url": "https://example.invalid"}}], 3))
            await until(lambda: len(self.actions) == 3)
        self.assertEqual(self.store.page(self.room)[-1].image, b"image")

    async def test_close_cancels_unconfirmed_turn(self):
        await self.start()
        pending = asyncio.Event()

        async def blocked(*args):
            pending.set()
            await asyncio.Event().wait()

        with patch.object(direct.Connection, "_send", side_effect=blocked):
            await self.send(message())
            await asyncio.wait_for(pending.wait(), 2)
            await self.stop()
        self.assertFalse(self.store.recent(self.room, 1))
        self.assertEqual(self.store.page(self.room)[-1].state, "uncertain")
