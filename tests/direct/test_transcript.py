"""Safety checks for profile ownership, schema upgrades and interrupted deliveries."""
import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
from threading import BoundedSemaphore, Event
import unittest
from unittest.mock import patch

from zhuangfy.application import background
from zhuangfy.application.direct import OwnerLink, valid_text
from zhuangfy.core.transcript import SCHEMA_VERSION, Transcript, check_turns
from zhuangfy.core.usage import TokenUsage


class TranscriptChecks(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.root / "direct.sqlite3"

    def test_rejects_foreign_and_future_databases_without_writing(self):
        for version in range(SCHEMA_VERSION + 2):
            file = self.root / f"unrelated-{version}.sqlite"
            with closing(sqlite3.connect(file)) as db:
                db.executescript(f"CREATE TABLE personal (id INTEGER); PRAGMA user_version={version};")
            before = file.read_bytes()
            with self.assertRaises(ValueError):
                Transcript(file)
            self.assertEqual(file.read_bytes(), before)

    def test_v6_receipts_daily_coverage_filters_midnight_and_clearing(self):
        from datetime import date, datetime
        from zhuangfy.core.usage import CallUsage
        from zhuangfy.core.web import WebUse
        day = date(2026, 12, 23)
        midnight = datetime(2026, 12, 23).timestamp()
        store = Transcript(self.file)
        web = WebUse(1, 0, ("version",))
        with patch("zhuangfy.core.transcript.time.time", return_value=midnight):
            store.begin("legacy", "main", "desktop", "last")
        store.record_web("legacy", web)
        store.record_usage("legacy", TokenUsage(100, 10, 80))
        store.settle("legacy", accepted=True, text="done")
        with closing(sqlite3.connect(self.file)) as db:
            db.executescript("ALTER TABLE turns DROP COLUMN usage_calls;"
                             "ALTER TABLE turns DROP COLUMN cache_write_tokens;PRAGMA user_version=6;")
        upgraded = Transcript(self.file)
        old, = upgraded.page("main")
        self.assertEqual((old.web,old.usage,old.calls), (web, TokenUsage(100, 10, 80), ()))
        with patch("zhuangfy.core.transcript.time.time", return_value=midnight+1):
            upgraded.begin("group", "other", "qq", "updated", scope="group")
        usage = TokenUsage(900, 25, 90, cache_write_tokens=40)
        calls = (CallUsage("planner", "chatgpt_subscription", usage),)
        upgraded.record_usage("group", usage, calls)
        upgraded.quiet_group("group")
        for k, stamp in (("yesterday", midnight-1), ("tomorrow", midnight+86400)):
            with patch("zhuangfy.core.transcript.time.time", return_value=stamp):
                upgraded.begin(k, "main", "qq", k)
            upgraded.record_usage(k, TokenUsage(5000, 20, 1000))
            upgraded.fail(k)
        report = upgraded.daily_usage(day)
        self.assertEqual((report.turns, report.total.inputs, report.total.reads, report.total.writes),
                         (2, 1000, 170, 40))
        self.assertAlmostEqual(report.total.rate, .17)
        self.assertEqual(report.total.coverage["writes"], 1)
        self.assertEqual(upgraded.daily_usage(day, source="qq_group").total.rate, .1)
        self.assertEqual(upgraded.daily_usage(day, source="qq_private").turns, 0)
        self.assertEqual(upgraded.daily_usage(day, room="main", query="DONE").total.inputs, 100)
        self.assertEqual(upgraded.stream(source="qq_group")[0].calls, calls)
        self.assertEqual(len(upgraded.stream(source="qq_private")), 2)
        self.assertEqual(len(upgraded.stream(source="qq")), 3)
        self.assertEqual(upgraded.recent("other", 1), [])
        upgraded.clear("other")
        self.assertEqual(upgraded.daily_usage(day).total.inputs, 100)

    def test_upgrade_keeps_confirmed_turns_and_no_replay_after_clear(self):
        store = Transcript(self.file)
        store.begin("first", "main", "qq", "question", origin="origin")
        store.prepare_qq("first", ("answer",))
        store.ack_part("first", 0)
        store.settle("first", accepted=True, text="", model="test")
        with closing(sqlite3.connect(self.file)) as db:
            db.executescript("DROP TABLE received; DROP TABLE copies; PRAGMA user_version=1;")
        upgraded = Transcript(self.file)
        self.assertEqual(upgraded.recent("main", 1)[-1]["content"], "answer")
        with closing(sqlite3.connect(self.file)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
        upgraded.clear("main")
        self.assertFalse(upgraded.begin("again", "main", "qq", "question", origin="origin"))
        self.assertFalse(upgraded.page("main"))

    def test_upgrade_v3_without_role_columns_preserves_options_copies_and_images(self):
        store = Transcript(self.file)
        store.save_options(turns=7, card="builtin")
        store.begin("old", "main", "desktop", "Q", image=b"image")
        store.settle("old", accepted=True, text="A", model="unit")
        store.begin_copy("old", "main", 1024)
        with closing(sqlite3.connect(self.file)) as db:
            db.executescript("ALTER TABLE turns DROP COLUMN skill;"
                             "ALTER TABLE turns DROP COLUMN scope; PRAGMA user_version=3;")
        upgraded = Transcript(self.file)
        self.assertEqual(upgraded.options(), {"turns": 7, "card": "builtin"})
        prior, = upgraded.page("main")
        self.assertEqual((prior.skill, prior.scope, prior.copy_state), ("", "private", "sending"))
        self.assertEqual(prior.image, b"image")
        upgraded.recover()
        upgraded.begin("new", "other", "qq", "new subject", scope="group")
        upgraded.record_skill("new", "wuling")
        new, old = upgraded.stream()
        self.assertEqual((new.scope, new.skill), ("group", "wuling"))
        self.assertIsNone(old.image)
        self.assertEqual(old.copy_state, "uncertain")
        self.assertEqual(upgraded.stream(source="desktop", query="q"), [old])
        self.assertEqual(upgraded.stream(room="other", query="subject"), [new])
        self.assertEqual(upgraded.recent("main", 1)[-1]["content"], "A")

    def test_upgrade_v4_keeps_history_and_unknown_usage_then_stores_new_counts(self):
        store = Transcript(self.file)
        store.save_options(turns=6, card="builtin")
        store.begin("old", "main", "desktop", "question", image=b"photo")
        store.record_skill("old", "wuling")
        store.settle("old", accepted=True, text="answer", model="before")
        store.begin_copy("old", "main", 1024)
        store.finish_copy("old", True)
        before = store.page("main")
        with closing(sqlite3.connect(self.file)) as db:
            db.executescript("ALTER TABLE turns DROP COLUMN input_tokens;"
                             "ALTER TABLE turns DROP COLUMN output_tokens;"
                             "ALTER TABLE turns DROP COLUMN cached_tokens;"
                             "ALTER TABLE turns DROP COLUMN usage_partial;"
                             "PRAGMA user_version=4;")
        upgraded = Transcript(self.file)
        self.assertEqual(upgraded.options(), {"turns": 6, "card": "builtin"})
        self.assertEqual(upgraded.page("main"), before)
        self.assertFalse(upgraded.stream()[0].usage.reported)
        upgraded.begin("new", "main", "voice", "next")
        upgraded.record_usage("new", TokenUsage(500, 10, 0))
        upgraded.settle("new", accepted=True, text="new answer", model="after")
        upgraded.record_usage("new", TokenUsage(999, 99, 99))
        reopened = Transcript(self.file)
        self.assertEqual(reopened.stream()[0].usage, TokenUsage(500, 10, 0))
        self.assertEqual(reopened.recent("main", 1), [
            {"role": "user", "content": "next"}, {"role": "assistant", "content": "new answer"}])
        with closing(sqlite3.connect(self.file)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
        reopened.clear("main")
        self.assertEqual(reopened.stream(), [])

    def test_recover_keeps_local_delivery_separate_from_uncertain_qq(self):
        store = Transcript(self.file)
        store.begin("t", "main", "desktop", "question")
        store.settle("t", accepted=True, text="reply", model="local")
        self.assertTrue(store.begin_copy("t", "main", 500))
        with self.assertRaises(RuntimeError):
            store.clear("main")
        store.begin("two", "main", "qq", "new")
        store.prepare_qq("two", ("1", "2"))
        store.ack_part("two", 0)
        store.begin("abandoned", "side", "voice", "unfinished")
        restored = Transcript(self.file)
        restored.recover()
        first, second = restored.page("main")
        self.assertEqual((first.state, first.copy_state), ("delivered", "uncertain"))
        self.assertEqual((second.state, second.answer), ("uncertain", "1"))
        self.assertEqual(restored.page("side")[0].state, "cancelled")
        self.assertEqual(len(restored.recent("main", 3)), 2)
        self.assertEqual(restored.resume_qq("main").confirmed, 1)

    def test_paging_and_context_bounds(self):
        store = Transcript(self.file)
        for i in range(40):
            store.begin(str(i), "room", "desktop", str(i))
            store.settle(str(i), accepted=True, text="answer")
        self.assertEqual(len(store.recent("room", 32)), 64)
        self.assertEqual(store.recent("room", 0), [])
        self.assertEqual([item.text for item in store.page("room", limit=3, offset=9)],
                         ["28", "29", "30"])
        for invalid in (-1, True, 33, "5", 1.0):
            with self.assertRaises(ValueError):
                check_turns(invalid)
        self.assertTrue(valid_text("甲" * 5000))
        self.assertFalse(valid_text("甲" * 5001))
        self.assertFalse(valid_text('"' * 9000))

    def test_binding_cannot_be_inferred_or_read_from_non_integer_fields(self):
        file = self.root / "owner_link.json"
        self.assertIsNone(OwnerLink.load(file))
        for value in (False, 0, -2, "202", 101, 202.0):
            file.write_text(json.dumps(dict(version=1, bot_id=101, owner_qq=value)))
            with self.assertRaises(ValueError):
                OwnerLink.load(file)
        file.write_text(json.dumps(dict(version=True, bot_id=101, owner_qq=202)))
        with self.assertRaises(ValueError):
            OwnerLink.load(file)
        self.assertNotEqual(OwnerLink(101, 202).primary, OwnerLink(303, 202).primary)

    def test_storage_switch_requires_closed_desktop_then_preserves_direct_data(self):
        from zhuangfy.storage import migrate
        repo = self.root / "test-project"
        folder = repo / "data/direct"
        store = Transcript(folder / "transcript.sqlite3")
        store.begin("t", "test", "desktop", "question")
        store.settle("t", accepted=True, text="answer")
        target = self.root / "new"
        lock = folder / "desktop.lock"
        lock.touch()
        with self.assertRaises(ValueError):
            migrate(repo, target)
        self.assertFalse(target.exists())
        lock.unlink()
        migrate(repo, target)
        copy = Transcript(target / "data/direct/transcript.sqlite3")
        self.assertEqual(copy.recent("test", 1), store.recent("test", 1))


class Cancellation(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_slow_read_counts_until_thread_finishes(self):
        entered, release = Event(), Event()
        slots = BoundedSemaphore(1)
        def read():
            entered.set()
            release.wait(5)
            return "late"
        with patch.object(background, "_slots", slots):
            task = asyncio.create_task(background.run_blocking(read))
            async with asyncio.timeout(2):
                while not entered.is_set():
                    await asyncio.sleep(0.01)
                try:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    with self.assertRaises(OverflowError):
                        await background.run_blocking(lambda: None)
                finally:
                    release.set()
                while not slots.acquire(blocking=False):
                    await asyncio.sleep(0.01)
                slots.release()
                self.assertEqual(await background.run_blocking(lambda: "new"), "new")
