"""Summarise data/decision_log.jsonl: admissions, plans, delivery choices.

Usage:
    python scripts/decision_report.py            # everything
    python scripts/decision_report.py --days 2   # last two days
    python scripts/decision_report.py --mismatch # only strict vs actual

The log is append-only JSONL written by zhuangfy.observability.decision_log.
No network, no model calls, standard library only.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]

from zhuangfy.paths import Paths  # noqa: E402

DEFAULT_PATH = Paths.current().project_data_root / "decision_log.jsonl"

REASONS = {"addressed": "@或回复", "named": "提到名字", "ambient": "在场"}
ACTIONS = {"reply": "回复", "stop": "沉默", "wait": "等待", "tool": "工具"}
DELIVERY = {"user_text": "用户要文字", "user_voice": "用户要语音",
            "mode_text": "长期文字", "mode_voice": "长期语音",
            "planner": "Planner 选语音", "planner_text": "Planner 选文字",
            "voice_unfit": "文本不适合念", "channel_disabled": "渠道无语音",
            "voice_unfit_after_cleanup": "清理后不适合念"}


def load(path: Path, days: float | None) -> list[dict]:
    if not path.is_file():
        raise SystemExit(f"没有找到 {path}。先让桥接跑一轮，或检查 storage_location.json。")
    cutoff = time.time() - days * 86400 if days else None
    rows = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        try:
            entry = json.loads(line.lstrip("\ufeff"))
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        if cutoff is not None and float(entry.get("ts", 0)) < cutoff:
            continue
        rows.append(entry)
    return rows


def stamp(entry: dict) -> str:
    return datetime.fromtimestamp(float(entry.get("ts", 0))).strftime("%m-%d %H:%M")


def main() -> int:
    parser = argparse.ArgumentParser(description="决策日志汇总")
    parser.add_argument("--path", type=Path, default=DEFAULT_PATH)
    parser.add_argument("--days", type=float, default=None)
    parser.add_argument("--mismatch", action="store_true",
                        help="只列出严格判定与实际投递不一致的记录")
    args = parser.parse_args()

    rows = load(args.path, args.days)
    if not rows:
        print("窗口内没有记录。")
        return 0

    deliveries = [row for row in rows if row.get("kind") == "delivery"]
    mismatches = [row for row in deliveries
                  if row.get("strict") and row.get("actual")
                  and row.get("strict") != row.get("actual")]

    print(f"文件: {args.path}")
    print(f"记录: {len(rows)} · 范围: {stamp(rows[0])} ~ {stamp(rows[-1])}")
    if args.mismatch:
        print(f"\n严格≠实际: {len(mismatches)} 次")
        for row in mismatches[-20:]:
            print(f"  {stamp(row)}  {row.get('scope','?')}  "
                  f"{DELIVERY.get(row.get('strict'), row.get('strict'))} -> "
                  f"{DELIVERY.get(row.get('actual'), row.get('actual'))}")
        return 0

    print("\n[群准入]")
    admitted = Counter(row.get("reason") for row in rows if row.get("kind") == "group_admission")
    for reason, count in admitted.most_common():
        print(f"  {REASONS.get(reason, reason)}: {count}")

    gates = [row for row in rows if row.get("kind") == "group_gate"]
    if gates:
        passed = sum(1 for row in gates if row.get("admitted"))
        scores = [float(row.get("score", 0)) for row in gates]
        thresholds = [float(row.get("threshold", 0)) for row in gates]
        print(f"\n[群门槛] 放行 {passed} / 静默 {len(gates) - passed}"
              f" · 平均分 {sum(scores) / len(scores):.2f}"
              f" · 平均阈值 {sum(thresholds) / len(thresholds):.2f}")

    plans = [row for row in rows if row.get("kind") == "plan"]
    if plans:
        actions = Counter(row.get("action") for row in plans)
        groups = sum(1 for row in plans if row.get("group"))
        print(f"\n[规划] 共 {len(plans)} 次（群聊 {groups}）")
        for action, count in actions.most_common():
            print(f"  {ACTIONS.get(action, action)}: {count}")

    if deliveries:
        voice = sum(1 for row in deliveries if row.get("voice"))
        print(f"\n[投递] 语音 {voice} / 文字 {len(deliveries) - voice}"
              f" · 严格≠实际 {len(mismatches)}")
        reasons = Counter(row.get("actual") for row in deliveries)
        for reason, count in reasons.most_common():
            print(f"  {DELIVERY.get(reason, reason)}: {count}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
