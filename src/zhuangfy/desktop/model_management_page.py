"""Connect an account once, then choose models directly for each task."""
from __future__ import annotations

from dataclasses import dataclass, replace

from PySide6.QtCore import QEvent, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
    QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QScrollArea,
    QStyledItemDelegate, QStyle, QStyleOptionViewItem, QTableWidget, QTableWidgetItem,
    QTabWidget, QVBoxLayout, QWidget,
)

from ..llm import chatgpt_subscription as subscription
from ..llm.model_registry import (
    MAX_PROVIDERS, ModelRegistry, ProviderConnection, RegisteredModel, load_registry,
    save_assignments as persist_registry, save_provider_key, save_registry,
)
from ..llm.model_probe import describe_probe_error, probe_model
from ..llm.providers import PROVIDER_SUGGESTED_MODELS, image_support
from ..llm.routes import MAX_ROUTES, ModelRoutes
from ..observability.activity_log import log_event
from .model_catalog import ModelPicker, saved_catalog_key
from .model_combo_box import ModelComboBox
from .model_dialogs import ModelDialog, ProviderDialog, THEME
from .settings_worker import SettingsWorker
from .subscription_page import SubscriptionPage

STAGE_LABELS = {"reply": "回复模型", "vision": "独立识图"}


@dataclass(frozen=True)
class Assignment:
    provider: str = ""
    model: str = ""
    identifier: str = ""
    effort: str | None = None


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


class ModelProbeWorker(SettingsWorker):
    checked = Signal(str, bool, str)

    def __init__(self, connection: ProviderConnection, model: RegisteredModel):
        # Keep the request alive if the settings page closes mid-test.
        super().__init__()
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


