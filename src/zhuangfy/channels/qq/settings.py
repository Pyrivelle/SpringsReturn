"""Configuration writes stay inside the active profile. Never copy linked credentials."""
from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from ...paths import Paths
from .onebot import QqSettings


def parse_ids(text: str) -> list[int]:
    ids = []
    for part in re.split(r"[,，、;；\s]+", text.strip()):
        if not part:
            continue
        if not re.fullmatch(r"[1-9][0-9]{0,18}", part):
            raise ValueError("白名单只能包含号码，请用逗号分隔。")
        ids.append(int(part))
    return sorted(set(ids))


def _save(path: Path, data: str):
    with NamedTemporaryFile(dir=path.parent, prefix=".env.", mode="w", encoding="utf-8",
                            delete=False) as writer:
        temp = Path(writer.name)
        writer.write(data)
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def save_config(values: dict, token: str, *, owner: int | None, paths: Paths | None = None):
    paths = paths or Paths.current()
    cfg = QqSettings.from_dict(values)
    if owner and owner not in cfg.allowed_private_ids and not cfg.allow_all_private:
        raise ValueError("主人会话已绑定，请将主人账号保留在私聊白名单。")
    if token and (len(token) > 2048 or any(c.isspace() or not c.isprintable() for c in token)):
        raise ValueError("OneBot Token 格式不正确。")
    paths.data_root.mkdir(parents=True, exist_ok=True)
    settings = paths.config_file("qq_settings.json")
    secrets = paths.config_file(".env.local")
    try:
        previous = QqSettings.load(paths.settings_source(settings)).ws_url
    except (ValueError, TypeError, OSError):
        previous = ""
    if token or previous != cfg.ws_url:
        lines = secrets.read_text(encoding="utf-8-sig").splitlines() if secrets.is_file() else []
        # An inherited or previously saved token cannot be sent to a different port.
        keep = [line for line in lines if line.partition("=")[0].strip() not in
                {"SNOWLUMA_ACCESS_TOKEN", "SNOWLUMA_ACCESS_TOKEN_TARGET"}]
        keep.extend(("SNOWLUMA_ACCESS_TOKEN=" + token, "SNOWLUMA_ACCESS_TOKEN_TARGET=" + cfg.ws_url))
        _save(secrets, "\n".join(keep) + "\n")
    # Only persist validated schema fields. Keep tokens out of the JSON file.
    public = asdict(cfg)
    for key in ("allowed_private_ids", "allowed_group_ids"):
        public[key] = sorted(public[key])
    for key in ("group_participation", "group_context_messages", "group_features"):
        public[key] = {str(group): value for group, value in public[key]}
    _save(settings, json.dumps(public, ensure_ascii=False, indent=2) + "\n")
    return cfg
