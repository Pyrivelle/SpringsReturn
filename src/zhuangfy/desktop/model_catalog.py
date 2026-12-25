"""A searchable, editable model selector. Browsing a catalog never saves it."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from PySide6.QtCore import QSignalBlocker, Qt, Signal, Slot
from PySide6.QtWidgets import (QComboBox, QCompleter, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout, QWidget)

from ..llm import chatgpt_subscription as subscription
from ..llm.model_registry import ProviderConnection, RegisteredModel, load_provider_key
from ..llm.providers import LlmSettings, list_models
from ..llm.routes import load_route_key
from .model_combo_box import ModelComboBox
from .settings_worker import SettingsWorker


class ModelCatalogWorker(SettingsWorker):
    completed = Signal(int, list, str)

    def __init__(self, settings: LlmSettings, key: str, request_id: int) -> None:
        super().__init__()
        self.settings = settings
        self.key = key
        self.request_id = request_id

    def run(self) -> None:
        choices, detail = [], ""
        try:
            choices = list_models(self.settings, self.key)
        except (OSError, ValueError, RuntimeError) as error:
            detail = str(error) or "无法获取模型列表"
            if self.key:
                detail = detail.replace(self.key, "•••")
        except Exception:
            detail = "读取模型列表失败，请检查接口"
        finally:
            self.key = ""
        self.completed.emit(self.request_id, choices, detail)


def saved_catalog_key(connection: ProviderConnection, model: RegisteredModel | None = None) -> str:
    """Look up only the selected connection or its original, bound route."""
    if connection.kind == subscription.PROVIDER:
        return ""
    key = load_provider_key(connection.id, connection.kind, connection.base_url)
    if not key and model and model.provider_id == connection.id:
        key = load_route_key(model.id, connection.kind, connection.base_url)
    return key


class ModelPicker(QWidget):
    catalog_changed = Signal(str, list)

    def __init__(self, source: Callable[[], tuple[ProviderConnection, str]], parent=None):
        super().__init__(parent)
        self.source = source
        self.worker: ModelCatalogWorker | None = None
        self._request_id = 0
        self._provider_kind = ""
        self.connection_id = ""
        self.catalog: list[str] = []
        self.saved: list[RegisteredModel] = []
        self.is_subscription = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        row = QHBoxLayout()
        self.box = ModelComboBox()
        self.box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.box.setMinimumContentsLength(6)
        self.box.setEditable(True)
        self.box.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.box.setMaxVisibleItems(14)
        self.box.lineEdit().setClearButtonEnabled(True)
        self.box.currentTextChanged.connect(self.box.setToolTip)
        self.box.lineEdit().setPlaceholderText("选择或输入模型 ID")
        completer = self.box.completer()
        completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.fetch_button = QPushButton("获取列表")
        self.fetch_button.setAutoDefault(False)
        self.fetch_button.setToolTip("读取当前账号的模型列表，不发送对话内容")
        self.fetch_button.clicked.connect(self.fetch)
        row.addWidget(self.box, 1)
        row.addWidget(self.fetch_button)
        layout.addLayout(row)
        self.status = QLabel()
        self.status.setObjectName("catalogStatus")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.hide()
        layout.addWidget(self.status)

    def configure(self, saved: Iterable[RegisteredModel] = (), catalog: Iterable[str] = (),
                  text: str = "", identifier: str = "", *, is_subscription: bool = False) -> None:
        # Invalidate any in-flight result, including a response for the same
        # URL after a change of account or key.
        self.worker = None
        self.fetch_button.setEnabled(True)
        self.status.hide()
        self.is_subscription = is_subscription
        self.saved = [m for m in saved if m.enabled]
        self.catalog = list(catalog)
        self._fill(text, identifier)

    def _fill(self, text: str, identifier: str) -> None:
        with QSignalBlocker(self.box):
            self.box.clear()
            known = set()
            for model in self.saved:
                self.box.addItem(model.model_id, model.id)
                self.box.setItemData(self.box.count() - 1, model.name, Qt.ItemDataRole.ToolTipRole)
                known.add(model.model_id)
            for name in self.catalog:
                if name not in known:
                    self.box.addItem(name, f"subscription:{name}" if self.is_subscription else "")
                    known.add(name)
            index = self.box.findData(identifier) if identifier else -1
            if index < 0:
                index = self.box.findText(text)
            self.box.setCurrentIndex(index)
            if index < 0:
                self.box.setEditText(text)
            self.box.setToolTip(self.box.currentText())
            if not self.box.hasFocus():
                self.box.lineEdit().setCursorPosition(0)

    def selection(self) -> RegisteredModel | None:
        # Typing into an editable QComboBox does not clear its previous index.
        text = self.box.currentText().strip()
        identifier = self.box.currentData()
        matches = [m for m in self.saved if m.model_id == text]
        return next((m for m in matches if m.id == identifier), matches[0] if matches else None)

    def _message(self, text: str) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def fetch(self) -> None:
        if self.worker is not None:
            return
        try:
            connection, key = self.source()
            settings = LlmSettings(connection.kind, connection.base_url, "_").validated()
        except (OSError, ValueError) as error:
            self._message(str(error))
            return
        self.connection_id = connection.id
        self._request_id += 1
        self._provider_kind = connection.kind
        self.worker = ModelCatalogWorker(settings, key, self._request_id)
        self.fetch_button.setEnabled(False)
        self._message("正在获取模型列表…")
        self.worker.completed.connect(self._completed)
        self.worker.start()

    @Slot(int, list, str)
    def _completed(self, request_id: int, choices: list[str], detail: str) -> None:
        # Qt can delete a finished sender before queued events reach this view.
        # Match the request by value and restore controls in the same update.
        if self.worker is None or request_id != self._request_id:
            return
        self.worker = None
        self.fetch_button.setEnabled(True)
        if detail:
            self._message(detail if "手动" in detail else f"{detail}。也可直接输入模型 ID。")
            return
        self.catalog = choices
        selected = self.selection()
        self._fill(self.box.currentText(), selected.id if selected else "")
        hint = ("请选择支持 Chat Completions 的模型" if self._provider_kind == "openai"
                else "可输入关键词筛选")
        self._message(f"获取到 {len(choices)} 个模型，{hint}")
        self.catalog_changed.emit(self.connection_id, choices)
        if self.isVisible() and self.window().isActiveWindow():
            self.box.setFocus()
            self.box.showPopup()
