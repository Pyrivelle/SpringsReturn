"""One desktop entry point. Headless commands never import Qt."""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import tempfile

from . import APP_NAME, __version__


async def terminal(check_only: bool) -> int:
    from .application.direct import DirectRuntime
    from .core.transcript import Transcript
    from .persona.packs import ZHUANG_FANGYI_V1
    from .sdk import Status

    with tempfile.TemporaryDirectory(prefix="springsreturn-cli-") as folder:
        store = Transcript(Path(folder) / "session.sqlite3")
        from .application.adapters import OPTIONAL
        store.save_options(disabled_adapters=list(OPTIONAL))
        runtime = DirectRuntime(store)
        await runtime.start()
        try:
            if check_only:
                if runtime.available != {"direct.chat"} or not ZHUANG_FANGYI_V1.prompt().strip():
                    return 1
                print(f"{APP_NAME} {__version__} | offline check passed: host, direct.chat, character card")
                return 0

            async def show(draft):
                print(draft.answer, flush=True)
                return True

            print("临时文字会话，输入 /quit 退出。")
            while True:
                try:
                    text = (await asyncio.to_thread(input, "> ")).strip()
                except EOFError:
                    return 0
                if text == "/quit":
                    return 0
                if text and await runtime.desktop(runtime.primary, text, show) != Status.HANDLED:
                    print("回复失败，请检查模型配置。", file=sys.stderr)
        finally:
            await runtime.close()


def main():
    args = sys.argv[1:]
    if args[:1] in (["host"], ["plugins"]):
        from .host_cli import main as host_main
        return host_main(args)
    if args == ["--version"]:
        print(f"{APP_NAME} {__version__}")
        return 0
    if args[:1] in (["check"], ["chat"]):
        if len(args) != 1:
            return 2
        try:
            return asyncio.run(terminal(args[0] == "check"))
        except KeyboardInterrupt:
            return 130
    from .desktop import main as desktop
    return desktop(args[1:] if args[:1] in (["desktop"], ["direct"]) else args)


if __name__ == "__main__":
    raise SystemExit(main())
