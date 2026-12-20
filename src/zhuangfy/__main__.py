"""SpringsReturn application launcher. Only the desktop command imports Qt."""
from __future__ import annotations

import argparse
import asyncio
import sys

from . import __version__


async def check():
    from types import SimpleNamespace
    from .agent_v2.planner import PlanDecision
    from .application.session import TextSession
    from .application.delivery import DeliveryReceipt

    def plan(*args, **kw):
        if kw["tool_feedback"]:
            return PlanDecision()
        return PlanDecision(action="tool", tool_name="calculator.evaluate",
                            tool_arguments={"expression": "2+2"})

    def generate(stage, *args, **kw):
        if stage != "reply" or "计算结果：4" not in kw["tool_context"]:
            raise RuntimeError("Missing calculator receipt")
        return "4"

    session = TextSession(SimpleNamespace(system_prompt="Local offline test"), "", planner=plan, invoke=generate)
    draft = await session.prepare("2+2")
    receipt = DeliveryReceipt(draft.turn_id, session.session_id, 1, 1, "accepted")
    if draft.text != "4" or not session.finish(receipt) or session.finish(receipt):
        raise RuntimeError("Unexpected delivery state")
    print(f"SpringsReturn {__version__} | offline check passed: plan -> tool -> reply -> receipt")
    return 0


async def chat():
    from .agent_v2.planner import plan_turn_v3
    from .application.session import TextSession
    from .application.delivery import DeliveryReceipt
    from .llm.providers import load_settings, load_key
    from .llm.routes import can_attempt_stage, invoke_stage
    settings = load_settings()
    key = load_key(settings.provider)
    if not can_attempt_stage("reply", settings, key):
        print("尚未配置可用的回复模型。请先在模型管理中配置。", file=sys.stderr)
        return 2
    session = TextSession(settings, key, planner=plan_turn_v3, invoke=invoke_stage)
    print("临时文字会话，使用已配置的模型。输入 /quit 退出。")
    while True:
        try:
            message = input("> ").strip()
        except EOFError:
            return 0
        if message == "/quit":
            return 0
        if not message:
            continue
        try:
            draft = await session.prepare(message)
        except Exception as exc:
            print(f"生成失败（{type(exc).__name__}）", file=sys.stderr)
            continue
        print(draft.text, flush=True)
        session.finish(DeliveryReceipt(draft.turn_id, session.session_id, 1, 1, "accepted"))


def main():
    parser = argparse.ArgumentParser(prog="springsreturn")
    parser.add_argument("--version", action="version", version=f"SpringsReturn {__version__}")
    parser.add_argument("mode", choices=("desktop", "check", "chat"), nargs="?", default="desktop")
    for flag in ("--arm-demo", "--start-services", "--start-tts"):
        parser.add_argument(flag, action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.mode == "desktop":
        from .paths import Paths
        if Paths.source_root() is None or not (Paths.current().legacy_root / "dashboard.py").is_file():
            print("This installation contains the SpringsReturn core. Use 'springsreturn chat' "
                  "or 'springsreturn check'. Desktop mode requires the desktop checkout.",
                  file=sys.stderr)
            return 2
        from .bootstrap import main as desktop
        return desktop()
    try:
        return asyncio.run(check() if args.mode == "check" else chat())
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