class ModelManagementPage(QWidget):
    saved = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("modelManagement")
        self.registry = load_registry(active_only=True)
        self._probe_worker: ModelProbeWorker | None = None
        outer = QVBoxLayout(self)
        title = QLabel("模型管理")
        title.setObjectName("pageTitle")
        outer.addWidget(title)
        self._catalogs: dict[str, list[str]] = {}
        self._drafts = {}
        self._expanded_rows = {}
        self._showing_stage = None
        self.tabs = QTabWidget()
        self.tabs.addTab(self._assignment_tab(), "任务分配")
        self.connection_tabs = QTabWidget()
        self.connection_tabs.addTab(self._models_tab(), "API 连接")
        self.subscription_page = SubscriptionPage(self)
        self.subscription_page.catalog_changed.connect(self._update_catalog)
        self.connection_tabs.addTab(self.subscription_page, "ChatGPT 订阅")
        self.tabs.addTab(self.connection_tabs, "供应商与账号")
        self.tabs.currentChanged.connect(self._switch_tab)
        outer.addWidget(self.tabs, 1)
        self.feedback = QLabel("")
        self.feedback.setObjectName("muted")
        self.feedback.setTextFormat(Qt.TextFormat.PlainText)
        self.feedback.setWordWrap(True)
        outer.addWidget(self.feedback)
        self.setStyleSheet(THEME)
        self.refresh()

    def _switch_tab(self, index: int) -> None:
        if index == 0:
            self.refresh_assignment()
        else:
            self._capture_assignment()
            self.refresh_models()

    def _subscription(self) -> ProviderConnection:
        existing = next((p for p in self.registry.providers if p.kind == subscription.PROVIDER), None)
        if existing:
            return existing
        used = {p.id for p in self.registry.providers}
        identifier = "chatgpt_subscription"
        while identifier in used:
            identifier += "_"
        return ProviderConnection(identifier, "ChatGPT 订阅", subscription.PROVIDER, subscription.BASE_URL)

    def _update_catalog(self, models: list[str]) -> None:
        self._capture_assignment()
        self._catalogs[self._subscription().id] = models
        self.refresh_assignment()
        self.refresh_models()

    def _choices(self, connection: ProviderConnection) -> list[str]:
        return self._catalogs.get(connection.id, PROVIDER_SUGGESTED_MODELS.get(connection.kind, []))

    def _remember_catalog(self, identifier: str, choices: list[str]) -> None:
        self._catalogs[identifier] = choices

    def _models_for(self, identifier: str) -> list[RegisteredModel]:
        return [m for m in self.registry.models if m.provider_id == identifier]

    def _models_tab(self) -> QWidget:
        tab = QWidget()
        layout = QHBoxLayout(tab)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(18)
        left = QVBoxLayout()
        left.setSpacing(10)
        left.addWidget(QLabel("供应商连接"))
        self.providers = QListWidget()
        self.providers.setMinimumWidth(178)
        self.providers.setMaximumWidth(275)
        self.providers.setItemDelegate(ProviderCountDelegate(self.providers))
        self.providers.currentRowChanged.connect(self.refresh_models)
        left.addWidget(self.providers, 1)
        left.addWidget(_button("＋ 添加连接", self.add_provider, primary=True))
        edit_row = QHBoxLayout()
        self.edit_connection = _button("编辑连接", self.edit_provider)
        self.remove_connection = _button("移除", self.remove_provider)
        edit_row.addWidget(self.edit_connection, 2)
        edit_row.addWidget(self.remove_connection, 1)
        left.addLayout(edit_row)
        layout.addLayout(left, 1)
        right = QVBoxLayout()
        right.setSpacing(10)
        self.connection_title = QLabel()
        self.connection_title.setObjectName("cardTitle")
        self.connection_title.setTextFormat(Qt.TextFormat.PlainText)
        right.addWidget(self.connection_title)
        self.connection_hint = QLabel()
        self.connection_hint.setObjectName("catalogStatus")
        self.connection_hint.setWordWrap(True)
        right.addWidget(self.connection_hint)
        self.quick_row = QWidget()
        quick = QHBoxLayout(self.quick_row)
        quick.setContentsMargins(0, 0, 0, 0)
        self.quick_picker = ModelPicker(self._quick_source)
        self.quick_picker.catalog_changed.connect(self._remember_catalog)
        self.quick_picker.box.currentTextChanged.connect(self._update_quick_actions)
        quick.addWidget(self.quick_picker, 1, Qt.AlignmentFlag.AlignTop)
        self.quick_reply = _button("用于回复", lambda: self._quick_assign("reply"), primary=True)
        self.quick_vision = _button("用于识图", lambda: self._quick_assign("vision"))
        for button in (self.quick_reply, self.quick_vision):
            quick.addWidget(button, 0, Qt.AlignmentFlag.AlignTop)
            button.setToolTip("保存为首选模型，保留现有的备用模型")
        right.addWidget(self.quick_row)
        right.addWidget(QLabel("已保存的模型"))
        self.table = QTableWidget(0, 5)
        self.table.setObjectName("savedModels")
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setHorizontalHeaderLabels(("任务", "模型 ID", "显示名称", "连接", "操作"))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.table.verticalHeader().hide()
        self.table.setColumnWidth(0, 80)
        self.table.setColumnWidth(4, 158)
        self.table.horizontalHeader().setMinimumHeight(34)
        self.table.viewport().installEventFilter(self)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.cellDoubleClicked.connect(lambda *_: self.edit_model())
        right.addWidget(self.table, 1)
        layout.addLayout(right, 3)
        return tab

    def _assignment_tab(self) -> QWidget:
        tab = QWidget()
        layout = QHBoxLayout(tab)
        layout.setContentsMargins(14, 16, 14, 16)
        layout.setSpacing(16)
        self.stages = QListWidget()
        self.stages.setMinimumWidth(136)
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
        self.assignment_providers = []
        self.assignment_pickers = []
        self.assignment_efforts = []
        self.model_labels = []
        self.effort_labels = []
        self.assignment_rows = []
        for index in range(MAX_ROUTES):
            row = QWidget()
            grid = QGridLayout(row)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(6)
            grid.setColumnStretch(0, 2)
            grid.setColumnStretch(1, 4)
            provider = ModelComboBox()
            provider.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            provider.setMinimumContentsLength(4)
            provider.setMinimumWidth(162)
            picker = ModelPicker(lambda i=index: self._assignment_source(i))
            picker.catalog_changed.connect(self._remember_catalog)
            effort = ModelComboBox()
            effort.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            effort.setMinimumContentsLength(7)
            effort.setMinimumWidth(170)
            label = "首选" if index == 0 else f"备用 {index}"
            for col, (caption, box) in enumerate((("连接", provider), ("模型 ID", picker.box),
                                                   ("推理等级", effort))):
                title = QLabel(("首选连接" if index == 0 else f"备用 {index} 连接") if col == 0 else caption)
                title.setObjectName("assignmentFieldLabel")
                title.setBuddy(box)
                box.setAccessibleName(label + caption)
                grid.addWidget(title, 0, col)
                if col == 1:
                    self.model_labels.append(title)
            self.effort_labels.append(title)
            self.assignment_providers.append(provider)
            self.assignment_pickers.append(picker)
            self.assignment_boxes.append(picker.box)
            self.assignment_efforts.append(effort)
            self.assignment_rows.append(row)
            provider.currentIndexChanged.connect(lambda _value, i=index: self._configure_row(i))
            picker.box.currentTextChanged.connect(lambda _value, i=index: self._set_assignment_efforts(i))
            for col, widget in enumerate((provider, picker, effort)):
                grid.addWidget(widget, 1, col, Qt.AlignmentFlag.AlignTop)
            rows.addWidget(row)
        actions = QHBoxLayout()
        actions.setSpacing(10)
        actions.addWidget(_button("＋ 添加连接", self.add_provider))
        actions.addWidget(_button("管理连接", self._open_connections))
        self.add_fallback = _button("添加备用模型", self._show_next_candidate)
        actions.addWidget(self.add_fallback)
        actions.addStretch()
        actions.addWidget(_button("保存任务分配", self.save_function_assignment, primary=True))
        rows.addLayout(actions)
        rows.addStretch()
        scroll.setWidget(fields)
        self.assignment_view = scroll.viewport()
        self.assignment_view.installEventFilter(self)
        right.addWidget(scroll, 1)
        layout.addLayout(right, 3)
        return tab

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize:
            if watched is self.assignment_view:
                narrow = event.size().width() < 675
                for row, title, effort in zip(self.assignment_rows, self.effort_labels, self.assignment_efforts):
                    grid = row.layout()
                    if grid.getItemPosition(grid.indexOf(effort))[0] == (2 if narrow else 1):
                        continue
                    grid.removeWidget(title)
                    grid.removeWidget(effort)
                    if narrow:
                        grid.addWidget(title, 2, 0)
                        grid.addWidget(effort, 2, 1)
                    else:
                        grid.addWidget(title, 0, 2)
                        grid.addWidget(effort, 1, 2, Qt.AlignmentFlag.AlignTop)
            elif watched is self.table.viewport():
                self._table_columns()
        return super().eventFilter(watched, event)

    def _table_columns(self) -> None:
        width = self.table.viewport().width()
        single = self._selected_provider() is not None
        self.table.setColumnHidden(2, width < (610 if single else 790) or not self.has_aliases)
        self.table.setColumnHidden(3, single or width < 590)
        for row in range(self.table.rowCount()):
            cell = self.table.item(row, 1)
            if cell is None:
                continue
            name = cell.data(Qt.ItemDataRole.UserRole + 1)
            if not single and self.table.isColumnHidden(3):
                name += "\n" + self.table.item(row, 3).text()
            cell.setText(name)

    def _show_next_candidate(self):
        self._capture_assignment()
        stage = self._showing_stage
        self._expanded_rows[stage] = self._visible_candidate_count(stage) + 1
        self.refresh_assignment()

    def _visible_candidate_count(self, stage):
        selected = self._drafts.get(stage, ())
        last_used = max((index + 1 for index, row in enumerate(selected) if row.provider),
                        default=len(getattr(self.registry, stage)))
        return min(MAX_ROUTES, max(1, last_used, self._expanded_rows.get(stage, 0)))

    def _open_connections(self):
        self.tabs.setCurrentWidget(self.connection_tabs)
        self.connection_tabs.setCurrentIndex(0)

    def _open_subscription(self):
        self.tabs.setCurrentWidget(self.connection_tabs)
        self.connection_tabs.setCurrentWidget(self.subscription_page)

    def refresh(self) -> None:
        selected = (self.providers.currentItem().data(Qt.ItemDataRole.UserRole)
                    if self.providers.currentItem() else "")
        self.providers.blockSignals(True)
        self.providers.clear()
        self._add_provider_item("全部连接", len(self.registry.models), "")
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
        connection = self._selected_provider()
        visible = self._models_for(selected) if selected else list(self.registry.models)
        names = {p.id: p.name for p in self.registry.providers}
        self.edit_connection.setEnabled(connection is not None)
        self.remove_connection.setEnabled(connection is not None)
        self.quick_row.setVisible(connection is not None)
        self.connection_title.setText(connection.name if connection else "选择连接即可使用模型")
        if connection:
            is_subscription = connection.kind == subscription.PROVIDER
            self.connection_hint.setText("选择模型后可直接设为首选。每个连接共用一份凭据。")
            self.quick_vision.setVisible(not is_subscription)
            self.quick_picker.configure(visible, self._choices(connection), is_subscription=is_subscription)
            self._update_quick_actions()
        else:
            self.quick_picker.configure()
            self.connection_hint.setText("在左侧添加或选择连接，获取可用模型或直接输入模型 ID。只会保存选中的模型。")
        self._refresh_table(visible, names)

    def _quick_source(self) -> tuple[ProviderConnection, str]:
        connection = self._selected_provider()
        if not connection:
            raise ValueError("请先选择连接")
        model = self.quick_picker.selection() or next(iter(self.quick_picker.saved), None)
        return connection, saved_catalog_key(connection, model)

    def _update_quick_actions(self) -> None:
        chosen = bool(self.quick_picker.box.currentText().strip())
        self.quick_reply.setEnabled(chosen)
        self.quick_vision.setEnabled(chosen)

    def _quick_assign(self, stage: str) -> None:
        connection = self._selected_provider()
        if not connection:
            return
        try:
            value = self.registry
            model = self.quick_picker.selection()
            if not model:
                value, model = value.with_model(connection.id, self.quick_picker.box.currentText())
            self._save(value.with_primary(stage, model.id), assigned=(stage,))
        except ValueError as error:
            self.feedback.setText(str(error))

    def _refresh_table(self, visible, names) -> None:
        self.has_aliases = any(model.name != model.model_id for model in visible)
        self.table.setRowCount(len(visible))
        for row, model in enumerate(visible):
            self.table.setRowHeight(row, 49)
            uses = []
            for stage, title in (("reply", "回复"), ("vision", "识图")):
                assigned = getattr(self.registry, stage)
                if model.id in assigned:
                    uses.append(title if model.id == assigned[0] else title + "备用")
            state = "\n".join(uses) if uses else ("未分配" if model.enabled else "已停用")
            for col, text in enumerate((state, model.model_id, model.name, names[model.provider_id])):
                cell = QTableWidgetItem(text)
                cell.setData(Qt.ItemDataRole.UserRole, model.id)
                cell.setToolTip(text)
                if col == 1:
                    cell.setData(Qt.ItemDataRole.UserRole + 1, model.model_id)
                    cell.setToolTip(f"{names[model.provider_id]} · {model.name}\n{model.model_id}")
                self.table.setItem(row, col, cell)
            controls = QWidget()
            controls.setObjectName("modelActions")
            controls_layout = QHBoxLayout(controls)
            controls_layout.setContentsMargins(2, 1, 2, 1)
            controls_layout.setSpacing(3)
            test_button = QPushButton("测试")
            test_button.setToolTip("测试文字回复。要验证图片输入，请选择「编辑 → 测试识图」。")
            test_button.clicked.connect(
                lambda _checked=False, identifier=model.id: self.test_model(identifier))
            controls_layout.addWidget(test_button)
            controls_layout.addWidget(_button(
                "编辑", lambda _checked=False, current=row: self._row_action(current, self.edit_model)))
            controls_layout.addWidget(_button(
                "删除", lambda _checked=False, current=row: self._row_action(current, self.remove_model)))
            self.table.setCellWidget(row, 4, controls)
        self._table_columns()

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
        self.table.setEnabled(False)
        worker.checked.connect(self._probe_checked)
        worker.finished.connect(self._probe_finished)
        worker.start()

    def _probe_checked(self, identifier: str, success: bool, detail: str) -> None:
        model = next((item for item in self.registry.models if item.id == identifier), None)
        label = model.name if model else identifier
        status = "成功" if success else "失败"
        self.feedback.setText(f"{label} · {status}：{detail}")
        log_event("模型测试", status, label)

    def _probe_finished(self) -> None:
        self._probe_worker = None
        self.table.setEnabled(True)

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

    def _save(self, value: ModelRegistry, key: tuple[ProviderConnection, str] | None = None,
              *, assigned: tuple[str, ...] = (), catalog: list[str] | None = None) -> bool:
        try:
            value.validated()
            if "vision" in assigned and any(
                    c.accepts_images is False for c in value.materialize(ModelRoutes()).vision.candidates):
                self.feedback.setText("独立识图中有仅支持文字的模型，请更换模型或移除该项。")
                return False
            if key and key[1]:
                save_provider_key(key[0].id, key[1], key[0].kind, key[0].base_url)
            if assigned or value.materialize(ModelRoutes()) != self.registry.materialize(ModelRoutes()):
                persist_registry(value)
            else:
                # Saving an account alone must not create an explicit task route
                # from the placeholder shown for a new or legacy profile.
                save_registry(value)
        except (OSError, ValueError, TypeError, KeyError) as error:
            QMessageBox.warning(self, "保存失败", str(error))
            return False
        self._capture_assignment()
        for stage in assigned:
            self._drafts.pop(stage, None)
        new_reply = "reply" in assigned or value.reply != self.registry.reply
        self.registry = value
        if key:
            self._catalogs.pop(key[0].id, None)
            if catalog:
                self._catalogs[key[0].id] = catalog
        self.refresh()
        if key:
            self.providers.setCurrentRow(value.providers.index(key[0]) + 1)
        if assigned:
            tasks = "、".join(STAGE_LABELS[stage] for stage in assigned)
            self.feedback.setText(f"{tasks}已保存，下轮对话生效。")
        else:
            self.feedback.setText("已保存。")
        self.saved.emit(new_reply)
        return True

    def add_provider(self) -> None:
        if len(self.registry.providers) >= MAX_PROVIDERS:
            QMessageBox.information(self, "供应商数量", f"最多添加 {MAX_PROVIDERS} 个供应商连接。")
            return
        self._configure_connection()

    def edit_provider(self) -> None:
        current = self._selected_provider()
        if current is None:
            return
        if current.kind == subscription.PROVIDER:
            self._open_subscription()
        else:
            self._configure_connection(current)

    def _configure_connection(self, current: ProviderConnection | None = None) -> None:
        dialog = ProviderDialog(current, self, registry=self.registry,
                                catalog=self._catalogs.get(current.id, ()) if current else ())
        if self.tabs.currentIndex() == 0 and self._showing_stage == "vision":
            dialog.usage.setCurrentIndex(1)
        try:
            while dialog.exec() == QDialog.DialogCode.Accepted:
                value, connection, key = dialog.updated_registry(self.registry)
                if self._save(value, (connection, key), assigned=dialog.selected_stages(),
                              catalog=dialog.picker.catalog):
                    return
        finally:
            dialog.key.clear()
            dialog.deleteLater()

    def remove_provider(self) -> None:
        current = self._selected_provider()
        if current is None:
            return
        if any(m.provider_id == current.id for m in self.registry.models):
            QMessageBox.information(self, "无法移除", "请先移除这个供应商下的模型。")
            return
        self._save(replace(self.registry, providers=tuple(p for p in self.registry.providers
                                                          if p.id != current.id)))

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
                       ("reply", "vision"))
        if assigned:
            QMessageBox.information(self, "模型正在使用", "请先在任务分配中移除这个模型。")
            return
        self._save(replace(self.registry, models=tuple(m for m in self.registry.models
                                                       if m.id != current.id)))

    def _saved_assignments(self, stage: str) -> tuple[Assignment, ...]:
        by_id = {m.id: m for m in self.registry.models}
        overrides = self.registry.stage_efforts.get(stage, {})
        return tuple(Assignment(by_id[key].provider_id, by_id[key].model_id, key, overrides.get(key))
                     for key in getattr(self.registry, stage))

    def _capture_assignment(self) -> None:
        stage = self._showing_stage
        if stage is None:
            return
        draft = []
        for provider, picker, effort in zip(self.assignment_providers, self.assignment_pickers,
                                            self.assignment_efforts):
            model = picker.selection()
            draft.append(Assignment(provider.currentData() or "", picker.box.currentText().strip(),
                                    model.id if model else "", effort.currentData()))
        while draft and not draft[-1].provider:
            draft.pop()
        if tuple(draft) == self._saved_assignments(stage):
            self._drafts.pop(stage, None)
        else:
            self._drafts[stage] = tuple(draft)

    def _change_stage(self, _index: int) -> None:
        self._capture_assignment()
        self.refresh_assignment()

    def _available_connections(self) -> list[ProviderConnection]:
        choices = [p for p in self.registry.providers
                   if self._showing_stage == "reply" or p.kind != subscription.PROVIDER]
        if self._showing_stage == "reply" and not any(p.kind == subscription.PROVIDER for p in choices):
            if self._catalogs.get(self._subscription().id) or subscription.connected():
                choices.append(self._subscription())
        return choices

    def _row_connection(self, index: int) -> ProviderConnection | None:
        return self._connections.get(self.assignment_providers[index].currentData())

    def _assignment_source(self, index: int) -> tuple[ProviderConnection, str]:
        connection = self._row_connection(index)
        if not connection:
            raise ValueError("请先选择连接")
        picker = self.assignment_pickers[index]
        model = picker.selection() or next(iter(picker.saved), None)
        return connection, saved_catalog_key(connection, model)

    def _configure_row(self, index: int, row: Assignment = Assignment()) -> None:
        connection = self._row_connection(index)
        picker = self.assignment_pickers[index]
        picker.setEnabled(bool(connection))
        if connection:
            picker.configure(self._models_for(connection.id), self._choices(connection),
                             row.model, row.identifier, is_subscription=connection.kind == subscription.PROVIDER)
        else:
            picker.configure()
        self._set_assignment_efforts(index, row.effort)

    def _set_assignment_efforts(self, row: int, selected=None) -> None:
        connection = self._row_connection(row)
        picker = self.assignment_pickers[row]
        model_id = picker.box.currentText().strip()
        model = picker.selection()
        label = self.model_labels[row]
        caption = "模型 ID"
        if connection and model_id:
            visual = image_support(connection.kind, model_id, model.image_input if model else None)
            caption += "  ·  " + {True: "支持图片", False: "仅文字", None: "图片能力未确认"}[visual]
        label.setText(caption)
        label.setToolTip("在「供应商与账号 → 编辑」中测试或设置图片输入。")
        box = self.assignment_efforts[row]
        box.clear()
        levels = (subscription.reasoning_levels(model_id) if model_id and connection and
                  connection.kind == subscription.PROVIDER else ())
        box.setEnabled(bool(levels))
        box.setVisible(bool(levels))
        self.effort_labels[row].setVisible(bool(levels))
        if not levels:
            return
        inherited = model.reasoning_effort if model else ""
        box.addItem(f"沿用设置（{inherited or '默认'}）", None)
        box.addItem("模型默认", "")
        for level in levels:
            box.addItem(level, level)
        box.setCurrentIndex(max(0, box.findData(selected)))

    def refresh_assignment(self) -> None:
        models = {m.id: m for m in self.registry.models}
        for index, (stage, label) in enumerate(STAGE_LABELS.items()):
            assigned = getattr(self.registry, stage)
            primary = models.get(assigned[0]) if assigned else None
            self.stages.item(index).setText(f"{label}\n{primary.name if primary else '未分配'}")
        index = self.stages.currentRow()
        if index < 0:
            return
        stage = tuple(STAGE_LABELS)[index]
        self._showing_stage = stage
        self.stage_title.setText(STAGE_LABELS[stage])
        notes = {
            "reply": "桌面与 QQ 共用。带图时按顺序选择支持图片的模型。\n在「供应商与账号 → 编辑」中可测试识图。",
            "vision": "可选。仅当回复模型都无法直接看图时，将图片和本轮问题交给这里的模型提取文字描述。",
        }
        self.stage_note.setText(notes[stage])
        draft = self._drafts.get(stage, self._saved_assignments(stage))
        self._connections = {c.id: c for c in self._available_connections()}
        visible_count = self._visible_candidate_count(stage)
        self.add_fallback.setVisible(visible_count < MAX_ROUTES)
        for position, box in enumerate(self.assignment_providers):
            row = draft[position] if position < len(draft) else Assignment()
            with QSignalBlocker(box):
                box.clear()
                box.addItem("选择连接" if position == 0 and stage == "reply" else "不使用", "")
                for connection in self._connections.values():
                    box.addItem(connection.name, connection.id)
                    box.setItemData(box.count() - 1, connection.name, Qt.ItemDataRole.ToolTipRole)
                box.setCurrentIndex(max(0, box.findData(row.provider)))
            self._configure_row(position, row)
            self.assignment_rows[position].setVisible(position < visible_count)

    def save_function_assignment(self) -> None:
        stage = self._showing_stage
        if stage is None:
            return
        self._capture_assignment()
        draft = self._drafts.get(stage, self._saved_assignments(stage))
        value = self.registry
        selected = []
        overrides = {}
        try:
            for row in draft:
                if not row.provider:
                    continue
                connection = self._connections[row.provider]
                if not row.model:
                    raise ValueError(f"请为「{connection.name}」选择或输入模型 ID")
                if connection not in value.providers:
                    value = replace(value, providers=value.providers + (connection,))
                identifier = row.identifier
                if not identifier:
                    value, model = value.with_model(row.provider, row.model)
                    identifier = model.id
                if identifier in selected:
                    raise ValueError("同一连接的同一个模型只能选择一次")
                selected.append(identifier)
                if row.effort is not None:
                    overrides[identifier] = row.effort
            if stage == "reply" and not selected:
                raise ValueError("请选择回复模型")
            efforts = dict(value.stage_efforts)
            efforts.pop(stage, None)
            if overrides:
                efforts[stage] = overrides
            value = replace(value, **{stage: tuple(selected)}, stage_efforts=efforts).validated()
        except ValueError as error:
            self.feedback.setText(str(error))
            return
        self._save(value, assigned=(stage,))
