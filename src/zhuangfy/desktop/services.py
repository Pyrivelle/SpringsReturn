"""On-demand controls for the two independently installed, local services."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import socket
from threading import Thread

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from ..paths import Paths


@dataclass(frozen=True, slots=True)
class Service:
    name: str
    directory: Path
    exe: Path
    arguments: tuple[str, ...]
    shared: bool = False
    python_home: Path | None = None


def service_spec(which: str) -> Service:
    if which == "snowluma":
        folder = Paths.current().snowluma_root
        exe, script = folder / "node.exe", folder / "index.mjs"
        if not exe.is_file() or not script.is_file():
            raise FileNotFoundError()
        return Service("SnowLuma", folder, exe, (str(script),))
    if which != "speech":
        raise ValueError()
    from ..speech.gpt_sovits import (ENGINE_ROOT, MODEL_CONFIG, SHARED_MODEL_CONFIG, VOICE_MODELS_CONFIG)
    if VOICE_MODELS_CONFIG.is_file() and SHARED_MODEL_CONFIG.is_file():
        # This is the existing service installed with the user's separate TTS setup.
        # Never register a task or terminate a shared process.
        launcher = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32" / "schtasks.exe"
        if not launcher.is_file():
            raise FileNotFoundError()
        return Service("GPT-SoVITS", ENGINE_ROOT, launcher,
                       ("/Run", "/TN", "GPT-SoVITS Shared v3"), shared=True)
    env = ENGINE_ROOT / ".venv"
    script = ENGINE_ROOT / "api_v2.py"
    exe = env / "Scripts" / "python-gpt-sovits.exe"
    if not exe.is_file():
        exe = env / "Scripts" / "python.exe"
    if not all(f.is_file() for f in (exe, script, MODEL_CONFIG)):
        raise FileNotFoundError()
    home = None
    config = env / "pyvenv.cfg"
    if config.is_file():
        for line in config.read_text(encoding="utf-8-sig").splitlines():
            key, _, value = line.partition("=")
            if key.strip().lower() == "home":
                candidate = Path(value.strip().strip('"'))
                if candidate.is_absolute() and candidate.is_dir():
                    home = candidate
    return Service("GPT-SoVITS", ENGINE_ROOT, exe,
                   (str(script), "-a", "127.0.0.1", "-p", "9880", "-c", str(MODEL_CONFIG)),
                   python_home=home)


def service_environment(spec: Service) -> QProcessEnvironment:
    env = QProcessEnvironment.systemEnvironment()
    for key in env.keys():
        name = key.upper()
        if (name.startswith(("PYTHON", "ZHUANGFY_", "SNOWLUMA_", "OPENAI_", "SHIMANO_"))
                or name.endswith(("_KEY", "_TOKEN", "_PASSWORD", "_SECRET"))
                or name in ("__PYVENV_LAUNCHER__", "VIRTUAL_ENV")):
            env.remove(key)
    if spec.python_home:
        env.insert("PATH", str(spec.python_home) + os.pathsep + env.value("PATH"))
    return env


class LocalServices(QObject):
    status = Signal(str)
    checked = Signal(str, str)

    def __init__(self, window):
        super().__init__(window)
        self.status.connect(window.notify)
        self.checked.connect(self._launch)
        self.processes = {}
        self.pending = set()
        self.closed = False

    def start(self, which: str):
        if which not in {"snowluma", "speech"} or self.closed:
            return
        if which in self.pending or which in self.processes:
            self.status.emit("服务已由本窗口启动，请等待就绪")
            return
        self.pending.add(which)
        self.status.emit("正在检查本机服务…")

        def inspect():
            port = 5099 if which == "snowluma" else 9880
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.6):
                    message = "本机服务端口已在使用，保留原进程"
            except OSError:
                message = ""
            try:
                self.checked.emit(which, message)
            except RuntimeError:
                pass

        Thread(target=inspect, name="SpringsReturn.service", daemon=True).start()

    def _launch(self, which, message):
        self.pending.discard(which)
        if self.closed:
            return
        if message:
            self.status.emit(message)
            return
        try:
            spec = service_spec(which)
        except (OSError, ValueError):
            self.status.emit("未找到对应服务，请检查本机安装和路径配置")
            return
        process = QProcess(self)
        process.setWorkingDirectory(str(spec.directory))
        process.setProcessEnvironment(service_environment(spec))
        process.setStandardErrorFile(QProcess.nullDevice())
        process.setStandardOutputFile(QProcess.nullDevice())
        process.errorOccurred.connect(lambda _: self._end(which, spec, False))
        process.finished.connect(lambda code, _: self._end(which, spec, code == 0))
        self.processes[which] = process
        process.start(str(spec.exe), list(spec.arguments))
        self.status.emit("正在启动 " + spec.name + "，请等待服务就绪")

    def _end(self, which, spec, ok):
        process = self.processes.pop(which, None)
        if not process:
            return
        process.deleteLater()
        if not self.closed:
            if not ok:
                self.status.emit(spec.name + " 启动或运行失败，请检查原服务配置")
            elif spec.shared:
                self.status.emit("已请求启动共享语音服务，请等待模型加载")
            else:
                self.status.emit(spec.name + " 已退出")

    def stop(self, which):
        # A shared service or an externally started server is never ours to stop.
        process = self.processes.get(which)
        if which == "snowluma" and process and process.state() != QProcess.NotRunning:
            process.terminate()
            QTimer.singleShot(2200, process, process.kill)

    def close(self):
        self.closed = True
        for process in list(self.processes.values()):
            if process.state() != QProcess.NotRunning:
                process.terminate()
                if not process.waitForFinished(800):
                    process.kill()
                    process.waitForFinished(500)
