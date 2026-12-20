"""Provider → model → function allocation UI for ZhuangFY."""
from __future__ import annotations

from dataclasses import replace
import re

from PySide6.QtCore import QSize, Qt, QThread, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QPushButton, QDoubleSpinBox, QSpinBox, QTableWidget, QTableWidgetItem,
    QStyledItemDelegate, QStyle, QStyleOptionViewItem, QTabWidget, QVBoxLayout, QGridLayout, QScrollArea, QFrame,
    QWidget,
)

from llm import (LlmSettings, PROVIDERS, PROVIDER_BASE_URLS,
                 PROVIDER_DEFAULT_MODELS, PROVIDER_SUGGESTED_MODELS, load_key)
from branding import APP_NAME
from model_catalog import ModelCatalogWorker
from model_combo_box import ModelComboBox
from subscription_page import SubscriptionPage
from model_routes import MAX_ROUTES, load_route_key
from zhuangfy.llm import chatgpt_subscription as subscription
from zhuangfy.llm.model_registry import (
    MAX_MODELS, MAX_PROVIDERS, ModelRegistry, ProviderConnection,
    RegisteredModel, load_provider_key, load_registry,
    save_assignments as persist_registry, save_provider_key,
)
from zhuangfy.llm.model_probe import describe_probe_error, probe_model
from zhuangfy.observability.activity_log import log_event

STAGE_LABELS = {"reply": "回复模型", "planner": "Planner 思考", "vision": "图片识别",
                "memory": "记忆整理"}
THINKING_LABELS = (("沿用模型默认", "auto"), ("启用", "enabled"), ("关闭", "disabled"))

THEME = """
    QWidget#modelManagement { background: #f4f6fa; color: #263247; }
    QDialog { background: #f4f6fa; color: #263247; }
    QTabWidget::pane { border: 1px solid #dce4f0; background: white; border-radius: 10px; }
    QTabBar::tab { background: #e9eef6; color: #536784; padding: 9px 24px;
                   border: 1px solid #dce4f0; }
    QTabBar::tab:selected { background: white; color: #3d5cc4;
                            border-bottom: 2px solid #5269c8; }
    QListWidget, QTableWidget { background: white; border: 1px solid #dce4f0;
                                border-radius: 7px; alternate-background-color: #f7f9fc; }
    QListWidget::item { padding: 8px; }
    QListWidget::item:selected, QTableWidget::item:selected { background: #e1e9fa; color: #263d76; }
    QPushButton { background: #edf1f8; color: #30405d; border: 1px solid #dce4ef;
                  border-radius: 8px; padding: 6px 13px; }
    QPushButton:hover { background: #e2e9f6; }
    QPushButton[primary="true"] { background: #5269c8; color: white; border-color: #5269c8; }
    QLineEdit, QSpinBox, QDoubleSpinBox { background: #fbfcfe;
        border: 1px solid #cdd7e5; border-radius: 9px; padding: 6px 9px; }
    QComboBox { background: #fbfcfe; border: 1px solid #cdd7e5;
        border-radius: 10px; padding: 8px 31px 8px 12px; min-height: 19px; }
    QComboBox:hover { border-color: #a1b0cd; }
    QComboBox:focus, QComboBox:on { border-color: #6078cb; }
    QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: center right;
        width: 29px; border: none; background: transparent; }
    QComboBox::down-arrow { image: none; width: 0px; height: 0px; }
    QComboBox QLineEdit { border: none; background: transparent; padding: 0px; }
    QLabel#assignmentFieldLabel { color: #536784; }
    QWidget#assignmentFields, QScrollArea#assignmentScroll { background: white; border: none; }
    QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled,
    QDoubleSpinBox:disabled, QCheckBox:disabled { color: #8795aa; border-color: #dce4ef; }
"""


def _button(label: str, callback, *, primary: bool = False) -> QPushButton:
    button = QPushButton(label)
    button.setProperty("primary", primary)
    button.clicked.connect(callback)
    return button


class ProviderCountDelegate(QStyledItemDelegate):
    """Keep the provider's model count aligned to the list's right edge."""

    def paint(self, painter, option, index) -> None:
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        styled.text = ""
        style = styled.widget.style() if styled.widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, styled, painter, styled.widget)
        painter.save()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        painter.setPen(QColor("#263d76") if selected else
                       option.palette.color(QPalette.ColorRole.Text))
        painter.drawText(option.rect.adjusted(12, 0, -42, 0),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         str(index.data(Qt.ItemDataRole.DisplayRole)))
        painter.drawText(option.rect.adjusted(0, 0, -12, 0),
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                         str(index.data(Qt.ItemDataRole.UserRole + 1)))
        painter.restore()


