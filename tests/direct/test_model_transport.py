"""Real HTTP/1.1 sockets, fake credentials, no external connections."""
import json
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest

from zhuangfy.llm import providers, transport
from zhuangfy.llm.errors import ModelRequestError
from zhuangfy.observability.activity_log import session_snapshot


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def handle(self):
        if self.server.tls_stall:
            self.request.recv(32)
            self.server.release.wait(3)
            return
        super().handle()

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.calls.append((self.client_address[1], self.headers.get("Authorization"),
                                  self.headers.get("Cookie"), self.path))
        path = self.path
        if path == "/stall":
            self.server.started.set()
            self.server.release.wait(3)
            self.close_connection = True
            return
        if path == "/drop":
            self.close_connection = True
            return
        if path == "/slow":
            time.sleep(.20)
        data = self.server.response or body
        self.send_response(307 if path == "/redirect" else 200)
        self.send_header("Set-Cookie", "fixture=never-forward")
        self.send_header("Content-Length", str(len(data)))
        if path == "/redirect":
            self.send_header("Location", "/wrong")
        if path == "/close":
            self.send_header("Connection", "close")
        self.end_headers()
        if path == "/slow":
            self.wfile.write(data[:1])
            self.server.release.wait(3)
            self.close_connection = True
            return
        self.wfile.write(data)


@pytest.fixture()
def peer():
    transport.close_pools()
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.calls = []
        server.response = None
        server.started = threading.Event()
        server.release = threading.Event()
        server.tls_stall = False
        server.url = f"http://127.0.0.1:{server.server_port}"
        worker = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.release.set()
            transport.close_pools()
            server.shutdown()
            worker.join(2)


def fetch(peer, path="/test", *, timeout=2, subscription=False, key="local-test", data=b"private-fixture"):
    req = urllib.request.Request(peer.url + path, data=data)
    req.add_unredirected_header("Authorization", "Bearer " + key)
    with transport.open_model(req, timeout=timeout, subscription=subscription) as result:
        return result.read()


def recent(count):
    return [e["detail"] for e in session_snapshot()[1] if e["phase"] == "网络耗时"][-count:]


def test_reuse_between_worker_threads_no_cookie_or_key_carryover(peer):
    with ThreadPoolExecutor(1) as first, ThreadPoolExecutor(1) as other:
        assert first.submit(fetch, peer).result() == b"private-fixture"
        assert other.submit(fetch, peer, key="second").result() == b"private-fixture"
        other.submit(fetch, peer, subscription=True, key="sub").result()
        first.submit(fetch, peer).result()
    ports, auth, cookies, _ = zip(*peer.calls)
    assert ports[0] == ports[1] == ports[3] and ports[2] != ports[0]
    assert auth == ("Bearer local-test", "Bearer second", "Bearer sub", "Bearer local-test")
    assert not any(cookies)
    events = recent(4)
    assert "新建" in events[0] and "复用" in events[1] and "订阅" in events[2]
    for marker in ("Bearer", "local-test", "second", "private-fixture", "/test", "127.0.0.1"):
        assert marker not in str(events)


def test_pool_recovers_from_close_no_post_replay_or_redirect(peer):
    fetch(peer, "/close")
    fetch(peer)
    assert peer.calls[0][0] != peer.calls[1][0]
    with pytest.raises(urllib.error.HTTPError) as caught:
        fetch(peer, "/redirect")
    assert caught.value.code == 307
    caught.value.close()
    with pytest.raises(ModelRequestError) as failed:
        fetch(peer, "/drop")
    assert (failed.value.phase, failed.value.kind) == ("等待响应", "network")
    assert [line[-1] for line in peer.calls] == ["/close", "/test", "/redirect", "/drop"]
    assert fetch(peer) == b"private-fixture"


def test_tls_has_own_shorter_limit_and_no_credentials_sent(peer, monkeypatch):
    peer.tls_stall = True
    peer.url = peer.url.replace("http:", "https:")
    monkeypatch.setattr(transport, "CONNECT_TIMEOUT", .35)
    t = time.monotonic()
    with pytest.raises(ModelRequestError) as failed:
        fetch(peer, timeout=2)
    assert time.monotonic() - t < 1.4
    assert (failed.value.kind, failed.value.phase) == ("timeout", "TLS 握手")
    assert "TLS 握手超时" in recent(1)[0]
    assert not peer.calls


def test_response_timeout_is_not_reset_for_body_and_does_not_poison_pool(peer):
    fetch(peer)
    start = time.monotonic()
    with pytest.raises(ModelRequestError) as exc:
        fetch(peer, "/slow", timeout=.56)
    assert (exc.value.kind, exc.value.phase) == ("timeout", "读取正文")
    assert .48 <= time.monotonic() - start < .73
    assert "复用" in recent(1)[0] and "读取正文超时" in recent(1)[0]
    peer.release.set()
    assert fetch(peer) == b"private-fixture"
    assert peer.calls[-1][0] != peer.calls[0][0]


def test_parallel_request_has_independent_deadline(peer):
    with ThreadPoolExecutor(2) as pool:
        blocked = pool.submit(fetch, peer, "/stall", timeout=.7)
        assert peer.started.wait(2)
        assert pool.submit(fetch, peer, data=b"other").result() == b"other"
        with pytest.raises(ModelRequestError) as exc:
            blocked.result()
        assert (exc.value.kind, exc.value.phase) == ("timeout", "等待响应")
    assert len(peer.calls) == 2 and peer.calls[0][0] != peer.calls[1][0]


def test_chat_json_and_responses_sse_can_share_the_same_api_pool(peer):
    from zhuangfy.sdk import ModelTool
    cfg = providers.LlmSettings("custom", peer.url, "fixture", "")
    peer.response = json.dumps({"choices": [{"message": {"content": "chat"}}]}).encode()
    assert providers.chat(cfg, "local", [], "plain") == "chat"
    peer.response = (b'data: {"type":"response.output_text.delta","delta":"stream"}\n\n'
                     b'data: {"type":"response.completed","response":{"output":[]}}\n\n')
    with patch.dict(providers.PROVIDER_BASE_URLS, openai=peer.url):
        api = providers.LlmSettings("openai", peer.url, "fixture", "")
        assert providers.chat(api, "local", [], "sse", tools=(ModelTool("sample", "read"),)) == "stream"
    assert [c[-1] for c in peer.calls] == ["/chat/completions", "/responses"]
    assert peer.calls[0][0] == peer.calls[1][0]


def test_oversized_body_is_discarded(peer):
    peer.response = b"x" * 2_000_001
    with pytest.raises(ModelRequestError) as exc:
        fetch(peer)
    assert exc.value.kind == "protocol"
    assert "响应过大" in recent(1)[0]
