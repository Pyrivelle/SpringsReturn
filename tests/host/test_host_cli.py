"""Offline CLI contracts, including real subprocess shutdown on SIGINT."""
import asyncio
from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from zhuangfy import host_cli

SRC = Path(__file__).resolve().parents[2] / "src"
# Build the Windows event loop's internal wake-up pair before denying networking.
# No business package may even be imported, including through a dynamic import.
PROGRAM = """
import asyncio, sys, signal
sys.path.insert(0, sys.argv.pop(1))
loop = asyncio.new_event_loop()
asyncio.get_event_loop_policy().new_event_loop = lambda: loop
def audit(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.sendto'):
        raise AssertionError(event)
sys.addaudithook(audit)
class Guard:
    def find_spec(self, name, path, target=None):
        if name.split('.')[0] in ('PySide6','PyQt6','dashboard','SenseVoice','spring_memory','qq_bridge','sherpa_onnx'):
            raise AssertionError(name)
        if name.startswith('zhuangfy.') and name.split('.')[1] not in ('sdk','host','host_cli','__main__','builtin_plugins'):
            raise AssertionError(name)
sys.meta_path.insert(0, Guard())
from zhuangfy.__main__ import main
if 'serve' in sys.argv:
    loop.call_later(0.1, signal.raise_signal, signal.SIGINT)
try:
    code = main()
finally:
    if not loop.is_closed():
        loop.close()
raise SystemExit(code)
"""


class HostCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def cli(self, *args, stdin="", expected=0):
        result = subprocess.run([sys.executable, "-I", "-S", "-B", "-X", "utf8",
                                 "-c", PROGRAM, str(SRC), *args],
                                cwd=self.tmp, input=stdin, capture_output=True,
                                encoding="utf8", timeout=10)
        self.assertEqual(result.returncode, expected, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("never awaited", result.stderr)
        self.assertNotIn("Task was destroyed", result.stderr)
        return result.stdout

    def test_packaged_checks_are_real_without_optional_imports_or_network(self):
        self.assertIn("unhandled, tasks=0", self.cli("host", "check", "--profile", "empty"))
        self.assertIn("pong, observed=2", self.cli("host", "check", "--profile", "demo"))
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_static_and_console(self):
        catalog = json.loads(self.cli("plugins", "list", "--json", "--profile", "demo"))
        enabled = [p for p in catalog if p["enabled"]]
        self.assertEqual([p["id"] for p in enabled], ["example.counter", "example.ping"])
        self.assertTrue(all(p["state"] == "eligible" for p in enabled))
        self.assertTrue(all(p["entry"] == "plugin.py" and p["manifest_version"] == 1
                            and p["sdk_version"] == 1 for p in enabled))
        text = self.cli("host", "console", "--profile", "demo",
                        stdin="/ping\nordinary\n/quit\n/ping\n")
        self.assertEqual(text.count("pong"), 1)
        self.assertIn("unhandled", text)
        self.assertNotIn("ordinary", text)

    def test_bad_input_does_not_terminate_console(self):
        text = self.cli("host", "console", "--profile", "demo",
                        stdin="x" * 17000 + "\n/ping\n  /quit  \n/ping\n")
        self.assertEqual(text.count("pong"), 1)
        self.assertNotIn("x" * 100, text)

    def test_empty_serve_ctrl_c(self):
        text = self.cli("host", "serve", "--profile", "empty", expected=130)
        self.assertIn("host running", text)
        self.assertIn("host stopped", text)

    def test_self_check_fails_nonzero_without_ping(self):
        with redirect_stderr(io.StringIO()):
            self.assertEqual(asyncio.run(host_cli.self_check(host_cli.make_host(), "demo")), 1)

    def test_drop_in_template_and_second_test_only_extension(self):
        template = SRC/"zhuangfy/builtin_plugins/templates/example.hello"
        root = (self.tmp/"extensions").resolve()
        rules = {}
        for word in ("hello", "temporary"):
            name = "example." + word
            folder = root/name
            shutil.copytree(template, folder)
            for f in ("plugin.json", "plugin.py"):
                path = folder/f
                code = path.read_text(encoding="utf8").replace("hello", word)
                path.write_text(code, encoding="utf8")
            rules[name] = dict(enabled=True, trusted_source=str(folder),
                               grants=["command.register"], settings={"greeting":"from-"+word})
        config = self.tmp/"policy.json"
        config.write_text(json.dumps({"plugins":rules}), encoding="utf8")
        args = ["--config", str(config), "--extensions", str(root)]
        catalog = json.loads(self.cli("plugins", "list", "--json", *args))
        self.assertEqual(sum(p["state"]=="eligible" for p in catalog), 2)
        self.assertNotIn("from-hello", str(catalog))
        output = self.cli("host", "console", *args, stdin="/hello\n/temporary\n/quit\n")
        self.assertIn("from-hello", output)
        self.assertIn("from-temporary", output)
        rules["example.temporary"]["enabled"] = False
        config.write_text(json.dumps({"plugins":rules}), encoding="utf8")
        output = self.cli("host", "console", *args, stdin="/temporary\n/quit\n")
        self.assertIn("unhandled", output)
        self.assertNotIn("from-temporary", output)
