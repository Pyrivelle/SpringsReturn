"""The direct Dashboard entry point must initialize its Memory Service."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from memory_startup import ensure_memory_startup


class MemoryStartupTests(unittest.TestCase):
    def test_direct_launch_starts_service_and_sets_client_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / "data"
            legacy = root / "SenseVoice"
            data.mkdir()
            legacy.mkdir()
            (data / "memory_runtime.json").write_text(json.dumps({
                "enabled": True, "qq_enabled": True,
                "desktop_enabled": True, "desktop_user_id": "local-test",
            }), encoding="utf-8")
            (legacy / ".env.local").write_text(
                "ZHUANGFY_MEMORY_TOKEN=client-test\n"
                "ZHUANGFY_MEMORY_ADMIN_TOKEN=admin-test\n", encoding="utf-8")
            paths = SimpleNamespace(project_root=root, project_data_root=data,
                                    data_root=legacy, storage_root=None)
            with patch("memory_startup.Paths.current", return_value=paths), \
                 patch("memory_startup.subprocess.run", return_value=SimpleNamespace(returncode=0)) as run, \
                 patch.dict(os.environ, {"ZHUANGFY_MEMORY_ADMIN_UI": ""}):
                self.assertEqual(ensure_memory_startup(), "")
                self.assertEqual(os.environ["ZHUANGFY_MEMORY_DESKTOP"], "1")
                self.assertEqual(os.environ["ZHUANGFY_MEMORY_DESKTOP_USER_ID"], "local-test")
                self.assertEqual(os.environ["ZHUANGFY_MEMORY_ADMIN_TOKEN"], "admin-test")
                self.assertIn("-ServiceOnly", run.call_args.args[0])
                self.assertNotIn("client-test", str(run.call_args))
                self.assertNotIn("admin-test", str(run.call_args))

    def test_normal_launcher_does_not_start_a_second_service(self):
        with patch("memory_startup.Paths.current") as paths, \
             patch("memory_startup.subprocess.run") as run, \
             patch.dict(os.environ, {"ZHUANGFY_MEMORY_ADMIN_UI": "1"}):
            with tempfile.TemporaryDirectory() as directory:
                data = Path(directory)
                (data / "memory_runtime.json").write_text(
                    '{"enabled": true}', encoding="utf-8")
                paths.return_value.project_data_root = data
                self.assertEqual(ensure_memory_startup(), "")
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
