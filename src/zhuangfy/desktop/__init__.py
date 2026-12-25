"""Standalone desktop launcher. No Qt, provider or audio imports until main()."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import tempfile


def main(argv=None):
    parser = argparse.ArgumentParser(prog="springsreturn", description="SpringsReturn 桌面控制台",
                                     epilog="命令行入口  check / chat / host / plugins")
    parser.add_argument("--data-dir", type=Path, help="独立配置和记录目录，不继承原账号")
    parser.add_argument("--smoke-test", action="store_true",
                        help="用临时空配置启动、检查和关闭窗口，不连接模型、QQ 或音频")
    args = parser.parse_args(argv)
    os.environ["ZHUANGFY_DIRECT_CHAT"] = "1"
    if args.smoke_test:
        with tempfile.TemporaryDirectory(prefix="springsreturn-check-") as directory:
            os.environ["ZHUANGFY_DATA_DIR"] = directory
            os.environ["LOCALAPPDATA"] = directory
            os.environ["ZHUANGFY_TEST_ISOLATION"] = "1"
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            return _launch(True)
    if args.data_dir:
        os.environ["ZHUANGFY_DATA_DIR"] = str(args.data_dir.expanduser().resolve())
    return _launch(False)


def _launch(check: bool):
    from PySide6.QtCore import QLockFile, QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox

    from ..application.direct import OwnerLink
    from ..core.transcript import Transcript, direct_root
    from .window import ChatWindow

    qt = QApplication([sys.argv[0]])
    qt.setApplicationName("SpringsReturn")
    qt.setStyle("Fusion")
    from PySide6.QtGui import QFont, QFontDatabase
    for name in ("msyh.ttc", "msyhbd.ttc"):
        path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / name
        if path.is_file():
            QFontDatabase.addApplicationFont(str(path))
    qt.setFont(QFont("Microsoft YaHei UI", 10))
    try:
        folder = direct_root()
        folder.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(folder / "desktop.lock"))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            if not check:
                QMessageBox.information(None, "SpringsReturn", "这个资料目录的 SpringsReturn 已经打开，或目录无法写入。")
            return 2
        owner = OwnerLink.load(folder / "owner_link.json")
        window = ChatWindow(Transcript(folder / "transcript.sqlite3"), owner)
    except Exception as exc:
        if check:
            raise
        QMessageBox.critical(None, "SpringsReturn",
                             f"无法打开 SpringsReturn（{type(exc).__name__}）。请检查配置与本机绑定文件。")
        return 2

    # A hidden window exiting from the tray may not trigger lastWindowClosed.
    if window.console.tray:
        qt.setQuitOnLastWindowClosed(False)
    window.closed.connect(qt.quit)
    verified = False
    if check:
        from ..application.adapters import OPTIONAL

        def verify_pages():
            nonlocal verified
            try:
                for key in window.console.nav:
                    window.navigate(key)
                    if window.console.current != key:
                        raise RuntimeError("cannot open " + key)
                verified = (window.started and len(window.console.pages) == 11
                            and set(window.worker.app.available) == {"direct.chat", *OPTIONAL}
                            and window.qq == "off" and not window.voice and not window.worker.qq)
            finally:
                window.request_exit()

        window.worker.ready.connect(lambda ok: QTimer.singleShot(0, window, verify_pages))
        QTimer.singleShot(12000, window, window.request_exit)
    window.show()
    window.start()
    result = qt.exec()
    window.shutdown()
    relocation = getattr(window, "relocate", None)
    if relocation and not check and not window.worker.isRunning():
        from ..paths import Paths
        from ..storage import migrate
        lock.unlock()
        try:
            migrate(Paths.current().project_root, relocation)
        except (OSError, ValueError):
            QMessageBox.warning(None, "保存位置", "迁移失败。原位置仍然有效，请检查目标文件夹和可用空间。")
            return 1
        QMessageBox.information(None, "保存位置", "新位置已校验，下次打开时使用。原数据仍保留。")
    else:
        lock.unlock()
    if check:
        if not verified or window.worker.isRunning():
            return 1
        print(f"SpringsReturn desktop | offline launch, 11 pages, {1 + len(OPTIONAL)} default plugins and shutdown passed")
    return result
