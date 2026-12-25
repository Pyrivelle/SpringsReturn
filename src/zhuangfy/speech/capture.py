"""Optional local microphone / WAV input. No Qt, LLM, account or chat storage."""
from __future__ import annotations

from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event
import wave

RATE = 16_000
LIMIT = 60


def input_devices():
    import sounddevice as sd
    return [(index, item["name"]) for index, item in enumerate(sd.query_devices())
            if item["max_input_channels"] > 0]


def _backend():
    from . import sensevoice as backend
    if not all(path.is_file() for path in (backend.MODEL, backend.TOKENS, backend.VAD_MODEL)):
        raise FileNotFoundError("缺少 SenseVoice 或 Silero VAD 模型")
    return backend


def read_samples(file: Path):
    """Accept common 16-bit mono and stereo WAVs, bounded to one minute."""
    import numpy as np

    with wave.open(str(file), "rb") as wav:
        count, rate, channels = wav.getnframes(), wav.getframerate(), wav.getnchannels()
        if (wav.getsampwidth() != 2 or wav.getcomptype() != "NONE" or channels not in (1, 2)
                or not 8000 <= rate <= 96000 or not 0 < count <= LIMIT * rate):
            raise ValueError("请选择 60 秒内的 16 位 PCM WAV")
        data = wav.readframes(count)
    if len(data) != count * 2 * channels:
        raise ValueError("WAV 不完整")
    signal = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768
    if channels == 2:
        signal = signal.reshape(-1, 2).mean(axis=1)
    if rate != RATE:
        signal = np.interp(np.arange(round(count * RATE / rate)) * (rate / RATE),
                           np.arange(count), signal).astype(np.float32)
    return signal


def transcribe(file: Path, language: str = "zh") -> str:
    return _backend().recognize(read_samples(file), language)[0]


def capture(stop: Event, *, continuous: bool, language: str, device: int | None,
            emit, stream_factory=None) -> None:
    """Run in a worker thread. Only copy frames inside the PortAudio callback."""
    import numpy as np
    from .vad import StreamingVad
    if stream_factory is None:
        from sounddevice import InputStream as stream_factory

    backend = _backend()
    engine = backend.create_recognizer(language) if continuous else None
    vad = StreamingVad() if continuous else None
    if stop.is_set():
        return
    frames = Queue(maxsize=256)
    overrun = Event()

    def receive(samples, _size, _stamp, flags):
        if flags:
            overrun.set()
        if not stop.is_set():
            try:
                frames.put_nowait(samples[:, 0].copy())
            except Full:
                overrun.set()

    audio, size, talking = [], 0, False
    with stream_factory(device=device, channels=1, samplerate=RATE, blocksize=1024,
                        dtype="float32", callback=receive) as stream:
        emit("ready", "")
        while not stop.is_set() and size < LIMIT * RATE:
            if overrun.is_set():
                raise BufferError("麦克风输入不稳定")
            try:
                data = frames.get(timeout=0.1)
            except Empty:
                if not stream.active:
                    raise OSError("麦克风已断开")
                continue
            if not continuous:
                audio.append(data)
                size += len(data)
                continue
            segments = vad.accept(data)
            active = vad.is_speech_detected()
            if active and not talking:
                emit("onset", "")
            talking = active
            for segment in segments:
                if stop.is_set():
                    return
                text = backend.decode_segment(engine, segment)[0]
                if text.strip() and not stop.is_set():
                    emit("segment", text)
    if not continuous and audio:
        emit("decoding", "")
        answer = backend.recognize(np.concatenate(audio)[:LIMIT * RATE], language)[0]
        emit("final", answer)
