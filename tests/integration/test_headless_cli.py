"""Exercise the real CLI, model router and planner using only a loopback model."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest


class HeadlessChatTests(unittest.TestCase):
    def test_two_turns_over_local_model(self):
        requests = []

        class Model(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, body))
                if body["stream"]:
                    output = json.dumps({
                        "schema_version": 3, "action": "reply", "confidence": 0.9,
                        "intent": "test", "tone": "natural", "attention": "",
                        "reply_style": "normal", "delivery": "text", "wait_seconds": 0,
                        "tool_name": "", "tool_arguments_json": "{}", "selection_reason": "",
                    })
                else:
                    output = "local-answer"
                payload = json.dumps({"choices": [{"message": {"content": output}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        with tempfile.TemporaryDirectory() as folder, ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
            path = Path(folder) / "llm_settings.json"
            path.write_text(json.dumps({"provider": "custom", "model": "fixture",
                "base_url": f"http://127.0.0.1:{server.server_port}/v1"}), encoding="utf-8")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                env = dict(os.environ, ZHUANGFY_DATA_DIR=folder, ZHUANGFY_TEST_ISOLATION="1",
                           LOCALAPPDATA=folder, NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
                result = subprocess.run(
                    [sys.executable, "-I", "-X", "utf8", "-m", "zhuangfy", "chat"],
                    input="first\nsecond\n/quit\n", encoding="utf8", capture_output=True,
                    cwd=folder, env=env, timeout=20)
            finally:
                server.shutdown()
                thread.join(5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("local-answer"), 2)
        self.assertEqual([url for url, _ in requests], ["/v1/chat/completions"] * 4)
        self.assertEqual([body["stream"] for _, body in requests], [True, False, True, False])
        self.assertIn({"role": "assistant", "content": "local-answer"}, requests[-1][1]["messages"])


if __name__ == "__main__":
    unittest.main()
