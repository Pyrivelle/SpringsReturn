"""Loopback-only authenticated memory HTTP service (M4).

Start: python -m spring_memory.http_server
A sole server process owns Qdrant Local. No network listener starts on import.
API tokens and optional cloud Curator settings are supplied only via env vars.

Security: the client token authenticates a trusted *channel adapter*, not an
arbitrary QQ user. The server resolves external identity against administrator-
approved mappings. Do not expose this HTTP listener outside localhost.
"""

from __future__ import annotations

import hmac
import hashlib
import json
import logging
import os
import threading
from uuid import uuid4
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from .coordinator import MemoryCore
from .llm_provider import configured_curator
from .vector import FastEmbedProvider
from .http_embedding import HttpEmbeddingProvider

MAX_REQUEST_BYTES = 18_000
ROUTES = {'/v1/onboard-qq': ('onboard_qq', None),
 '/v1/onboard-qq-group-member': ('onboard_qq_group_member', None),
 '/v1/receive': ('receive', None),
 '/v1/task-state': ('task_state', None),
 '/v1/identity/resolve': ('resolve_identity', None),
 '/v1/task-recall': ('task_recall', None),
 '/v1/task-origin': ('task_origin', None),
 '/v1/recall': ('recall', None),
 '/v1/complete-reply': ('complete_reply', None),
 '/v1/erase-self': ('erase_self', None),
 '/v1/self-profile/snapshot': ('self_profile_snapshot', None),
 '/v1/admin/self-profile/get': ('admin_self_profile_get', None),
 '/v1/admin/self-profile/set': ('admin_self_profile_set', None),
 '/v1/admin/create-person': ('admin_create_person', None),
 '/v1/admin/rename-person': ('admin_rename_person', None),
 '/v1/admin/link': ('admin_link', None),
 '/v1/admin/consent': ('admin_consent', None),
 '/v1/admin/evidence': ('admin_evidence', None),
 '/v1/admin/correct': ('admin_correct', None),
 '/v1/admin/forget-memory': ('admin_forget_memory', None),
 '/v1/admin/forget-person': ('admin_forget_person', None),
 '/v1/admin/task-event-review': ('admin_task_event_review', None),
 '/v1/admin/task-event-correct': ('admin_task_event_correct', None),
 '/v1/admin/bind-goal-origin': ('admin_bind_goal_origin', None),
 '/v1/admin/link-episodes': ('admin_link_episodes', None),
 '/v1/admin/list-jobs': ('admin_list_jobs', None),
 '/v1/admin/job-details': ('admin_job_details', None),
 '/v1/admin/retry-job': ('admin_retry_job', None),
 '/v1/admin/list-people': ('list_people', 'people'),
 '/v1/admin/list-memories': ('list_memories', 'memories'),
 '/v1/admin/sync-index': ('project', None),
 '/v1/admin/reflect-one': ('reflect_one', None),
 '/v2/query': ('query', None),
 '/v2/source': ('source', None),
 '/v2/admin/retry-index': ('retry_index', None)}



def _token(name: str) -> str:
    value = os.environ.get(name, "")
    if len(value) < 32 or value != value.strip():
        raise RuntimeError(f"Set {name} to a unique random token of at least 32 characters")
    return value


