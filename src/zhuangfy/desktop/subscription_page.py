"""Desktop settings for the independent ChatGPT subscription reply route."""
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QFormLayout, QLabel, QPushButton, QWidget

from .model_combo_box import ModelComboBox
from .settings_worker import SettingsWorker
from zhuangfy.llm import chatgpt_subscription as subscription
from zhuangfy.llm.providers import ModelRequestError


class SubscriptionWorker(SettingsWorker):
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, action):
        super().__init__()
        self.action = action

    def run(self):
        try:
            self.completed.emit(self.action())
        except (ValueError, ModelRequestError) as error:
            self.failed.emit(str(error))
        except Exception:
            self.failed.emit("操作失败。请检查网络和 ChatGPT 授权，然后重试。")


class SubscriptionPage(QWidget):
    saved = Signal()
    catalog_changed = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.worker = None
        layout = QFormLayout(self)
        description = QLabel("连接后，可从任务分配直接选择账号可用模型。"
                             "使用订阅模型时，角色卡、选定的对话上下文和本轮资料会发给 OpenAI。")
        description.setWordWrap(True)
        layout.addRow(description)
        self.status = QLabel("已连接" if subscription.connected() else "尚未连接")
        self.status.setWordWrap(True)
        layout.addRow(self.status)
        self.models = ModelComboBox()
        self.models.setEditable(True)
        self.enabled = QCheckBox("未配置回复任务时，桌面优先使用订阅")
        enabled, model, effort = subscription.desktop_selection()
        self.enabled.setChecked(enabled)
        self.models.setCurrentText(model)
        self.controls = []
        self._button(layout, "Continue with ChatGPT", self.connect_account)
        self._button(layout, "断开本机连接", self.disconnect_account)
        self._button(layout, "刷新账号模型", self.fetch_models)
        self.legacy_options = QWidget(self)
        legacy = QFormLayout(self.legacy_options)
        legacy.addRow("回复模型", self.models)
        self.effort = ModelComboBox()
        self.models.currentTextChanged.connect(self._refresh_efforts)
        self._refresh_efforts(model)
        self.effort.setCurrentIndex(max(0, self.effort.findData(effort)))
        legacy.addRow("推理等级", self.effort)
        legacy.addRow(self.enabled)
        self._button(legacy, "保存桌面专用设置", self.save)
        button = QPushButton("原桌面专用设置")
        button.setCheckable(True)
        button.toggled.connect(self.legacy_options.setVisible)
        layout.addRow(button)
        layout.addRow(self.legacy_options)
        self.legacy_options.hide()

    def _refresh_efforts(self, model):
        selected = self.effort.currentData()
        choices = subscription.reasoning_levels(model.strip())
        self.effort.clear()
        self.effort.addItem("模型默认", "")
        for level in choices:
            self.effort.addItem(level, level)
        self.effort.setCurrentIndex(max(0, self.effort.findData(selected)))
        self.effort.setEnabled(bool(choices))

    def _button(self, layout, label, action):
        button = QPushButton(label, self)
        button.clicked.connect(action)
        self.controls.append(button)
        layout.addRow(button)

    def connect_account(self):
        def connect_and_list():
            subscription.sign_in()
            return subscription.list_models(15)
        self._start(connect_and_list, "请在浏览器完成 SpringsReturn 授权…")

    def fetch_models(self):
        self._start(lambda: subscription.list_models(15), "正在读取账号可用模型…")

    def disconnect_account(self):
        self._start(subscription.disconnect, "正在断开本机连接…")

    def _start(self, action, detail):
        if self.worker is not None:
            return
        self.status.setText(detail)
        for button in self.controls:
            button.setEnabled(False)
        self.worker = SubscriptionWorker(action)
        self.worker.completed.connect(self._completed)
        self.worker.failed.connect(self.status.setText)
        self.worker.finished.connect(self._finished)
        self.worker.start()

    def _completed(self, models):
        if models is not None:
            selected = self.models.currentText()
            self.models.blockSignals(True)
            try:
                self.models.clear()
                self.models.addItems(models)
                self.models.setCurrentText(selected or (models[0] if models else ""))
            finally:
                self.models.blockSignals(False)
            self._refresh_efforts(self.models.currentText())
            self.status.setText(f"已连接 · {len(models)} 个账号模型")
            self.catalog_changed.emit(models)
        elif subscription.connected():
            self.status.setText("已连接 · 可以获取账号模型列表")
        else:
            self.enabled.setChecked(False)
            self.catalog_changed.emit([])
            self.status.setText("本机连接已断开，可在 ChatGPT 设置 → 用量撤销应用授权。")

    def _finished(self):
        self.saved.emit()
        self.worker = None
        for button in self.controls:
            button.setEnabled(True)

    def save(self):
        try:
            subscription.save_desktop_selection(
                self.enabled.isChecked(), self.models.currentText(), self.effort.currentData())
            self.status.setText("已保存。已分配的回复任务优先，桌面专用设置只在未分配时生效。")
            self.saved.emit()
        except ValueError as error:
            self.status.setText(str(error))
        except OSError:
            self.status.setText("无法保存 ChatGPT 订阅设置。")
