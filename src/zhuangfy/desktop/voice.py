"""Qt boundary for optional input and playback. All microphone and file I/O runs off the UI."""
from __future__ import annotations

import json
from pathlib import Path
from threading import Event
import time

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from ..speech.voice_turn import VoiceTurnManager
from ..application.adapters import Capture, INPUT, OUTPUT, Play
from ..paths import Paths
from ..speech.interaction import likely_playback_echo, speech_chunks
from ..speech.wake import ConversationGate, DEFAULT_ALIASES, DEFAULT_NAME, TRAILING, parse_aliases


def system_speaker(parent):
    """Create an idle Qt speech backend for preview choices or fallback playback."""
    from PySide6.QtCore import QLocale
    from PySide6.QtTextToSpeech import QTextToSpeech

    engines = QTextToSpeech.availableEngines()
    preferred = [name for name in ("winrt", "sapi") if name in engines]
    for name in preferred or engines[:1]:
        speaker = QTextToSpeech(name, parent)
        if speaker.state() == QTextToSpeech.Error:
            speaker.deleteLater()
            continue
        if speaker.locale().language() != QLocale.Chinese:
            chinese = next((v for v in speaker.availableLocales() if v.language() == QLocale.Chinese), None)
            if chinese:
                speaker.setLocale(chinese)
        return speaker
    raise RuntimeError("没有可用的系统语音")


def preferences(options: dict) -> dict:
    original = {}
    try:
        source = Paths.current().settings_source(Paths.current().config_file("settings.json"))
        if source.is_file():
            saved = json.loads(source.read_text(encoding="utf-8-sig"))
            if isinstance(saved, dict):
                original = saved
    except (OSError, ValueError):
        pass
    try:
        seconds = min(180, max(10, int(original.get("timeout", 30))))
    except (TypeError, ValueError):
        seconds = 30
    values = {
        "wake_name": str(original.get("name") or DEFAULT_NAME)[:20],
        "aliases": str(original.get("aliases", DEFAULT_ALIASES))[:256],
        "wake_seconds": seconds,
        "barge": "headphones" if original.get("barge_in_mode") == "headphones" else "speakers",
        "combine": original.get("voice_turn_mode") == "combined",
        "auto_reply": original.get("auto_reply", True) is True,
        "speak_live": original.get("speak_reply", True) is True,
        "voice_name": str(original.get("voice_name") or "Microsoft Yaoyao"),
        "device": None, "language": "zh", "engine": "configured",
    }
    values.update(options)
    return values


def _forward(signal, serial: int, kind: str, value: str = ""):
    try:
        signal.emit(serial, kind, value)
    except RuntimeError:
        pass  # already closed


