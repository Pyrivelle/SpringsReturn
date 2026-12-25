"""Replaceable local speech protocol. Device playback and QQ transport stay outside."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import Protocol
import urllib.error
import urllib.request

from .gpt_sovits import SpeechSettings


@dataclass(frozen=True, slots=True)
class SynthesisRequest:
    url: str
    body: bytes = field(repr=False)
    content_type: str = "application/json"
    timeout_seconds: int = 60


class SpeechProvider(Protocol):
    def request(self, text: str) -> SynthesisRequest: ...
    def validate_audio(self, data: bytes, *, limit: int) -> bytes: ...


@dataclass(frozen=True)
class GPTSoVITS:
    settings: SpeechSettings = field(repr=False)

    def request(self, text: str) -> SynthesisRequest:
        payload = self.settings.payload(text)  # validates loopback, engine and voice
        # Loading a voice on the shared local GPU can exceed one minute.
        return SynthesisRequest(self.settings.endpoint.rstrip("/") + "/tts",
                                json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                timeout_seconds=120)

    def validate_audio(self, data: bytes, *, limit: int) -> bytes:
        if len(data) > limit or not data.startswith(b"RIFF") or data[8:12] != b"WAVE":
            raise ValueError("本地语音服务未返回有效 WAV")
        return data


class SpeechDeviceError(RuntimeError):
    """A local engine refused inference on its configured device."""


def synthesize_wav(provider: SpeechProvider, text: str, *, limit: int = 12_000_000) -> bytes:
    """Blocking adapter for worker threads. Qt keeps its cancellable network client."""
    spec = provider.request(text)
    req = urllib.request.Request(spec.url, data=spec.body,
                                 headers={"Content-Type": spec.content_type}, method="POST")
    try:
        stream = urllib.request.urlopen(req, timeout=spec.timeout_seconds)
    except urllib.error.HTTPError as exc:
        # A running shared service can lose its CUDA context. Do not log the
        # remote traceback, local reference path or text from the response.
        if isinstance(provider, GPTSoVITS):
            with exc:
                diagnostic = exc.read(8192).lower()
            if b"cuda error" in diagnostic or b"cuda out of memory" in diagnostic:
                raise SpeechDeviceError("本机语音服务报告 GPU 错误") from None
        raise
    with stream as response:
        size = response.headers.get("Content-Length")
        if size and int(size) > limit:
            raise ValueError("生成的语音文件过大")
        data = response.read(limit + 1)
    return provider.validate_audio(data, limit=limit)
