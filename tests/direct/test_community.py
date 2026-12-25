"""All evidence here is synthetic. Exercise the actual local plugin and QQ adapter boundary."""
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage

from zhuangfy.channels.qq.discussion import public_window
from zhuangfy.channels.qq.onebot import GROUP_FEATURES, Incoming, QqSettings, parse_message
from zhuangfy.channels.qq.participation import Line, Snapshot
from zhuangfy.channels.qq.profiles import GroupProfiles, Interaction, group_key, member_key
from zhuangfy.community import store
from zhuangfy.community.service import Service
from zhuangfy.core.community import CommunityRequest, Hints, Proposal
from zhuangfy.core.group import Discussion
from zhuangfy.llm.group_planner import parse


def jpeg():
    img = QImage(620, 524, QImage.Format_RGB32)
    img.fill(0xff5577bb)
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    assert img.save(buf, "JPEG")
    return bytes(buf.data())


class PublicTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, ZHUANGFY_DATA_DIR=str(self.root)))
        self.path = self.root/"chat.db"
        self.book = GroupProfiles(self.path)
        self.scope = group_key(1, 404)
        self.service = Service()
        self.service.encoder.failed = True

    def frame(self, msgs, gid=404, media=0):
        now = time.monotonic()
        lines = []
        for uid, mid, text in msgs:
            msg = Incoming("group", uid, gid, str(mid), text, directed=False)
            self.book.add([Interaction.received(1, msg)])
            lines.append(Line.incoming(msg, now, GROUP_FEATURES))
        return public_window(Snapshot(tuple(lines), len(lines)), GROUP_FEATURES, 1, gid, media)

    def run_op(self, op, ctx, **kwargs):
        request = CommunityRequest(op, self.book.community_db, ctx, **kwargs)
        self.service.handle(request)
        return request

    def lookup(self, ctx):
        return self.run_op("lookup", ctx).hints

    def learn(self, ctx, *proposals):
        return self.run_op("learn", ctx, hints=self.lookup(ctx), proposals=proposals)

    def test_topic_retrieval_after_window_rolls_and_clear_while_pending(self):
        ctx = self.frame([(2, 10, "今天试了一台电钢琴"), (3, 11, "音色不错但琴键偏重。")])
        candidate = Proposal("topic", 1, "电钢琴", "琴键偏重", 2)
        self.assertEqual(self.learn(ctx, candidate).learned, 1)
        self.assertEqual(self.learn(ctx, candidate).learned, 0)
        query = [(4, 180, "所以最后买了哪台琴？")]
        self.assertEqual(self.lookup(self.frame(query)).topics, (("电钢琴", "琴键偏重"),))
        self.assertFalse(self.lookup(self.frame(query, 405)).topics)
        self.assertFalse(self.lookup(self.frame([(3, 181, "晚上看星星")])).topics)
        second = self.frame([(2, 12, "上回去试的三角钢琴听起来很通透。")])
        self.assertEqual(self.learn(second, Proposal("topic", 1, "三角钢琴", "很通透")).learned, 1)
        with patch.object(self.service.encoder, "similarities", return_value=[.98, .5]):
            self.assertFalse(self.lookup(self.frame(query)).topics)
        self.book.clear(self.scope, member_key(1,404,3))
        self.assertEqual(self.learn(ctx, candidate).learned, 0)
        with self.book.community_db() as db:
            self.assertEqual(len(store.entries(db, self.scope, "topic", time.time())), 1)
            store.discard(db, self.scope, "topic")
        self.assertFalse(self.learn(second, Proposal("topic", 1, "三角钢琴", "很通透")).learned)

    def test_refuse_fabricated_data_sensitive_text_and_lost_negation(self):
        bad = [("手提电脑已经到店", "相机", "已经到店"),
               ("笔记本没有买下那台", "笔记本", "买下那台"),
               ("照片里有电话号码", "照片", "电话号码"),
               ("我的画板坏了", "画板", "刚买的"),
               ("今天测试电脑", "电脑", "今天测试电脑"),
               ("别记住今天聚餐的事情", "聚餐", "今天聚餐")]
        for i,(text,title,detail) in enumerate(bad):
            with self.subTest(i=i):
                ctx = self.frame([(2, i+1, text)])
                self.assertEqual(self.learn(ctx, Proposal("topic", 1, title, detail)).learned, 0)

    def test_jargon_independent_sources_conflicts_retention_and_removal(self):
        def submit(uid, n, meaning="阴天看不到星星"):
            ctx = self.frame([(uid,n,"说云开会就是"+meaning)])
            candidate = Proposal("jargon",1,"云开会",meaning)
            self.learn(ctx, candidate)
            self.learn(ctx, candidate)
            return self.lookup(ctx).jargon
        self.assertFalse(submit(2, 1))
        self.assertFalse(submit(2, 2))
        self.assertFalse(submit(2, 3))
        self.assertEqual(submit(3, 4), (("云开会","阴天看不到星星"),))
        self.assertFalse(self.lookup(self.frame([(2,6,"云开会咯")],gid=405)).jargon)
        self.assertFalse(submit(4, 5, "多人线上会议"))
        self.book.clear(self.scope, member_key(1,404,4))
        self.assertTrue(self.lookup(self.frame([(5, 6, "又要云开会了")])).jargon)
        with self.book.community_db() as db:
            store.purge(db, time.time()+89*store.DAY)
            self.assertEqual(len(store.entries(db,self.scope,"jargon",time.time())), 4)
            store.purge(db, time.time()+90*store.DAY+1)
            self.assertFalse(store.entries(db,self.scope,"jargon",time.time()))

    def test_only_trusted_media_tags_moderation_and_cooldown(self):
        ctx = self.frame([(2,10,"测试图片")],media=1)
        raw = jpeg()
        item = Proposal("sticker", 1, "惊喜", "海豹鼓掌")
        request = self.run_op("learn", ctx, hints=self.lookup(ctx), proposals=(item,), photo=raw)
        self.assertTrue(request.collected)
        self.assertFalse(self.run_op("learn", ctx, hints=self.lookup(ctx), proposals=(item,), photo=raw).collected)
        self.assertFalse(self.lookup(ctx).stickers)
        with self.book.community_db() as db:
            sticker, = store.entries(db,self.scope,"sticker",time.time())
            self.assertFalse(store.image(db,self.scope,sticker.key,time.time()))
            image = store.image(db,self.scope,sticker.key,time.time(),preview=True)
            self.assertLessEqual(QImage.fromData(image).width(),480)
            self.assertTrue(store.moderate(db,self.scope,sticker,allow=True,emotion="高兴",content="海豹鼓掌"))
            self.assertFalse(store.moderate(db,self.scope,sticker,allow=True,emotion="高兴",content="海豹鼓掌"))
        hints = self.lookup(ctx)
        self.assertEqual(hints.stickers, ((sticker.key,"高兴","海豹鼓掌"),))
        cross = self.frame([(2,10,"测试图片")],gid=405,media=1)
        self.assertFalse(self.run_op("resolve",cross,key=sticker.key,hints=hints).media)
        self.assertEqual(self.run_op("resolve",ctx,key=sticker.key,hints=hints).media,image)
        self.run_op("ack",ctx,key=sticker.key,hints=hints)
        self.assertFalse(self.lookup(ctx).stickers)
        with self.book.community_db() as db:
            self.assertFalse(store.image(db,self.scope,sticker.key,time.time()+901))
            self.assertEqual(store.image(db,self.scope,sticker.key,time.time()+1810),image)
            store.purge(db,time.time()+30*store.DAY+1)
            self.assertEqual(db.execute("SELECT count(*) FROM community_media_v1").fetchone()[0],0)
        self.assertFalse(self.run_op("resolve",ctx,key=sticker.key,hints=hints).media)

    def test_revocation_invalidates_in_flight_sticker_candidate(self):
        ctx = self.frame([(2,11,"测试图片")],media=1)
        item = Proposal("sticker", 1, "惊喜", "海豹鼓掌")
        self.run_op("learn", ctx, hints=self.lookup(ctx), proposals=(item,), photo=jpeg())
        with self.book.community_db() as db:
            sticker, = store.entries(db, self.scope, "sticker", time.time())
            store.moderate(db,self.scope,sticker,allow=True,emotion="高兴",content="海豹鼓掌")
        hints = self.lookup(ctx)
        self.assertTrue(hints.stickers)
        with self.book.community_db() as db:
            approved, = store.entries(db,self.scope,"sticker",time.time())
            store.moderate(db,self.scope,approved,allow=False)
        self.assertFalse(self.run_op("resolve",ctx,key=sticker.key,hints=hints).media)
        self.assertFalse(self.lookup(ctx).stickers)

    def test_single_approved_index_only_no_file_or_model_code(self):
        s = Discussion("{}", 1, (True,), planner=True, features=GROUP_FEATURES,
                       hints=Hints(stickers=(("id","惊讶","兔子"),)))
        for value in ('true', '0', '2', '"id"', '1,"file":"file:///sample"'):
            with self.assertRaises(ValueError):
                parse('{"action":"sticker","index":'+value+'}',s,"chat")
        choice,_ = parse('{"action":"sticker","index":1}',s,"chat")
        self.assertEqual(choice.sticker,1)

    def test_only_protocol_stickers_never_plain_images_or_flash(self):
        cfg = QqSettings(allowed_group_ids=frozenset({404}),group_features=((404,tuple(GROUP_FEATURES)),))
        for data, expected in (({"sub_type":1},True),({"summary":"[动画表情]"},False),
                              ({"sub_type":1,"type":"flash"},False),({"sub_type":0},False)):
            event = {"message_type":"group","post_type":"message","user_id":2,"group_id":404,
                     "message_id":1,"message":[{"type":"image","data":{"file":"demo",**data}}]}
            self.assertEqual(parse_message(event,1,cfg).image.sticker, expected)
