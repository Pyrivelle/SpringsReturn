"""Asynchronous status of known local service ports. No login or side effects."""
from __future__ import annotations

import os
import socket
from threading import Thread
from urllib.parse import urlsplit

from PySide6.QtCore import QObject, QTimer, Signal

from ..channels.qq.onebot import QqSettings
from ..paths import Paths


class ServiceMonitor(QObject):
    checked = Signal(object)

    def __init__(self, parent):
        super().__init__(parent)
        self.running = False
        self.closed = False
        self.timer = QTimer(self, interval=12000)
        self.timer.timeout.connect(self.check)
        self.checked.connect(self._finished)

    def start(self):
        if os.environ.get("ZHUANGFY_TEST_ISOLATION") != "1":
            self.timer.start()
            self.check()

    def close(self):
        self.closed = True
        self.timer.stop()

    def _finished(self, _):
        self.running = False

    def check(self):
        if self.closed or self.running or os.environ.get("ZHUANGFY_TEST_ISOLATION") == "1":
            return
        self.running = True

        def inspect():
            try:
                result = inspect_local_services()
            except (OSError, TypeError, ValueError):
                result = {}
            try:
                self.checked.emit(result)
            except RuntimeError:
                pass

        Thread(target=inspect, name="SpringsReturn.status", daemon=True).start()


def inspect_local_services():
    """Check reachability and installed model files, never claim authentication."""
    checks = {"snowluma": ("127.0.0.1", 5099), "speech": ("127.0.0.1", 9880)}
    result = {}
    try:
        ws = urlsplit(QqSettings.load().ws_url)
        if ws.hostname in {"127.0.0.1", "localhost", "::1"} and ws.port:
            checks["onebot"] = (ws.hostname, ws.port)
    except (OSError, ValueError, TypeError, KeyError):
        pass
    for key, address in checks.items():
        try:
            with socket.create_connection(address, timeout=0.35):
                result[key] = True
        except OSError:
            result[key] = False
    directory = Paths.current().models_root
    result["recognition"] = all((directory / name).is_file()
                                for name in ("model.int8.onnx", "tokens.txt", "silero_vad.onnx"))
    return result
