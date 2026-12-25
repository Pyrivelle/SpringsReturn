"""SpringsReturn console. One Qt event loop, worker and user profile for every page."""
from __future__ import annotations

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtWidgets import QFrame, QStackedWidget, QWidget

from .. import APP_NAME, __version__
from ..application.adapters import OPTIONAL
from ..application.extensions import MEMORY
from ..core.transcript import DEFAULT_TURNS
from ..llm.direct import role_prompt
from ..llm.providers import load_settings
from ..observability.activity_log import format_event, log_event, session_snapshot
from ..persona.skill import availability, fangyi_card
from ..persona.skill_reference import DOCUMENTS
from ..speech.gpt_sovits import load_settings as speech_settings
from ..ui.window_preferences import WindowPreferences, fit_to_screen, load_preferences, save_preferences
from .panels import action, actions, caption, card, page, select
from .services import LocalServices
from .status import ServiceMonitor
from .system import setup_tray
from .widgets import layout

SECTIONS = (
    ("", (("overview", "首页"), ("chat", "聊天"), ("stream", "聊天流"))),
    ("工作空间", (("memory", "记忆中心"), ("voice", "语音交互"), ("persona", "角色设置"), ("models", "模型管理"))),
    ("服务管理", (("platform", "平台连接"), ("plugins", "插件管理"), ("monitor", "运行监控"))),
    ("高级", (("system", "系统设置"),)),
)
BRIDGE = {"off": "未连接", "connecting": "正在连接", "online": "身份已核验，已连接",
          "retrying": "等待重连", "closing": "正在断开"}


