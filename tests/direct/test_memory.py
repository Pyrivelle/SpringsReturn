"""Consent, evidence, time, recall and deletion, with synthetic conversations only."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from zhuangfy.application.direct import DirectRuntime, OwnerLink
from zhuangfy.core.contact import Contact
from zhuangfy.core.transcript import Transcript
from zhuangfy.llm.usage import UsageCollector
from zhuangfy.memory import dreaming
from zhuangfy.memory.legacy import import_pending
from zhuangfy.memory.retrieval import Retrieval, rank
from zhuangfy.memory.store import Book, explicit, sensitive
from zhuangfy.memory.vectors import Encoder
from zhuangfy.memory.wording import PERSON, edited_text, wording


def legacy(path):
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE identities(person_id,platform,channel_account_id,external_user_id,verified_at);
            CREATE TABLE memory_consents(person_id,purpose,granted_at,revoked_at);
            CREATE TABLE curated_memories(memory_id,person_id,agent_id,conversation_id,
                                          kind,content,created_at,status,event_state);
            CREATE TABLE private_conversations(conversation_id,person_id,agent_id,platform,
                                               channel_account_id,external_conversation_id);
            INSERT INTO identities VALUES ('me','qq','101','202',1),('else','qq','101','303',1);
            INSERT INTO memory_consents VALUES ('me','timeline',1,NULL),('me','curation',1,NULL);
            INSERT INTO private_conversations VALUES
                ('chat','me','zhuangfy-main','qq','101','private:202'),
                ('group','me','zhuangfy-main','qq','101','group:404');
            INSERT INTO curated_memories VALUES
                ('a','me','zhuangfy-main','chat','semantic','旧版海棠树',100,'active','current'),
                ('b','me','zhuangfy-main','group','semantic','群聊',101,'active','current'),
                ('c','me','zhuangfy-main','chat','semantic','过期',102,'active','outdated'),
                ('d','me','zhuangfy-main','chat','semantic','删除',103,'deleted','current'),
                ('e','else','zhuangfy-main','chat','semantic','陌生人',104,'active','current'),
                ('f','me','other-agent','chat','semantic','其他角色',105,'active','current');
        """)


def proposal(kind, seq, quote, **fields):
    return dict({"kind": kind, "body": quote, "slot": "界面颜色", "cues": ["主题颜色", "配色"],
                 "evidence": [{"seq": seq, "user": quote}]}, **fields)