class DesktopVoice(QObject):
    input_event = Signal(int, str, str)
    playback_event = Signal(int, str, str)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.input_event.connect(self._capture_event)
        self.playback_event.connect(self._output_event)
        self.mode = ""
        self.input_serial = self.output_serial = 0
        self.reader = self.player = None
        self.input_stop, self.output_stop = Event(), Event()
        self.tts = None
        self.speaking = False
        self.spoken = ""
        self.guard_until = 0.0
        self.segments = VoiceTurnManager()
        self.gate = None
        self.queue = []
        self.timer = QTimer(self, interval=200)
        self.timer.timeout.connect(self._tick)
        self.options = preferences(window.options)

    def _show(self, text):
        self.window.voice_state.setText(text)
        self.window.hint.setVisible(not text)

    def _tick(self):
        if self.mode != "continuous":
            return
        now = time.monotonic()
        ready = self.segments.take_ready(now=now)
        if ready:
            self._commit(ready.text)
        if self.speaking:
            return
        seconds = self.gate.remaining(now)
        if self.segments.has_pending:
            self._show("正在听…")
        elif seconds:
            self._show(f"已唤醒，继续说话 · {seconds} 秒")
        else:
            self._show(f"等待唤醒 · {self.gate.name}")

    def record(self):
        if self.mode == "record":
            self.input_stop.set()
            self._show("正在识别…")
        elif self.mode:
            self.reset()
        else:
            self._start("record")

    def listen(self):
        if self.mode:
            self.reset()
        else:
            self._start("continuous")

    def transcribe(self, file: Path):
        if self.mode:
            self.window.notify("请先停止当前录音或监听")
            return
        self._start("file", file)

    def _start(self, mode, file=None):
        if self.reader and not self.reader.done():
            self.window.notify("上一段音频正在结束，请稍后再试")
            self._buttons()
            return
        self.stop_reading()
        self.mode = mode
        self.options = config = preferences(self.window.options)
        self.gate = ConversationGate(config["wake_name"], parse_aliases(config["aliases"]),
                                     config["wake_seconds"])
        self.input_serial += 1
        self.input_stop = stop = Event()
        serial = self.input_serial
        channel = self.input_event
        self._buttons()
        self._show("正在加载语音识别…" if mode != "record" else "正在打开麦克风…")

        def emit(kind, value=""):
            _forward(channel, serial, kind, value)

        def finished(result):
            try:
                result.result()
            except (ImportError, FileNotFoundError):
                emit("error", "请检查 SenseVoice 模型、VAD 和语音依赖")
            except ValueError:
                emit("error", "没有检测到有效语音，请使用 60 秒内的 16 位 PCM WAV 或检查麦克风")
            except Exception:
                emit("error", "语音输入失败，请检查音频格式、设备和麦克风权限")
            finally:
                emit("end")

        request = Capture(mode, config["language"], config["device"], emit, stop, file)
        self.reader = self.window.worker.adapter(INPUT, "listen", request)
        self.reader.add_done_callback(finished)

    def _buttons(self):
        self.window.mic.setChecked(self.mode == "record")
        self.window.live.setChecked(self.mode == "continuous")
        self.window.adapt_composer()
        active = INPUT in self.window.worker.app.available
        self.window.mic.setEnabled(active and self.mode in ("", "record"))
        self.window.live.setEnabled(active and self.mode in ("", "continuous"))

    @Slot(int, str, str)
    def _capture_event(self, serial, kind, value):
        if serial != self.input_serial:
            return
        if kind == "ready":
            if self.mode == "continuous":
                self.timer.start()
                self._tick()
            else:
                self._show("正在录音 · 再点麦克风结束")
        elif kind == "decoding":
            self._show("正在识别…")
        elif kind == "onset" and self.speaking and self.options["barge"] == "headphones":
            self.stop_reading()
        elif kind == "segment":
            self._heard(value)
        elif kind == "final":
            self._insert(value)
        elif kind == "error":
            self.window.notify(value)
        elif kind == "end":
            self.mode = ""
            self.timer.stop()
            self._buttons()
            if not self.speaking:
                self._show("")

    def _insert(self, text: str):
        if text.strip():
            self.window.is_voice = True
            self.window.editor.insertPlainText(text.strip())
            self.window.editor.setFocus()
        else:
            self.window.notify("没有识别到文字")

    def _heard(self, text: str):
        now = time.monotonic()
        if (self.speaking or now < self.guard_until) and likely_playback_echo(text, self.spoken):
            return
        if self.speaking and self.options["barge"] == "speakers":
            if not text.lstrip(TRAILING).startswith(self.gate.aliases):
                return
        result = self.gate.process(text, now)
        if result.event == "ignored":
            return
        if self.speaking:
            self.stop_reading()
        body = result.text[len(self.gate.name):].lstrip(TRAILING) if result.called_by_name else result.text
        if not body:
            return
        if not self.options["combine"] or len(body) > 800:
            self._commit(body)
            return
        ready = self.segments.offer_final(body, at=now)
        if ready:
            self._commit(ready.text)

    def _commit(self, text):
        if not self.options["auto_reply"] or self.window.room in self.window.busy:
            self._insert(text)
            if self.window.room in self.window.busy:
                self.window.notify("上一轮还在生成，新识别的内容已放入输入框")
        elif not self.window._submit(text, voice=True):
            self._insert(text)

    def speak(self, text):
        self.stop_reading()
        self.options = config = preferences(self.window.options)
        self.speaking = True
        self.spoken = text
        self.window.silence.show()
        self._show("正在准备朗读…")
        serial, channel = self.output_serial, self.playback_event
        self.output_stop = stop = Event()

        def emit(kind, value=""):
            _forward(channel, serial, kind, value)

        def finished(result):
            try:
                result.result()
            except Exception:
                emit("error")

        request = Play(text, config["engine"] == "system", emit, stop)
        self.player = self.window.worker.adapter(OUTPUT, "speak", request)
        self.player.add_done_callback(finished)

    @Slot(int, str, str)
    def _output_event(self, serial, kind, value):
        if serial != self.output_serial:
            return
        if kind == "preparing":
            self._show("正在合成语音…")
        elif kind == "playing":
            self._show("正在朗读 · Esc 停止")
        elif kind == "system":
            self._system(value)
        elif kind in ("fallback", "device_error"):
            self.window.notify("GPT-SoVITS 报告 GPU 错误，改用系统语音" if kind == "device_error"
                               else "本机语音服务未就绪，改用系统语音")
            self._system(value)
        elif kind == "done":
            self.stop_reading()
        elif kind == "error":
            self.window.notify("播放失败，请检查扬声器或语音服务")
            self.stop_reading()

    def _system(self, text):
        try:
            self.tts = speaker = system_speaker(self)
            selected = self.options["voice_name"]
            voice = next((v for v in speaker.availableVoices() if selected and selected in v.name()), None)
            if voice:
                speaker.setVoice(voice)
            self.queue = speech_chunks(text)
            speaker.stateChanged.connect(self._system_state)
            self._show("正在朗读 · Esc 停止")
            self._advance()
        except Exception:
            self.window.notify("系统语音不可用，请检查本机语音设置")
            self.stop_reading()

    def _system_state(self, state):
        if self.sender() is not self.tts:
            return
        if state == self.tts.State.Ready:
            QTimer.singleShot(0, self, self._advance)
        elif state == self.tts.State.Error:
            self.window.notify("系统朗读失败")
            self.stop_reading()

    def _advance(self):
        if self.tts and self.tts.state() == self.tts.State.Ready:
            if self.queue:
                self.tts.say(self.queue.pop(0))
            else:
                self.stop_reading()

    def stop_reading(self):
        self.output_serial += 1
        self.output_stop.set()
        if self.speaking:
            self.guard_until = time.monotonic() + 1.6
            if self.gate:
                self.gate.touch()
        self.speaking = False
        self.queue.clear()
        if self.tts:
            speaker, self.tts = self.tts, None
            speaker.stop()
            speaker.deleteLater()
        self.window.silence.hide()
        if self.mode in ("", "continuous"):
            self._show("")

    def reset(self):
        self.input_serial += 1
        self.input_stop.set()
        self.timer.stop()
        self.mode = ""
        self.gate = None
        self.segments.interrupt()
        self.stop_reading()
        self._buttons()

    def close(self):
        self.reset()