class Console(QObject):
    def __init__(self, window, chat):
        super().__init__(window)
        self.window = window
        self.pages, self.nav = {"chat": chat}, {}
        self.current = ""
        self.health = {}
        self.log_revision = -1
        self.models = self.settings = self.platform = self.stream = self.voice = None
        self.plugins = self.system = self.monitor = self.memory = None
        self.tray = setup_tray(self)
        self.ports = ServiceMonitor(self)
        self.ports.checked.connect(self.update_health)
        window.services = LocalServices(window)
        self.timer = QTimer(self, interval=750)
        self.timer.timeout.connect(self.tick)
        self._build(chat)
        self.resize_timer = QTimer(self, singleShot=True, interval=500)
        self.resize_timer.timeout.connect(self.save_size)
        self.window_size = load_preferences()
        window.resize(*self.fitted_size())

    def fitted_size(self):
        screen = self.window.screen().availableGeometry()
        return fit_to_screen(self.window_size, screen.width() - 12, screen.height() - 44)

    def resized(self):
        win = self.window
        if not win.started or win.closing or not win.isVisible() or win.windowState() & (
                Qt.WindowMaximized | Qt.WindowMinimized | Qt.WindowFullScreen):
            return
        self.resize_timer.stop()
        if (win.width(), win.height()) != self.fitted_size():
            if self.system:
                self.system.preset.setCurrentIndex(0)
            self.resize_timer.start()

    def save_size(self, value=None):
        self.resize_timer.stop()
        win = self.window
        if value is None:
            if win.isMaximized() or win.isMinimized() or win.isFullScreen():
                return False
            value = WindowPreferences(win.width(), win.height())
        try:
            save_preferences(value)
        except (ValueError, OSError):
            win.statusBar().showMessage("窗口尺寸未保存，请检查尺寸和数据目录。", 5000)
            return False
        self.window_size = value
        return True

    def _build(self, chat):
        root = QWidget()
        root.setObjectName("root")
        self.window.setCentralWidget(root)
        shell = layout(root, row=True)
        sidebar = QFrame()
        sidebar.setFixedWidth(222)
        sidebar.setObjectName("sidebar")
        side = layout(sidebar, margins=(16, 25, 16, 20), gap=4)
        side.addWidget(caption(APP_NAME, "brand"))
        self.subbrand = caption("", "subbrand")
        side.addWidget(self.subbrand)
        side.addSpacing(25)
        for section, values in SECTIONS:
            if section:
                side.addSpacing(18)
                side.addWidget(caption(section, "navGroup"))
                side.addSpacing(4)
            for key, title in values:
                item = action(title, lambda checked=False, name=key: self.open(name))
                item.setObjectName("nav")
                item.setFixedHeight(39)
                self.nav[key] = item
                side.addWidget(item)
        side.addStretch()
        state = layout(None, row=True, gap=5)
        self.dot = caption("●", "serviceDot")
        self.status = caption("正在启动", "sidebarService")
        state.addWidget(self.dot)
        state.addWidget(self.status)
        state.addStretch()
        side.addLayout(state)
        shell.addWidget(sidebar)
        self.stack = QStackedWidget()
        self.stack.setObjectName("pages")
        shell.addWidget(self.stack, 1)
        self.pages["overview"] = self._home()
        self.stack.addWidget(self.pages["overview"])
        self.stack.addWidget(chat)
        self.window.statusBar().showMessage("正在启动控制台")

    def _home(self):
        wrapper, column = page("欢迎回来")
        self.greeting = caption("", "muted", wrap=True)
        column.addWidget(self.greeting)
        hero, box = card("今天想聊些什么？", kind="heroCard")
        self.intro = caption("", "muted", wrap=True)
        box.addWidget(self.intro)
        actions(box, action("开始聊天  →", lambda: self.open("chat"), primary=True),
                action("语音交互", lambda: self.open("voice")),
                action("打开聊天流  →", lambda: self.open("stream")))
        column.addWidget(hero)

        row = layout(None, row=True, gap=18)
        self.values = {}
        for title, keys, target, button in (
            ("对话能力", ("model", "role", "skill", "turns", "memory"), "models", "查看模型管理  →"),
            ("平台与声音", ("snowluma", "onebot", "bridge", "speech"), "platform", "查看平台连接  →"),
        ):
            tile, body = card(title)
            for key in keys:
                self.values[key] = caption("", wrap=True)
                body.addWidget(self.values[key])
            body.addStretch()
            body.addWidget(action(button, lambda checked=False, k=target: self.open(k)))
            row.addWidget(tile, 1)
        column.addLayout(row)
        block, body = card("最近运行")
        self.recent = caption("本次启动尚无记录", "muted", wrap=True)
        body.addWidget(self.recent)
        body.addWidget(action("打开运行监控  →", lambda: self.open("monitor")))
        column.addWidget(block)
        column.addStretch()
        return wrapper

    def start(self):
        self.ports.start()
        self.timer.start()

    def ready(self, ok):
        self.memory_status()
        select(self.dot, "online", ok)
        self.status.setText("服务运行中" if ok else "对话服务未启动")
        message = "控制台已就绪" if ok else "启动异常，请查看运行监控"
        self.window.statusBar().showMessage(message)
        log_event("控制台", "服务", message)
        if ok:
            for key in OPTIONAL:
                if key not in self.window.worker.app.available and key not in self.window.options.get("disabled_adapters", []):
                    log_event("插件", "加载失败", key)
        self.tick()

    def memory_status(self):
        app = self.window.worker.app
        active = app.extensions.enabled()
        live = MEMORY in app.available and active
        status = "已加载 · 主会话" if live else "已保存 · 待重启" if active else "已关闭"
        self.values["memory"].setText("本地记忆： " + status)
        return status, live

    def update_settings(self):
        win = self.window
        name = win.role
        self.engine = ("system" if win.options.get("engine") == "system" else speech_settings().engine)
        short = self.subbrand.fontMetrics().elidedText(name, Qt.ElideRight, 100)
        self.subbrand.setText(f"v{__version__}  ·  {short}")
        self.subbrand.setToolTip(name)
        self.greeting.setText(f"从这里开始对话，或查看{name}正在使用的服务。")
        self.intro.setText("文字与语音入口都在这里。对话使用当前角色卡、回复模型和最近的聊天记录。")
        turns = win.options.get("turns", DEFAULT_TURNS)
        self.values["model"].setText("回复模型： " + win.model)
        self.memory_status()
        self.values["turns"].setText(f"对话上下文： 最近 {turns} 轮" if turns else "对话上下文： 仅本轮")
        try:
            prompt = role_prompt(load_settings(), win.options)
            self.fangyi = fangyi_card(prompt)
        except (OSError, TypeError, ValueError):
            self.fangyi = False
        role = "庄方宜" if self.fangyi else "自定义" if win.options.get("card") == "custom" else "本地设置"
        self.values["role"].setText("角色卡： " + role)
        found, count = availability()
        self.skill_status = ("当前角色不适用" if not self.fangyi else
                             "已停用" if not win.options.get("character_skill", True) else
                             f"按需查阅 · {count}/{len(DOCUMENTS)} 份资料" if found and count else
                             "资料不可用")
        self.values["skill"].setText("庄方宜 Skill： " + self.skill_status)
        if self.settings:
            self.settings.sync()
        self.tick()

    def bridge(self, state):
        text = BRIDGE[state]
        self.values["bridge"].setText("QQ 桥接： " + text)
        if state != getattr(self, "_previous", "off"):
            log_event("QQ 桥接", "连接", text)
        self._previous = state
        if self.platform:
            self.platform.bridge_changed(state)
        if self.stream:
            self.stream.changed()
        self.tick()

    def update_health(self, data):
        if self.window.closing:
            return
        for key, title in (("snowluma", "SnowLuma WebUI"), ("onebot", "OneBot 端口"),
                           ("speech", "GPT-SoVITS")):
            if key in data and self.health.get(key) != data[key]:
                log_event("控制台", title, "端口可达" if data[key] else "端口未连接")
        self.health = data
        self.tick()

    def changed(self, room):
        if self.current != "chat" and room == self.window.primary:
            self.nav["chat"].setText("聊天   •")
        if self.stream:
            self.stream.changed()

    def tick(self):
        if self.window.closing:
            return
        for key, title in (("snowluma", "SnowLuma WebUI"), ("onebot", "OneBot 端口"),
                           ("speech", "GPT-SoVITS")):
            status = "未检测" if key not in self.health else "端口可达" if self.health[key] else "未连接"
            if key == "onebot" and key not in self.health and self.health:
                status = "请检查配置"
            elif key == "onebot" and self.health.get(key):
                status = "可达"
            self.values[key].setText(f"{title}： {status}")
        revision, logs = session_snapshot()
        if revision != self.log_revision:
            self.log_revision = revision
            if logs:
                self.recent.setText("\n".join(format_event(item) for item in logs[-4:]))
        active = getattr(self, self.current, None)
        if self.current in {"memory", "plugins", "voice", "platform", "monitor", "system"} and active:
            active.refresh()

    def open(self, key):
        if self.window.closing or key not in self.nav:
            return
        if key not in self.pages:
            try:
                view = self._build_page(key)
            except (OSError, TypeError, ValueError, KeyError) as error:
                self.window.notify("页面配置无法读取，请检查本地设置（" + type(error).__name__ + "）")
                return
            self.pages[key] = view
            self.stack.addWidget(view)
        self.current = key
        self.stack.setCurrentWidget(self.pages[key])
        for name, nav in self.nav.items():
            select(nav, "selected", name == key)
        if key == "chat":
            self.nav["chat"].setText("聊天")
            self.window.editor.setFocus()
        elif key == "stream":
            self.stream.refresh()
        elif key == "memory":
            self.memory.refresh(force=True)
        elif key == "overview":
            self.update_settings()
        self.tick()

    def _build_page(self, key):
        if key == "models":
            from .model_management_page import ModelManagementPage
            self.models = ModelManagementPage(self.window)
            self.models.layout().setContentsMargins(36, 28, 36, 22)
            self.models.layout().setSpacing(16)
            self.models.saved.connect(self._models_saved)
            self.models.subscription_page.saved.connect(self.window.refresh_settings)
            return self.models
        if key in {"persona", "voice"}:
            from .preferences import Preferences
            if not self.settings:
                self.settings = Preferences(self.window)
            if key == "persona":
                return self.settings.role_page()
            self.voice = self.settings
            return self.settings.voice_page()
        if key == "platform":
            from .platform_page import PlatformPage
            panel = self.platform = PlatformPage(self)
        elif key == "memory":
            from .memory_page import MemoryPage
            panel = self.memory = MemoryPage(self)
        elif key == "plugins":
            from .plugins import PluginPage
            panel = self.plugins = PluginPage(self)
        elif key == "stream":
            from .stream import StreamPage
            panel = self.stream = StreamPage(self)
        elif key == "monitor":
            from .monitor import MonitorPage
            panel = self.monitor = MonitorPage(self)
        elif key == "system":
            from .system import SystemPage
            panel = self.system = SystemPage(self)
        else:
            raise KeyError(key)
        return panel.view

    def _models_saved(self, new_reply):
        # Assignment in the model page takes precedence over a prior single-route pin.
        if new_reply and self.window.options.get("route"):
            self.window.store.save_options(route="")
        self.window.refresh_settings()
        self.window.notify("回复模型已保存，下轮对话生效。" if new_reply else "模型设置已保存。")

    def close(self):
        if self.resize_timer.isActive():
            self.save_size()
        self.ports.close()
        self.timer.stop()
        if self.tray:
            self.tray.hide()
