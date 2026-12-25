"""Synthetic accounts, native Responses events and real direct-runtime receipts."""
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from zhuangfy.application.direct import Address, DirectRuntime, OwnerLink
from zhuangfy.channels.qq.reply_formatter import MAX_QQ_CHARS, format_qq_reply
from zhuangfy.core.transcript import Transcript, SCHEMA_VERSION
from zhuangfy.core.web import WebUse, public_url
from zhuangfy.llm import chatgpt_subscription as subscription
from zhuangfy.llm.providers import chat, LlmSettings, ModelRequestError, OPENAI_URL
from zhuangfy.llm.routes import invoke_stage, ModelCandidate, ModelRoutes, ModelRoutesFailed, StagePolicy
from zhuangfy.llm.web_search import WebRun, permitted
from zhuangfy.sdk import ModelTool, Status

LINK = "https://docs.example.org/news?a=1&b=2"
TOOL = ModelTool("memory_search", "查阅本地记忆")
SEARCH = {"type":"web_search_call", "status":"completed", "id":"ws_1",
          "action":{"type":"search", "queries":["版本 发布页", "版本 发布页", "user@example.org"],
                    "sources":[{"url":"https://uncited.example.org/"}]}}


def stream(*events):
    return BytesIO(b"".join(b"data: " + json.dumps(event).encode() + b"\n" for event in events))


def answer(text="有新版本。[1]", *, search=True):
    notes = [{"type":"url_citation", "start_index":len(text)-3, "end_index":len(text),
              "url":LINK, "title":"新闻 <更新>"}] if search else []
    output = [SEARCH] if search else []
    output.append({"type":"message", "content":[{"type":"output_text", "text":text, "annotations":notes}]})
    return stream({"type":"response.output_text.delta", "delta":text},
                  {"type":"response.completed", "response":{"output":output, "usage":{"input_tokens":99}}})


