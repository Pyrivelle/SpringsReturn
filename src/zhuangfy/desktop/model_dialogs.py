"""One-step connection setup and optional editing of saved model preferences."""
from __future__ import annotations

from dataclasses import replace
from urllib.parse import urlsplit
from uuid import uuid4

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QVBoxLayout,
)

from ..llm import chatgpt_subscription as subscription
from ..llm.model_registry import ModelRegistry, ProviderConnection, RegisteredModel
from ..llm.providers import PROVIDERS, PROVIDER_BASE_URLS, PROVIDER_SUGGESTED_MODELS, image_support
from .image_probe import ImageProbeWorker
from .model_catalog import ModelPicker, saved_catalog_key
from .model_combo_box import ModelComboBox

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
    QTableWidget#savedModels QHeaderView::section { background: #edf1f8; color: #536784;
        border: none; border-bottom: 1px solid #dce4f0; padding: 6px 1px; }
    QTableWidget#savedModels::item { padding: 3px 6px; }
    QWidget#modelActions QPushButton { padding: 5px 7px; }
    QPushButton { background: #edf1f8; color: #30405d; border: 1px solid #dce4ef;
                  border-radius: 8px; padding: 6px 13px; }
    QPushButton:hover { background: #e2e9f6; }
    QPushButton[primary="true"] { background: #5269c8; color: white; border-color: #5269c8; }
    QLineEdit, QSpinBox, QDoubleSpinBox { background: #fbfcfe;
        border: 1px solid #cdd7e5; border-radius: 9px; padding: 6px 9px; }
    QComboBox { background: #fbfcfe; border: 1px solid #cdd7e5;
        border-radius: 10px; padding: 8px 9px 8px 11px; min-height: 19px; }
    QComboBox:hover { border-color: #a1b0cd; }
    QComboBox:focus, QComboBox:on { border-color: #6078cb; }
    QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: center right;
        width: 29px; border: none; background: transparent; }
    QComboBox::down-arrow { image: none; width: 0px; height: 0px; }
    QComboBox QLineEdit { border: none; background: transparent; padding: 0px; }
    QLabel#assignmentFieldLabel, QLabel#catalogStatus { color: #536784; }
    QDialog QLineEdit:read-only { color: #536784; background: #edf1f8; }
    QDialog QComboBox QLineEdit { background: transparent; }
    QPushButton:disabled { color: #91a0b7; background: #f3f5fa; border-color: #e3e9f2; }
    QPushButton[primary="true"]:hover { background: #465dbb; }
    QComboBox QAbstractItemView { background: white; color: #263247;
        selection-background-color: #5269c8; selection-color: white; outline: none; }
    QWidget#assignmentFields, QScrollArea#assignmentScroll { background: white; border: none; }
    QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled,
    QDoubleSpinBox:disabled, QCheckBox:disabled { color: #8795aa; border-color: #dce4ef; }
"""


def _form() -> QFormLayout:
    form = QFormLayout()
    form.setHorizontalSpacing(18)
    form.setVerticalSpacing(12)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    return form


def _buttons(layout, dialog) -> QPushButton:
    buttons = QHBoxLayout()
    cancel = QPushButton("取消")
    cancel.setAutoDefault(False)
    cancel.clicked.connect(dialog.reject)
    save = QPushButton("保存")
    save.setProperty("primary", True)
    # Enter in the editable model search must not submit a partial model ID.
    save.setAutoDefault(False)
    save.clicked.connect(dialog.accept)
    buttons.addStretch()
    buttons.addWidget(cancel)
    buttons.addWidget(save)
    layout.addLayout(buttons)
    return save


def _hint(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setObjectName("catalogStatus")
    return label


def _base_url(value: str) -> str:
    """Also accept a pasted OpenAI-compatible chat or list endpoint."""
    url = value.strip().rstrip("/")
    path = urlsplit(url).path
    for suffix in ("/chat/completions", "/models"):
        if path.endswith(suffix) and url.endswith(suffix):
            return url[:-len(suffix)]
    return url


class ProviderDialog(QDialog):
    def __init__(self, connection: ProviderConnection | None = None, parent=None, *,
                 registry: ModelRegistry | None = None, catalog=()):
        super().__init__(parent)
        self.connection = connection
        self.registry = registry
        self.identifier = connection.id if connection else "account_" + uuid4().hex[:16]
        self.setWindowTitle("编辑连接" if connection else "添加 API 连接")
        self.setStyleSheet(THEME)
        self.setMinimumWidth(550)
        self.resize(630, 388)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(14)
        form = _form()
        self.kind = ModelComboBox()
        for kind, label in PROVIDERS.items():
            self.kind.addItem(label, kind)
        if connection:
            self.kind.setCurrentIndex(self.kind.findData(connection.kind))
        self.name = QLineEdit(connection.name if connection else "")
        self.name.setMaxLength(60)
        self.base_url = QLineEdit()
        self.base_url.setPlaceholderText("例如 https://api.example.com/v1")
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setClearButtonEnabled(True)
        form.addRow("供应商", self.kind)
        form.addRow("API 地址", self.base_url)
        form.addRow("API Key", self.key)
        form.addRow("连接名称", self.name)
        layout.addLayout(form)
        self.note = _hint("")
        layout.addWidget(self.note)
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet("color: #dce4f0;")
        layout.addWidget(divider)
        model_form = _form()
        self.picker = ModelPicker(self._source)
        self.model_id = self.picker.box
        self.model_id.lineEdit().setPlaceholderText("选填，选择或输入模型 ID")
        self.usage = ModelComboBox()
        self.usage.addItem("用于回复", ("reply",))
        self.usage.addItem("用于识图", ("vision",))
        self.usage.addItem("用于回复和识图", ("reply", "vision"))
        self.usage.addItem("仅保存模型", ())
        model_row = QHBoxLayout()
        model_row.setSpacing(8)
        model_row.addWidget(self.picker, 1, Qt.AlignmentFlag.AlignTop)
        model_row.addWidget(self.usage, 0, Qt.AlignmentFlag.AlignTop)
        model_form.addRow("选择模型", model_row)
        layout.addLayout(model_form)
        self.summary = _hint("")
        layout.addWidget(self.summary)
        layout.addStretch()
        self.save_button = _buttons(layout, self)
        self.kind.currentIndexChanged.connect(self._template_changed)
        self.base_url.textChanged.connect(self._address_changed)
        self.key.textChanged.connect(self._key_changed)
        self.model_id.currentTextChanged.connect(self._summary)
        self.usage.currentIndexChanged.connect(self._summary)
        self._template_changed()
        if catalog:
            self._reset_models(catalog=catalog)
        (self.base_url if not self.base_url.text() else self.key).setFocus()

    def _template_changed(self) -> None:
        kind = self.kind.currentData()
        pinned = kind in PROVIDER_BASE_URLS
        self.base_url.setReadOnly(pinned)
        self.base_url.setFocusPolicy(Qt.FocusPolicy.ClickFocus if pinned else Qt.FocusPolicy.StrongFocus)
        original = self.connection if self.connection and kind == self.connection.kind else None
        with QSignalBlocker(self.base_url):
            self.base_url.setText(original.base_url if original else PROVIDER_BASE_URLS.get(kind, ""))
        self._address_changed()

    def _original_endpoint(self) -> bool:
        return bool(self.connection and self.connection.kind == self.kind.currentData()
                    and self.base_url.text().strip().rstrip("/") == self.connection.base_url)

    def _default_name(self) -> str:
        name = PROVIDERS[self.kind.currentData()]
        if self.kind.currentData() == "custom":
            try:
                name = urlsplit(self.base_url.text().strip()).hostname or "自定义接口"
            except ValueError:
                name = "自定义接口"
        names = {p.name for p in self.registry.providers if p.id != self.identifier} if self.registry else set()
        name = name[:55]
        index = 2
        while f"{name} {index}" in names:
            index += 1
        return f"{name} {index}" if name in names else name

    def _address_changed(self) -> None:
        with QSignalBlocker(self.key):
            self.key.clear()
        self.name.setPlaceholderText(f"选填，默认使用 {self._default_name()}")
        if self._original_endpoint():
            placeholder = "留空保留已保存的密钥"
        elif self.kind.currentData() == "custom":
            placeholder = "无需鉴权的本地接口可留空"
        else:
            placeholder = "输入 API Key，同一连接的所有模型共用"
        self.key.setPlaceholderText(placeholder)
        if self.kind.currentData() == "openai":
            self.note.setText("使用 OpenAI API Key。ChatGPT 订阅请在单独的「ChatGPT 订阅」页连接。")
        elif self.kind.currentData() == "custom":
            self.note.setText("支持 OpenAI 兼容接口。可粘贴完整的 /chat/completions 地址。")
        else:
            self.note.setText("密钥只保存在本机。同一厂商的不同账号可以分别添加连接。")
        self._reset_models()

    def _key_changed(self) -> None:
        # Do not throw away a model ID entered before the user pasted a key.
        self._reset_models(text=self.model_id.currentText())

    def _reset_models(self, *, catalog=None, text="") -> None:
        saved = ()
        if self.registry and self._original_endpoint():
            saved = tuple(m for m in self.registry.models if m.provider_id == self.identifier)
        choices = catalog if catalog is not None else PROVIDER_SUGGESTED_MODELS[self.kind.currentData()]
        self.picker.configure(saved, choices, text)
        self._summary()

    def selected_stages(self) -> tuple[str, ...]:
        return self.usage.currentData() if self.model_id.currentText().strip() else ()

    def _summary(self) -> None:
        chosen = bool(self.model_id.currentText().strip())
        self.usage.setEnabled(chosen)
        stages = self.selected_stages()
        if stages:
            target = {"reply": "回复", "vision": "识图"}[stages[0]] if len(stages) == 1 else "回复和识图"
            self.summary.setText(f"保存后将替换{target}的首选模型，保留现有备用模型。")
            self.save_button.setText(f"保存并用于{target}")
        else:
            self.summary.setText("可以稍后在「任务分配」中选择模型。当前任务保持不变。")
            self.save_button.setText("保存连接和模型" if chosen else "保存连接")

    def values(self, identifier: str) -> tuple[ProviderConnection, str]:
        url = self.base_url.text().strip()
        if self.kind.currentData() == "custom":
            url = _base_url(url)
        connection = ProviderConnection(identifier, self.name.text().strip() or self._default_name(),
                                        self.kind.currentData(), url).validated()
        key = self.key.text().strip()
        if "\r" in key or "\n" in key:
            raise ValueError("API Key 不能包含换行")
        if key and any(value == key or (len(key) >= 8 and key in value)
                       for value in (connection.name, connection.base_url, self.model_id.currentText().strip())):
            raise ValueError("密钥只能填在 API Key 栏")
        return connection, key

    def _source(self) -> tuple[ProviderConnection, str]:
        connection, key = self.values(self.identifier)
        if not key and self._original_endpoint():
            model = self.picker.saved[0] if self.picker.saved else None
            key = saved_catalog_key(connection, model)
        return connection, key

    def updated_registry(self, registry: ModelRegistry) -> tuple[ModelRegistry, ProviderConnection, str]:
        connection, key = self.values(self.identifier)
        if not key and connection.kind != "custom" and not self._original_endpoint():
            raise ValueError("请填写此连接的 API Key")
        if self.connection:
            providers = tuple(connection if p.id == connection.id else p for p in registry.providers)
        else:
            providers = registry.providers + (connection,)
        models = registry.models
        if self.connection and not self._original_endpoint():
            models = tuple(replace(m, image_input=None) if m.provider_id == connection.id else m
                           for m in models)
        value = replace(registry, providers=providers, models=models)
        model_id = self.model_id.currentText().strip()
        if model_id:
            value, model = value.with_model(connection.id, model_id)
            for stage in self.selected_stages():
                value = value.with_primary(stage, model.id)
        return value.validated(), connection, key

    def accept(self) -> None:
        try:
            if self.registry:
                self.updated_registry(self.registry)
            else:
                self.values(self.identifier)
        except ValueError as error:
            self.summary.setText(str(error))
            return
        super().accept()


class ModelDialog(QDialog):
    """Optional overrides for a model that has already been selected."""

    def __init__(self, registry: ModelRegistry, model: RegisteredModel, parent=None):
        super().__init__(parent)
        self.registry = registry
        self.original_model = model
        self.setWindowTitle("编辑模型")
        self.setStyleSheet(THEME)
        self.resize(580, 390)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(14)
        self.form = _form()
        self.provider = ModelComboBox()
        for connection in registry.providers:
            self.provider.addItem(connection.name, connection.id)
        self.provider.setCurrentIndex(self.provider.findData(model.provider_id))
        self.picker = ModelPicker(self._source)
        self.model_id = self.picker.box
        self.name = QLineEdit(model.name)
        self.name.setMaxLength(80)
        self.name.setPlaceholderText("留空使用模型名")
        self.enabled = QCheckBox("启用模型")
        self.enabled.setChecked(model.enabled)
        self.form.addRow("连接", self.provider)
        self.form.addRow("模型 ID", self.picker)
        self.form.addRow("显示名称", self.name)
        image_row = QHBoxLayout()
        self.image_input = ModelComboBox()
        self.image_input.addItem("自动", None)
        self.image_input.addItem("支持图片", True)
        self.image_input.addItem("仅文字", False)
        image_row.addWidget(self.image_input, 1)
        self.image_test = QPushButton("测试识图")
        self.image_test.setAutoDefault(False)
        self.image_test.setToolTip("仅发送随机生成的色块图，不含聊天记录或私人图片。可能消耗模型额度。")
        self.image_test.clicked.connect(self._test_image)
        self.image_worker = None
        image_row.addWidget(self.image_test)
        self.form.addRow("图片输入", image_row)
        self.thinking = ModelComboBox()
        for label, value in THINKING_LABELS:
            self.thinking.addItem(label, value)
        self.thinking.setCurrentIndex(max(0, self.thinking.findData(model.thinking)))
        self.form.addRow("思考模式", self.thinking)
        self.reasoning_effort = ModelComboBox()
        self.form.addRow("推理等级", self.reasoning_effort)
        self.form.addRow("", self.enabled)
        layout.addLayout(self.form)
        layout.addStretch()
        self.feedback = _hint("修改会应用到使用这个模型的所有任务。")
        self.feedback.setTextFormat(Qt.PlainText)
        layout.addWidget(self.feedback)
        self.save_button = _buttons(layout, self)
        self.model_id.currentTextChanged.connect(self._refresh_efforts)
        self.model_id.currentTextChanged.connect(self._refresh_images)
        self.provider.currentIndexChanged.connect(self._provider_changed)
        self._provider_changed()
        self.reasoning_effort.setCurrentIndex(max(0, self.reasoning_effort.findData(model.reasoning_effort)))

    def _connection(self) -> ProviderConnection:
        return next(p for p in self.registry.providers if p.id == self.provider.currentData())

    def _source(self) -> tuple[ProviderConnection, str]:
        connection = self._connection()
        return connection, saved_catalog_key(connection, self.original_model)

    def _provider_changed(self) -> None:
        connection = self._connection()
        text = self.model_id.currentText().strip() or self.original_model.model_id
        self.picker.configure((m for m in self.registry.models if m.provider_id == connection.id),
                              PROVIDER_SUGGESTED_MODELS.get(connection.kind, ()), text,
                              self.original_model.id, is_subscription=connection.kind == subscription.PROVIDER)
        supported = connection.kind in {"deepseek", "siliconflow"}
        self.thinking.setEnabled(supported)
        self.form.setRowVisible(self.thinking, supported)
        if not supported:
            self.thinking.setCurrentIndex(0)
        self._refresh_efforts()
        self._refresh_images()

    def _refresh_images(self):
        connection = self._connection()
        model = self.model_id.currentText().strip()
        support = image_support(connection.kind, model)
        label = {True: "支持图片", False: "仅文字", None: "未确认，回复时仅发文字"}[support]
        self.image_input.setItemText(0, f"自动（{label}）")
        original = self.original_model
        value = original.image_input if (connection.id, model) == (original.provider_id, original.model_id) else None
        self.image_input.setCurrentIndex({None: 0, True: 1, False: 2}[value])
        self.feedback.setText("测试只发送随机色块图。选择「仅文字」可阻止该模型接收图片。")

    def _test_image(self):
        if self.image_worker is not None:
            return
        try:
            model = self.values()
        except ValueError as error:
            self.feedback.setText(str(error))
            return
        worker = self.image_worker = ImageProbeWorker(self._connection(), model)
        for item in (self.provider, self.picker, self.image_input, self.image_test, self.save_button):
            item.setEnabled(False)
        self.feedback.setText("正在验证色块顺序…")
        worker.checked.connect(self._image_checked)
        worker.start()

    def _image_checked(self, success, detail):
        worker, self.image_worker = self.image_worker, None
        for item in (self.provider, self.picker, self.image_input, self.image_test, self.save_button):
            item.setEnabled(True)
        if worker.connection != self._connection() or worker.model.model_id != self.model_id.currentText().strip():
            self._refresh_images()
            return
        if success:
            self.image_input.setCurrentIndex(1)
        self.feedback.setText(detail)

    def _refresh_efforts(self) -> None:
        choices = (subscription.reasoning_levels(self.model_id.currentText().strip())
                   if self._connection().kind == subscription.PROVIDER else ())
        selected = self.reasoning_effort.currentData()
        self.reasoning_effort.clear()
        self.reasoning_effort.addItem("模型默认", "")
        for effort in choices:
            self.reasoning_effort.addItem(effort, effort)
        self.reasoning_effort.setCurrentIndex(max(0, self.reasoning_effort.findData(selected)))
        self.reasoning_effort.setEnabled(bool(choices))
        self.form.setRowVisible(self.reasoning_effort, bool(choices))

    def values(self) -> RegisteredModel:
        model_id = self.model_id.currentText().strip()
        name = self.name.text().strip() or (model_id.rsplit("/", 1)[-1] or model_id)[:80]
        return RegisteredModel(self.original_model.id, name, self.provider.currentData(), model_id,
                               self.enabled.isChecked(), self.thinking.currentData(),
                               self.reasoning_effort.currentData() or "", self.image_input.currentData()).validated()

    def accept(self) -> None:
        if self.image_worker is not None:
            return
        try:
            model = self.values()
            models = tuple(model if m.id == model.id else m for m in self.registry.models)
            replace(self.registry, models=models).validated()
        except ValueError as error:
            self.feedback.setText(str(error))
            return
        super().accept()