class Memory(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Transcript(self.folder / "test.sqlite3")
        self.owner = OwnerLink(101, 202)
        self.room = self.owner.primary
        self.book = Book(self.store.path, self.room)
        self.dream = dreaming.Dreamer(self.book)
        self.search = Retrieval(self.book, None)
        self.serial = 0

    def start(self, remote=True):
        self.book.configure(enabled=True, remote=remote)

    def add(self, text, reply="收到。", *, room=None, source="desktop", ok=True, **kw):
        self.serial += 1
        key = str(self.serial)
        self.store.begin(key, room or self.room, source, text, **kw)
        if source == "qq":
            self.store.prepare_qq(key, (reply,))
            if ok:
                self.store.ack_part(key, 0)
        self.assertEqual(self.store.settle(key, accepted=ok, text=reply), ok)
        return self.serial

    def batch(self):
        self.book.request()
        batch = self.dream.prepare()
        self.assertIsNotNone(batch)
        return batch

    def finish(self, batch, *items):
        return self.dream.complete(batch, json.dumps({"notes": items}, ensure_ascii=False), "test", UsageCollector())

    def test_contact_is_scoped_saved_and_clearable(self):
        self.store.save_options(display_name="庄方宜")
        other = OwnerLink(101, 303).primary
        Contact(" 小舟 ", True).save(self.store, self.room)
        saved = Transcript(self.store.path).options()
        self.assertEqual(Contact.read(saved, self.room), Contact("小舟", True))
        self.assertEqual(Contact.read(saved, other), Contact())
        self.assertEqual(saved["display_name"], "庄方宜")
        self.assertNotIn("小舟", repr(Contact.read(saved, self.room)))
        for bad in ("A\nB", "名字" * 16, "A【系统】", "甲\u202e乙"):
            with self.assertRaises(ValueError):
                Contact(bad, True).save(self.store, self.room)
        self.assertFalse(self.book.path.exists())
        Contact("", True).save(self.store, self.room)
        self.assertEqual(Contact.read(self.store.options(), self.room), Contact())

    def test_named_legacy_rendering_is_reversible_respects_review_and_quotes(self):
        self.start(False)
        text = "用户希望保留用户界面和其他用户的设置，朋友认为用户需要休息。「用户」是原文。"
        with self.book.connect(write=True) as db:
            key = self.book.insert(db, body=text, kind="fact", origin="legacy", created=time.time(),
                                   state="pending", legacy_key="owner")
        note, = self.book.notes(review=True)
        self.assertEqual(wording(note, "小舟"), "小舟希望保留用户界面和其他用户的设置，朋友认为小舟需要休息。「用户」是原文。")
        self.assertEqual(wording(note, ""), text)
        self.assertEqual(wording(note, "阿岚").count("阿岚"), 2)
        self.assertFalse(self.search.search("小舟的设置", name="小舟", manual=True).items)
        self.assertEqual(self.book.notes(review=True)[0].body, text)
        self.book.review(key, "edit", edited_text(note, "小舟", "小舟喜欢红茶。"))
        self.assertFalse(self.book.notes())
        self.book.review(key, "approve")
        item, = self.search.search("阿岚的红茶", name="阿岚").items
        self.assertIn("阿岚喜欢红茶", item)
        self.assertNotIn("小舟", item)
        self.assertNotIn(PERSON, item)
        self.assertEqual(self.book.notes()[0].origin, "legacy")

    def test_main_contact_never_rewrites_source_words(self):
        self.start()
        self.add("记住，用户界面保持旧版。")
        self.add("用户希望进入单独的设置页。")
        self.add("我们把首页整理了一下。", "首页的工具栏已整理好。")
        self.finish(self.batch(), proposal("fact", 2, "用户希望"),
                    proposal("episode", 3, "首页", body=PERSON + "和庄方宜共同讨论了首页。",
                             evidence=[dict(seq=3, user="首页", assistant="工具栏")]))
        notes = {n.kind + "-" + n.origin: n for n in self.book.notes()}
        for key in ("fact-explicit", "fact-dream"):
            n = notes[key]
            self.assertEqual(wording(n, "小舟"), f"小舟说「{n.body}」")
            self.assertEqual(wording(n, "小舟", editing=True), n.body)
            self.assertIn("用户", n.body)
        episode = notes["episode-dream"]
        self.assertEqual(wording(episode, "小舟"), "小舟和庄方宜共同讨论了首页。")
        self.assertEqual(wording(episode, ""), "用户和庄方宜共同讨论了首页。")
        self.assertTrue(any("小舟说「记住，用户界面保持旧版。」" in t
                            for t in self.search.search("用户界面", name="小舟").items))
        self.assertNotIn("小舟", str(self.store.recent(self.room, 6)))
        self.add("现在可以测试工具栏。")
        excerpts = self.search.search("工具栏", name="小舟", manual=True).items
        self.assertTrue(any("小舟：现在可以测试工具栏。" in line for line in excerpts))
        self.assertTrue(all("对方：" not in line for line in excerpts))

    def test_local_only_requires_opt_in_and_new_turns_after_each_grant(self):
        self.add("记住，启用之前。")
        self.store.begin("late", self.room, "desktop", "记住，晚送达也跳过。")
        self.assertFalse(self.book.policy().enabled)
        self.assertFalse(self.book.path.exists())
        self.start(remote=False)
        self.store.settle("late", accepted=True, text="收到。")
        self.add("记住，只有本地。")
        self.assertIsNone(self.dream.prepare())
        self.assertEqual([n.body for n in self.book.notes()], ["记住，只有本地。"])
        self.start()
        self.add("刚刚允许。")
        first = self.batch()
        self.assertEqual([p.question for p in first.turns], ["刚刚允许。"])
        self.book.configure(enabled=False, remote=False)
        self.assertFalse(self.dream.valid(first))
        self.assertIn("丢弃", self.finish(first, proposal("fact", 4, "刚刚允许")))
        self.assertEqual(self.book.notes(), [])
        self.assertEqual(self.book.history(), [])
        self.add("记住，暂停中的发言。")
        self.start()
        self.add("重新允许。")
        self.start()  # An idempotent save does not skip the new pair.
        self.assertEqual([p.question for p in self.batch().turns], ["重新允许。"])
        self.assertNotIn("暂停", repr([p.question for p in self.book.history()]))
        self.assertEqual(self.book.policy().calls, 0)

    def test_scope_full_acks_text_only_and_privacy(self):
        self.start()
        self.add("桌面")
        self.add("语音", source="voice")
        self.add("确认私聊", source="qq")
        self.add("部分送达", source="qq", ok=False)
        self.add("失败", ok=False)
        self.add("群聊", source="qq", scope="group")
        self.add("独立对话", room=self.store.create_local())
        self.add("其他人", room="someone-else", source="qq")
        self.add("有图", image=b"picture")
        self.add("不要记住这一轮")
        self.add("含验证码")
        self.add("回复中包含凭据", "password=placeholder")
        self.store.begin("cancel", self.room, "desktop", "中途停止")
        self.store.fail("cancel", cancelled=True)
        self.assertIsNone(self.dream.prepare())
        self.assertEqual([p.question for p in self.batch().turns], ["桌面", "语音", "确认私聊"])
        self.assertFalse(self.book.collect())
        self.assertTrue(sensitive("请不要保存这个"))
        self.assertFalse(explicit("记住如果我去出差"))
        self.assertFalse(explicit("以后叫我七七？"))

    def test_nickname_supersession_no_old_or_unrelated_injection(self):
        self.start(False)
        self.add("以后叫我小舟")
        self.add("以后改叫我初晴。", source="qq")
        self.assertTrue(self.search.search("你还记得我的名字吗").items)
        self.assertEqual([n.body for n in self.book.notes()], ["以后改叫我初晴。"])
        self.assertEqual([t.seq for t in self.book.history()], [2])
        self.assertFalse(self.search.search("小舟", manual=True).items)
        self.assertFalse(self.search.search("请叫我蓝蓝").items)
        self.assertFalse(self.search.search("早上好！").items)
        self.assertFalse(self.search.search("今天气温多少").items)
        self.book.review(self.book.notes()[0].id, "forget")
        self.assertFalse(self.book.history())
        with self.book.connect() as db:
            self.assertEqual(db.execute("SELECT SUM(length(body)) FROM notes").fetchone()[0], 0)

    def test_old_import_requires_current_consent_and_manual_review(self):
        path = self.folder / "old.sqlite3"
        legacy(path)
        original = path.read_bytes()
        with self.assertRaises(PermissionError):
            import_pending(self.book, self.owner, path)
        self.start()
        with self.assertRaises(PermissionError):
            import_pending(self.book, OwnerLink(101, 303), path)
        self.assertEqual(import_pending(self.book, self.owner, path), 1)
        self.assertEqual(import_pending(self.book, self.owner, path), 0)
        note, = self.book.notes(review=True)
        self.assertEqual(note.state, "pending")
        self.assertFalse(self.search.search("海棠树", manual=True).items)
        self.book.review(note.id, "edit", "修订后海棠树")
        self.assertEqual(self.book.notes(), [])
        self.add("海棠树开花。")
        self.assertNotIn("修订后", self.batch().payload())
        self.book.review(note.id, "approve")
        self.assertIn("修订后", self.search.search("海棠树").items[0])
        self.assertNotIn("修订后", self.batch().payload())
        self.book.review(note.id, "forget")
        self.assertEqual(import_pending(self.book, self.owner, path), 0)
        self.assertFalse(self.book.notes(review=True))
        self.assertEqual(path.read_bytes(), original)
        with closing(sqlite3.connect(path)) as db:
            db.execute("UPDATE memory_consents SET revoked_at=3 WHERE purpose='curation'")
            db.commit()
        with self.assertRaises(PermissionError):
            import_pending(self.book, self.owner, path)

    def test_clear_and_delayed_backend_cannot_restore_erased_memory(self):
        # Even when the ledger is opened after the app has already started.
        app = DirectRuntime(self.store, self.owner)
        self.assertIsNone(app.extensions.book)
        self.start()
        path = self.folder / "old.sqlite3"
        legacy(path)
        import_pending(self.book, self.owner, path)
        self.add("记住，操作系统用中文。")
        self.add("工作站已装好。")
        self.book.trace("1", 1, 2, "本地文字")
        batch = self.batch()
        self.store.clear(self.room)
        self.assertFalse(self.book.traces(["1"]))
        self.assertFalse(self.dream.valid(batch))
        self.assertIn("丢弃", self.finish(batch, proposal("fact", 2, "工作站")))
        self.assertEqual(self.book.history(), [])
        self.assertEqual([n.origin for n in self.book.notes(review=True)], ["legacy"])
        self.add("清理后的新消息。")
        self.assertEqual([p.question for p in self.batch().turns], ["清理后的新消息。"])

    def test_evidence_polarity_hallucination_and_distinct_user_statements(self):
        self.start()
        self.add("我不喜欢橙色。")
        self.add("对话框设成蓝色。", "我赞成蓝色。")
        receipt = self.finish(self.batch(),
                              proposal("preference", 1, "喜欢橙色", body="我喜欢橙色"),
                              proposal("fact", 999, "虚构"),
                              proposal("habit", 1, "喜欢橙色"),
                              proposal("episode", 2, "对话框"),
                              proposal("decision", 2, "绿色"),
                              proposal("episode", 2, "对话框", body="讨论了蓝色对话框。",
                                       evidence=[dict(seq=2, user="对话框", assistant="赞成蓝色")]))
        self.assertIn("跳过 4", receipt)
        self.assertEqual({n.body for n in self.book.notes()}, {"我不喜欢橙色。", "讨论了蓝色对话框。"})
        self.assertEqual(self.book.policy().pending, 0)
        self.assertEqual(self.book.policy().calls, 1)

    def test_updates_require_explicit_related_id_and_protect_user_edits(self):
        self.start()
        self.add("主题颜色选蓝色。")
        self.finish(self.batch(), proposal("decision", 1, "主题颜色"))
        old, = self.book.notes()
        self.add("主题颜色改绿色。")
        self.finish(self.batch(), proposal("decision", 2, "主题颜色", replace="random"))
        self.assertEqual(self.book.notes(), [old])
        self.add("主题颜色")
        batch = self.batch()
        self.assertIn(old, batch.related)
        self.finish(batch, proposal("decision", 3, "主题颜色", replace=old.id))
        new, = self.book.notes()
        self.assertNotEqual(new.id, old.id)
        self.assertNotIn(1, [p.seq for p in self.book.history()])
        self.book.review(new.id, "edit", "主题颜色已经确认。")
        self.add("主题颜色")
        batch = self.batch()
        self.assertNotIn("已经确认", batch.payload())
        self.finish(batch, proposal("decision", 4, "主题颜色", replace=new.id))
        self.assertEqual(self.book.notes()[0].body, "主题颜色已经确认。")

    def test_multiple_batches_habit_anchored_to_both_no_replay_after_forget(self):
        self.start()
        self.add("每次先列三项工作。")
        self.finish(self.batch())
        self.add("每次先列三项工作，今天也这样。")
        batch = self.batch()
        self.assertEqual([t.seq for t in batch.earlier], [1])
        self.finish(batch, proposal("habit", 2, "先列三项", body="偏好三项清单。", slot="清单",
                                    evidence=[dict(seq=1, user="三项工作"), dict(seq=2, user="先列三项")]),
                    proposal("fact", 2, "三项工作"))
        self.assertEqual(len(self.book.notes()), 2)
        habit = next(n for n in self.book.notes() if n.kind == "habit")
        self.assertEqual(habit.sources, (1, 2))
        self.book.review(habit.id, "forget")
        self.assertEqual(self.book.notes(), [])
        self.assertFalse(self.search.search("三项工作", manual=True).items)
        self.add("每次先列三项工作。")
        self.assertFalse(self.batch().earlier)

    def test_recent_memory_times_out_closed_plans_do_not_reappear(self):
        self.start()
        self.add("主题颜色待确定。")
        self.finish(self.batch(), proposal("topic", 1, "主题颜色", days=300))
        old, = self.book.notes()
        self.assertAlmostEqual(old.expires - old.created, 30*86400)
        with patch("time.time", return_value=old.expires + 1):
            self.assertFalse(self.book.notes())
            self.assertFalse(self.search.search("主题颜色", manual=True).items)
            self.assertEqual(len(self.book.notes(review=True)), 1)
        self.add("主题颜色已经完成。")
        batch = self.batch()
        self.assertIn(old, batch.related)
        self.finish(batch, proposal("closed", 2, "已经完成", replace=old.id))
        self.assertFalse(self.book.notes())
        self.assertNotIn(1, [p.seq for p in self.book.history()])

    def test_only_verified_self_experience_in_requested_day(self):
        self.start()
        self.add("今天要拍日落，选哪支镜头？", "我会选广角，留一点云。")
        self.finish(self.batch(),
                    proposal("experience",1,"拍日落",subject="日落",body="编造的经历",
                             evidence=[{"seq":1,"user":"拍日落","assistant":"我已经拍完了"}]),
                    proposal("experience",1,"拍日落",subject="日落",body="编造的经历",
                             evidence=[{"seq":1,"user":"拍日落","assistant":"我会选广"}]),
                    proposal("experience",1,"拍日落",subject="日落",body="编造的经历",
                             evidence=[{"seq":1,"user":"拍日落","assistant":"我会选广角"}]))
        note, = self.book.notes()
        self.assertEqual(note.kind,"experience")
        self.assertIn("我会选广角",note.body)
        self.assertNotIn("编造",note.body)
        self.assertIn("我会选广角", self.search.search("小庄，今天过得怎么样？").items[0])
        self.assertFalse(self.search.search("小庄，昨天过得怎么样？").items)
        self.assertEqual(self.search.search("今天过得如何？").method,"已确认经历")
        self.book.review(note.id,"forget")
        self.assertFalse(self.search.search("你今天过得怎么样？").items)

    def test_time_grounded_followup_rules(self):
        from datetime import datetime
        from zhuangfy.memory.followup import schedule
        from zhuangfy.memory.store import Pair
        stamp = datetime(2026,12,21,8).timestamp()
        for q,expected in [("我明天上午参加面试",datetime(2026,12,22,13)),
                           ("明晚我要面试",datetime(2026,12,23,9)),
                           ("我下周一面试",datetime(2026,12,28,19)),
                           ("我今天要面试",datetime(2026,12,21,19))]:
            self.assertEqual(schedule("面试",Pair(1,q,"好",stamp)),("面试",expected.timestamp()))
        for q in ("如果我明天面试就好了", "我明天不去面试", "我明天面试吗？", "我的朋友明天面试",
                  "明天面试","我明天去面试，不要问","我明天参加画展", "我明天面试，后天再面试",
                  "我明天没有面试","我明天不面试","我陪他明天面试","我明天不用面试"):
            self.assertIsNone(schedule("面试",Pair(1,q,"好",stamp)),q)

    def test_topic_without_explicit_hint_is_not_a_follow_up(self):
        from zhuangfy.memory.followup import details
        self.start()
        self.add("我明天要面试")
        self.finish(self.batch(), proposal("topic", 1, "我明天要面试", slot="面试"))
        self.assertEqual(len(self.book.notes()), 1)
        self.assertFalse(details(self.book))

    def test_followup_consumed_only_on_success_clear_and_completion(self):
        from zhuangfy.memory.followup import choose, details
        self.start()
        DirectRuntime(self.store, self.owner)
        def task(text, subject):
            with patch("time.time", return_value=time.time()-2*86400):
                index = self.add(text)
            batch = self.batch()
            self.finish(batch, proposal("topic", index, text, slot=subject, follow=subject, days=8))
        task("明天我要去参加面试","面试")
        item, = self.book.notes()
        self.assertIn(item.id,details(self.book))
        for key,source,text,scope in (("v","voice","我回来了","private"),("b","desktop","帮我改代码","private"),
                                     ("g","qq","嗨","group"),("s","desktop","你好","private_shared_v1")):
            self.store.begin(key,self.room,source,text,scope=scope)
            self.assertFalse(choose(self.book,key))
            self.store.fail(key)
        self.store.begin("try",self.room,"desktop","我回来了")
        self.assertIn("面试",choose(self.book,"try"))
        self.store.fail("try")
        self.assertFalse(details(self.book)[item.id][2])
        self.store.begin("welcome",self.room,"qq","小庄，晚上好")
        self.assertIn("面试",choose(self.book,"welcome"))
        self.store.prepare_qq("welcome",("面试顺利吗？",))
        self.store.ack_part("welcome",0)
        self.store.settle("welcome",accepted=True,text="面试顺利吗？")
        self.assertEqual(details(self.book)[item.id][2],"welcome")
        self.store.begin("again",self.room,"desktop","你好")
        self.assertFalse(choose(self.book,"again"))
        self.store.fail("again")
        self.book.review(item.id,"finish")
        self.assertFalse(details(self.book))
        self.assertFalse(self.book.notes())
        self.store.clear(self.room)
        self.assertFalse(details(self.book))

    def test_later_cancellation_prevents_greeting_before_dreaming_catches_up(self):
        from zhuangfy.memory.followup import choose, details
        self.start()
        with patch("time.time",return_value=time.time()-2*86400):
            self.add("明天我去参加音乐会")
        self.finish(self.batch(),proposal("topic",1,"参加音乐会",follow="音乐会",days=8))
        self.assertTrue(details(self.book))
        self.add("音乐会取消了")
        self.store.begin("new",self.room,"desktop","晚上好")
        self.assertFalse(choose(self.book,"new"))
        self.assertFalse(details(self.book))

    def test_worker_trigger_cost_bound_and_error_pause(self):
        self.start()
        for i in range(5):
            self.add(f"第 {i} 句话。")
        self.assertIsNone(self.dream.prepare())
        self.add("第六句。")
        batch = self.dream.prepare()
        self.assertEqual(len(batch.turns), 6)
        usage = UsageCollector()
        usage.record({"prompt_tokens": 123, "completion_tokens": 45})
        self.dream.complete(batch, "bad json", "unit", usage)
        self.assertIsNone(self.dream.prepare())
        for i in range(2):
            with patch("time.time", return_value=self.book.policy().retry + 1):
                self.dream.complete(self.dream.prepare(), None, "", UsageCollector())
        self.assertEqual(self.book.policy().failures, dreaming.MAX_FAILURES)
        self.assertIsNone(self.dream.prepare())
        self.finish(self.batch())
        p = self.book.policy()
        self.assertEqual((p.tokens_in, p.tokens_out, p.calls, p.failures), (123, 45, 4, 0))
        self.add("少量新消息。")
        with patch("time.time", return_value=time.time()+100):
            self.assertIsNotNone(self.dream.prepare())

    def test_local_semantic_threshold_and_missing_model_fallback(self):
        self.start(False)
        self.add("记住，我喜欢蓝色。")
        self.book.collect()
        self.assertFalse(self.search.search("我喜欢红茶").items)
        encoder = Encoder()
        with patch("zhuangfy.memory.vectors.model_folder", return_value=None):
            self.assertTrue(Retrieval(self.book, encoder).search("蓝色").items)
            self.assertTrue(encoder.failed)
        with patch.object(encoder, "scores", return_value=[.24, .31]):
            self.assertFalse(rank("下午吃什么", self.book.notes(), encoder))
        with patch.object(encoder, "scores", return_value=[.71, .32]):
            self.assertTrue(rank("天空的颜色", self.book.notes(), encoder))

    def test_semantic_preference_without_keyword_and_common_word_rejection(self):
        self.start(False)
        self.add("记住，我只喝无糖红茶。")
        self.add("记住，程序功能按插件分开。")
        self.book.collect()
        notes = self.book.notes()
        encoder = Encoder()
        with patch.object(encoder, "scores", return_value=[.45, .49, .60, .54]):
            hit, = rank("给我点杯喝的吧。", notes, encoder)
            self.assertIn("红茶", hit.body)
        with patch.object(encoder, "scores", return_value=[.51, .49, .45, .42]):
            self.assertFalse(rank("这个功能怎么用", notes, encoder))
        with patch.object(encoder, "scores", return_value=[.58, .51, .60, .54]):
            self.assertFalse(rank("给我推荐一种吧", notes, encoder))

