"""Local fixture used by test_desktop_flow only. All conversation text is synthetic."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
from threading import Thread
import time
from unittest.mock import patch


def main():
    sys.path.insert(0, sys.argv[1])
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon
    from websockets.sync.server import serve

    from zhuangfy.application.direct import OwnerLink
    from zhuangfy.core.transcript import Transcript, direct_root
    from zhuangfy.desktop.window import ChatWindow
    from zhuangfy.desktop.system import setup_tray

    root = Path.cwd()
    assert os.environ["ZHUANGFY_TEST_ISOLATION"] == "1"
    assert direct_root() == root / "direct"
    requests, actions, peers = [], [], []
    responses = {
        "周六去湖边。": "好啊，清晨光线很柔和。",
        "带相机吗？": "带上吧，我们可以拍湖面的倒影。",
        "那就七点出发。": "七点出发。记得带件薄外套。",
    }

    class LocalModel(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(request)
            text = request["messages"][-1]["content"]
            answer = responses.get(text, "看到了。") if isinstance(text, str) else "红色方块"
            vision = request["model"] == "vision"
            usage = {"prompt_tokens": 400 if vision else 1600,
                     "completion_tokens": 40 if vision else 32,
                     "prompt_tokens_details": {"cached_tokens": 0 if vision else 1280}}
            raw = json.dumps({"choices": [{"message": {"content": answer}}],
                              "usage": usage}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    def peer(ws):
        peers.append(ws)
        for raw in ws:
            call = json.loads(raw)
            if call["action"] == "get_login_info":
                data = {"user_id": 101}
            else:
                actions.append(call)
                data = {"message_id": 80 + len(actions)}
            ws.send(json.dumps(dict(status="ok", retcode=0, data=data, echo=call["echo"])))

    def write(path, data):
        path.write_text(json.dumps(data), encoding="utf8")

    qt = QApplication([])
    qt.setStyle("Fusion")

    def wait(check):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            qt.processEvents()
            if check():
                return
            time.sleep(.01)
        raise AssertionError("desktop timed out")

    with ThreadingHTTPServer(("127.0.0.1", 0), LocalModel) as model, serve(peer, "127.0.0.1", 0) as qq:
        def candidate(stage):
            return {"candidates": [{"id": stage, "model": stage, "provider": "custom",
                                    "base_url": f"http://127.0.0.1:{model.server_port}/v1"}],
                    "retries": 0}

        # A broken legacy planner configuration must never block the new desktop.
        write(root / "model_routes.json", {"version": 1, "planner": {"candidates": "invalid"},
                                           "reply": candidate("direct"), "vision": candidate("vision")})
        write(root / "llm_settings.json", {"provider": "custom", "model": "direct",
                                           "base_url": f"http://127.0.0.1:{model.server_port}/v1",
                                           "memory_enabled": True, "system_prompt": "local test role"})
        write(root / "qq_settings.json", {"ws_url": f"ws://127.0.0.1:{qq.socket.getsockname()[1]}/",
                                          "allowed_private_ids": [202], "private_cooldown_seconds": 0})
        write(root / "qq_identity.json", {"bot_id": 101})
        store = Transcript(direct_root() / "transcript.sqlite3")
        path = direct_root() / "owner_link.json"
        write(path, {"version": 1, "bot_id": 101, "owner_qq": 202})
        store.save_options(turns=2)
        host = Thread(target=qq.serve_forever, daemon=True)
        http = Thread(target=model.serve_forever, daemon=True)
        host.start()
        http.start()
        win = ChatWindow(store, OwnerLink.load(path))

        def enter(text):
            win.editor.setPlainText(text)
            QTest.keyClick(win.editor, Qt.Key_Return)
            wait(lambda: not win.busy)

        try:
            win.show()
            win.start()
            wait(lambda: win.started)
            win.navigate("chat")
            assert not requests and not peers
            QTest.mouseClick(win.connect_button, Qt.LeftButton)
            wait(lambda: win.qq == "online")
            assert win.share.isVisible()
            enter("周六去湖边。")
            assert len(requests) == 1 and not actions
            assert requests[0]["messages"][0] == {"role": "system", "content": "local test role"}
            with patch.object(QSystemTrayIcon, "isSystemTrayAvailable", return_value=True):
                with patch.dict(os.environ, ZHUANGFY_TEST_ISOLATION="0"):
                    win.console.tray = setup_tray(win.console)
                assert not win.close() and not win.isVisible()
            assert win.qq == "online" and win.worker.isRunning()
            peers[0].send(json.dumps({"post_type": "message", "self_id": 101,
                                      "message_type": "private", "user_id": 202, "message_id": 66,
                                      "message": "带相机吗？"}))
            wait(lambda: len(store.recent(win.primary, 2)) == 4 and len(win.scroll.bubbles) == 4)
            assert actions[0]["params"]["user_id"] == 202
            assert requests[1]["messages"][-2]["content"] == responses["周六去湖边。"]
            assert not win.isVisible() and win.qq == "online"
            win.console.tray.activated.emit(QSystemTrayIcon.Trigger)
            assert win.isVisible() and win.share.isVisible()
            QTest.mouseClick(win.share, Qt.LeftButton)
            enter("那就七点出发。")
            assert not win.share.isChecked()
            assert [m["content"] for m in requests[2]["messages"][1:]] == [
                "周六去湖边。", responses["周六去湖边。"], "带相机吗？", responses["带相机吗？"], "那就七点出发。"]
            wait(lambda: len(actions) == 2)
            assert actions[1]["params"]["user_id"] == 202
            assert actions[1]["params"]["auto_escape"] is True
            assert actions[1]["params"]["message"].endswith(responses["那就七点出发。"])
            assert len(store.page(win.primary)) == 3
            assert store.page(win.primary)[-1].copy_state == "delivered"
            win.new_room()
            assert not win.share.isVisible()
            image = QImage(80, 80, QImage.Format_RGB32)
            image.fill(Qt.red)
            win.paste_photo(image)
            enter("这是什么？")
            assert [x["model"] for x in requests] == ["direct", "direct", "direct", "vision", "direct"]
            assert "红色方块" in requests[-1]["messages"][-1]["content"]
            assert "周六去湖边" not in json.dumps(requests[-1], ensure_ascii=False)
            assert len(actions) == 2 and len(store.page(win.room)) == 1
            win.navigate("stream")
            panel = win.console.stream
            history = " ".join(panel.body.toPlainText().split())
            assert "输入 2,000 · 输出 72 · 缓存命中 1,280 · 命中率 64.0%" in history
            # Three text turns plus the text stage of the fourth (vision + reply) turn.
            assert history.count("Token 用量 输入 1,600 · 输出 32 · 缓存命中 1,280 · 命中率 80.0%") == 3
            assert "回复 · 兼容接口 输入 1,600 · 输出 32 · 缓存命中 1,280 · 命中率 80.0%" in history
            assert "识图 · 兼容接口 输入 400 · 输出 40 · 缓存命中 0 · 命中率 0.0%" in history
            assert history.count("命中率 80.0%") == 4
            today = " ".join(panel.usage.totals.text().split())
            assert "输入 6,800" in today and "缓存命中 5,120" in today and "命中率 75.3%" in today
            panel.source.setCurrentIndex(panel.source.findData("qq"))
            panel.refresh()
            assert panel.body.toPlainText().count("80.0%") == 1
            assert "64.0%" not in panel.body.toPlainText()
            assert len(requests) == 5 and len(actions) == 2
            # A supported reply candidate bypasses even an unreadable helper.
            native = candidate("native")
            native["candidates"][0]["image_input"] = True
            write(root / "model_routes.json", {"version": 1, "reply": native,
                                               "vision": {"candidates": "invalid"}})
            win.navigate("chat")
            win.paste_photo(image)
            enter("是什么颜色？")
            assert len(requests) == 6 and requests[-1]["model"] == "native"
            content = requests[-1]["messages"][-1]["content"]
            assert content[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
            assert content[1]["text"] == "是什么颜色？"
            assert store.page(win.room)[-1].answer == "红色方块"
            assert len(actions) == 2
            win.request_exit()
            wait(lambda: not win.worker.isRunning())
            assert win.worker.app.host.status()["tasks"] == 0
            assert len(Transcript(store.path).page(win.primary)) == 3
            forbidden = ("zhuangfy.agent_v2.planner", "zhuangfy.application.turn", "zhuangfy.memory",
                         "qq_bridge", "turn_planner", "dashboard", "gui", "memory_service")
            assert not any(n == p or n.startswith(p + ".") for n in sys.modules for p in forbidden)
            assert not any("/SenseVoice/" in str(getattr(m, "__file__", "")).replace("\\", "/")
                           and "site-packages" not in str(getattr(m, "__file__", ""))
                           for m in sys.modules.values())
            assert not (root / "memory_data").exists()
            print("flow OK")
        finally:
            win.request_exit()
            win.shutdown()
            model.shutdown()
            qq.shutdown()
            host.join(3)
            http.join(3)


if __name__ == "__main__":
    main()
