"""Independent ChatGPT plan transport for SpringsReturn model routes."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
import urllib.error
import urllib.request
import uuid
import webbrowser
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

PROVIDER = "chatgpt_subscription"
BASE_URL = "https://api.openai.com/v1"
ISSUER = "https://auth.openai.com"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
CALLBACK = "/auth/callback"
REASONING_LEVELS = ("low", "medium", "high", "xhigh", "max")
MODELS_WITH_NONE = frozenset({"gpt-6-sol", "gpt-6-luna", "gpt-6.1-terra"})
MODELS_REQUIRING_REASONING = frozenset({"gpt-6-astra", "gpt-6.1-sol", "gpt-6.2-astra", "gpt-6.2-sol"})


def reasoning_levels(model: str) -> tuple[str, ...]:
    if model in MODELS_WITH_NONE:
        return ("none", *REASONING_LEVELS)
    if model in MODELS_REQUIRING_REASONING:
        return REASONING_LEVELS
    return ()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request(url, *, token=None, form=None, body=None, timeout=15):
    headers = {}
    data = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if form is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        data = urlencode({**form, "resource": BASE_URL}).encode()
    if body is not None:
        headers.update({"Content-Type": "application/json", "Accept": "text/event-stream"})
        data = json.dumps(body).encode()
    request = urllib.request.Request(url, headers=headers, data=data)
    return urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout)


def _token(form, timeout=15):
    with _request(ISSUER + "/api/accounts/oauth/token", form=form, timeout=timeout) as response:
        return json.load(response)


def _database_path():
    root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "state")
    return root / "SpringsReturn" / "chatgpt" / "connection.sqlite"


def _db():
    path = _database_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.touch(mode=0o600, exist_ok=True)
    db = sqlite3.connect(path, timeout=3)
    db.execute("PRAGMA secure_delete = ON")
    db.execute("CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
    return db


def _read(db, key):
    row = db.execute("SELECT value FROM settings WHERE name=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def _write(db, key, value):
    db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, json.dumps(value)))


def connected():
    if not _database_path().is_file():
        return False
    try:
        with closing(_db()) as db:
            return bool(_read(db, "grant"))
    except (OSError, ValueError, sqlite3.Error):
        return False


def disconnect():
    with closing(_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM settings WHERE name IN ('grant', 'desktop_reply')")


def _grant(payload, client_id, subject, previous_scope=""):
    scope = payload.get("scope", previous_scope)
    if not isinstance(scope, str) or PLAN_SCOPE not in scope.split():
        raise ValueError("请在 ChatGPT 授权页面允许使用套餐。")
    access, refresh = payload.get("access_token"), payload.get("refresh_token")
    expires = payload.get("expires_in")
    if not all(isinstance(value, str) and value for value in (access, refresh)) or type(expires) is not int or expires <= 0:
        raise ValueError("OpenAI 返回的授权凭据不完整。")
    return dict(client_id=client_id, subject=subject, scope=scope, access=access,
                refresh=refresh, expires=time.time() + expires)


def sign_in(open_browser=webbrowser.open):
    import jwt

    with closing(_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        host = _read(db, "host") or f"urn:uuid:{uuid.uuid4()}"
        _write(db, "host", host)
        previous = _read(db, "grant")
    verifier, state, nonce = (secrets.token_urlsafe(48) for _ in range(3))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    result = {}

    class CallbackHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            target = urlsplit(self.path)
            query = parse_qs(target.query)
            valid = target.path == CALLBACK and hmac.compare_digest(query.get("state", [""])[0], state)
            if valid:
                result.update(query)
            self.send_response(200 if valid else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b"Callback received. Return to SpringsReturn to check the result." if valid else b"Invalid callback.")

    with HTTPServer(("127.0.0.1", 0), CallbackHandler) as server:
        server.timeout = 1
        redirect = f"http://127.0.0.1:{server.server_port}{CALLBACK}"
        params = dict(client_id=previous["client_id"] if previous else "dynamic_agent_client",
                      ext_agent_host_id=host, redirect_uri=redirect, scope=SCOPES, resource=BASE_URL,
                      response_type="code", state=state, nonce=nonce, code_challenge=challenge,
                      code_challenge_method="S256")
        if not previous:
            params["agent_name_hint"] = "SpringsReturn"
        url = ISSUER + "/api/accounts/authorize?" + urlencode(params)
        if not open_browser(url):
            raise ValueError("无法打开系统浏览器。")
        deadline = time.monotonic() + 180
        while not result and time.monotonic() < deadline:
            server.handle_request()
    code = result.get("code", [""])[0]
    client_id = result.get("client_id", [previous["client_id"] if previous else ""])[0]
    if (not code or not client_id or client_id == "dynamic_agent_client" or
            (previous and client_id != previous["client_id"])):
        raise ValueError("ChatGPT 授权未完成、被取消或已超时。")
    payload = _token(dict(grant_type="authorization_code", client_id=client_id, code=code,
                          code_verifier=verifier, redirect_uri=redirect))
    id_token = payload["id_token"]
    keys = jwt.PyJWKClient(ISSUER + "/.well-known/jwks.json", timeout=10)
    claims = jwt.decode(id_token, keys.get_signing_key_from_jwt(id_token).key,
                        algorithms=["RS256"], audience=client_id, issuer=ISSUER,
                        options={"require": ["exp", "iat", "sub", "nonce"]})
    if claims["nonce"] != nonce or (previous and previous["subject"] != claims["sub"]):
        raise ValueError("ChatGPT 身份校验失败。")
    grant = _grant(payload, client_id, claims["sub"])
    with closing(_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        current = _read(db, "grant")
        if (current and (not previous or current["client_id"] != previous["client_id"])) or (previous and not current):
            raise ValueError("ChatGPT 连接已变更，请重试。")
        _write(db, "grant", grant)


def _access(timeout):
    with closing(_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        grant = _read(db, "grant")
        if not grant:
            raise ValueError("请在模型路由中先完成 ChatGPT 套餐授权。")
        if grant["expires"] <= time.time() + 15:
            payload = _token(dict(grant_type="refresh_token", client_id=grant["client_id"],
                                  refresh_token=grant["refresh"]), timeout)
            grant = _grant(payload, grant["client_id"], grant["subject"], grant["scope"])
            _write(db, "grant", grant)
        return grant["access"]


def _model_request(path, timeout, body=None):
    from zhuangfy.llm.providers import ModelRequestError

    try:
        token = _access(timeout)
    except urllib.error.HTTPError as error:
        raise ModelRequestError("ChatGPT 授权续期失败，请重新连接。", kind="auth", status=error.code) from None
    except ValueError:
        raise ModelRequestError("请检查 ChatGPT 套餐权限或重新连接。", kind="auth") from None
    except (OSError, sqlite3.Error):
        raise ModelRequestError("暂时无法读取或续期 ChatGPT 授权。", kind="network", retryable=True) from None
    try:
        return _request(BASE_URL + path, token=token, body=body, timeout=timeout)
    except urllib.error.HTTPError as error:
        status = error.code
        code = None
        try:
            code = json.loads(error.read(8192)).get("error", {}).get("code")
        except (ValueError, AttributeError):
            pass
        if code == "subscription_sharing_usage_limit_exceeded" or status == 429:
            raise ModelRequestError("ChatGPT 套餐或应用用量已达上限，请查看 ChatGPT 设置 → 用量。",
                                    kind="quota", status=status) from None
        if status in (401, 403):
            raise ModelRequestError("ChatGPT 套餐授权不可用，请检查账号权限或重新连接。",
                                    kind="auth", status=status) from None
        raise ModelRequestError(f"ChatGPT 订阅请求失败（HTTP {status}）。",
                                status=status, retryable=status >= 500) from None
    except OSError:
        raise ModelRequestError("ChatGPT 订阅连接失败或超时。", kind="network", retryable=True) from None


def list_models(timeout):
    from zhuangfy.llm.providers import ModelRequestError

    with _model_request("/models", timeout) as response:
        payload = json.load(response)
    if not isinstance(payload, dict) or not isinstance(payload.get("models"), list):
        raise ModelRequestError("ChatGPT 返回了无法识别的模型列表。", kind="protocol")
    return list(dict.fromkeys(model["slug"] for model in payload["models"]
                              if isinstance(model, dict) and model.get("visibility") == "list"
                              and isinstance(model.get("slug"), str)))


def reply(model, messages, timeout, *, reasoning_effort: str = "", text_format: dict | None = None):
    from zhuangfy.llm.providers import ModelRequestError

    inputs = [{"role": "developer" if entry["role"] == "system" else entry["role"],
               "content": entry["content"]} for entry in messages]
    body = {"model": model, "input": inputs, "store": False, "stream": True}
    if reasoning_effort:
        if reasoning_effort not in reasoning_levels(model):
            raise ValueError("所选 ChatGPT 模型不支持这个推理等级。")
        body["reasoning"] = {"effort": reasoning_effort}
    if text_format is not None:
        body["text"] = {"format": text_format}
    pieces = []
    deadline = time.monotonic() + timeout
    try:
        with _model_request("/responses", timeout, body) as response:
            for line in response:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Responses deadline exceeded")
                if not line.startswith(b"data:"):
                    continue
                raw = line[5:].strip()
                if not raw or raw == b"[DONE]":
                    continue
                event = json.loads(raw)
                kind = event.get("type")
                if kind == "response.output_text.delta":
                    pieces.append(event["delta"])
                elif kind == "response.completed":
                    result = "".join(pieces).strip()
                    if result:
                        return result
                    break
                elif kind in {"response.failed", "response.incomplete", "error"}:
                    break
    except (OSError, ValueError, KeyError, TypeError):
        raise ModelRequestError("ChatGPT 订阅回复读取失败。", kind="protocol", retryable=True) from None
    raise ModelRequestError("ChatGPT 订阅未返回完整文本回复。", kind="protocol", retryable=True)


def desktop_selection() -> tuple[bool, str, str]:
    if not _database_path().is_file():
        return False, "", ""
    try:
        with closing(_db()) as db:
            value = _read(db, "desktop_reply") or {}
    except (OSError, ValueError, sqlite3.Error):
        return False, "", ""
    return bool(value.get("enabled")), value.get("model", ""), value.get("reasoning_effort", "")


def desktop_model():
    enabled, model, _ = desktop_selection()
    return model if enabled else ""


def save_desktop_selection(enabled, model, reasoning_effort: str = ""):
    model = model.strip()
    if reasoning_effort and reasoning_effort not in reasoning_levels(model):
        raise ValueError("所选 ChatGPT 模型不支持这个推理等级。")
    with closing(_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if enabled and (not model or not _read(db, "grant")):
            raise ValueError("请先连接 ChatGPT，再选择回复模型。")
        _write(db, "desktop_reply", {"enabled": bool(enabled), "model": model,
                                     "reasoning_effort": reasoning_effort})
