"""Start the local Memory Service when Dashboard is launched directly."""

from __future__ import annotations

import json
import os
import subprocess

from zhuangfy.paths import Paths


def _local_key(path, name: str) -> str:
    for line in reversed(path.read_text(encoding="utf-8-sig").splitlines()):
        key, separator, value = line.partition("=")
        if separator and key.strip() == name:
            return value.strip().strip('"').strip("'")
    raise ValueError(f"本地记忆配置缺少 {name}")


def ensure_memory_startup() -> str:
    """Return a UI-safe status; the launch script handles service credentials."""
    paths = Paths.current()
    runtime = paths.project_data_root / "memory_runtime.json"
    try:
        linked = None
        if not runtime.is_file():
            linked = paths.linked_directory("memory_service")
            if not linked or not paths.linked_settings:
                return ""
            runtime = linked / "memory_runtime.json"
        settings = json.loads(runtime.read_text(encoding="utf-8"))
        if not settings.get("enabled"):
            return ""
        # The normal Windows launcher has already initialized both the service
        # and the Dashboard's client identity. Direct pythonw launches have not.
        if os.environ.get("ZHUANGFY_MEMORY_ADMIN_UI") == "1":
            return ""
        env_file = (paths.linked_settings if linked else paths.data_root) / ".env.local"
        client_token = _local_key(env_file, "ZHUANGFY_MEMORY_TOKEN")
        admin_token = _local_key(env_file, "ZHUANGFY_MEMORY_ADMIN_TOKEN")
        if linked:
            # Attach only to the existing service. Never open its SQLite files,
            # launch a second worker, or forward its tokens to a different URL.
            from zhuangfy.memory.client import MemoryClient
            url = "http://127.0.0.1:8769"
            MemoryClient(url=url, token=client_token)
            MemoryClient(url=url, token=admin_token)
            os.environ["ZHUANGFY_MEMORY_URL"] = url
        else:
            script = paths.project_root / "scripts" / "windows" / "start-memory-enabled.ps1"
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", str(script), "-ServiceOnly"],
                cwd=paths.project_root, capture_output=True, timeout=55,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=False,
            )
            if result.returncode:
                return "记忆服务启动失败；请检查 data/memory-service.err.log 与启动脚本配置。"
        os.environ.update({
            "ZHUANGFY_MEMORY_TOKEN": client_token,
            "ZHUANGFY_MEMORY_ADMIN_TOKEN": admin_token,
            "ZHUANGFY_MEMORY_ADMIN_UI": "1",
            "ZHUANGFY_MEMORY_QQ": "1" if settings.get("qq_enabled") else "0",
            "ZHUANGFY_MEMORY_DESKTOP": "1" if settings.get("desktop_enabled") else "0",
            "ZHUANGFY_MEMORY_DESKTOP_USER_ID": str(settings.get("desktop_user_id", "")),
        })
        if not linked:
            os.environ["ZHUANGFY_MEMORY_DIR"] = str(paths.project_data_root / "memory_core")
        if paths.storage_root:
            os.environ["ZHUANGFY_DATA_DIR"] = str(paths.storage_root / "legacy")
        return ""
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return "记忆服务初始化失败；请检查本地配置与 data/memory-service.err.log。"
