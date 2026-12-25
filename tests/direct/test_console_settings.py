"""Local settings and data relocation use disposable profiles, no real accounts."""
from dataclasses import asdict
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from zhuangfy.channels.qq.onebot import Incoming, QqSettings, ReplyLimiter, load_snowluma_token
from zhuangfy.channels.qq.settings import parse_ids, save_config
from zhuangfy.paths import Paths
from zhuangfy.storage import migrate, validate_target


class PrivateSettings(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "app"
        self.paths = Paths(self.root, {"ZHUANGFY_TEST_ISOLATION": "1"})
        self.paths.data_root.mkdir(parents=True)
        self.enterContext(patch.object(Paths, "current", return_value=self.paths))

    def test_qq_round_trip_rejects_bad_numbers_and_never_serializes_extra_fields(self):
        self.assertEqual(parse_ids("30, 20，30、10 \n10"), [10, 20, 30])
        for raw in ("1.5", "3e4", "-1", "0", "01", "one", "2 3x"):
            with self.assertRaises(ValueError):
                parse_ids(raw)
        for url in ("ws://example.invalid:8080", "ws://localhost:70000",
                    "ws://localhost:3000/?token=bad", "ws://@localhost:3000/"):
            with self.assertRaises(ValueError):
                save_config({"ws_url": url}, "", owner=None)
        with self.assertRaises(ValueError):
            save_config({"allowed_private_ids": []}, "", owner=11)
        with self.assertRaises(ValueError):
            save_config({}, "line\nbreak", owner=None)
        self.assertFalse(any(self.paths.data_root.iterdir()))
        settings = dict(allowed_private_ids=[11, "22", 11], allowed_group_ids=[33],
                        ws_url="ws://127.0.0.1:3800/", extra="ignore")
        saved = save_config(settings, "placeholder", owner=11)
        self.assertEqual(QqSettings.load(), saved)
        public = json.loads(self.paths.config_file("qq_settings.json").read_text(encoding="utf-8"))
        self.assertEqual(set(public), set(asdict(saved)))
        self.assertEqual(public["allowed_private_ids"], [11, 22])
        self.assertNotIn("placeholder", str(public))

    def test_endpoint_change_clears_previous_value_preserving_unrelated_settings(self):
        env = self.paths.config_file(".env.local")
        env.write_text("UNRELATED=keep\n", encoding="utf-8")
        first, other = "ws://127.0.0.1:3800/", "ws://127.0.0.1:3801/"
        save_config({"ws_url": first}, "example", owner=None)
        save_config({"ws_url": first}, "", owner=None)
        self.assertEqual(load_snowluma_token(first), "example")
        self.assertFalse(load_snowluma_token(other))
        save_config({"ws_url": other}, "", owner=None)
        self.assertFalse(load_snowluma_token(first) or load_snowluma_token(other))
        self.assertIn("UNRELATED=keep", env.read_text(encoding="utf-8"))
        self.assertNotIn("example", env.read_text(encoding="utf-8"))

    def test_linked_profile_stays_read_only_and_writes_do_not_inherit_a_changed_endpoint(self):
        prior = self.tmp / "linked"
        prior.mkdir()
        old = prior / "qq_settings.json"
        old.write_text('{"allowed_private_ids":[11]}', encoding="utf-8")
        original = prior / ".env.local"
        original.write_text("SNOWLUMA_ACCESS_TOKEN=external\n", encoding="utf-8")
        before = old.read_bytes(), original.read_bytes()
        with patch.object(Paths, "linked_directory", return_value=prior):
            cfg = QqSettings.load()
            local = self.paths.config_file(".env.local")
            save_config({"allowed_private_ids": [11, 22]}, "", owner=11)
            self.assertFalse(local.exists())
            self.assertEqual(load_snowluma_token(cfg.ws_url), "external")
            new = save_config({"ws_url": "ws://localhost:3803/", "allowed_private_ids": [11]}, "", owner=11)
            self.assertFalse(load_snowluma_token(new.ws_url))
            self.assertNotIn("external", local.read_text(encoding="utf-8"))
        self.assertEqual((old.read_bytes(), original.read_bytes()), before)

    def test_direct_mentions_obey_group_budget_across_members(self):
        limiter = ReplyLimiter(QqSettings(group_cooldown_seconds=12, group_max_replies_per_hour=2))
        one = Incoming("group", 11, 33, "a", "hello")
        two = Incoming("group", 22, 33, "b", "hello")
        limiter.mark_sent(one, 100)
        self.assertEqual(limiter.check(two, 105), (7, False))
        limiter.mark_sent(two, 112)
        self.assertEqual(limiter.check(one, 120), (0, True))
        self.assertEqual(limiter.check(Incoming("private", 11, None, "c", "test"), 120), (0, False))
        self.assertEqual(limiter.check(one, 3701), (0, False))

    def test_copy_then_switch_refuses_busy_nested_or_existing_target(self):
        src = self.paths.data_root / "direct"
        src.mkdir()
        sample = src / "sample"
        sample.write_bytes(b"before")
        dest = self.tmp / "moved"
        lock = src / "desktop.lock"
        lock.touch()
        with self.assertRaises(ValueError):
            migrate(self.root, dest)
        lock.unlink()
        with self.assertRaises(ValueError):
            validate_target(self.root, self.root / "nested")
        self.assertFalse(self.paths.storage_root)
        self.assertEqual(migrate(self.root, dest), dest.resolve())
        self.assertEqual(self.paths.data_root, dest.resolve() / "data")
        self.assertEqual((self.paths.data_root / "direct/sample").read_bytes(), b"before")
        self.assertEqual(sample.read_bytes(), b"before")
        with self.assertRaises(ValueError):
            migrate(self.root, dest)
        other = self.tmp / "nonempty"
        other.mkdir()
        (other / "keep").touch()
        with self.assertRaises(ValueError):
            migrate(self.root, other)
        self.assertEqual(self.paths.storage_root, dest.resolve())
