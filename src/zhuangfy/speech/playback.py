"""Optional local GPT-SoVITS speech output. Cancellation never replays an old segment."""
from __future__ import annotations

from io import BytesIO
from threading import Event
import wave

from .interaction import speech_chunks


def play_wav(data: bytes, stop: Event, *, stream_factory=None) -> None:
    if stream_factory is None:
        from sounddevice import RawOutputStream as stream_factory
    with wave.open(BytesIO(data), "rb") as audio:
        channels, rate = audio.getnchannels(), audio.getframerate()
        if (audio.getcomptype() != "NONE" or audio.getsampwidth() != 2 or channels not in (1, 2)
                or not 8000 <= rate <= 96000 or not 0 < audio.getnframes() <= rate * 180):
            raise ValueError("不支持的播放格式")
        if stop.is_set():
            return
        with stream_factory(channels=channels, samplerate=rate, dtype="int16") as speaker:
            while not stop.is_set():
                frames = audio.readframes(1024)
                if not frames:
                    return
                speaker.write(frames)
            speaker.abort()


def speak(settings, text: str, stop: Event, emit):
    """The UI may fall back to a system voice for unsynthesized chunks only."""
    from .synthesis import GPTSoVITS, SpeechDeviceError, synthesize_wav

    provider = GPTSoVITS(settings)
    chunks = speech_chunks(text)
    for index, chunk in enumerate(chunks):
        if stop.is_set():
            return
        emit("preparing", "")
        try:
            audio = synthesize_wav(provider, chunk)
        except Exception as exc:
            if not stop.is_set():
                kind = "device_error" if isinstance(exc, SpeechDeviceError) else "fallback"
                emit(kind, "".join(chunks[index:]))
            return
        if stop.is_set():
            return
        emit("playing", chunk)
        play_wav(audio, stop)
    if not stop.is_set():
        emit("done", "")
