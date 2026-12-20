"""Durable decision log: append, skip empty fields, rotate, never raise."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from zhuangfy.observability import decision_log


class DecisionLogTests(unittest.TestCase):
    def test_append_writes_one_json_object_per_line(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "decision_log.jsonl"
            decision_log.append_to(path, "group_admission", scope="group:9",
                                   reason="named", sender=42, missing=None)
            decision_log.append_to(path, "plan", action="reply", confidence=0.8)
            lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        first, second = (json.loads(line) for line in lines)
        self.assertEqual(first["kind"], "group_admission")
        self.assertEqual(first["reason"], "named")
        self.assertNotIn("missing", first)
        self.assertIn("ts", first)
        self.assertEqual(second["action"], "reply")

    def test_rotation_keeps_the_previous_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "decision_log.jsonl"
            path.write_text("x" * (decision_log.MAX_BYTES + 10), encoding="utf-8")
            decision_log.append_to(path, "delivery", voice=1)
            backup = path.with_suffix(".jsonl.1")
            self.assertTrue(backup.exists())
            self.assertGreaterEqual(backup.stat().st_size, decision_log.MAX_BYTES)
            self.assertIn("delivery", path.read_text(encoding="utf-8"))

    def test_bad_values_do_not_raise(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "decision_log.jsonl"
            decision_log.append_to(path, "plan", weird=object())  # must not raise
            self.assertFalse(path.exists() and path.read_text(encoding="utf-8").strip())

    def test_record_is_skipped_in_a_test_process(self):
        # unittest is running, so the production entry point must not write into
        # the real data directory.
        self.assertTrue(decision_log.TEST_PROCESS)


if __name__ == "__main__":
    unittest.main()
