"""Composition root for optional host commands. No desktop or model imports."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys

from .host import Host
from .host.plugins.catalog import Invalid, read_object
from .sdk import Outcome, Status

_PROFILES = Path(__file__).resolve().parent / "builtin_plugins/profiles"
_OPTIONS = ("empty", "demo")
_TARGET = "terminal"


def make_host(profile: str = "empty", *, config: Path | None = None,
              extensions: Path | None = None) -> Host:
    if profile not in _OPTIONS:
        raise Invalid("invalid_profile")
    settings = read_object(config if config is not None else _PROFILES / f"{profile}.json")
    return Host(settings, builtins=config is not None or profile != "empty", extensions=extensions)


async def submit_text(host: Host, text: str, session_id: str = "console") -> Outcome:
    return await host.submit(host.event(source="console", session_id=session_id,
                                       target=_TARGET, payload={"text": text}))


def display(host: Host, result: Outcome, write=print) -> None:
    text = result.text if result.status == Status.HANDLED else {
        Status.UNHANDLED: "未处理 (unhandled)", Status.DENIED: "未授权 (denied)",
        Status.BUSY: "稍后再试 (busy)", Status.CANCELLED: "已取消 (cancelled)",
        Status.FAILED: "处理失败 (failed)",
    }[result.status]
    accepted = False
    try:
        if text:
            write(text, flush=True)
            accepted = True
    finally:
        if result.ticket is not None:
            host.finish(result.ticket, target=_TARGET, accepted=accepted)


async def console(host: Host) -> int:
    while True:
        try:
            message = (await asyncio.to_thread(input, "> ")).strip()
        except EOFError:
            return 0
        if message == "/quit":
            return 0
        if not message:
            continue
        try:
            result = await submit_text(host, message)
        except ValueError:
            print("输入无效或超过事件大小限制。", file=sys.stderr)
            continue
        display(host, result)


async def self_check(host: Host, profile: str) -> int:
    """Verify outcomes, teardown and the real observer. Never rely on assert."""
    await host.start()
    try:
        ok = True
        if profile == "demo":
            ping = await submit_text(host, "/ping")
            ok = ping.status == Status.HANDLED and ping.text == "pong" and ping.ticket is None
        ordinary = await submit_text(host, "offline")
        ok = ok and ordinary.status == Status.UNHANDLED and ordinary.ticket is None
        active = {item["id"]: item for item in host.status()["plugins"] if item["state"] == "running"}
        if profile == "demo":
            ok = (ok and active.keys() == {"example.ping", "example.counter"}
                  and active["example.counter"]["count"] == 2
                  and all(not item["errors"] for item in active.values()))
        else:
            ok = ok and not active
    finally:
        await host.close()
    final = host.status()
    ok = (ok and final["state"] == "stopped" and not final["tasks"]
          and not final["queue_depth"] and not final["pending"]
          and all(item["state"] in ("stopped", "disabled") and not item["errors"]
                  for item in final["plugins"]))
    if not ok:
        print(f"host check failed ({profile})", file=sys.stderr)
        return 1
    proof = "pong, observed=2, " if profile == "demo" else ""
    print(f"host check passed ({profile}): {proof}unhandled, tasks=0")
    return 0


async def run_host(host: Host, *, serve: bool = False) -> int:
    await host.start()
    try:
        for item in host.status()["plugins"]:
            if item["state"] in ("blocked", "failed"):
                print(f'{item["id"]} ({item["source"]}): {item["reason"]}', file=sys.stderr)
        if serve:
            print("SpringsReturn host running. Ctrl+C to stop.", flush=True)
            await asyncio.Event().wait()
            return 0
        return await console(host)
    finally:
        await host.close()
        if serve:
            print("SpringsReturn host stopped.", flush=True)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog=f"springsreturn {argv[0]}")
    listing = argv[0] == "plugins"
    parser.add_argument("action", choices=["list"] if listing else ["check", "console", "serve"])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--profile", choices=_OPTIONS, default="empty")
    group.add_argument("--config", type=Path, help="Explicit JSON policy instead of a profile")
    parser.add_argument("--extensions", type=Path, help="Explicit local extension directory")
    if listing:
        parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv[1:])
    if args.action == "check" and (args.config or args.extensions):
        parser.error("host check runs packaged offline profiles only")
    try:
        host = make_host(args.profile, config=args.config, extensions=args.extensions)
        if listing:
            items = host.inspect()
            if args.json:
                print(json.dumps(items, ensure_ascii=True))
            else:
                for item in items:
                    print(item["id"], item["source"], item["state"], item["reason"])
            return 0
        if args.action == "check":
            return asyncio.run(self_check(host, args.profile))
        return asyncio.run(run_host(host, serve=args.action == "serve"))
    except Invalid as exc:
        print(f"Invalid plugin configuration: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
