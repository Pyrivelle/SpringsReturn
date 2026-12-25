"""SnowLuma and authenticated OneBot controls for the active conversation host."""
from __future__ import annotations

import sqlite3
import time

from PySide6.QtCore import QObject, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDoubleSpinBox, QGridLayout, QLineEdit, QMessageBox, QPlainTextEdit

from ..application.adapters import SNOWLUMA
from ..channels.qq.onebot import QqSettings, RESPONSE_LIMIT, load_snowluma_token
from ..channels.qq.participation import MAX_CONTEXT_MESSAGES, PACES
from ..channels.qq.profiles import group_key
from ..channels.qq.settings import parse_ids, save_config
from ..llm.group import DEFAULT_STYLE, MAX_STYLE_CHARS, style_from
from .panels import Columns, action, actions, card, hint, page
from .preferences import Number, combo, form, spin
from .toggle_switch import ToggleSwitch


def _switch(title, value):
    box = ToggleSwitch(title)
    box.setChecked(value)
    return box


class DecimalSeconds(QDoubleSpinBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        Number.draw_arrows(self)


def _seconds(value):
    item = DecimalSeconds()
    item.setObjectName("number")
    item.setRange(0, 120)
    item.setDecimals(1)
    item.setSingleStep(0.5)
    item.setValue(value)
    item.setSuffix(" 秒")
    return item


class PlatformPage(QObject):
    def __init__(self, console):
        super().__init__(console)
        self.console = console
        self.win = console.window
        self.view, column = page("平台连接", "SnowLuma 管理页用于登录和配置 QQ，OneBot WebSocket 用于收发消息。")
        block, body = card("服务控制")
        self.status = hint("")
        body.addWidget(self.status)
        self.guidance = hint("")
        body.addWidget(self.guidance)
        self.snow = action("启动 SnowLuma", self.toggle_service, primary=True)
        self.bridge = action("启动 QQ 桥接", self.win.toggle_qq)
        actions(body, self.snow, action("打开 SnowLuma 配置页面  ↗",
                lambda: QDesktopServices.openUrl(QUrl("http://127.0.0.1:5099/"))),
                self.bridge, action("刷新状态", self.console.ports.check))
        self.auto = _switch("手动启动 SnowLuma 时同时连接 QQ 桥接", self.win.options.get("auto_bridge", False))
        self.auto.toggled.connect(lambda value: self.win.store.save_options(auto_bridge=value))
        body.addWidget(self.auto)
        body.addWidget(hint("已绑定主人私聊。桌面与该私聊共享对话记录，默认只向消息来源回复。"
                            if self.win.owner else "未绑定主人私聊。QQ 会话与本机聊天记录分开。"))
        column.addWidget(block)
        self.config_error = False
        try:
            self.config = QqSettings.load()
        except FileNotFoundError:
            self.config = QqSettings(allowed_private_ids=frozenset({self.win.owner.user})
                                     if self.win.owner else frozenset())
        except (ValueError, OSError, TypeError, KeyError):
            self.config_error = True
            self.config = QqSettings()
        cfg = self.config
        block, body = card("OneBot 连接与白名单", "请填写本机 ws:// 地址。更换地址后需要重填对应 Token。多个号码用逗号分隔。")
        fields = form()
        self.ws = QLineEdit(cfg.ws_url)
        self.ws.setMaxLength(300)
        fields.addRow("WebSocket", self.ws)
        self.token = QLineEdit()
        self.token.setMaxLength(2048)
        self.token.setEchoMode(QLineEdit.Password)
        self._token_hint()
        fields.addRow("OneBot Token", self.token)
        body.addLayout(fields)
        connection, allowed, connection_body = block, fields, body
        block, body = card("回复规则", "私聊按人、群聊按群限频。启用话题关注后，群聊每小时上限只计主动发言，回应仍遵守群聊间隔。")
        fields = form()
        self.private = QLineEdit(", ".join(map(str, sorted(cfg.allowed_private_ids))))
        self.groups = QLineEdit(", ".join(map(str, sorted(cfg.allowed_group_ids))))
        self.private.setPlaceholderText("填写允许私聊的 QQ 号")
        self.groups.setPlaceholderText("留空关闭群聊")
        self.allow_all = _switch("允许所有私聊账号", cfg.allow_all_private)
        self.private_voice = _switch("按需发送私聊语音", cfg.private_voice_enabled)
        self.group_voice = _switch("按需发送群聊语音", cfg.group_voice_enabled)
        self.private_interval = _seconds(cfg.private_cooldown_seconds)
        self.group_interval = _seconds(cfg.group_cooldown_seconds)
        self.private_limit = spin(cfg.private_max_replies_per_hour, 1, 120, " 条")
        self.group_limit = spin(cfg.group_max_replies_per_hour, 1, 120, " 条")
        self.parts = spin(cfg.private_max_reply_parts, 1, 3, " 条")
        allowed.addRow("私聊 QQ 号", self.private)
        allowed.addRow("私聊范围", self.allow_all)
        allowed.addRow("群号", self.groups)
        self._modes = dict(cfg.group_participation)
        self._sizes = dict(cfg.group_context_messages)
        self._features = {gid: frozenset(items) for gid, items in cfg.group_features}
        self._scopes = {}
        self.feature_boxes = {}
        feature_panel, feature_body = card("本群的参与方式",
            "按上方选中的群设置，断开桥接后保存 QQ 配置并重新连接。"
            "扩展的群聊资料只交给首选回复模型。")
        grid = QGridLayout()
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(8)
        for i, (key, title, tip) in enumerate((
                ("planner", "Planner 决定行动，Replyer 写正文", "先判断话题和是否开口。发言时额外调用一次首选模型。"),
                ("revisit", "等待补充和静默重看", "群友停止发言时，可以再看一次同一段讨论。"),
                ("references", "保留提及和引用关系", "理解群友彼此的回复。需要时，庄方宜可以引用一条原消息。"),
                ("images", "按需附一张群聊图片", "只在查看讨论时读取近期图片或表情包，压缩后交给首选模型。"),
                ("names", "显示群名片与昵称", "同一个人在不同群里独立区分。群名片和昵称不用于身份验证。"),
                ("profiles", "本机保存本群画像", "默认保存 30 天。名片和计数来自 QQ，Planner 可结合前文整理本人称呼和喜好。"),
                ("profile_180d", "稳定称呼与偏好保留 180 天", "仅延长本人明确的称呼、喜好和长期兴趣。名片和近况仍为 30 天。"),
                ("profile_topics", "记录公开兴趣、近况与互动", "整理本群已查看的公开自述和确认送达的互动话题。近况保留 30 天，不存整段原话。"),
                ("attention", "关注话题，直接回应单独计数", "自然参与时最多跟看 2 批、90 秒。@、引用本人、直接点名和接话独立防刷，每群每小时最多回应 30 次。"),
                ("profile_review", "限量补充整理公开自述", "允许首选模型查看今后未抽中的明确自述和少量相关前文。每群每小时至多 4 次，不发言。"),
                ("shared_public", "主会话可回忆共同群聊", "在线核实双方仍在本群后，主会话可回忆参与过的话题。明确问到群友时才提供其公开资料。"),
                ("topics", "本群话题记忆 · 30 天", "只从 Planner 已看的新讨论摘取主题和要点，按最近几句关联本群旧话题。"),
                ("jargon", "本群用语与梗 · 90 天", "至少三条不同消息、两名群友印证，释义一致后才在本群参考。"),
                ("stickers", "收集待审表情 · 仅发已批准", "只留已查看并识别的本群表情包静态预览，保存 30 天。手动批准后可在本群单独发送，计入发言额度。"))):
            toggle = self.feature_boxes[key] = _switch(title, False)
            toggle.setToolTip(tip)
            toggle.toggled.connect(lambda checked, key=key: self._feature_changed(key, checked))
            grid.addWidget(toggle, i // 2, i % 2)
        feature_body.addLayout(grid)
        self.profiles_button = action("查看与清除画像", self._profiles)
        self.community_button = action("话题、群内梗与表情审核", self._resources)
        self.feature_hint = hint("")
        actions(feature_body, self.profiles_button, self.community_button, self.feature_hint)
        self.group_selector = combo([], "")
        self.participation = combo([("仅 @ 回复", "mention")] + [
            (pace.label, key) for key, pace in PACES.items()], "mention")
        self.context_size = spin(0, 0, MAX_CONTEXT_MESSAGES, " 条")
        self.context_size.setSpecialValueText("默认")
        self.context_size.setToolTip("填写 1–30，按群缓存最近的文字。调回 0 恢复默认，断开桥接后清空前文。")
        self.group_status = hint("")
        self.group_help = hint("")
        allowed.addRow("设置群聊", self.group_selector)
        allowed.addRow("参与方式", self.participation)
        allowed.addRow("群聊前文", self.context_size)
        connection_body.addWidget(self.group_status)
        connection_body.addWidget(self.group_help)
        self.groups.textChanged.connect(self._list_groups)
        self.group_selector.currentIndexChanged.connect(self._load_mode)
        self.participation.currentIndexChanged.connect(self._choose_mode)
        self.context_size.valueChanged.connect(self._choose_mode)
        self._list_groups()
        for title, field in (("私聊语音", self.private_voice), ("私聊间隔", self.private_interval),
                             ("私聊每小时上限", self.private_limit), ("私聊一轮最多分几条", self.parts),
                             ("群聊语音", self.group_voice),
                             ("群聊间隔", self.group_interval), ("群聊每小时上限", self.group_limit)):
            fields.addRow(title, field)
        body.addLayout(fields)
        self.save_button = action("保存 QQ 配置", self.save, primary=True)
        self.feedback = hint("原配置读取失败，请检查后再保存。" if self.config_error else "更改配置前请断开本机桥接。")
        actions(body, self.save_button, self.feedback)
        column.addWidget(Columns(connection, block, ratio=(4, 5)))
        column.addWidget(feature_panel)
        block, body = card("群聊提示词", "所有群共用。庄方宜可以围绕一个话题自然加入，被 @ 时优先回应。"
                          "保存后下次请求生效，无需断开桥接。")
        self._saved_style = style_from(self.win.options)
        self.group_style = QPlainTextEdit(self._saved_style)
        self.group_style.setAccessibleName("群聊提示词")
        self.group_style.setFixedHeight(152)
        self.group_style.setTabChangesFocus(True)
        body.addWidget(self.group_style)
        self.style_save = action("保存提示词", self._save_style, primary=True)
        self.style_reset = action("恢复默认", lambda: self.group_style.setPlainText(DEFAULT_STYLE))
        self.style_status = hint("")
        actions(body, self.style_save, self.style_reset, self.style_status)
        self.group_style.textChanged.connect(self._style_changed)
        self._style_changed()
        column.addWidget(block)
        column.addStretch()
        self.refresh()

    def _style_changed(self):
        text = self.group_style.toPlainText().strip()
        changed = text != self._saved_style
        self.style_save.setEnabled(changed and 0 < len(text) <= MAX_STYLE_CHARS)
        self.style_reset.setEnabled(text != DEFAULT_STYLE)
        status = "待保存" if changed else ("使用默认提示词" if text == DEFAULT_STYLE else "已保存")
        if not text:
            status = "请填写提示词或恢复默认"
        elif len(text) > MAX_STYLE_CHARS:
            status = "超出字数限制，请缩短后再保存"
        self.style_status.setText(f"{status}  ·  {len(text)} / {MAX_STYLE_CHARS} 字")

    def _save_style(self):
        text = self.group_style.toPlainText().strip()
        if not 0 < len(text) <= MAX_STYLE_CHARS:
            return
        # Independent of the bridge form. Don't apply unsaved whitelist or token edits.
        value = "" if text == DEFAULT_STYLE else text
        try:
            self.win.store.save_options(qq_group_style=value)
        except sqlite3.Error:
            self.style_status.setText("提示词未保存，请检查本地资料目录后重试。")
            return
        self.win.options["qq_group_style"] = value
        self._saved_style = text
        self._style_changed()
        self.win.notify("群聊提示词已保存，下次群聊请求生效。")

    def _list_groups(self):
        current = self.group_selector.currentData()
        try:
            groups = parse_ids(self.groups.text())
        except ValueError:
            groups = []
        self.group_selector.blockSignals(True)
        self.group_selector.clear()
        for gid in groups:
            self.group_selector.addItem(str(gid), str(gid))
        if not groups:
            self.group_selector.addItem("请先填写群号")
        self.group_selector.setCurrentIndex(max(0, self.group_selector.findData(current)))
        self.group_selector.setEnabled(bool(groups))
        self.participation.setEnabled(bool(groups))
        self.context_size.setEnabled(bool(groups))
        self.group_selector.blockSignals(False)
        self._load_mode()

    def _load_mode(self):
        group = self.group_selector.currentData()
        mode = self._modes.get(int(group), "mention") if group else "mention"
        self.participation.blockSignals(True)
        self.participation.setCurrentIndex(self.participation.findData(mode))
        self.participation.blockSignals(False)
        self.context_size.blockSignals(True)
        self.context_size.setValue(self._sizes.get(int(group), 0) if group else 0)
        self.context_size.blockSignals(False)
        enabled = self._features.get(int(group), ()) if group else ()
        for key, switch in self.feature_boxes.items():
            switch.blockSignals(True)
            switch.setChecked(key in enabled)
            switch.setEnabled(bool(group))
            switch.blockSignals(False)
        self.profiles_button.setEnabled(bool(group))
        self.community_button.setEnabled(bool(group))
        self._profile_options()
        self._choose_mode()

    def _profile_options(self):
        boxes = self.feature_boxes
        enabled = bool(self.group_selector.currentData()) and boxes["profiles"].isChecked()
        boxes["profile_180d"].setEnabled(enabled)
        boxes["profile_topics"].setEnabled(enabled and boxes["planner"].isChecked())
        boxes["attention"].setEnabled(bool(self.group_selector.currentData()) and boxes["planner"].isChecked())
        for key in ("profile_review", "shared_public"):
            boxes[key].setEnabled(enabled and boxes["profile_topics"].isChecked())
        for key in ("topics", "jargon", "stickers"):
            boxes[key].setEnabled(enabled and boxes["planner"].isChecked()
                                  and (key != "stickers" or boxes["images"].isChecked()))

    def _feature_changed(self, key, checked):
        group = self.group_selector.currentData()
        if not group:
            return
        if key == "profiles" and checked:
            self.feature_boxes["names"].setChecked(True)
        if key == "names" and not checked:
            self.feature_boxes["profiles"].setChecked(False)
        if key == "profiles" and not checked:
            self.feature_boxes["profile_180d"].setChecked(False)
        if key in ("profiles", "planner") and not checked:
            self.feature_boxes["profile_topics"].setChecked(False)
            for dependent in ("topics", "jargon", "stickers"):
                self.feature_boxes[dependent].setChecked(False)
        if key == "images" and not checked:
            self.feature_boxes["stickers"].setChecked(False)
        if key == "planner" and not checked:
            self.feature_boxes["attention"].setChecked(False)
        if key == "profile_topics" and not checked:
            self.feature_boxes["profile_review"].setChecked(False)
            self.feature_boxes["shared_public"].setChecked(False)
        self._profile_options()
        self._features[int(group)] = frozenset(k for k, switch in self.feature_boxes.items()
                                              if switch.isChecked())
        self._choose_mode()

    def _profiles(self):
        self._group_dialog(False)

    def _resources(self):
        self._group_dialog(True)

    def _group_dialog(self, resources):
        group = self.group_selector.currentData()
        if not group:
            return
        gid = int(group)
        scope = self._scopes.get(gid)
        if not scope and self.win.owner:
            scope = group_key(self.win.owner.bot, gid)
        if not scope:
            self.feature_hint.setText("请先连接 QQ，核验当前机器人身份。")
            return
        if resources:
            from .group_resources import ResourcesDialog
            dialog = ResourcesDialog(self.win, gid, scope, self.win.store.path)
        else:
            from .group_profiles import ProfilesDialog
            dialog = ProfilesDialog(self.win, gid, scope, self.win.store.path)
        dialog.exec()
        dialog.deleteLater()

    def _choose_mode(self):
        group, mode = self.group_selector.currentData(), self.participation.currentData()
        if not group:
            self.group_status.hide()
            self.group_help.setText("群号留空时不接收群聊。添加后可为每个群选择参与方式。")
            self.feature_hint.setText("请先在上方选择白名单群。")
            return
        size = self.context_size.value()
        gid = int(group)
        if size:
            self._sizes[gid] = size
        else:
            self._sizes.pop(gid, None)
        self._refresh_group_status()
        features = self._features.get(gid, ())
        text = "先判断话题，决定发言时再组织语言。" if "planner" in features else "一次调用决定是否接话和正文。"
        if "profiles" in features:
            days = 180 if "profile_180d" in features else 30
            text += f"本群称呼与偏好 {days} 天，名片和互动 30 天。"
        text += "主会话可回忆本群公开信息。" if "shared_public" in features else "与私聊分开。"
        self.feature_hint.setText(f"群 {gid} · {text}")
        context = (f"首选模型最多带上本群最近 {size} 条前文，断开后清空。" if size else
                   "默认参考本群近 3 分钟内最多 12 条发言。")
        if mode == "mention":
            self._modes.pop(gid, None)
            self.group_help.setText(
                "仅在明确 @ 庄方宜时回复。" + (context if size else "默认不缓存旁人的发言。"))
            return
        self._modes[gid] = mode
        pace = PACES[mode]
        gap = ("聊到同一话题时可以继续跟进，发言受群聊间隔和总量限制。" if "planner" in features else
               f"发言后至少 {pace.reply_gap} 秒再参与闲聊，点名和引用优先。")
        if "attention" in features:
            gap = "感兴趣可跟看 2 批。直接回应单独计数，每群每小时最多 30 次。"
        self.group_help.setText(
            f"符合条件的闲聊每批约有 {pace.probability:.0%} 的机会交给模型判断。" + gap + context)

    def _refresh_group_status(self):
        group = self.group_selector.currentData()
        if not group:
            return
        gid = int(group)
        mode, size = self.participation.currentData(), self.context_size.value()
        live = self.win.worker.app.active_groups.get(gid)
        if live and live.profile_scope:
            self._scopes[gid] = live.profile_scope
        features = self._features.get(gid, frozenset())
        if (gid not in self.config.allowed_group_ids or mode != self.config.group_mode(gid)
                or size != self.config.context_size(gid) or features != self.config.features(gid)):
            status = "待保存 · " + ("此群尚未接入" if not live else "当前连接仍使用已保存的设置")
            if self.win.qq != "off":
                status += "。断开桥接后保存并重新连接。"
        elif self.win.qq != "online" or not live:
            status = "已保存 · 等待桥接加载"
        elif (mode, size, features) != (live.mode, live.context_size, live.features):
            status = "已保存 · 重新连接后生效"
        else:
            status = "桥接已加载 · " + self.participation.currentText()
            if "planner" in features:
                status += " · Planner + Replyer"
            if size:
                status += f" · 已缓存 {live.buffered} / {size} 条"
            if "attention" in features and mode != "mention":
                now = time.monotonic()
                deadline, remaining = live.attention
                status += f" · 关注中，最多再看 {remaining} 批" if remaining and deadline > now else " · 普通查看"
                active = sum(now - t < 3600 for t in live.proactive)
                responses = sum(now - t < 3600 for t in live.responses)
                status += f" · 近一小时主动 {active}/{self.config.group_max_replies_per_hour}，回应 {responses}/{RESPONSE_LIMIT}"
        self.group_status.show()
        if self.group_status.text() != status:
            self.group_status.setText(status)

    def _token_hint(self):
        try:
            saved = bool(load_snowluma_token(self.config.ws_url))
        except (OSError, ValueError):
            saved = False
        self.token.setPlaceholderText("已配置，留空保持当前 Token" if saved else "未设置，无需 Token 可留空")

    def toggle_service(self):
        services = self.win.services
        if "snowluma" in services.processes:
            if self.win.qq not in {"off", "closing"}:
                self.win.toggle_qq()
            services.stop("snowluma")
        else:
            services.start("snowluma")
            if self.auto.isChecked() and self.win.qq == "off" and self.bridge.isEnabled():
                self.win.toggle_qq()
        self.refresh()

    def bridge_changed(self, state):
        self.refresh()

    def refresh(self):
        state = self.win.qq
        self._refresh_group_status()
        active = SNOWLUMA in self.win.worker.app.available
        self.bridge.setEnabled(self.win.started and state != "closing" and active)
        self.bridge.setText("启动 QQ 桥接" if state == "off" else "断开 QQ 桥接")
        self.bridge.setAccessibleName(self.bridge.text())
        self.auto.setEnabled(active)
        self.save_button.setEnabled(state == "off")
        running = "snowluma" in self.win.services.processes
        self.snow.setText("停止 SnowLuma" if running else "启动 SnowLuma")
        self.snow.setEnabled(running or not self.console.health.get("snowluma"))
        self.status.setText("    ·    ".join(self.console.values[key].text()
                             for key in ("snowluma", "onebot", "bridge")))
        health = self.console.health
        message = ""
        if not active and self.win.started:
            message = "QQ 桥接没有加载。请在插件管理中启用并重启应用。"
        elif state == "online":
            message = "当前机器人身份已核验。QQ 回复在 OneBot 确认后才会加入上下文。"
        elif self.config_error or not (self.config.allowed_private_ids or self.config.allowed_group_ids
                                       or self.config.allow_all_private):
            message = "请先检查下方的本机地址与白名单，再保存 QQ 配置。"
        elif health.get("onebot") is False and health.get("snowluma"):
            account = "绑定的机器人账号" if self.win.owner else "机器人账号"
            message = ("管理页已启动，消息端口还未就绪。请打开 SnowLuma 配置页面，确认已登录"
                       + account + "，并已开启与下方地址一致的正向 WebSocket 服务。")
        elif health.get("onebot") and state == "off":
            message = "OneBot 端口可达。启动 QQ 桥接后才会核验登录身份并开始收发消息。"
        elif state == "retrying":
            message = "正在重连。请核对本机 WebSocket 地址及 Token，或断开后修改配置。"
        self.guidance.setVisible(bool(message))
        self.guidance.setText(message)

    def save(self):
        if self.win.qq != "off":
            self.feedback.setText("请先断开 QQ 桥接。")
            return
        if self.allow_all.isChecked() and not self.config.allow_all_private:
            if QMessageBox.question(self.win, "开放私聊", "允许名单以外的 QQ 用户向当前模型发送消息？",
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
        if self.config_error and QMessageBox.question(
            self.win, "重建本机配置", "之前的配置无法读取，确认用当前表单保存本机 QQ 设置？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            groups = parse_ids(self.groups.text())
            values = dict(ws_url=self.ws.text().strip(), allowed_private_ids=parse_ids(self.private.text()),
                          allowed_group_ids=groups, allow_all_private=self.allow_all.isChecked(),
                          group_participation={str(g): self._modes[g] for g in groups if g in self._modes},
                          group_context_messages={str(g): self._sizes[g] for g in groups if g in self._sizes},
                          group_features={str(g): sorted(self._features[g]) for g in groups if self._features.get(g)},
                          private_voice_enabled=self.private_voice.isChecked(),
                          group_voice_enabled=self.group_voice.isChecked(),
                          private_cooldown_seconds=self.private_interval.value(),
                          group_cooldown_seconds=self.group_interval.value(),
                          private_max_replies_per_hour=self.private_limit.value(),
                          group_max_replies_per_hour=self.group_limit.value(),
                          private_max_reply_parts=self.parts.value(), quiet_seconds=self.config.quiet_seconds)
            self.config = save_config(values, self.token.text().strip(),
                                      owner=self.win.owner.user if self.win.owner else None)
        except ValueError as error:
            self.feedback.setText(str(error))
            return
        except OSError:
            self.feedback.setText("无法保存，请检查数据目录。")
            return
        self.config_error = False
        self._modes = dict(self.config.group_participation)
        self._sizes = dict(self.config.group_context_messages)
        self._features = {gid: frozenset(items) for gid, items in self.config.group_features}
        self._refresh_group_status()
        self.token.clear()
        self._token_hint()
        self.console.ports.check()
        self.feedback.setText("QQ 配置已保存。点击启动 QQ 桥接后生效。")
        self.win.notify("QQ 配置已保存。")
