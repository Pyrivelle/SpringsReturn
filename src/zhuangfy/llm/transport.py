"""Synchronous, bounded HTTP for model calls. No cookies, redirects or POST replay."""
from __future__ import annotations

import atexit
from contextvars import ContextVar
from email.message import Message
from io import BytesIO
import ssl
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import unquote, urlsplit

import httpcore

from ..observability.activity_log import log_event
from .errors import ModelRequestError


CONNECT_TIMEOUT = 15.0
KEEPALIVE_SECONDS = 120.0
_PHASES = {
    "connect_tcp": "建连", "start_tls": "TLS 握手",
    "send_request_headers": "发送请求", "send_request_body": "发送请求",
    "receive_response_headers": "等待响应", "receive_response_body": "读取正文",
}


class _Timing:
    def __init__(self, timeout: float):
        self.start = self.since = time.monotonic()
        self.end = self.start + timeout
        self.connect_end = min(self.end, self.start + CONNECT_TIMEOUT)
        self.phase = "等待连接池"
        self.durations: dict[str, float] = {}
        self.new = False

    def remaining(self) -> float:
        connecting = self.phase in {"建连", "代理隧道", "TLS 握手"}
        remaining = (self.connect_end if connecting else self.end) - time.monotonic()
        if remaining <= 0:
            raise httpcore.ConnectTimeout() if connecting else httpcore.ReadTimeout()
        return remaining

    def _tick(self, now: float):
        self.durations[self.phase] = self.durations.get(self.phase, 0.0) + now - self.since
        self.since = now

    def trace(self, name: str, info: dict):
        # Never serialize trace info. It can include headers and request data.
        _, action, state = name.rsplit(".", 2)
        if state != "started" or action not in _PHASES:
            return
        phase = _PHASES[action]
        if getattr(info.get("request"), "method", None) == b"CONNECT":
            phase = "代理隧道"
        self.new |= action == "connect_tcp"
        self._tick(time.monotonic())
        self.phase = phase

    def report(self, channel: str, outcome: str):
        now = time.monotonic()
        self._tick(now)
        connection = "新建" if self.new else ("排队" if self.phase == "等待连接池" else "复用")
        parts = [f"{label} {value:.2f}s" for label, value in self.durations.items()
                 if label != "等待连接池" or value >= .05]
        log_event("模型", "网络耗时", " · ".join(
            [channel, connection, *parts, f"共 {now - self.start:.2f}s", outcome]))


# httpcore's socket timeout normally starts afresh on every read. A pooled
# stream may serve many workers, so derive its budget from the active call,
# never from the request that created the socket.
_active: ContextVar[_Timing] = ContextVar("model_http_budget")


class _Stream(httpcore.NetworkStream):
    def __init__(self, inner):
        self.inner = inner

    def read(self, max_bytes, timeout=None):
        return self.inner.read(max_bytes, timeout=_active.get().remaining())

    def write(self, buffer, timeout=None):
        self.inner.write(buffer, timeout=_active.get().remaining())

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        try:
            return _Stream(self.inner.start_tls(ssl_context, server_hostname,
                                                timeout=_active.get().remaining()))
        except BaseException:
            self.inner.close()
            raise

    def close(self):
        self.inner.close()

    def get_extra_info(self, info):
        return self.inner.get_extra_info(info)


class _Backend(httpcore.SyncBackend):
    def connect_tcp(self, host, port, timeout=None, **kwargs):
        return _Stream(super().connect_tcp(host, port, timeout=_active.get().remaining(), **kwargs))


_lock = threading.Lock()
_pools: dict[tuple[bool, str], httpcore.ConnectionPool] = {}


def _proxy_url(request: urllib.request.Request) -> str:
    if urlsplit(request.full_url).hostname in {"localhost", "127.0.0.1", "::1"}:
        return ""
    url = urllib.request.getproxies().get(request.type, "")
    return url if url and not urllib.request.proxy_bypass(request.host) else ""


def _proxy(url: str, context: ssl.SSLContext) -> httpcore.Proxy | None:
    if not url:
        return None
    addr = urlsplit(url if "://" in url else "http://" + url)
    if addr.scheme not in {"http", "https"} or not addr.hostname:
        raise httpcore.ProxyError()
    auth = None
    if addr.username is not None:
        auth = (unquote(addr.username).encode(), unquote(addr.password or "").encode())
    return httpcore.Proxy(addr.scheme + "://" + addr.netloc.rsplit("@", 1)[-1], auth=auth,
                          ssl_context=context if addr.scheme == "https" else None)


def _pool(request, subscription):
    # Pools keep transport state only. httpcore separates origins internally.
    key = (subscription, _proxy_url(request))
    with _lock:
        if key not in _pools:
            context = ssl.create_default_context()
            _pools[key] = httpcore.ConnectionPool(
                ssl_context=context, proxy=_proxy(key[1], context), network_backend=_Backend(),
                max_connections=12, max_keepalive_connections=6, keepalive_expiry=KEEPALIVE_SECONDS,
                retries=0, http2=False)
        return _pools[key]


def close_pools():
    with _lock:
        pools = tuple(_pools.values())
        _pools.clear()
    for pool in pools:
        pool.close()


atexit.register(close_pools)


class _Body(BytesIO):
    def __init__(self, headers):
        super().__init__()
        self.headers = Message()
        for name, value in headers:
            if name.lower() == b"content-type":
                self.headers["Content-Type"] = value.decode("latin-1")


def open_model(request: urllib.request.Request, *, timeout: float, subscription=False):
    """Return a bounded file-like body, releasing the socket before a tool continuation."""
    timing = _Timing(timeout)
    active = _active.set(timing)
    path = urlsplit(request.full_url).path
    kind = "Responses" if path.endswith("/responses") else ("模型列表" if request.data is None else "Chat")
    channel = ("订阅 " if subscription else "API ") + kind
    outcome = "请求失败"
    try:
        pool = _pool(request, subscription)
        extensions = {"trace": timing.trace, "timeout": {"pool": min(5.0, timing.remaining()),
                      "connect": min(timeout, CONNECT_TIMEOUT), "write": timeout, "read": timeout}}
        headers = dict(request.header_items())
        headers.setdefault("User-agent", "SpringsReturn")
        headers["Accept-Encoding"] = "identity"
        with pool.stream(request.get_method(), request.full_url, headers=headers,
                         content=request.data, extensions=extensions) as response:
            ok = 200 <= response.status < 300
            limit = (8_000_000 if kind == "Responses" else 2_000_000) if ok else 8192
            body = _Body(response.headers)
            for chunk in response.iter_stream():
                timing.remaining()
                body.write(chunk[:limit + 1 - body.tell()])
                if body.tell() > limit:
                    if ok:
                        outcome = "响应过大"
                        raise ModelRequestError("模型响应过大", kind="protocol")
                    break
            body.seek(0)
            outcome = f"HTTP {response.status}"
            if not ok:
                raise urllib.error.HTTPError(request.full_url, response.status, "model request failed",
                                             body.headers, body)
            return body
    except urllib.error.HTTPError:
        raise
    except (httpcore.TimeoutException, TimeoutError):
        outcome = timing.phase + "超时"
        raise ModelRequestError(outcome, kind="timeout", phase=timing.phase, retryable=True) from None
    except (httpcore.NetworkError, httpcore.ProtocolError, httpcore.ProxyError, OSError):
        outcome = "网络错误（" + timing.phase + "）"
        raise ModelRequestError(outcome, kind="network", phase=timing.phase, retryable=True) from None
    finally:
        _active.reset(active)
        timing.report(channel, outcome)
