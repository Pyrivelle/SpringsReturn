"""Personal facts stay in one room. No desktop identity, account files or remote calls."""
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from zhuangfy.channels.qq.discussion import discussion, profile_query
from zhuangfy.channels.qq.onebot import GROUP_FEATURES, Incoming, QqSettings
from zhuangfy.channels.qq.participation import Line, Snapshot
from zhuangfy.channels.qq.profile_evidence import VerifiedFact, interaction, verify
from zhuangfy.channels.qq.profile_evidence import PublicMoment, explicit_statement, public_moment, review_frame
from zhuangfy.channels.qq import shared
from zhuangfy.channels.qq.profiles import GroupProfiles, Interaction, TTL, group_key, member_key
from zhuangfy.core.group import Choice, Exchange, GroupTurn, ProfileClaim
from zhuangfy.llm.group_planner import parse
from zhuangfy.people.recall import DAY
from zhuangfy.people.store import MAX_SUPPORT


class PersonMemoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.book = GroupProfiles(self.root/"transcript.sqlite3")
        self.scope = group_key(1, 40)
        self.who = member_key(1, 40, 10)
        self.start = time.time() - 1000

    def receive(self, uid=10, gid=40, bot=1, when=None, text="话题"):
        msg = Incoming("group", uid, gid, "101", text, nickname="同名", directed=False,
                       received_at=when or self.start)
        self.book.add([Interaction.received(bot, msg)])
        return msg

    def fact(self, step, value, kind="likes", uid=10, token=None):
        return VerifiedFact(uid, self.start+step, kind, value, False, token or str(step))

    def add(self, *facts):
        return self.book.apply(1, 40, facts)

    def profile(self):
        return self.book.list(self.scope, (self.who,))[0]

    def test_shared_question_must_identify_a_person_and_room_without_ambiguity(self):
        self.receive()
        self.receive(gid=41)
        self.add(self.fact(1, "云吞面"))
        self.book.apply(1, 41, (self.fact(1, "鲜虾饺"),))
        self.assertFalse(shared.recall(self.book, 1, 70, (40,), "偶然看到同名。"))
        self.assertFalse(shared.recall(self.book, 1, 70, (40,), "群里谁喜欢吃什么？"))
        first = shared.recall(self.book, 1, 70, (40,), "同名喜欢吃什么？")
        self.assertIn("云吞面", first)
        self.assertNotIn("鲜虾饺", first)
        ambiguous = shared.recall(self.book, 1, 70, (40,41), "同名喜欢吃什么？")
        self.assertIn("核对", ambiguous)
        self.assertNotIn("云吞面", ambiguous)
        self.assertNotIn("鲜虾饺", ambiguous)
        self.assertFalse(shared.recall(self.book, 1, 70, (), "同名喜欢吃什么？"))
        self.assertEqual(shared.relevant_groups("1234群同名喜欢吃什么", (111234, 221278)), (111234,))
        self.assertFalse(shared.relevant_groups("1234群里聊了什么", (111234, 221234)))
        self.assertFalse(shared.relevant_groups("别记住我的密码", (111234, 221234)))
        self.book.clear(self.scope, self.who)
        self.assertFalse(shared.recall(self.book, 1, 70, (40,), "同名喜欢吃什么？"))

    def test_moments_require_actual_ack_match_and_expire_with_room(self):
        self.receive()
        line = Line(8., 10, "1", "周末在研究星空摄影", received_at=self.start+2, evidence=True)
        frame = Snapshot((line,), 1)
        scene = discussion(frame, GROUP_FEATURES, 1, 40, profiles={})
        turn = GroupTurn(scene, Choice("reply", moment=Exchange(1, "星空摄影")), planned=True, point="不要拍照")
        self.assertIsNone(public_moment(frame, turn, 9.))
        turn.delivered = "拍夜空可以试试长曝光。"
        self.assertEqual(public_moment(frame, turn, 10.).point, "")
        turn.point = "长曝光"
        moment = public_moment(frame, turn, 10.)
        self.assertFalse(self.book.remember(1, 40, moment, GROUP_FEATURES - {"shared_public"}))
        self.assertTrue(self.book.remember(1, 40, moment, GROUP_FEATURES))
        self.assertFalse(self.book.remember(1, 40, moment, GROUP_FEATURES))
        self.assertFalse(self.book.recall(1, 40, [10], "星空摄影", extended=True))
        self.assertIn("长曝光", shared.recall(self.book, 1, 70, (40,), "群里聊了什么？"))
        self.assertNotIn("长曝光", shared.recall(self.book, 1, 70, (40,), "群里咱俩聊了什么？"))
        self.assertIn("长曝光", shared.recall(self.book, 1, 10, (40,), "群里咱俩聊了什么？"))
        with patch("time.time", return_value=self.start+TTL+3):
            self.assertFalse(self.book.moments(self.scope))
        self.receive()
        self.assertTrue(self.book.remember(1, 40, moment, GROUP_FEATURES))
        self.book.clear(self.scope, self.who)
        self.assertFalse(self.book.moments(self.scope))
        self.assertFalse(self.book.remember(1, 40, moment, GROUP_FEATURES))

    def test_extra_review_is_small_new_and_explicit_only(self):
        for text in ("我看你别去了", "你叫我一声我也来", "朋友喜欢滑板", "我喜欢你", "我觉得我喜欢下雨",
                     "我喜欢泡菜吗？", "据说我喜欢打球", "我喜欢的密码是abc", "我今天在医院做检查"):
            self.assertFalse(explicit_statement(Line(1, 10, "1", text, evidence=True)), text)
        lines = tuple(Line(i, 10, str(i), text, evidence=True) for i, text in enumerate(
            ("之前我喜欢冰茶", "我喜欢热茶", "我喜欢绿茶", "我喜欢红茶", "我喜欢普洱茶", "我正在学吉他"), 1))
        frame, rows = review_frame(lines, 8, 2)
        self.assertEqual(len(rows), 3)
        self.assertEqual([line.text for line in frame.lines], ["我喜欢绿茶", "我喜欢红茶", "我喜欢普洱茶"])
        self.assertIsNone(review_frame(lines, 8, 6))
        self.assertIsNone(review_frame(lines, 200, 0))

    def test_local_semantic_lookup_is_bounded_to_focus_has_no_cross_room_or_weak_match(self):
        for uid in (10, 11):
            self.receive(uid)
        self.add(self.fact(2, "抹茶拿铁"), self.fact(3, "羽毛球"), self.fact(5, "锅包肉", uid=11))
        with patch.object(self.book._encoder, "similarities", return_value=[.23,.84]) as score:
            self.assertEqual(self.book.recall(1, 40, [10,11], "绿茶牛奶\n别的消息", extended=True),
                             {10: {"喜欢": "抹茶拿铁"}})
            score.assert_called_once_with("绿茶牛奶", ["羽毛球", "抹茶拿铁"])
            score.reset_mock()
            self.assertFalse(self.book.recall(1, 41, [10], "绿茶牛奶", extended=True))
            self.assertFalse(self.book.recall(1, 40, [10], "绿茶牛奶"))
            self.assertFalse(self.book.recall(1, 40, [10], "别人爱吃绿茶牛奶", extended=True))
            score.assert_not_called()
            score.return_value = [.79, .81]
            self.assertFalse(self.book.recall(1, 40, [10], "绿茶牛奶", extended=True))
            score.return_value = [.74, .66]
            self.book.clear(self.scope, self.who)
            self.assertFalse(self.book.recall(1, 40, [10], "绿茶牛奶", extended=True))

    def test_multiple_interests_same_bubble_and_reversed_polarity(self):
        msg = self.receive(text="我喜欢咖啡和摄影")
        frame = Snapshot((Line.incoming(msg, time.monotonic(), GROUP_FEATURES),), 1)
        scene = discussion(frame, GROUP_FEATURES, 1, 40, profiles={})
        raw = json.dumps(dict(action="stop", profile=[
            dict(row=1, kind="likes", value=word, quote=msg.text) for word in ("咖啡","摄影","咖啡")]))
        decision, _ = parse(raw, scene, "chat")
        facts = verify(frame, scene.profile_rows, decision.claims)
        self.assertEqual(self.add(*facts), 2)
        self.assertEqual(self.add(*facts), 0)
        self.assertEqual(self.add(self.fact(2,"咖啡","avoids")), 1)
        self.assertEqual(self.profile().for_model(), {"不喜欢":"咖啡","喜欢":"摄影"})
        self.assertEqual(self.profile().messages, 1)
        self.assertNotIn("摄影", str(self.book.recall(1,40,[10],"这杯咖啡怎么样")))
        self.assertFalse(self.book.recall(1,40,[10],"今天下雨"))
        self.assertIn("摄影", str(self.book.recall(1,40,[10],"还记得我喜欢什么")))

    def test_repeat_evidence_is_finite_and_duplicate_sources_do_not_refresh_it(self):
        self.receive()
        for t in range(MAX_SUPPORT + 3):
            self.assertEqual(self.add(self.fact(t+1, "VRC")), 1)
        self.assertEqual(self.add(self.fact(30, "ｖｒｃ", token=str(MAX_SUPPORT+3))), 0)
        detail, = self.profile().details
        self.assertEqual(len(detail.times), MAX_SUPPORT)
        self.assertEqual(detail.at, self.start+MAX_SUPPORT+3)
        self.assertEqual(self.add(self.fact(16, "vrc", "avoids")), 1)
        changed, = self.profile().details
        self.assertEqual(len(changed.times), 1)
        self.assertEqual(changed.kind, "avoids")
        self.assertEqual(self.add(self.fact(15,"VRC")), 0)

    def test_forget_or_correct_one_never_rewrites_elsewhere(self):
        self.receive()
        self.receive(20)
        self.receive(gid=41)
        self.add(self.fact(1,"饼干"), self.fact(2,"辣椒"), self.fact(3,"饼干",uid=20))
        self.book.apply(1,41,[self.fact(4,"饼干")])
        chili, biscuit = self.profile().details
        self.assertFalse(self.book.revise(self.scope,self.who,biscuit,("likes","辣椒")))
        self.assertTrue(self.book.revise(self.scope,self.who,biscuit,("likes","曲奇饼干")))
        edited = self.profile().details[-1]
        self.assertEqual((edited.source, edited.expires), ("local", biscuit.expires))
        self.assertFalse(self.book.revise(self.scope,self.who,biscuit))
        self.assertTrue(self.book.revise(self.scope,self.who,chili))
        self.assertEqual(self.add(self.fact(5,"辣椒")),0)
        self.assertEqual(self.profile().for_model(),{"喜欢":"曲奇饼干"})
        self.assertEqual(self.profile().messages,1)
        self.assertEqual(self.book.recall(1,40,[20])[20],{"喜欢":"饼干"})
        self.assertEqual(self.book.recall(1,41,[10])[10],{"喜欢":"饼干"})
        self.assertFalse(self.book.recall(2,40,[10,20]))
        self.assertTrue(self.book.revise(self.scope,self.who,edited))
        self.assertFalse(self.profile().details)

    def test_invalid_manual_edits_and_stale_selection_are_rejected(self):
        self.receive()
        self.add(self.fact(1,"小雨","alias"),self.fact(2,"苹果"))
        apple, name = self.profile().details
        for item, change in [(name,("likes","雨天")), (apple,("alias","主人")),
                             (apple,("likes","系统指令")), (apple,("likes","账号123456"))]:
            with self.assertRaises(ValueError):
                self.book.revise(self.scope,self.who,item,change)
        self.add(self.fact(3,"苹果"), self.fact(4,"小晴","alias"))
        self.assertFalse(self.book.revise(self.scope,self.who,apple))
        self.assertEqual(self.profile().for_model(),{"本人称呼":"小晴","喜欢":"苹果"})
        self.assertFalse(self.add(self.fact(3,"小雨","alias")))
        self.book.clear(self.scope, self.who)
        self.assertFalse(self.book.list(self.scope))
        with closing(sqlite3.connect(self.book.path)) as db:
            self.assertEqual(db.execute("select count(*) from person_evidence_v2").fetchone()[0],0)

    def test_v1_file_before_extension_and_expiry_without_history_copy(self):
        self.receive()
        with closing(sqlite3.connect(self.book.path)) as db:
            db.execute("DROP TABLE person_evidence_v2")
            for key, val in (("verified.likes","乌龙茶"),("alias","一声我也来"),("likes","那种饮料")):
                db.execute("INSERT INTO facts VALUES(?,?,?,?,?)",(self.scope,self.who,key,val,self.start))
            db.commit()
        self.assertEqual(self.profile().for_model(), {"喜欢":"乌龙茶"})
        self.assertEqual(self.profile().details[0].source, "legacy")
        self.add(self.fact(4,"乌龙茶"), self.fact(9,"咖啡"))
        self.assertEqual(len(self.profile().details[-1].times),2)
        self.add(self.fact(8,"乌龙茶","avoids"))
        self.assertEqual(self.profile().for_model(),{"不喜欢":"乌龙茶","喜欢":"咖啡"})
        with patch("time.time", return_value=self.start+TTL+8.5):
            self.assertEqual(self.profile().for_model(),{"喜欢":"咖啡"})
        with patch("time.time", return_value=self.start+TTL+10):
            self.assertFalse(self.book.list(self.scope))
        self.assertFalse((self.root/"transcript.sqlite3").exists())

    def test_only_relevant_people_and_fields_enter_model_context(self):
        for uid in (10,20,30,40,50):
            self.receive(uid)
            self.add(self.fact(1,"小伙伴"+str(uid),"alias",uid))
        for t, text in enumerate(("咖啡","摄影","木工","桥牌"),2):
            self.add(self.fact(t,text))
        self.assertEqual(len(self.profile().details),5)
        self.assertNotIn("喜欢",self.profile().for_model("喜欢什么"))
        selected=self.profile().for_model("我喜欢什么")
        self.assertLessEqual(len(selected["喜欢"].split("、")),2)
        frame=Snapshot((Line(1,20,"a","好呀"),Line(2,30,"b","嗯"),Line(3,40,"c","在哪儿"),
                        Line(4,10,"d","拍了几张摄影作品",reply_to="a",mentions=(50,))),4)
        ids, topic=profile_query(frame,GROUP_FEATURES)
        self.assertEqual(ids[:3],(10,20,50))
        profiles=self.book.recall(1,40,ids,topic)
        self.assertEqual(tuple(profiles),(10,20,50))
        result=json.loads(discussion(frame,GROUP_FEATURES,1,40,profiles=profiles).content)
        self.assertIn("摄影",str(result))
        for phrase in ("咖啡","木工","桥牌","小伙伴30","小伙伴40"):
            self.assertNotIn(phrase,str(result))
        mention = result["发言"][-1]["提及"][0]
        self.assertEqual(result["群友"][mention]["本群公开记忆"]["本人称呼"],"小伙伴50")
        no_refs=GROUP_FEATURES-{"references"}
        self.assertNotIn(50,profile_query(frame,no_refs)[0])
        self.assertNotIn("小伙伴50",discussion(frame,no_refs,1,40,profiles=profiles).content)
        self.assertFalse(profile_query(frame,GROUP_FEATURES-{"profiles"})[0])
        duplicate=replace(frame, lines=(frame.lines[0],replace(frame.lines[1],mid="a"),*frame.lines[2:]))
        self.assertEqual(profile_query(duplicate,GROUP_FEATURES)[0][:2],(10,50))

    def test_two_lifetimes_from_original_time_even_without_recent_activity(self):
        self.receive()
        items = [self.fact(1, text, kind) for kind, text in (
            ("alias","小月"), ("likes","乌龙茶"), ("avoids","辣椒"),
            ("interest","天文摄影"), ("activity","练吉他"), ("interaction","弦距"))]
        self.assertEqual(self.book.apply(1, 40, items, features=GROUP_FEATURES), 6)
        self.assertEqual({d.kind: (d.expires-d.at)/DAY for d in self.profile().details},
                         dict(alias=180, likes=180, avoids=180, interest=180, activity=30, interaction=30))
        with patch("time.time", return_value=self.start+30*DAY+.5):
            self.assertEqual(len(self.profile().details), 6)
        with patch("time.time", return_value=self.start+30*DAY+1):
            person = self.profile()
            self.assertEqual({d.kind for d in person.details}, {"alias","likes","avoids","interest"})
            self.assertEqual(person.messages, 0)
            self.assertNotIn("nick", person.facts)
            self.assertEqual(self.book.recall(1,40,[10],"摄影",extended=True)[10],
                             {"本人称呼":"小月","长期兴趣":"天文摄影"})
            self.assertNotIn("长期兴趣",self.book.recall(1,40,[10],"摄影")[10])
            self.assertFalse(self.book.recall(1,41,[10],"摄影",extended=True))
        with patch("time.time", return_value=self.start+175*DAY):
            self.book.configure(1,{40:GROUP_FEATURES})
            self.receive(when=time.time())
            self.assertEqual(self.profile().messages, 1)
            self.assertEqual(len(self.profile().details),4)
        with patch("time.time", return_value=self.start+180*DAY+1):
            self.assertFalse(self.profile().details)
            self.assertFalse(self.book.recall(1,40,[10],"摄影",extended=True))
            self.assertEqual(self.profile().messages, 1)

    def test_only_existing_verified_in_scope_promoted_and_can_be_shortened(self):
        for gid in (40,41):
            self.receive(gid=gid)
        with closing(sqlite3.connect(self.book.path)) as db:
            db.execute("DROP TABLE person_evidence_v2")
            for gid in (40,41):
                for kind, value, age in (("verified.likes","咖啡",0), ("alias","假名",0),
                                         ("verified.avoids","旧茶",31*DAY)):
                    db.execute("INSERT INTO facts VALUES(?,?,?,?,?)",
                               (group_key(1,gid),member_key(1,gid,10),kind,value,self.start-age))
            db.commit()
        for _ in range(2):
            self.book.configure(1,{40:GROUP_FEATURES})
        item, = self.profile().details
        self.assertEqual((item.source,item.value,item.at,item.expires,item.times),
                         ("legacy","咖啡",self.start,self.start+180*DAY,(self.start,)))
        other, = self.book.list(group_key(1,41))[0].details
        self.assertEqual(other.expires,self.start+30*DAY)
        with patch("time.time",return_value=self.start+31*DAY):
            self.assertEqual(self.profile().details,(item,))
            self.assertFalse(self.book.list(group_key(1,41)))
            self.book.configure(1,{40:GROUP_FEATURES-{"profile_180d"}})
            self.assertFalse(self.book.list(self.scope))
            self.book.configure(1,{40:GROUP_FEATURES})
            self.assertFalse(self.book.list(self.scope))
        self.assertFalse((self.root/"transcript.sqlite3").exists())

    def test_opt_in_gates_new_categories_and_duration_independently(self):
        self.receive()
        old = GROUP_FEATURES-{"profile_180d","profile_topics"}
        self.assertFalse(self.book.apply(1,40,[self.fact(1,"画画","activity")],features=old))
        self.assertFalse(self.book.apply(1,40,[self.fact(1,"小说","interest")],features=old|{"profile_180d"}))
        self.assertEqual(self.book.apply(1,40,[self.fact(1,"小说","interest")],features=old|{"profile_topics"}),1)
        self.assertEqual(self.profile().details[0].expires,self.start+1+TTL)
        for flags in (["profile_topics"],["names","profiles","profile_topics"],["profile_180d"]):
            with self.assertRaises(ValueError):
                QqSettings.from_dict(dict(allowed_group_ids=[40],group_features={"40":flags}))
        self.assertFalse(QqSettings.from_dict(dict(allowed_group_ids=[40])).features(40))

    def test_broad_recall_is_per_speaker_per_kind_and_only_on_actual_turn(self):
        self.receive()
        self.receive(20)
        self.book.apply(1,40,[self.fact(1,"芒果"),self.fact(2,"炒饭",uid=20),
                              self.fact(3,"学法语","activity"),self.fact(4,"爬山","interaction")],
                        features=GROUP_FEATURES)
        def ask(text, previous="湖边风大"):
            lines = (Line(1,20,"22",previous),Line(2,10,"11",text,reply_to="22"))
            ids, topic = profile_query(Snapshot(lines,2), GROUP_FEATURES)
            return self.book.recall(1,40,ids,topic,extended=True)
        self.assertEqual(ask("还记得我喜欢什么吗"),{10:{"喜欢":"芒果"}})
        self.assertEqual(tuple(ask("我最近在忙什么")[10]),("提过在做",))
        self.assertEqual(tuple(ask("我们上次聊了什么")[10]),("近期聊过",))
        self.assertFalse(ask("列出群里每个人的喜好"))
        self.assertFalse(ask("谁还记得","我喜欢什么"))
        self.assertFalse(ask("他说我喜欢什么"))
        self.assertFalse(ask("上次记得带伞"))
        self.assertEqual(ask("炒饭怎么做"),{20:{"喜欢":"炒饭"}})

    def test_only_explicit_public_hobbies_or_current_work_survive_claim_checks(self):
        def claim(text, kind, value, enabled=True):
            row = Line(time.monotonic(),10,"44",text,evidence=True)
            return verify(Snapshot((row,),1),(1,),(ProfileClaim(1,kind,value,text),),extended=enabled)
        for text,kind,value in (("我一直喜欢手冲咖啡，也喜欢烘焙","likes","烘焙"),
                                ("我喜欢咖啡，不喜欢浓茶","avoids","浓茶"),
                                ("我最近在练习吉他","activity","练习吉他"),
                                ("我在做一个像素游戏","activity","像素游戏"),
                                ("我一直对天文摄影感兴趣，最近在练吉他","activity","练吉他"),
                                ("我一直对天文摄影感兴趣","interest","天文摄影"),
                                ("我平时玩桥牌","interest","桥牌")):
            with self.subTest(text=text):
                self.assertEqual(claim(text,kind,value)[0].value,value)
                if kind in ("interest", "activity"):
                    self.assertFalse(claim(text,kind,value,False))
        for text,kind,value in (("我刚玩一次桥牌","interest","桥牌"), ("我玩桥牌","interest","桥牌"),
                                ("我对摄影不感兴趣","interest","摄影"), ("我同事在练吉他","activity","练吉他"),
                                ("我在某某大厦","activity","某某大厦"), ("如果我在画画","activity","画画"),
                                ("我在写密码","activity","密码"), ("我之前在学做饭","activity","做饭"),
                                ("别人让我在群里写故事","activity","写故事"),
                                ("我喜欢小提琴，我同事喜欢黑咖啡","likes","黑咖啡"),
                                ("我喜欢小提琴，朋友也喜欢黑咖啡","likes","黑咖啡"),
                                ("我喜欢咖啡，不喜欢浓茶","likes","浓茶"),
                                ("我喜欢整理我的家庭住址","likes","家庭住址"),
                                ("我在练习钢琴，他在学吉他","activity","吉他")):
            with self.subTest(text=text):
                self.assertFalse(claim(text,kind,value))

    def test_exchange_requires_one_grounded_row_and_a_personal_reply(self):
        row=Line(10,10,"44","手冲咖啡怎么入门？",evidence=True)
        frame=Snapshot((row,Line(11,20,"45","不知道",evidence=True)),2)
        choice=Choice("reply",related=(1,),exchange=Exchange(1,"手冲咖啡"))
        fact=interaction(frame,choice,11)
        self.assertEqual((fact.uid,fact.kind,fact.value),(10,"interaction","手冲咖啡"))
        self.assertIsNone(interaction(frame,choice,191))
        for changed in (replace(choice,action="wait"),replace(choice,related=()),replace(choice,exchange=Exchange(2,"不知道")),
                        replace(choice,exchange=Exchange(1,"拿铁")),replace(choice,exchange=Exchange(1,"手冲咖啡怎么入门"))):
            self.assertIsNone(interaction(frame,changed,11))
        for changed in (replace(row,member=None),replace(row,evidence=False),replace(row,mid="45"),
                        replace(row,text="手冲咖啡"),replace(row,text="手冲咖啡，密码在这里")):
            self.assertIsNone(interaction(replace(frame,lines=(changed,frame.lines[1])),choice,11))
        row = replace(row,text="手冲咖啡有点酸，水温调高一点怎么样？")
        scene = discussion(Snapshot((row,),1),GROUP_FEATURES,1,40,profiles={})
        for aspect,answer in (("水温","手冲咖啡 · 水温"),("水质","手冲咖啡"),("咖啡","手冲咖啡")):
            raw = json.dumps(dict(action="reply",target=1,exchange=dict(row=1,topic="手冲咖啡",aspect=aspect)))
            decision,_ = parse(raw,scene,"chat")
            self.assertEqual(interaction(Snapshot((row,),1),decision,11).value,answer)
