"""Fresh-process desktop, real HTTP and real OneBot sockets, isolated end to end."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

import zhuangfy


class DesktopFlow(unittest.TestCase):
    def test_standalone(self):
        with tempfile.TemporaryDirectory() as folder:
            env = dict(os.environ, PYTHONUTF8="1", ZHUANGFY_DIRECT_CHAT="1",
                       ZHUANGFY_TEST_ISOLATION="1", QT_QPA_PLATFORM="offscreen",
                       LOCALAPPDATA=folder, ZHUANGFY_DATA_DIR=folder, NO_PROXY="127.0.0.1,localhost")
            script = Path(__file__).with_name("desktop_scenario.py")
            run = subprocess.run([sys.executable, "-I", "-B", str(script),
                                  str(Path(zhuangfy.__file__).resolve().parents[1])],
                                 cwd=folder, env=env, capture_output=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stderr.decode(errors="replace")[-2000:])
            self.assertIn(b"flow OK", run.stdout)