class SearchProtocol(unittest.TestCase):
    def test_receipt_links_and_legacy_transcript_are_isolated(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        dbfile = folder/"test.db"
        store = Transcript(dbfile)
        store.begin("old", "room", "desktop", "之前")
        store.settle("old", accepted=True, text="之前的回复")
        with sqlite3.connect(dbfile) as db:
            db.executescript("ALTER TABLE turns DROP COLUMN web_receipt; PRAGMA user_version=5;")
        db.close()
        store = Transcript(dbfile)
        self.assertEqual(store.stream()[0].answer, "之前的回复")
        self.assertFalse(store.stream()[0].web.label)
        receipt = WebUse(1, 0, ("公开检索",), ((LINK, "新版本"),))
        store.begin("new", "room", "desktop", "今天")
        store.record_web("new", receipt)
        store.settle("new", accepted=True, text="完成")
        store.record_web("new", WebUse(9))
        self.assertEqual(Transcript(dbfile).page("room")[-1].web, receipt)
        self.assertNotIn("公开检索", str(store.recent("room", 4)))
        with sqlite3.connect(dbfile) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            db.execute("UPDATE turns SET web_receipt='malformed' WHERE id='new'")
        db.close()
        self.assertFalse(store.stream()[0].web.label)
        store.clear("room")
        self.assertFalse(store.stream())

    def test_openai_web_alone_and_with_local_tools(self):
        settings = LlmSettings("openai", OPENAI_URL, "gpt-6.3-astra", "角色")
        for tools in ((), (TOOL,)):
            web = WebRun()
            with patch("zhuangfy.llm.transport.open_model", return_value=answer()) as http:
                body = chat(settings, "fixture", [], "公开信息", tools=tools, web=web)
            self.assertIn(LINK, body)
            req = http.call_args.args[0]
            self.assertEqual(req.full_url, OPENAI_URL+"/responses")
            payload = json.loads(req.data)
            self.assertIn({"type":"web_search"}, payload["tools"])
            self.assertEqual(len(payload["tools"]), 1+len(tools))
            self.assertNotIn("tool_choice", payload)
            self.assertFalse(payload["store"])
            self.assertEqual(web.receipt(), WebUse(1, 0, ("版本 发布页",), ((LINK, "新闻 <更新>"),)))
            self.assertNotIn("uncited", web.receipt().dump())

    def test_subscription_search_and_reading_are_not_double_counted(self):
        web = WebRun()
        incomplete = dict(SEARCH, status="failed")
        opened = dict(SEARCH, id="ws_2", action={"type":"open_page","url":LINK})
        events = stream({"type":"response.web_search_call.completed"},
                        {"type":"response.output_item.done","item":SEARCH},
                        {"type":"response.output_text.delta","delta":"看到了"},
                        {"type":"response.completed","response":{"output":[SEARCH,opened,incomplete]}})
        with patch.object(subscription, "_model_request", return_value=events) as mock:
            self.assertEqual(subscription.reply("test", [], 10, web=web), "看到了")
            payload = mock.call_args.args[2]
        self.assertNotIn("max_tool_calls", payload)
        self.assertIn("web_search_call.action.sources", payload["include"])
        self.assertEqual(web.receipt(), WebUse(1, 1, ("版本 发布页",), (), "incomplete"))

    def test_verified_markdown_does_not_drop_version_labels_or_split_a_qq_url(self):
        for label in ("docs.example.org", "Python 3.14.1"):
            text = f"参考 ([{label}]({LINK}))"
            note = {"type":"url_citation","url":LINK,"title":"来源","start_index":4,"end_index":len(text)-1}
            output = [SEARCH,{"type":"message","content":[
                {"type":"output_text","text":text,"annotations":[note]}]}]
            web = WebRun()
            web.observe(output)
            result = web.answer(output,text)
            self.assertEqual(result.count(LINK),1)
            if label.startswith("Python"):
                self.assertIn(label,result)
            body, parts = format_qq_reply("前文。" * 81 + result + " 然后。" * 40, private=True)
            self.assertIn(LINK,body)
            self.assertEqual(sum(LINK in p for p in parts),1)
        body,_ = format_qq_reply("字" * (MAX_QQ_CHARS-25) + " " + LINK,private=True)
        self.assertNotIn("https:",body)
        self.assertLessEqual(len(body),MAX_QQ_CHARS)

    def test_plain_answer_cannot_make_a_web_receipt(self):
        web = WebRun()
        text = "我查过了。"+LINK
        with patch.object(subscription,"_model_request",return_value=answer(text,search=False)):
            self.assertEqual(subscription.reply("test",[],5,web=web),text)
        self.assertFalse(web.receipt().label)
        self.assertFalse(web.receipt().citations)

    def test_declined_web_keeps_memory_and_no_web_after_private_tool(self):
        item = dict(type="function_call", name="memory_search", call_id="demo", arguments='{"query":"过去"}')
        tool = stream({"type":"response.completed","response":{"output":[item]}})
        web = WebRun()
        with patch.object(subscription, "_model_request", side_effect=[
                ModelRequestError("unsupported", status=400), tool, answer("好",search=False)]) as mock:
            call = subscription.reply("test", [], 6, tools=(TOOL,), web=web)
            self.assertEqual(call.resume("回忆"), "好")
            first,second,third = [v.args[2] for v in mock.call_args_list]
        self.assertEqual([t["type"] for t in first["tools"]], ["function","web_search"])
        self.assertEqual([t["type"] for t in second["tools"]], ["function"])
        self.assertNotIn("tools", third)
        self.assertEqual(web.receipt(), WebUse(issue="unsupported"))

    def test_no_replay_or_fallback_after_search_started(self):
        sub = ModelCandidate("first", subscription.PROVIDER, subscription.BASE_URL, "gpt-6.3-astra")
        other = ModelCandidate("second", "openai", OPENAI_URL, "gpt-6.3-astra")
        routes = ModelRoutes(reply=StagePolicy(candidates=(sub, other), retries=1))
        web = WebRun()
        events = stream({"type":"response.web_search_call.in_progress"},{"type":"response.failed"})
        with patch.object(subscription, "_model_request", return_value=events) as mock, \
                patch("zhuangfy.llm.routes.load_route_key",return_value=""), self.assertRaises(ModelRoutesFailed):
            invoke_stage("reply", LlmSettings(), "", [], "问题", routes=routes, web=web)
        self.assertEqual(mock.call_count,1)
        self.assertEqual(web.receipt().issue,"incomplete")

    def test_public_context_or_other_stages_never_receive_search(self):
        for stage, flags in (("planner",{}),("vision",{}),("reply",{"group_context":"群聊"}),
                             ("reply",{"public_discussion":True}),("reply",{"group_position":1})):
            with self.assertRaises(ValueError):
                invoke_stage(stage, LlmSettings(), "", [], "问题", web=WebRun(), **flags)
        for item in ("别联网", "不要使用网络", "不用搜", "不要上网查", "don't search",
                     "密码：private", "联系 me@example.org", "QQ 123456789"):
            self.assertFalse(permitted(item), item)
        self.assertTrue(permitted("最近有新版本吗"))
        for raw in ("javascript:alert(1)", "file:///tmp/a", "https://me:pass@example.org",
                    "https://192.168.1.1/", "https://x.local/", "https://[::1]/", "https://a.com/ bad",
                    "https://a.com/?token=example", "https://a.com\\@b.org", None, {}, "https://a.com:80/"):
            self.assertFalse(public_url(raw),raw)


class SearchScope(unittest.IsolatedAsyncioTestCase):
    async def test_real_host_binding_controls_discovery_and_receipts(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = Transcript(folder/"db.sqlite3")
        app = DirectRuntime(store, OwnerLink(101,202))
        self.enterContext(patch("zhuangfy.llm.direct.load_settings", return_value=LlmSettings(
            subscription.PROVIDER,subscription.BASE_URL,"gpt-6.3-astra","私有角色")))
        self.enterContext(patch("zhuangfy.llm.direct.load_routes", return_value=ModelRoutes()))
        self.enterContext(patch.object(subscription,"desktop_selection",return_value=(False,"","")))
        sent = []
        def provide(path,timeout,payload):
            enabled = {"type":"web_search"} in payload.get("tools", ())
            sent.append(enabled)
            return answer() if enabled else answer("收到",search=False)
        self.enterContext(patch.object(subscription,"_model_request",side_effect=provide))
        await app.start()
        self.addAsyncCleanup(app.close)
        async def show(draft):
            if draft.source == "qq":
                store.prepare_qq(draft.turn, (draft.answer,))
                store.ack_part(draft.turn,0)
            return True
        self.assertEqual(await app.desktop(app.primary,"刚开始",show),Status.HANDLED)
        store.save_options(native_web_search=True)
        for source, addr, text in (("desktop",None,"世界新闻"),("qq",Address(101,202),"官网更新"),
                                   ("qq",Address(101,203),"搜一下"),("qq",Address(101,202,404),"查一下"),
                                   ("voice",None,"新闻"),("desktop",None,"不要联网")):
            if addr:
                status = await app.qq(addr,"m"+str(len(sent)),text,show)
            else:
                status = await app.desktop(app.primary,text,show,voice=source=="voice")
            self.assertEqual(status,Status.HANDLED)
        store.save_options(native_web_search=False)
        self.assertEqual(await app.desktop(app.primary,"关掉了",show),Status.HANDLED)
        self.assertEqual(sent,[False,True,True,False,False,False,False,False])
        verified = [t for t in store.stream() if t.web.searches]
        self.assertEqual([t.source for t in verified],["qq","desktop"])
        self.assertTrue(all(t.room==app.primary and LINK in t.answer and t.usage.input_tokens==99 for t in verified))
