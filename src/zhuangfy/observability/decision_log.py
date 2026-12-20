"""Durable, bounded JSONL for participation and delivery decisions.

Why not `activity_log`: the console deque holds ~2000 events in memory and the
chat journal persists only a fixed allow-list of phases. Experiment data has to
survive restarts and be greppable, so it goes to a plain append-only file.

Records are small (one JSON object per line), capped in length, rotated at a
few megabytes, and never raise into the caller: a logging failure must not stop
a reply.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from zhuangfy.paths import Paths

MAX_BYTES = 2_000_000
MAX_LINE = 4000
TEST_PROCESS = (os.environ.get("ZHUANGFY_TEST_ISOLATION") == "1"
                or "pytest" in sys.modules
                or any(name == "unittest" or name.startswith("unittest.")
                       for name in sys.modules))


def default_path() -> Path:
    return Paths.current().project_data_root / "decision_log.jsonl"


def append_to(path: Path, kind: str, **fields) -> None:
    """Append one decision record. Callers may pass a path for tests."""
    try:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > MAX_BYTES:
            os.replace(path, path.with_suffix(".jsonl.1"))
        entry = {"ts": round(time.time(), 3), "kind": str(kind)[:40]}
        entry.update({key: value for key, value in fields.items()
                      if value is not None and key != "ts"})
        line = json.dumps(entry, ensure_ascii=False)[:MAX_LINE]
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except (OSError, TypeError, ValueError):
        # Observation must never break a turn.
        return


def record(kind: str, **fields) -> None:
    """Production entry point: writes to the project data directory.

    Test processes are skipped so a test run cannot pollute the real sample;
    tests exercise `append_to` with a temporary path instead.
    """
    if TEST_PROCESS:
        return
    append_to(default_path(), kind, **fields)
