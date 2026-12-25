"""Own the asyncio runtime for exactly the lifetime of the desktop window."""
from __future__ import annotations

import asyncio
from concurrent.futures import Future
from PySide6.QtCore import QThread, Signal

from ..application.direct import DirectRuntime, Draft, OwnerLink
from ..application.adapters import SNOWLUMA
from ..core.transcript import Transcript
from ..sdk import Denied, Status


class ChatWorker(QThread):
    ready = Signal(bool)
    changed = Signal(str)
    present = Signal(object, object)
    problem = Signal(str)
    bridge = Signal(str)
    completed = Signal(str, str)
    reloaded = Signal(str, str)

    def __init__(self, store: Transcript, owner: OwnerLink | None, parent=None):
        super().__init__(parent)
        self.app = DirectRuntime(store, owner, self.changed.emit)
        self.loop = None
        self.done = None
        self.qq = None
        self.update_task = None
        self.want_qq = False
        self.jobs: dict[str, asyncio.Task] = {}

    def run(self):
        try:
            asyncio.run(self._serve())
        except Exception:
            self.ready.emit(False)
            self.problem.emit("无法启动直聊插件，请检查本地配置或安装。")

    async def _serve(self):
        self.loop = asyncio.get_running_loop()
        self.done = asyncio.Event()
        await self.app.start()
        try:
            self.ready.emit(True)
            if not self.isInterruptionRequested():
                await self.done.wait()
        finally:
            self.loop = None
            tasks = list(self.jobs.values())
            if self.qq:
                tasks.append(self.qq)
            if self.update_task:
                tasks.append(self.update_task)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.app.close()

    def _schedule(self, fn, *args):
        loop = self.loop
        if loop and not self.isInterruptionRequested():
            try:
                loop.call_soon_threadsafe(fn, *args)
                return True
            except RuntimeError:
                pass
        return False

    def shutdown(self):
        self.requestInterruption()
        loop = self.loop
        if loop and self.done:
            try:
                loop.call_soon_threadsafe(self.done.set)
            except RuntimeError:
                pass

    def submit(self, room: str, text: str, image: bytes | None, voice: bool, share=False) -> bool:
        return self._schedule(self._start_chat, room, text, image, voice, share)

    def adapter(self, plugin: str, capability: str, request: object) -> Future:
        loop = self.loop
        if loop and not self.isInterruptionRequested() and plugin in self.app.available:
            coroutine = self.app.host.run_adapter(plugin, capability, request)
            try:
                return asyncio.run_coroutine_threadsafe(coroutine, loop)
            except RuntimeError:
                coroutine.close()
        denied = Future()
        denied.set_exception(Denied())
        return denied

    def _start_chat(self, room, text, image, voice, share):
        if room in self.jobs:
            self.problem.emit("当前对话正在生成回复")
            return
        def done(task):
            if self.jobs.get(room) is task:  # cancelled before entering the coroutine
                self.jobs.pop(room)
                self.completed.emit(room, Status.CANCELLED.value)

        task = asyncio.create_task(self._send(room, text, image, voice, share))
        self.jobs[room] = task
        task.add_done_callback(done)

    def cancel(self, room):
        def stop():
            if task := self.jobs.get(room):
                task.cancel()
        self._schedule(stop)

    async def _present(self, draft: Draft) -> bool:
        receipt = Future()
        self.present.emit(draft, receipt)
        return await asyncio.wait_for(asyncio.wrap_future(receipt), timeout=20)

    async def _send(self, room, text, image, voice, share):
        result = Status.FAILED
        callback = self.app.copy_to_owner if share and room == self.app.primary else None
        presented = None

        async def present(draft):
            nonlocal presented
            presented = draft
            return await self._present(draft)

        try:
            result = await self.app.desktop(room, text, present, voice=voice, image=image)
            if result == Status.DENIED:
                self.problem.emit("会话已删除或消息过长")
            elif result == Status.FAILED:
                self.problem.emit("图片回复未完成，请查看消息下方的提示或「运行监控 → 模型」。"
                                  if image else "生成失败，请检查模型、密钥和服务连接，可在消息下重试。")
            elif share and result == Status.HANDLED:
                try:
                    if not callback or callback is not self.app.copy_to_owner:
                        self.problem.emit("QQ 连接已变化，本轮只保存在桌面")
                    elif not await callback(presented.turn):
                        self.problem.emit("本轮桌面回复已保存，QQ 未确认副本")
                except ValueError:
                    self.problem.emit("本轮文字过长，已保留桌面记录，未发送 QQ 副本")
                except Exception:
                    self.problem.emit("QQ 发送结果未确认，请先在手机核对")
        except asyncio.CancelledError:
            result = Status.CANCELLED
        except Exception:
            self.problem.emit("发送失败，请检查本地模型和数据目录")
        finally:
            self.jobs.pop(room, None)
            self.completed.emit(room, result.value)

    def connect_qq(self, enabled: bool):
        self._schedule(self._toggle, enabled)

    def reload_plugin(self, plugin: str):
        def start():
            if self.update_task and not self.update_task.done():
                self.reloaded.emit(plugin, "busy")
                return
            self.update_task = asyncio.create_task(self._reload(plugin))
        return self._schedule(start)

    async def _reload(self, plugin):
        resume = False
        result = "load_failed"
        try:
            if plugin == SNOWLUMA and self.qq and not self.qq.done():
                if not self.app.bridge_can_pause():
                    result = "busy"
                    return
                resume = True
                self.qq.cancel()
                await asyncio.gather(self.qq, return_exceptions=True)
            result = await self.app.reload_plugin(plugin)
        except Exception:
            result = "load_failed"
        finally:
            if not self.isInterruptionRequested():
                if resume and self.want_qq:
                    self.qq = asyncio.create_task(self._bridge())
                self.reloaded.emit(plugin, result)

    def _toggle(self, enabled):
        self.want_qq = enabled
        if self.qq and not self.qq.done():
            if not enabled:
                self.qq.cancel()
        elif enabled:
            self.qq = asyncio.create_task(self._bridge())

    async def _bridge(self):
        try:
            await self.app.bridge(self.bridge.emit, self.problem.emit)
        except (Denied, ImportError):
            self.problem.emit("请安装直聊依赖以连接 SnowLuma")
        except Exception:
            self.problem.emit("QQ 插件启动失败，请检查服务配置")
        finally:
            self.bridge.emit("off")
