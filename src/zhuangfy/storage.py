"""Opt-in storage relocation after the desktop and its worker have stopped."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

from .paths import Paths

POINTER_FILE = "storage_location.json"


def validate_target(project_root: Path, target: Path) -> tuple[Path, Path]:
    project = project_root.resolve()
    source = Paths(project, {}).project_data_root.resolve()
    if target.is_symlink() or target.is_junction():
        raise ValueError("请选择普通空文件夹。")
    target = target.expanduser().resolve()
    if any(target.is_relative_to(folder) or folder.is_relative_to(target)
           for folder in (project, source)) or not target.parent.is_dir():
        raise ValueError("请在程序与当前数据目录外选择空文件夹。")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ValueError("目标文件夹必须为空。")
    return source, target


def _inventory(root: Path):
    result = {}
    for file in root.rglob("*"):
        if file.is_symlink() or file.is_junction():
            raise ValueError("数据目录包含链接，未更改存储位置。")
        if file.is_file():
            with file.open("rb") as stream:
                result[file.relative_to(root)] = hashlib.file_digest(stream, "sha256").digest()
    return result


def migrate(project_root: Path, target: Path) -> Path:
    """Verify a closed snapshot before switching the pointer. Keep all originals."""
    source, target = validate_target(project_root, target)
    if (source / "direct/desktop.lock").exists():
        raise ValueError("请先退出 SpringsReturn。")
    previous = _inventory(source)
    target.mkdir(exist_ok=True)
    destination = target / "data"
    # copytree never replaces an existing data directory.
    shutil.copytree(source, destination, symlinks=True)
    if _inventory(destination) != previous or _inventory(source) != previous:
        raise OSError("复制校验失败，原数据位置保持不变。")
    pointer = project_root / POINTER_FILE
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=project_root,
                                     prefix=POINTER_FILE, delete=False) as pending:
        json.dump({"version": 2, "path": str(target)}, pending, ensure_ascii=False, indent=2)
    try:
        os.replace(pending.name, pointer)
    finally:
        Path(pending.name).unlink(missing_ok=True)
    return target