class ModelProbeWorker(QThread):
    checked = Signal(str, bool, str)

    def __init__(self, connection: ProviderConnection, model: RegisteredModel):
        # Keep the request alive if the settings page closes mid-test.
        super().__init__(QApplication.instance())
        self.connection = connection
        self.model = model

    def run(self) -> None:
        try:
            result = probe_model(self.connection, self.model)
            answer = result.answer.replace("\r", " ").replace("\n", " ").strip()
            detail = f"连接正常 · {result.elapsed_seconds:.1f} 秒 · 返回：{answer[:120]}"
            self.checked.emit(self.model.id, True, detail)
        except (OSError, ValueError, RuntimeError) as error:
            self.checked.emit(self.model.id, False, describe_probe_error(error))


class ProviderDialog(QDialog):
    def __init__(self, connection: ProviderConnection | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("编辑模型供应商" if connection else "添加模型供应商")
        self.setStyleSheet(THEME)
        self.resize(580, 280)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.kind = ModelComboBox()
        for kind, label in PROVIDERS.items():
            self.kind.addItem(label, kind)
        if connection:
            self.kind.setCurrentIndex(max(0, self.kind.findData(connection.kind)))
        self.name = QLineEdit(connection.name if connection else "")
        self.base_url = QLineEdit(connection.base_url if connection else "")
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText("已有密钥可留空保留；新密钥只存本机")
        self.kind.currentIndexChanged.connect(self._template_changed)
        form.addRow("供应商模板", self.kind)
        form.addRow("名称", self.name)
        form.addRow("API Base URL", self.base_url)
        form.addRow("API Key", self.key)
        layout.addLayout(form)
        note = QLabel("同一供应商连接下的模型共享 API 地址与密钥；密钥不会写进模型目录。")
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.base_url.setReadOnly(self.kind.currentData() in PROVIDER_BASE_URLS)
        if not connection:
            self._template_changed()

    def _template_changed(self, _index: int = -1) -> None:
        kind = self.kind.currentData()
        self.base_url.setReadOnly(kind in PROVIDER_BASE_URLS)
        if kind in PROVIDER_BASE_URLS:
            self.base_url.setText(PROVIDER_BASE_URLS[kind])
        elif not self.base_url.text().strip():
            self.base_url.setText("http://127.0.0.1:11434/v1")
        if not self.name.text().strip() or self.name.text() in PROVIDERS.values():
            self.name.setText(PROVIDERS.get(kind, "自定义供应商"))

    def values(self, identifier: str) -> tuple[ProviderConnection, str]:
        return (ProviderConnection(identifier, self.name.text().strip(),
                                   self.kind.currentData(), self.base_url.text().strip()).validated(),
                self.key.text().strip())

    def accept(self) -> None:
        try:
            self.values("provider_preview")
            if "\r" in self.key.text() or "\n" in self.key.text():
                raise ValueError("API Key 不能包含换行")
        except ValueError as error:
            QMessageBox.warning(self, "供应商配置无效", str(error))
            return
        super().accept()


class ModelDialog(QDialog):
    def __init__(self, registry: ModelRegistry, model: RegisteredModel | None = None,
                 selected_provider: str = "", parent=None):
        super().__init__(parent)
        self.registry = registry
        self.original_model = model
        self.worker = None
        self.setWindowTitle("编辑模型" if model else "添加模型")
        self.setStyleSheet(THEME)
        self.resize(760, 610)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit(model.name if model else "")
        self.identifier = QLineEdit(model.id if model else "")
        self.identifier.setPlaceholderText("例如 kimi_k26 或 deepseek_v4_pro")
        self.identifier.setReadOnly(model is not None)
        self.provider = ModelComboBox()
        for connection in registry.providers:
            self.provider.addItem(connection.name, connection.id)
        chosen = model.provider_id if model else selected_provider
        self.provider.setCurrentIndex(max(0, self.provider.findData(chosen)))
        self.model_id = ModelComboBox()
        self.model_id.setEditable(True)
        self.model_id.setMaxVisibleItems(20)
        self.model_id.setCurrentText(model.model_id if model else "")
        self.fetch_button = _button("获取模型列表", self.fetch_models)
        remote_row = QHBoxLayout()
        remote_row.addWidget(self.model_id, 1)
        remote_row.addWidget(self.fetch_button)
        self.enabled = QCheckBox("启用模型")
        self.enabled.setChecked(model.enabled if model else True)
        form.addRow("模型名称", self.name)
        form.addRow("模型标识符", self.identifier)
        form.addRow("供应商", self.provider)
        form.addRow("API 模型 ID", remote_row)
        form.addRow("状态", self.enabled)
        layout.addLayout(form)
        self.fetch_state = QLabel(f"模型标识符在 {APP_NAME} 内唯一。API 模型 ID 是供应商接口实际使用的名称。")
        self.fetch_state.setWordWrap(True)
        layout.addWidget(self.fetch_state)
        layout.addWidget(QLabel("参考价格（暂不可编辑）"))
        prices = QHBoxLayout()
        for caption in ("输入 ¥/M", "输出 ¥/M", "缓存 ¥/M"):
            column = QVBoxLayout()
            field = QDoubleSpinBox()
            field.setRange(0, 100000)
            field.setDecimals(2)
            field.setEnabled(False)
            field.setFixedWidth(110)
            column.addWidget(QLabel(caption))
            column.addWidget(field)
            prices.addLayout(column)
        prices.addStretch()
        layout.addLayout(prices)
        layout.addWidget(QLabel("模型能力与参数"))
        options = QFormLayout()
        self.thinking = ModelComboBox()
        for label, value in THINKING_LABELS:
            self.thinking.addItem(label, value)
        self.thinking.setCurrentIndex(max(0, self.thinking.findData(
            model.thinking if model else "auto")))
        options.addRow("思考模式", self.thinking)
        self.web_search = QCheckBox("启用联网搜索（DeepSeek Responses API）")
        self.web_search.setEnabled(False)
        self.web_search.setToolTip("当前请求仍使用 chat/completions；接入 Responses API 后开放。")
        options.addRow("联网搜索", self.web_search)
        self.reasoning_effort = ModelComboBox()
        self.model_id.currentTextChanged.connect(self._refresh_efforts)
        options.addRow("思考力度", self.reasoning_effort)
        self.temperature = QDoubleSpinBox()
        self.temperature.setRange(0, 2)
        self.temperature.setSingleStep(0.1)
        self.temperature.setValue(1.0)
        self.temperature.setEnabled(False)
        options.addRow("自定义模型温度", self.temperature)
        self.max_tokens = QSpinBox()
        self.max_tokens.setRange(1, 393216)
        self.max_tokens.setValue(8192)
        self.max_tokens.setEnabled(False)
        options.addRow("自定义最大 Token", self.max_tokens)
        layout.addLayout(options)
        pending = QLabel("温度与最大 Token 暂不可设置。ChatGPT 订阅可按模型设置推理等级。")
        pending.setWordWrap(True)
        layout.addWidget(pending)
        self.provider.currentIndexChanged.connect(self._provider_changed)
        self._provider_changed()
        self.reasoning_effort.setCurrentIndex(max(0, self.reasoning_effort.findData(
            model.reasoning_effort if model else "")))
        if not model:
            self.model_id.setCurrentText(PROVIDER_DEFAULT_MODELS.get(self._connection().kind, ""))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _connection(self) -> ProviderConnection:
        return next(p for p in self.registry.providers if p.id == self.provider.currentData())

    def _provider_changed(self, _index: int = -1) -> None:
        connection = self._connection()
        value = self.model_id.currentText().strip()
        choices = PROVIDER_SUGGESTED_MODELS.get(connection.kind, [])
        self.model_id.clear()
        self.model_id.addItems(choices)
        self.model_id.setCurrentText(value or PROVIDER_DEFAULT_MODELS.get(connection.kind, ""))
        self._refresh_efforts()
        thinking_supported = connection.kind in {"deepseek", "siliconflow"}
        self.thinking.setEnabled(thinking_supported)
        self.thinking.setToolTip("通过当前 chat/completions 接口设置" if thinking_supported
                                else "当前供应商尚未接入手动思考模式")
        if not thinking_supported:
            self.thinking.setCurrentIndex(0)

    def _refresh_efforts(self, _model="") -> None:
        choices = (subscription.reasoning_levels(self.model_id.currentText().strip())
                   if self._connection().kind == subscription.PROVIDER else ())
        selected = self.reasoning_effort.currentData()
        self.reasoning_effort.clear()
        self.reasoning_effort.addItem("模型默认", "")
        for effort in choices:
            self.reasoning_effort.addItem(effort, effort)
        self.reasoning_effort.setCurrentIndex(max(0, self.reasoning_effort.findData(selected)))
        self.reasoning_effort.setEnabled(bool(choices))

    def fetch_models(self) -> None:
        if self.worker is not None:
            return
        try:
            provider = self._connection()
            settings = LlmSettings(provider.kind, provider.base_url,
                                   self.model_id.currentText().strip() or "_" ).validated()
            key = (load_route_key(self.original_model.id, provider.kind, provider.base_url)
                   if self.original_model else "")
            if provider.kind != subscription.PROVIDER:
                key = (key or load_provider_key(provider.id, provider.kind, provider.base_url)
                       or load_key(provider.kind))
            worker = ModelCatalogWorker(settings, key)
            self.worker = worker
            self.fetch_button.setEnabled(False)
            self.fetch_state.setText("正在获取模型列表…")
            worker.loaded.connect(self._models_loaded)
            worker.failed.connect(self.fetch_state.setText)
            worker.finished.connect(self._models_finished)
            worker.start()
        except (OSError, ValueError) as error:
            self.fetch_state.setText(str(error))

    def _models_loaded(self, choices: list[str]) -> None:
        selected = self.model_id.currentText()
        self.model_id.blockSignals(True)
        try:
            self.model_id.clear()
            self.model_id.addItems(choices)
            self.model_id.setCurrentText(selected)
        finally:
            self.model_id.blockSignals(False)
        self._refresh_efforts()
        self.fetch_state.setText(f"获取到 {len(choices)} 个模型；仍可手动填写 API 模型 ID。")
        self.model_id.showPopup()

    def _models_finished(self) -> None:
        worker = self.worker
        self.worker = None
        self.fetch_button.setEnabled(True)
        if worker is not None:
            worker.deleteLater()

    def values(self) -> RegisteredModel:
        return RegisteredModel(self.identifier.text().strip(), self.name.text().strip(),
                               self.provider.currentData(), self.model_id.currentText().strip(),
                               self.enabled.isChecked(), self.thinking.currentData(),
                               self.reasoning_effort.currentData() or "").validated()

    def accept(self) -> None:
        try:
            model = self.values()
            if self.original_model is None and any(m.id == model.id for m in self.registry.models):
                raise ValueError("模型标识符已存在，请换一个唯一名称")
            connection = self._connection()
            LlmSettings(connection.kind, connection.base_url, model.model_id).validated()
        except ValueError as error:
            QMessageBox.warning(self, "模型配置无效", str(error))
            return
        super().accept()


class ModelManagementPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("modelManagement")
        self.registry = load_registry()
        self._probe_worker: ModelProbeWorker | None = None
        outer = QVBoxLayout(self)
        title = QLabel("模型管理")
        title.setObjectName("pageTitle")
        outer.addWidget(title)
        self._catalog = []
        self._drafts = {}
        self._expanded_rows = {}
        self._showing_stage = None
        self.tabs = QTabWidget()
        self.tabs.addTab(self._assignment_tab(), "任务分配")
        self.connection_tabs = QTabWidget()
        self.connection_tabs.addTab(self._models_tab(), "API 与已保存模型")
        self.subscription_page = SubscriptionPage(self)
        self.subscription_page.catalog_changed.connect(self._update_catalog)
        self.connection_tabs.addTab(self.subscription_page, "ChatGPT 订阅")
        self.tabs.addTab(self.connection_tabs, "供应商与账号")
        self.tabs.currentChanged.connect(lambda index: self._capture_assignment() if index != 0 else None)
        outer.addWidget(self.tabs, 1)
        self.feedback = QLabel("")
        self.feedback.setObjectName("muted")
        self.feedback.setWordWrap(True)
        outer.addWidget(self.feedback)
        self.setStyleSheet(THEME)
        self.refresh()

    def _register_subscription_model(self, registry: ModelRegistry, model_id: str) -> tuple[ModelRegistry, str]:
        provider = next((item for item in registry.providers if item.kind == subscription.PROVIDER), None)
        if provider is None:
            used = {item.id for item in registry.providers}
            provider_id = next(name for name in ("chatgpt_subscription", *(f"chatgpt_subscription_{n}" for n in range(2, 100)))
                               if name not in used)
            provider = ProviderConnection(provider_id, "ChatGPT 订阅", subscription.PROVIDER, subscription.BASE_URL)
            registry = replace(registry, providers=registry.providers + (provider,))
        model = next((item for item in registry.models
                      if item.provider_id == provider.id and item.model_id == model_id), None)
        if model is None:
            stem = "chatgpt_" + re.sub(r"[^a-z0-9]+", "_", model_id.lower()).strip("_")[:27]
            used = {item.id for item in registry.models}
            identifier = next(name for name in (stem, *(f"{stem}_{n}" for n in range(2, 100))) if name not in used)
            model = RegisteredModel(identifier, model_id, provider.id, model_id)
            registry = replace(registry, models=registry.models + (model,))
        return registry, model.id

    def _update_catalog(self, models: list[str]) -> None:
        self._capture_assignment()
        self._catalog = models
        self.refresh_assignment()

    def _models_tab(self) -> QWidget:
        tab = QWidget()
        layout = QHBoxLayout(tab)
        left = QVBoxLayout()
        left.addWidget(QLabel("模型厂商"))
        self.providers = QListWidget()
        self.providers.setItemDelegate(ProviderCountDelegate(self.providers))
        self.providers.currentRowChanged.connect(self.refresh_models)
        left.addWidget(self.providers, 1)
        left.addWidget(_button("＋ 添加厂商", self.add_provider, primary=True))
        left.addWidget(_button("编辑厂商", self.edit_provider))
        left.addWidget(_button("移除厂商", self.remove_provider))
        layout.addLayout(left, 1)
        right = QVBoxLayout()
        actions = QHBoxLayout()
        actions.addWidget(QLabel("已登记模型"))
        actions.addStretch()
        actions.addWidget(_button("＋ 添加模型", self.add_model, primary=True))
        right.addLayout(actions)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(("使用", "模型名称", "模型标识符", "供应商", "操作"))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 50)
        self.table.setColumnWidth(4, 178)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.cellDoubleClicked.connect(lambda *_: self.edit_model())
        right.addWidget(self.table, 1)
        layout.addLayout(right, 3)
        return tab

    def _assignment_tab(self) -> QWidget:
        tab = QWidget()
        layout = QHBoxLayout(tab)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(24)
        self.stages = QListWidget()
        self.stages.setMinimumWidth(150)
        self.stages.setMaximumWidth(215)
        self.stages.setSpacing(4)
        for stage in STAGE_LABELS:
            item = QListWidgetItem(STAGE_LABELS[stage])
            item.setSizeHint(QSize(0, 58))
            self.stages.addItem(item)
        self.stages.currentRowChanged.connect(self._change_stage)
        layout.addWidget(self.stages, 1)
        right = QVBoxLayout()
        right.setSpacing(12)
        self.stage_title = QLabel()
        self.stage_title.setObjectName("cardTitle")
        right.addWidget(self.stage_title)
        self.stage_note = QLabel()
        self.stage_note.setObjectName("muted")
        self.stage_note.setWordWrap(True)
        right.addWidget(self.stage_note)

        scroll = QScrollArea()
        scroll.setObjectName("assignmentScroll")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        fields = QWidget()
        fields.setObjectName("assignmentFields")
        rows = QVBoxLayout(fields)
        rows.setContentsMargins(0, 3, 6, 3)
        rows.setSpacing(18)
        self.assignment_boxes = []
        self.assignment_efforts = []
        self.assignment_rows = []
        for index in range(MAX_ROUTES):
            row = QWidget()
            grid = QGridLayout(row)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(6)
            grid.setColumnStretch(0, 3)
            grid.setColumnStretch(1, 2)
            model = ModelComboBox()
            model.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            model.setMinimumContentsLength(12)
            effort = ModelComboBox()
            label = QLabel("首选模型" if index == 0 else f"备用模型 {index}")
            effort_label = QLabel("推理等级")
            for caption, box in ((label, model), (effort_label, effort)):
                caption.setObjectName("assignmentFieldLabel")
                caption.setBuddy(box)
            model.setAccessibleName(label.text())
            effort.setAccessibleName(label.text() + "推理等级")
            self.assignment_boxes.append(model)
            self.assignment_efforts.append(effort)
            self.assignment_rows.append(row)
            model.currentIndexChanged.connect(lambda _value, row=index: self._set_assignment_efforts(row))
            grid.addWidget(label, 0, 0)
            grid.addWidget(effort_label, 0, 1)
            grid.addWidget(model, 1, 0)
            grid.addWidget(effort, 1, 1)
            rows.addWidget(row)
        actions = QHBoxLayout()
        actions.setSpacing(10)
        actions.addWidget(_button("管理账号与模型", self._open_subscription))
        self.add_fallback = _button("添加备用模型", self._show_next_candidate)
        actions.addWidget(self.add_fallback)
        actions.addStretch()
        actions.addWidget(_button("保存任务分配", self.save_function_assignment, primary=True))
        rows.addLayout(actions)
        rows.addStretch()
        scroll.setWidget(fields)
        right.addWidget(scroll, 1)
        layout.addLayout(right, 3)
        return tab

    def _show_next_candidate(self):
        self._capture_assignment()
        stage = self._showing_stage
        self._expanded_rows[stage] = self._visible_candidate_count(stage) + 1
        self.refresh_assignment()

    def _visible_candidate_count(self, stage):
        if stage == "memory":
            return 1
        selected = self._drafts.get(stage, ())
        last_used = max((index + 1 for index, (choice, _) in enumerate(selected) if choice),
                        default=len(getattr(self.registry, stage)))
        return min(MAX_ROUTES, max(2, last_used, self._expanded_rows.get(stage, 0)))

    def _open_subscription(self):
        self.tabs.setCurrentWidget(self.connection_tabs)
        self.connection_tabs.setCurrentWidget(self.subscription_page)

    def refresh(self) -> None:
        selected = (self.providers.currentItem().data(Qt.ItemDataRole.UserRole)
                    if self.providers.currentItem() else "")
        self.providers.blockSignals(True)
        self.providers.clear()
        self._add_provider_item("全部", len(self.registry.models), "")
        for connection in self.registry.providers:
            count = sum(model.provider_id == connection.id for model in self.registry.models)
            self._add_provider_item(connection.name, count, connection.id)
        chosen = next((i for i in range(self.providers.count())
                       if self.providers.item(i).data(Qt.ItemDataRole.UserRole) == selected), 0)
        self.providers.setCurrentRow(chosen)
        self.providers.blockSignals(False)
        self.refresh_models()
        if self.stages.currentRow() < 0:
            self.stages.setCurrentRow(0)
        else:
            self.refresh_assignment()

    def _add_provider_item(self, name: str, count: int, identifier: str) -> None:
        item = QListWidgetItem(name)
        item.setData(Qt.ItemDataRole.UserRole, identifier)
        item.setData(Qt.ItemDataRole.UserRole + 1, count)
        item.setSizeHint(QSize(0, 36))
        self.providers.addItem(item)

    def refresh_models(self, _index: int = -1) -> None:
        item = self.providers.currentItem()
        selected = item.data(Qt.ItemDataRole.UserRole) if item else ""
        visible = [m for m in self.registry.models if not selected or m.provider_id == selected]
        names = {p.id: p.name for p in self.registry.providers}
        self.table.setRowCount(len(visible))
        for row, model in enumerate(visible):
            self.table.setRowHeight(row, 49)
            for col, text in enumerate(("●" if model.enabled else "○", model.name,
                                        model.id, names[model.provider_id])):
                cell = QTableWidgetItem(text)
                cell.setData(Qt.ItemDataRole.UserRole, model.id)
                if col == 1:
                    cell.setToolTip(f"API 模型 ID：{model.model_id}\n思考：{model.thinking}")
                self.table.setItem(row, col, cell)
            controls = QWidget()
            controls_layout = QHBoxLayout(controls)
            controls_layout.setContentsMargins(2, 1, 2, 1)
            controls_layout.setSpacing(3)
            test_button = QPushButton("测试")
            test_button.setEnabled(self._probe_worker is None)
            test_button.setToolTip("向此模型发送一条内置短请求，验证密钥、模型 ID 与回复接口")
            test_button.clicked.connect(
                lambda _checked=False, identifier=model.id: self.test_model(identifier))
            controls_layout.addWidget(test_button)
            controls_layout.addWidget(_button(
                "编辑", lambda _checked=False, current=row: self._row_action(current, self.edit_model)))
            controls_layout.addWidget(_button(
                "删除", lambda _checked=False, current=row: self._row_action(current, self.remove_model)))
            self.table.setCellWidget(row, 4, controls)

    def test_model(self, identifier: str) -> None:
        if self._probe_worker is not None:
            return
        model = next((item for item in self.registry.models if item.id == identifier), None)
        if model is None:
            return
        connection = next((item for item in self.registry.providers
                           if item.id == model.provider_id), None)
        if connection is None:
            return
        worker = ModelProbeWorker(connection, model)
        self._probe_worker = worker
        self.feedback.setText(f"正在测试 {model.name} 的连接与回复…")
        log_event("模型测试", "开始", f"{connection.name} · {model.name}")
        self.refresh_models()
        worker.checked.connect(self._probe_checked)
        worker.finished.connect(self._probe_finished)
        worker.start()

    def _probe_checked(self, identifier: str, success: bool, detail: str) -> None:
        model = next((item for item in self.registry.models if item.id == identifier), None)
        label = model.name if model else identifier
        status = "成功" if success else "失败"
        self.feedback.setText(f"{label} · {status}：{detail}")
        log_event("模型测试", status, f"{label} · {detail}")

    def _probe_finished(self) -> None:
        worker = self._probe_worker
        self._probe_worker = None
        self.refresh_models()
        if worker is not None:
            worker.deleteLater()

    def _row_action(self, row: int, callback) -> None:
        self.table.selectRow(row)
        callback()

    def _selected_provider(self) -> ProviderConnection | None:
        item = self.providers.currentItem()
        name = item.data(Qt.ItemDataRole.UserRole) if item else ""
        return next((p for p in self.registry.providers if p.id == name), None)

    def _selected_model(self) -> RegisteredModel | None:
        row = self.table.currentRow()
        if row < 0 or self.table.item(row, 0) is None:
            return None
        identifier = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        return next((m for m in self.registry.models if m.id == identifier), None)

    def _save(self, value: ModelRegistry, key: tuple[ProviderConnection, str] | None = None) -> bool:
        try:
            value.validated()
            if key and key[1]:
                save_provider_key(key[0].id, key[1], key[0].kind, key[0].base_url)
            persist_registry(value)
        except (OSError, ValueError, TypeError, KeyError) as error:
            QMessageBox.warning(self, "保存失败", str(error))
            return False
        self.registry = value
        self.refresh()
        self.feedback.setText("模型管理已保存；QQ 桥接读取新路由需重启连接，记忆服务需重新启动。")
        return True

    def add_provider(self) -> None:
        if len(self.registry.providers) >= MAX_PROVIDERS:
            QMessageBox.information(self, "供应商数量", "最多添加 12 个供应商连接。")
            return
        dialog = ProviderDialog(parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        used = {p.id for p in self.registry.providers}
        identifier = next(f"provider_{i}" for i in range(1, 100) if f"provider_{i}" not in used)
        try:
            connection, key = dialog.values(identifier)
            self._save(replace(self.registry, providers=self.registry.providers + (connection,)),
                       (connection, key))
        except ValueError as error:
            QMessageBox.warning(self, "供应商配置无效", str(error))

    def edit_provider(self) -> None:
        current = self._selected_provider()
        if current is None:
            return
        if current.kind == subscription.PROVIDER:
            self._open_subscription()
            return
        dialog = ProviderDialog(current, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            changed, key = dialog.values(current.id)
            updated = tuple(changed if p.id == current.id else p for p in self.registry.providers)
            self._save(replace(self.registry, providers=updated), (changed, key))
        except ValueError as error:
            QMessageBox.warning(self, "供应商配置无效", str(error))

    def remove_provider(self) -> None:
        current = self._selected_provider()
        if current is None:
            return
        if any(m.provider_id == current.id for m in self.registry.models):
            QMessageBox.information(self, "无法移除", "请先移除这个供应商下的模型。")
            return
        self._save(replace(self.registry, providers=tuple(p for p in self.registry.providers
                                                          if p.id != current.id)))

    def add_model(self) -> None:
        if not self.registry.providers:
            QMessageBox.information(self, "先添加供应商", "请先建立一个模型供应商连接。")
            return
        if len(self.registry.models) >= MAX_MODELS:
            QMessageBox.information(self, "模型数量", "最多登记 40 个模型。")
            return
        current = self._selected_provider()
        dialog = ModelDialog(self.registry, selected_provider=current.id if current else "", parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            model = dialog.values()
            self._save(replace(self.registry, models=self.registry.models + (model,)))
        except ValueError as error:
            QMessageBox.warning(self, "模型配置无效", str(error))

    def edit_model(self) -> None:
        current = self._selected_model()
        if current is None:
            return
        dialog = ModelDialog(self.registry, current, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            model = dialog.values()
            self._save(replace(self.registry, models=tuple(model if m.id == current.id else m
                                                           for m in self.registry.models)))
        except ValueError as error:
            QMessageBox.warning(self, "模型配置无效", str(error))

    def remove_model(self) -> None:
        current = self._selected_model()
        if current is None:
            return
        assigned = any(current.id in getattr(self.registry, stage) for stage in
                       ("planner", "reply", "vision")) or current.id == self.registry.memory
        if assigned:
            QMessageBox.information(self, "模型正在使用", "请先在功能分配中移除这个模型。")
            return
        self._save(replace(self.registry, models=tuple(m for m in self.registry.models
                                                       if m.id != current.id)))

    def _capture_assignment(self) -> None:
        if self._showing_stage is not None:
            self._drafts[self._showing_stage] = tuple(
                (box.currentData(), effort.currentData())
                for box, effort in zip(self.assignment_boxes, self.assignment_efforts))

    def _change_stage(self, _index: int) -> None:
        self._capture_assignment()
        self.refresh_assignment()

    def _subscription_model_id(self, choice: str) -> str:
        if choice.startswith("subscription:"):
            return choice.split(":", 1)[1]
        model = next((item for item in self.registry.models if item.id == choice), None)
        if model and any(p.id == model.provider_id and p.kind == subscription.PROVIDER
                         for p in self.registry.providers):
            return model.model_id
        return ""

    def _set_assignment_efforts(self, row: int, selected=None) -> None:
        model_id = self._subscription_model_id(self.assignment_boxes[row].currentData() or "")
        box = self.assignment_efforts[row]
        box.clear()
        if not model_id:
            box.addItem("由模型设置", None)
            box.setEnabled(False)
            return
        levels = subscription.reasoning_levels(model_id)
        model = next((item for item in self.registry.models
                      if item.id == self.assignment_boxes[row].currentData()), None)
        inherited = model.reasoning_effort if model else ""
        box.addItem(f"沿用模型设置（{inherited or '默认'}）", None)
        if levels:
            box.addItem("模型默认", "")
        for level in levels:
            box.addItem(level, level)
        box.setCurrentIndex(max(0, box.findData(selected)))
        box.setEnabled(bool(levels))

    def refresh_assignment(self) -> None:
        models = {m.id: m for m in self.registry.models}
        for index, (stage, label) in enumerate(STAGE_LABELS.items()):
            assigned = ((self.registry.memory,) if self.registry.memory else ()) if stage == "memory" else getattr(self.registry, stage)
            primary = models.get(assigned[0]) if assigned else None
            self.stages.item(index).setText(f"{label}\n{primary.name if primary else '未分配'}")
        index = self.stages.currentRow()
        if index < 0:
            return
        stage = tuple(STAGE_LABELS)[index]
        self._showing_stage = stage
        self.stage_title.setText(STAGE_LABELS[stage])
        notes = {
            "reply": "桌面文字、语音和 QQ 的最终回复。候选按行从上到下尝试。",
            "planner": "桌面和 QQ 的行动决策。候选按行从上到下尝试。",
            "vision": "理解消息中的图片。请选择支持图片输入的模型。",
            "memory": "整理长期记忆。更改在记忆服务下次启动时生效。",
        }
        self.stage_note.setText(notes[stage])
        assigned = ((self.registry.memory,) if self.registry.memory else ()) if stage == "memory" else getattr(self.registry, stage)
        overrides = self.registry.stage_efforts.get(stage, {})
        draft = self._drafts.get(stage, tuple((name, overrides.get(name)) for name in assigned))
        providers = {p.id: p for p in self.registry.providers}
        include_subscription = stage in {"reply", "planner"}
        stored_subscriptions = {m.model_id: m.id for m in models.values()
                                if providers[m.provider_id].kind == subscription.PROVIDER}
        visible_count = self._visible_candidate_count(stage)
        self.add_fallback.setVisible(stage != "memory" and visible_count < MAX_ROUTES)
        for position, box in enumerate(self.assignment_boxes):
            choice, effort = draft[position] if position < len(draft) else ("", None)
            if choice and choice.startswith("subscription:"):
                choice = stored_subscriptions.get(self._subscription_model_id(choice), choice)
            box.blockSignals(True)
            try:
                box.clear()
                box.addItem("不使用", "")
                for model in models.values():
                    provider = providers[model.provider_id]
                    if model.enabled and (include_subscription or provider.kind != subscription.PROVIDER):
                        box.addItem(f"{model.name} · {provider.name}", model.id)
                if include_subscription:
                    for model_id in self._catalog:
                        if model_id not in stored_subscriptions:
                            box.addItem(f"{model_id} · ChatGPT 订阅", f"subscription:{model_id}")
                box.setCurrentIndex(max(0, box.findData(choice or "")))
            finally:
                box.blockSignals(False)
            self._set_assignment_efforts(position, effort)
            self.assignment_rows[position].setVisible(position < visible_count)

    def save_function_assignment(self) -> None:
        stage = self._showing_stage
        if stage is None:
            return
        self._capture_assignment()
        draft = self._drafts[stage]
        value = self.registry
        selected = []
        overrides = {}
        for choice, effort in (draft[:1] if stage == "memory" else draft):
            if not choice:
                continue
            if choice.startswith("subscription:"):
                value, choice = self._register_subscription_model(value, self._subscription_model_id(choice))
            selected.append(choice)
            if effort is not None:
                overrides[choice] = effort
        if stage == "memory":
            if not selected:
                QMessageBox.warning(self, "记忆整理模型", "请选择一个模型；关闭记忆整理请在记忆中心操作。")
                return
            model = next(m for m in value.models if m.id == selected[0])
            connection = next(p for p in value.providers if p.id == model.provider_id)
            key = (load_route_key(model.id, connection.kind, connection.base_url)
                   or load_provider_key(connection.id, connection.kind, connection.base_url)
                   or load_key(connection.kind))
            if len(key) < 8:
                QMessageBox.warning(self, "记忆模型缺少密钥", "请先给该模型的供应商保存 API Key。")
                return
            value = replace(value, memory=selected[0])
        else:
            stage_efforts = dict(value.stage_efforts)
            stage_efforts.pop(stage, None)
            if overrides:
                stage_efforts[stage] = overrides
            value = replace(value, **{stage: tuple(selected)}, stage_efforts=stage_efforts)
        self._drafts.pop(stage)
        if not self._save(value):
            self._drafts[stage] = draft


class ModelManagementDialog(QDialog):
    """Same manager for the standalone text-test window."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"{APP_NAME} · 模型管理")
        self.resize(1100, 720)
        layout = QVBoxLayout(self)
        layout.addWidget(ModelManagementPage(self))
