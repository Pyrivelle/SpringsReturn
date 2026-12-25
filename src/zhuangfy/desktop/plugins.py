"""Visible controls for the actual built-in capabilities, not a second registry."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QFrame, QGridLayout

from ..application.adapters import COMMUNITY, FOLLOWUP, INPUT, OPTIONAL, OUTPUT, SNOWLUMA
from ..application.extensions import MEMORY
from .panels import action, actions, caption, card, hint, page
from .preferences import combo
from .toggle_switch import ToggleSwitch
from .widgets import button, label, layout

SKILL = "character_skill"
# The service and its OneBot client have different lifetimes. The service gets
# an explicit management action, while the client has an enable/disable switch.
TILES = (
    ("service", "SnowLuma", "QQ 登录与 OneBot 服务", "platform"),
    (SNOWLUMA, "QQ 桥接", "私聊、群聊与投递确认", "platform"),
    (INPUT, "SenseVoice", "语音识别与持续监听", "voice"),
    (OUTPUT, "GPT-SoVITS", "角色语音合成与系统朗读", "voice"),
    (SKILL, "庄方宜 Skill", "按话题查阅本地角色资料", "persona"),
    ("direct.chat", "角色卡直聊", "当前消息与最近几轮对话", "persona"),
    (MEMORY, "主会话记忆", "本地召回、后台整理与核对", "memory"),
    (COMMUNITY, "群聊记忆与表情", "按群回想话题、理解梗、审核表情包", "platform"),
    (FOLLOWUP, "未完事项跟进", "只在主会话下一次闲聊时自然提起", "memory"),
)


class PluginPage(QObject):
    def __init__(self, console):
        super().__init__(console)
        self.console = console
        self.win = console.window
        self.view, stack = page("插件管理", "查看服务连接和插件状态。点击卡片名称可打开对应设置。")
        self.grid = QGridLayout()
        self.grid.setSpacing(14)
        self.boxes, self.switches, self.states = [], {}, {}
        self.columns = 0
        for key, name, desc, target in TILES:
            block = QFrame()
            block.setObjectName("pluginCard")
            box = layout(block, margins=(16, 13, 16, 15), gap=6)
            head = layout(None, row=True, gap=8)
            link = button(name, lambda checked=False, k=target: console.open(k), kind="link",
                          height=29, tip=f"打开{name}设置")
            link.setStyleSheet("font-size:15px;font-weight:700;padding:0;text-align:left;color:#314985")
            head.addWidget(link)
            head.addStretch()
            if key in OPTIONAL or key == SKILL:
                toggle = ToggleSwitch()
                toggle.setFixedWidth(46)
                toggle.setAccessibleName("启用" + name)
                toggle.setToolTip("保存后立即生效" if key == SKILL else "保存后重启应用生效")
                toggle.toggled.connect(self._modified)
                self.switches[key] = toggle
                head.addWidget(toggle)
            else:
                tag = {"service": "外部服务", MEMORY: "独立设置"}.get(key, "对话引擎")
                head.addWidget(label(tag, size=12, color="#66758b"))
            box.addLayout(head)
            box.addWidget(hint(desc))
            line = layout(None, row=True, gap=6)
            dot = caption("●")
            text = caption("", wrap=True)
            line.addWidget(dot, 0, Qt.AlignTop)
            line.addWidget(text, 1)
            box.addLayout(line)
            self.states[key] = (dot, text)
            self.boxes.append(block)
        self._reflow(3)
        stack.addLayout(self.grid)
        self.view.viewport().installEventFilter(self)
        update, update_body = card("单独更新插件", "从本机载入已启用插件的新代码。权限与接口需保持一致。插件忙时保留当前版本，请空闲后重试。")
        self.selector = combo([], "")
        self.selector.setMinimumWidth(216)
        self.selector.setAccessibleName("选择要重载的插件")
        self.reload_button = action("重载所选插件", self._reload_code, primary=True)
        self.selector.currentIndexChanged.connect(self._update_hint)
        self.reloading = False
        self.reload_hint = hint("")
        actions(update_body, self.selector, self.reload_button)
        update_body.addWidget(self.reload_hint)
        self.reload_result = hint("")
        self.reload_result.hide()
        update_body.addWidget(self.reload_result)
        self.win.worker.reloaded.connect(self._updated)
        stack.addWidget(update)
        group, body = card("启用设置", "可选插件开关在下次启动时生效。群聊功能还须在平台连接按群开启。")
        web_row = layout(None, row=True, gap=10)
        web_row.addWidget(label("原生联网搜索", size=15, weight=600))
        self.web_status = label("", size=12, color="#5269c8")
        web_row.addWidget(self.web_status)
        web_row.addStretch()
        self.web = ToggleSwitch()
        self.web.setFixedWidth(46)
        self.web.setAccessibleName("启用原生联网搜索")
        self.web.setToolTip("保存后下一轮生效，不用重启。")
        self.web.toggled.connect(self._modified)
        web_row.addWidget(self.web)
        body.addLayout(web_row)
        body.addWidget(hint("桌面文字和主人 QQ 私聊由模型按需查公开资料。仅限支持搜索的 ChatGPT 订阅与 OpenAI 官方模型。"
                            "关键词会交给搜索服务，API 搜索另计费。群聊、其他人私聊和后台任务不使用。"))
        self.info = hint("")
        body.addWidget(self.info)
        self.tools = hint("")
        body.addWidget(self.tools)
        self.save_button = action("保存设置", self.save, primary=True)
        actions(body, self.save_button, action("重新读取配置", self.reload),
                action("查看平台连接  →", lambda: self.console.open("platform")))
        stack.addWidget(group)
        stack.addStretch()
        self.dirty = False
        self.reload()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize:
            self._reflow(3 if event.size().width() >= 925 else 2)
        return False

    def _reflow(self, columns):
        if columns != self.columns:
            for block in self.boxes:
                self.grid.removeWidget(block)
            for i, block in enumerate(self.boxes):
                self.grid.addWidget(block, i // columns, i % columns)
            for c in range(3):
                self.grid.setColumnStretch(c, int(c < columns))
            self.columns = columns

    def reload(self):
        cfg = self.win.store.options()
        self.web.blockSignals(True)
        self.web.setChecked(cfg.get("native_web_search") is True)
        self.web.blockSignals(False)
        disabled = cfg.get("disabled_adapters", [])
        for name, toggle in self.switches.items():
            toggle.blockSignals(True)
            toggle.setChecked(cfg.get(SKILL, True) if name == SKILL else name not in disabled)
            toggle.blockSignals(False)
        self.dirty = False
        self.save_button.setEnabled(False)
        self.refresh()

    def _modified(self):
        self.dirty = True
        self.save_button.setEnabled(True)
        self.info.setText("有未保存的修改。")

    def _choose_updates(self, active):
        visible = [(label, k) for k, label, _, _ in TILES if k in active and k != MEMORY]
        visible += [(k, k) for k in sorted(active - {MEMORY, "direct.chat", *OPTIONAL})]
        if [self.selector.itemData(i) for i in range(self.selector.count())] != [k for _, k in visible]:
            previous = self.selector.currentData() or "direct.chat"
            self.selector.blockSignals(True)
            self.selector.clear()
            for label, key in visible:
                self.selector.addItem(label, key)
            self.selector.setCurrentIndex(max(0, self.selector.findData(previous)))
            self.selector.blockSignals(False)
        self._update_hint()

    def _update_hint(self):
        plugin = self.selector.currentData()
        reconnect = plugin == SNOWLUMA and self.win.qq != "off"
        self.reload_button.setText("重载并重连 QQ" if reconnect else "重载所选插件")
        self.reload_button.setEnabled(bool(plugin and not self.reloading and self.win.started))
        text = {
            "direct.chat": "包含直聊、群聊 Planner 和 Replyer。QQ 保持连接。",
            SNOWLUMA: "包含消息合并、关注、画像和收发。重连会清空短期群聊缓冲，保留本机记录。",
            COMMUNITY: "更新话题检索、群内梗学习和表情包筛选。QQ 保持连接。",
            FOLLOWUP: "更新合适的跟进时机。不会启动定时器或主动发送消息。",
            INPUT: "更新语音采集代码。停止录音和持续监听后再操作。",
            OUTPUT: "更新语音播放代码。外部语音服务保持运行。",
        }.get(plugin, "只更新当前授权的工具代码。权限、工具清单和共享模块的变化需要重启。")
        if self.reload_hint.text() != text:
            self.reload_hint.setText(text)

    def _reload_code(self):
        plugin = self.selector.currentData()
        if not plugin or self.reloading:
            return
        self.reloading = True
        self.selector.setEnabled(False)
        self.reload_button.setEnabled(False)
        self.reload_result.setText("正在检查并载入新代码…")
        self.reload_result.show()
        if not self.win.worker.reload_plugin(plugin):
            self._updated(plugin, "not_running")

    def _updated(self, plugin, result):
        self.reloading = False
        self.selector.setEnabled(True)
        self._update_hint()
        message = {"updated": "已重载。", "busy": "正在处理消息或设备任务，请空闲后重试。",
                   "not_running": "未在运行，请检查启用设置。",
                   "updated_stop_failed": "已切换新版，旧实例释放异常，建议重启。",
                   "restart_required": "该变更需要重启程序。",
                   "contract_changed": "授权、路径或接口有变化，已保留原实例。请核对配置。"
                   }.get(result, "新代码未通过加载或启动检查，已保留原实例。")
        label = next((title for k, title, _, _ in TILES if k == plugin), plugin)
        self.reload_result.setText(label + " · " + message)
        self.reload_result.show()
        self.win.notify(self.reload_result.text())

    def save(self):
        self.win.store.save_options(
            disabled_adapters=[k for k in OPTIONAL if not self.switches[k].isChecked()],
            character_skill=self.switches[SKILL].isChecked(),
            native_web_search=self.web.isChecked())
        self.dirty = False
        self.win.refresh_settings()
        self.reload()
        self.win.notify("插件设置已保存。" + self.info.text())

    def _state(self, key, text, online):
        dot, field = self.states[key]
        if field.text() != text:
            field.setText(text)
            field.setStyleSheet("color:#4c617b;font-weight:600")
        if dot.property("active") != online:
            dot.setProperty("active", online)
            dot.setStyleSheet("color:#35aa70" if online else "color:#a5afbf")

    def refresh(self):
        active = self.win.worker.app.available
        self._choose_updates(active)
        health = self.console.health
        loaded = self.win.started
        service = health.get("snowluma")
        service_text = ("WebUI 可达 · OneBot 端口可达" if health.get("onebot") else "WebUI 可达 · 等待 OneBot")
        self._state("service", service_text if service else "WebUI 未连接" if service is False else "未检测", bool(service))
        off = "未加载" if loaded else "正在启动"
        self._state(SNOWLUMA, self.win.qq_state.text() if SNOWLUMA in active else off, self.win.qq == "online")
        listening = bool(self.win.voice and self.win.voice.mode)
        voice = "正在识别" if listening else "模型已就绪 · 未监听" if health.get("recognition") else (
            "请检查模型文件" if "recognition" in health else "已加载 · 未监听")
        self._state(INPUT, voice if INPUT in active else off, INPUT in active and (listening or bool(health.get("recognition"))))
        speech = health.get("speech")
        tts = ("系统语音" if self.console.engine == "system" else
               "服务端口可达" if speech else "服务未连接 · 可用系统语音" if speech is False else "语音输出已加载")
        self._state(OUTPUT, tts if OUTPUT in active else off, OUTPUT in active and (bool(speech) or tts == "系统语音"))
        self._state(SKILL, self.console.skill_status, self.console.skill_status.startswith("按需"))
        self._state("direct.chat", "运行中" if loaded else "未就绪", loaded)
        status, memory = self.console.memory_status()
        self._state(MEMORY, status, memory)
        self._state(COMMUNITY, "已加载 · 按群启用" if COMMUNITY in active else off, COMMUNITY in active)
        care = FOLLOWUP in active and memory
        self._state(FOLLOWUP, "已加载 · 只在对话中跟进" if care else
                    "等待主会话记忆" if FOLLOWUP in active else off, care)
        names = [name for name, plugin in self.win.worker.app.extensions.calls.items()
                 if name != "memory_context" and plugin in active and (plugin != MEMORY or memory)]
        search = self.win.options.get("native_web_search") is True
        self.web_status.setText("按需使用" if search else "未启用")
        if search:
            names.append("web_search（支持的模型）")
        self.tools.setText("主会话可用工具    " + ("、".join(names) or "暂无已启用的工具"))
        if not self.dirty:
            wanted = set(OPTIONAL) - set(self.win.options.get("disabled_adapters", []))
            diff = wanted ^ (set(active) & set(OPTIONAL))
            self.info.setText(("配置与当前运行状态不同，重启后请检查 " + "、".join(OPTIONAL[k] for k in sorted(diff)))
                              if loaded and diff else "当前设置已保存。角色资料和联网搜索开关下轮生效。")
