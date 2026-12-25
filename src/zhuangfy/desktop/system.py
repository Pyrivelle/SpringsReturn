"""Window size, optional tray access and explicit data location control."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QObject, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QLineEdit, QMenu, QMessageBox, QSystemTrayIcon

from ..paths import Paths
from ..storage import validate_target
from ..ui.window_preferences import PRESETS, WindowPreferences
from .panels import action, actions, card, hint, page
from .preferences import combo
from .widgets import layout


def setup_tray(console):
    if os.environ.get("ZHUANGFY_TEST_ISOLATION") == "1" or not QSystemTrayIcon.isSystemTrayAvailable():
        return None
    window = console.window
    tray = QSystemTrayIcon(window.windowIcon(), window)
    tray.setToolTip("SpringsReturn")
    menu = QMenu(window)

    def show(key=""):
        if window.closing:
            return
        if key:
            console.open(key)
        if window.isMinimized():
            window.showNormal()
        window.show()
        window.raise_()
        window.activateWindow()

    for name, target in (("打开控制台", "overview"), ("聊天", "chat"), ("语音交互", "voice"),
                         ("平台连接", "platform"), ("运行监控", "monitor")):
        menu.addAction(name, lambda checked=False, k=target: show(k))
    menu.addSeparator()
    menu.addAction("退出 SpringsReturn", window.request_exit)
    tray.activated.connect(lambda why: show() if why in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick) else None)
    tray.setContextMenu(menu)
    tray.show()
    return tray


class SystemPage(QObject):
    def __init__(self, console):
        super().__init__(console)
        self.console = console
        self.win = console.window
        self.view, column = page("系统设置", "设置窗口大小、托盘与本机数据的保存位置。")
        close_hint = ("点击右上角 × 会收起到托盘，QQ 桥接和语音监听继续运行。点击托盘图标可恢复窗口。"
                      if self.console.tray else "当前系统托盘不可用，关闭窗口会退出程序。")
        block, body = card("窗口与退出", close_hint + "选择「退出 SpringsReturn」会停止本机桥接与监听。")
        self.preset = combo([("当前窗口大小", None)] +
                            [(f"{w} × {h}", (w, h)) for w, h in PRESETS], None)
        self.dimensions = hint("")
        actions(body, self.preset, action("应用并保存", self.apply, primary=True), self.dimensions)
        self.tray_button = action("收起到托盘", self.win.minimize_to_tray)
        self.tray_button.setEnabled(self.console.tray is not None)
        actions(body, self.tray_button, action("退出 SpringsReturn", self.win.request_exit))
        column.addWidget(block)
        self.paths = Paths.current()
        block, body = card("文件保存", "更换位置时会在退出后复制并校验本机配置和聊天记录。下次启动使用新位置，原文件保留。")
        self.directory = self.win.store.path.parent.parent
        address = QLineEdit(str(self.directory))
        address.setReadOnly(True)
        controls = layout(None, row=True, gap=12)
        controls.addWidget(address, 1)
        controls.addWidget(action("打开数据目录", self.open_directory))
        self.change = action("更换", self.relocate)
        self.change.setEnabled(not os.environ.get("ZHUANGFY_DATA_DIR", "").strip()
                               and self.directory.resolve() == self.paths.project_data_root.resolve())
        controls.addWidget(self.change)
        body.addLayout(controls)
        body.addWidget(hint("独立安装的引擎、角色 Skill 和已关联的外部资料保留原位置。"
                            if self.change.isEnabled() else "此窗口使用独立资料目录。"))
        column.addWidget(block)
        block, body = card("启动与运行")
        self.core = hint("")
        body.addWidget(self.core)
        actions(body, action("插件管理  →", lambda: console.open("plugins")),
                action("运行监控  →", lambda: console.open("monitor")))
        column.addWidget(block)
        column.addStretch()

    def open_directory(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.directory)))

    def refresh(self):
        self.dimensions.setText(f"当前  {self.win.width()} × {self.win.height()}")
        active = self.win.worker.app.available
        self.core.setText(f"直聊引擎  direct.chat    ·    已加载 {max(len(active)-1,0)} 个可选插件")

    def apply(self):
        width, height = self.preset.currentData() or (self.win.width(), self.win.height())
        settings = WindowPreferences(width, height)
        if not self.console.save_size(settings):
            return
        if self.win.isMaximized():
            self.win.showNormal()
        self.win.resize(*self.console.fitted_size())
        self.console.resize_timer.stop()
        self.refresh()
        self.win.statusBar().showMessage("窗口尺寸已保存", 5000)

    def relocate(self):
        if not self.change.isEnabled():
            return
        if self.win.busy or self.win.qq != "off" or (self.win.voice and self.win.voice.mode):
            self.win.notify("请等对话结束、断开 QQ 并停止监听后再更换位置。")
            return
        folder = QFileDialog.getExistingDirectory(self.win, "选择新的空文件夹")
        if not folder:
            return
        try:
            _, destination = validate_target(self.paths.project_root, Path(folder))
        except (OSError, ValueError):
            self.win.notify("请在程序与当前数据目录外选择可写的空文件夹。")
            return
        if QMessageBox.question(self.win, "更换保存位置", "将关闭程序并复制本机数据到所选目录。"
                                "原文件仍会保留。确认继续？", QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) == QMessageBox.Yes:
            self.win.relocate = destination
            self.win.request_exit()