def build_handler(core: MemoryCore, *, client_token: str, admin_token: str, extensions=None, adapter_principals=None):
    for token, principal in (adapter_principals or {}).items():
        if (len(token)<32 or token in {client_token,admin_token} or
                not isinstance(principal,dict) or set(principal)!={'app_id','agent_id','identity','permissions'} or
                not all(isinstance(principal[k],str) and 1<=len(principal[k])<=128 for k in ('app_id','agent_id')) or
                not isinstance(principal['permissions'],list) or
                not set(principal['permissions'])<= {'read','record','update','manage'} or
                'read' not in principal['permissions']):
            raise ValueError('Invalid Adapter principal')
        core._person(principal['identity'])
    from .adapter_api import AdapterAPI, AdapterConflict
    adapter = AdapterAPI(core) if adapter_principals else None
    routes = dict(ROUTES)
    routes.update(extensions or {})
    if (len(client_token) < 32 or len(admin_token) < 32
            or hmac.compare_digest(client_token, admin_token)):
        raise ValueError("Client and admin tokens must be distinct strong secrets")

    class Handler(BaseHTTPRequestHandler):
        server_version = "ZhuangFYMemory/0.1"
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args) -> None:
            # Don't log full paths, headers, body or private memories.
            return

        def _send(self, code: int, data: dict) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            if code >= 400 and self.path.startswith('/v3/adapter/'):
                self.close_connection = True
                self.send_header("Connection", "close")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            try:
                self.end_headers()
                self.wfile.write(raw)
            except OSError:
                # A disconnected caller does not roll back a committed mutation.
                # Do not try to send a second (503) response on the same socket.
                self.close_connection = True
                logging.getLogger(__name__).info('Memory response disconnected status=%s', code)

        def do_GET(self) -> None:
            self._send(404, {"error": "Not found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if path.startswith("/v3/adapter/"):
                allowed = {"record_events", "get_context", "search_memory", "read_evidence", "update_memory", "update_status", "sync_status", "manage_knowledge"}
                operation = path.removeprefix("/v3/adapter/")
                trace_id=uuid4().hex
                def failure(status,code,retryable,error=None):
                    # Log classification only, never request bodies, tokens or exception text.
                    logging.getLogger(__name__).warning('Memory adapter trace=%s operation=%s status=%s code=%s exception=%s sqlite=%s',
                        trace_id,operation if operation in allowed else 'unknown',status,code,type(error).__name__ if error else 'none',
                        getattr(error,'sqlite_errorname','none'))
                    self._send(status,dict(error=code,code=code,retryable=retryable,trace_id=trace_id))
                authorization = self.headers.get("Authorization", "")
                principal = None
                for token, candidate in (adapter_principals or {}).items():
                    if hmac.compare_digest(authorization, "Bearer " + token):
                        principal = candidate
                if principal is None:
                    failure(401,'AUTHENTICATION_FAILED',False)
                    return
                try:
                    person_id = core._person(principal['identity'])
                except PermissionError:
                    failure(403,'IDENTITY_UNVERIFIED',False)
                    return
                scope_id = hashlib.sha256(json.dumps([principal['app_id'], principal['agent_id'], person_id],
                    separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()
                if not hmac.compare_digest(self.headers.get('X-Memory-Scope', ''), scope_id):
                    failure(403,'SCOPE_MISMATCH',False)
                    return
                if operation not in allowed:
                    self._send(404, {"error": "Not found"})
                    return
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 2 <= size <= 512000:
                        raise ValueError("Invalid batch size")
                    payload = json.loads(self.rfile.read(size))
                    if not isinstance(payload, dict):
                        raise ValueError("JSON object required")
                    result = getattr(adapter, operation)(principal, **payload)
                    self._send(200, {"result": result})
                except PermissionError as error:
                    failure(403,'ACCESS_DENIED',False,error)
                except AdapterConflict as error:
                    failure(409,'WRITE_CONFLICT',False,error)
                except (ValueError, TypeError, KeyError) as error:
                    failure(400,'INVALID_REQUEST',False,error)
                except Exception as error:
                    import sqlite3
                    transient=isinstance(error,sqlite3.OperationalError) and getattr(error,'sqlite_errorname','') in {
                        'SQLITE_BUSY','SQLITE_LOCKED','SQLITE_BUSY_SNAPSHOT','SQLITE_BUSY_TIMEOUT'}
                    failure(503,'DATABASE_BUSY' if transient else 'SERVICE_ERROR',True,error)
                return
            route = routes.get(path)
            role = ("admin" if "/admin/" in path else "client") if route else None
            if not role:
                self._send(404, {"error": "Not found"})
                return
            authorization = self.headers.get("Authorization", "")
            required = admin_token if role == "admin" else client_token
            if not hmac.compare_digest(authorization, "Bearer " + required):
                self._send(401, {"error": "Unauthorized"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if size < 2 or size > MAX_REQUEST_BYTES:
                    raise ValueError("Invalid request length")
                payload = json.loads(self.rfile.read(size))
                if not isinstance(payload, dict):
                    raise ValueError("JSON object required")
                method, envelope = route
                result = getattr(core, method)(**payload)
                if envelope:
                    result = {envelope: result}
                self._send(200, {"result": result})
            except PermissionError:
                self._send(403, {"error": "Access denied or consent required"})
            except (ValueError, TypeError, KeyError):
                self._send(400, {"error": "Invalid request"})
            except Exception:
                # Never reflect exception messages containing model data,
                # account identifiers, secrets or file paths to clients.
                self._send(503, {"error": "Memory service temporarily unavailable"})

    Handler.adapter_api = adapter
    return Handler


def serve(core: MemoryCore, *, host: str = "127.0.0.1", port: int = 8769,
          client_token: str, admin_token: str, extensions=None, adapter_principals=None) -> ThreadingHTTPServer:
    if host != "127.0.0.1":
        raise ValueError("Memory service must bind only to IPv4 loopback")
    if not 1024 <= port <= 65535:
        raise ValueError("Port must be in 1024..65535")
    return ThreadingHTTPServer(
        (host, port),
        build_handler(core, client_token=client_token, admin_token=admin_token, extensions=extensions, adapter_principals=adapter_principals),
    )


def main(*, core_factory=MemoryCore, default_root=None, extensions=None) -> None:
    principal_file = os.environ.get("MEMORY_ADAPTER_PRINCIPALS_FILE")
    adapter_principals = json.loads(Path(principal_file).read_text(encoding="utf-8")) if principal_file else None
    client_token = _token("ZHUANGFY_MEMORY_TOKEN")
    admin_token = _token("ZHUANGFY_MEMORY_ADMIN_TOKEN")
    root = Path(os.environ.get("ZHUANGFY_MEMORY_DIR", "")).expanduser() if os.environ.get(
        "ZHUANGFY_MEMORY_DIR") else Path(default_root) if default_root is not None else Path.home() / ".spring-memory"
    port = int(os.environ.get("ZHUANGFY_MEMORY_PORT", "8769"))
    embedding = (HttpEmbeddingProvider(os.environ["MEMORY_EMBEDDING_URL"],
        model_id=os.environ["MEMORY_EMBEDDING_MODEL"],
        dimension=int(os.environ.get("MEMORY_EMBEDDING_DIMENSION", "512")),
        revision=os.environ.get("MEMORY_EMBEDDING_REVISION", "1"),
        query_prefix=os.environ.get("MEMORY_EMBEDDING_QUERY_PREFIX", ""))
        if os.environ.get("MEMORY_EMBEDDING_URL") else FastEmbedProvider(cache_dir=root / "embedding_cache"))
    auto_capture = os.environ.get("ZHUANGFY_MEMORY_QQ_AUTO_TIMELINE", "1")
    if auto_capture not in {"0", "1"}:
        raise ValueError("ZHUANGFY_MEMORY_QQ_AUTO_TIMELINE must be 0 or 1")
    core = core_factory(root, embedding=embedding, curator_model=configured_curator(),
                      auto_qq_timeline=(auto_capture == "1"),
                      agent_id=os.environ.get("MEMORY_AGENT_ID", "zhuangfy-main"))
    stop_worker = threading.Event()

    def background() -> None:
        while not stop_worker.wait(8):
            try:
                if core.curator is not None:
                    core.schedule_due_reflections()
                    core.reflect_one()
                else:
                    core.project()
            except Exception:
                # Never print model payloads, tokens or private dialogue.
                print("Memory background job failed (see local administrator checks)")

    worker = threading.Thread(target=background, name="zhuangfy-memory-worker", daemon=True)
    try:
        # Explicitly sync only after starting on a single owner process.
        core.project()
        server = serve(core, port=port, client_token=client_token, admin_token=admin_token, extensions=extensions, adapter_principals=adapter_principals)
        worker.start()
        print(f"Memory Service listening only on 127.0.0.1:{port}")
        try:
            server.serve_forever(poll_interval=0.5)
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
    finally:
        stop_worker.set()
        if worker.is_alive():
            worker.join(timeout=5)
        core.close()


if __name__ == "__main__":
    main()
