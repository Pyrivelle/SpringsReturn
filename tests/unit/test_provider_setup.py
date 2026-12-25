"""Connection-first model setup. All HTTP and credentials are local fixtures."""
import base64
import json
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from threading import Event, Thread, get_ident
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from zhuangfy.desktop import image_probe, model_catalog, model_management_page as ui
from zhuangfy.llm.model_probe import ModelProbeResult
from zhuangfy.llm import chatgpt_subscription as subscription
from zhuangfy.llm import model_registry as registry
from zhuangfy.llm import providers, routes
from zhuangfy.llm.direct import model_name
from zhuangfy.llm.model_registry import ModelRegistry, ProviderConnection, RegisteredModel


@pytest.fixture
def app():
    application = QApplication.instance() or QApplication([])
    yield application
    # These tests drive Qt manually without app.exec(). Flush deleteLater()
    # while its event loop and the owning Python objects are still available.
    application.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    application.processEvents()


@pytest.fixture
def saved():
    connection = ProviderConnection("local", "本地", "custom", "http://127.0.0.1:11434/v1")
    original = RegisteredModel("my_chat", "本地别名", connection.id, "demo-chat")
    return ModelRegistry((connection,), (original,), (), (original.id,))


@pytest.fixture
def page(app, saved, monkeypatch):
    monkeypatch.setattr(ui, "load_registry", lambda **_: saved)
    monkeypatch.setattr(ui, "persist_registry", Mock())
    monkeypatch.setattr(subscription, "connected", lambda: False)
    widget = ui.ModelManagementPage()
    yield widget
    widget.close()
    widget.deleteLater()
    app.processEvents()


def wait_for(app, predicate):
    deadline = time.monotonic() + 4
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.005)
    assert predicate()


def test_image_probe_checks_pixels_before_enabling_and_resets_on_model_change(app, saved, monkeypatch):
    main_thread = get_ident()
    observed = []
    colors = {"#ff0000": "红", "#00ff00": "绿", "#0000ff": "蓝",
              "#ffff00": "黄", "#000000": "黑", "#ffffff": "白"}

    def fake_probe(connection, model, *, image_data_url):
        image = QImage.fromData(base64.b64decode(image_data_url.split(",", 1)[1]))
        names = [colors[image.pixelColor(x, 64).name()] for x in (40, 120, 200, 280)]
        observed.append((get_ident(), connection.id, model.id, names))
        return ModelProbeResult("收到图片" if len(observed) == 1 else "、".join(names), .1)

    monkeypatch.setattr(image_probe, "probe_model", fake_probe)
    dialog = ui.ModelDialog(saved, saved.models[0])
    try:
        assert dialog.values().image_input is None
        dialog.image_test.click()
        assert not dialog.save_button.isEnabled()
        wait_for(app, lambda: dialog.image_worker is None)
        assert "不符" in dialog.feedback.text()
        assert dialog.values().image_input is None
        dialog.image_test.click()
        wait_for(app, lambda: dialog.image_worker is None)
        assert "通过" in dialog.feedback.text()
        assert dialog.save_button.isEnabled()
        assert dialog.values().image_input is True
        assert saved.models[0].image_input is None
        for worker, provider, model, names in observed:
            assert worker != main_thread
            assert (provider, model, len(set(names))) == ("local", "my_chat", 4)
        dialog.model_id.setEditText("a-different-model")
        assert dialog.values().image_input is None
    finally:
        dialog.close()
        dialog.deleteLater()


@pytest.mark.parametrize("value", [None, True, False])
def test_image_input_roundtrips_catalog_and_routes_without_guessing_custom_capabilities(saved, tmp_path, value):
    model = replace(saved.models[0], model_id="gpt-6.3-astra", image_input=value)
    edited = replace(saved, models=(model,))
    catalog_path, routes_path = tmp_path / "catalog.json", tmp_path / "routes.json"
    registry.save_registry(edited, catalog_path)
    reloaded = registry.load_registry(catalog_path)
    assert reloaded == edited
    routes.save_routes(reloaded.materialize(routes.ModelRoutes()), routes_path)
    loaded = routes.load_routes(routes_path)
    assert loaded.reply.candidates[0].accepts_images is value
    assert providers.image_support("openai", model.model_id) is True
    assert providers.image_support(subscription.PROVIDER, model.model_id, False) is False
    assert providers.image_support("siliconflow", "Qwen/Qwen2.5-14B-Instruct") is False
    with pytest.raises(ValueError, match="图片输入"):
        replace(model, image_input="false").validated()


def test_image_probe_settings_are_not_inherited_by_a_new_endpoint(saved):
    saved = replace(saved, models=(replace(saved.models[0], image_input=True),))
    dialog = ui.ProviderDialog(saved.providers[0], registry=saved)
    try:
        dialog.base_url.setText("http://127.0.0.1:11111/v1")
        updated, _, _ = dialog.updated_registry(saved)
        assert updated.models[0].image_input is None
    finally:
        dialog.close()
        dialog.deleteLater()


def test_account_key_and_chosen_model_are_used_for_both_desktop_and_qq(app, tmp_path, monkeypatch, saved):
    """Real GET, POST, settings write/read and desktop controls, no external host."""
    calls = []

    class LocalProvider(BaseHTTPRequestHandler):
        def respond(self, data):
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            calls.append((self.path, self.headers.get("Authorization"), None))
            self.respond({"data": [{"id": f"sample-{i:03}"} for i in range(120)]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, self.headers.get("Authorization"), body["model"]))
            self.respond({"choices": [{"message": {"content": "fixture response"}}]})

        def log_message(self, *_args):
            pass

    registry_file = tmp_path / "model_registry.json"
    routes_file = tmp_path / "model_routes.json"
    env_file = tmp_path / "config" / ".env.local"
    for module in (providers, routes, registry):
        monkeypatch.setattr(module, "ENV_FILE", env_file)
    monkeypatch.setattr(registry, "REGISTRY_FILE", registry_file)
    monkeypatch.setattr(registry, "save_routes", lambda value: routes.save_routes(value, routes_file))
    monkeypatch.setattr(registry, "load_routes", lambda **kw: routes.load_routes(routes_file, **kw))
    monkeypatch.setattr(subscription, "desktop_selection", lambda: (True, "old-desktop", ""))
    monkeypatch.setattr(subscription, "connected", lambda: False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    registry.save_registry(saved)
    server = ThreadingHTTPServer(("127.0.0.1", 0), LocalProvider)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    widget = ui.ModelManagementPage()
    base = f"http://127.0.0.1:{server.server_port}/v1"

    def configure(dialog):
        dialog.kind.setCurrentIndex(dialog.kind.findData("custom"))
        dialog.base_url.setText(base + "/chat/completions/")
        dialog.key.setText("dummy-account-A")
        assert not calls
        dialog.picker.fetch_button.click()
        wait_for(app, lambda: dialog.picker.worker is None)
        assert dialog.model_id.count() == 120
        assert dialog.model_id.currentText() == ""
        assert not env_file.exists()
        assert registry.load_registry() == saved
        dialog.model_id.setCurrentIndex(dialog.model_id.findText("sample-057"))
        dialog.usage.setCurrentIndex(2)
        dialog.save_button.click()
        assert dialog.result() == QDialog.DialogCode.Accepted
        return dialog.result()

    monkeypatch.setattr(ui.ProviderDialog, "exec", configure)
    try:
        widget.add_provider()
        assert len(widget.registry.models) == 2
        assert widget.registry.reply == widget.registry.vision
        assert widget.registry.models[-1].model_id == "sample-057"
        assert widget.registry == registry.load_registry(active_only=True)
        assert widget._selected_provider().base_url == base
        assert widget.assignment_boxes[0].findText("sample-099") >= 0
        widget.assignment_boxes[0].setEditText("typed/model")
        widget.save_function_assignment()
        assert widget.registry.reply != widget.registry.vision
        assert len(widget.registry.models) == 3
        assert "dummy-account-A" not in registry_file.read_text(encoding="utf-8")
        assert "dummy-account-A" not in routes_file.read_text(encoding="utf-8")
        assert env_file.read_text(encoding="utf-8").count("dummy-account-A") == 1
        config = routes.load_routes(routes_file)
        settings = providers.LlmSettings()
        assert model_name(settings, config, desktop=True) == "typed/model"
        for desktop in (True, False):
            assert routes.invoke_stage("reply", settings, "", [], "hello", routes=config,
                                       desktop_reply=desktop) == "fixture response"
        assert routes.invoke_stage("vision", settings, "", [], "describe", routes=config,
                                   image_data_url="data:image/png;base64,AA==") == "fixture response"
        assert calls == [
            ("/v1/models", "Bearer dummy-account-A", None),
            ("/v1/chat/completions", "Bearer dummy-account-A", "typed/model"),
            ("/v1/chat/completions", "Bearer dummy-account-A", "typed/model"),
            ("/v1/chat/completions", "Bearer dummy-account-A", "sample-057"),
        ]
    finally:
        widget.close()
        widget.deleteLater()
        server.shutdown()
        thread.join(2)
        server.server_close()


def test_openai_template_and_requests_are_separate_from_subscription(app, saved, monkeypatch):
    dialog = ui.ProviderDialog(registry=saved)
    try:
        assert dialog.kind.currentData() == "openai"
        assert dialog.base_url.isReadOnly()
        assert dialog.base_url.text() == "https://api.openai.com/v1"
        with pytest.raises(ValueError, match="API Key"):
            dialog.updated_registry(saved)
        dialog.key.setText("fake-secret")
        value, connection, key = dialog.updated_registry(saved)
        assert len(value.models) == 1 and value.reply == saved.reply
        assert connection.name == "OpenAI 官方 API"
        assert key == "fake-secret"
        settings = providers.LlmSettings(connection.kind, connection.base_url, "sample")
        requests = []

        def simulated(request, **_kwargs):
            requests.append(request)
            if request.get_method() == "GET":
                return BytesIO(json.dumps({"data": [{"id": "sample"}, {"id": "sample"},
                                                     {"id": "fake-secret"}, {"id": "a\nb"}]}).encode())
            return BytesIO(b'{"choices":[{"message":{"content":"ok"}}]}')

        monkeypatch.setattr(providers.transport, "open_model", simulated)
        monkeypatch.setattr(subscription, "reply", Mock(side_effect=AssertionError()))
        assert providers.list_models(settings, key) == ["sample"]
        assert providers.chat(settings, key, [], "test") == "ok"
        assert [r.full_url for r in requests] == [
            "https://api.openai.com/v1/models", "https://api.openai.com/v1/chat/completions"]
        assert all(r.get_header("Authorization") == "Bearer fake-secret" for r in requests)
        assert json.loads(requests[1].data)["model"] == "sample"
        with pytest.raises(ValueError):
            replace(settings, base_url="https://example.invalid/v1").validated()
        dialog.kind.setCurrentIndex(dialog.kind.findData("custom"))
        assert not dialog.key.text() and not dialog.base_url.text()
        assert not dialog.base_url.isReadOnly()
    finally:
        dialog.close()
        dialog.deleteLater()


def test_catalog_cancel_switch_and_manual_fallback(app, monkeypatch, saved):
    dialog = ui.ProviderDialog(registry=saved)
    main_thread = get_ident()
    entered = Event()
    release = Event()
    calls = []

    def fetch(settings, key):
        assert get_ident() != main_thread
        calls.append((settings.provider, key))
        if settings.provider == "openai":
            entered.set()
            release.wait(3)
            return ["stale-model"]
        raise RuntimeError("HTTP 404")

    monkeypatch.setattr(model_catalog, "list_models", fetch)
    try:
        dialog.key.setText("fixture-Key-A")
        dialog.picker.fetch()
        assert entered.wait(2)
        first = dialog.picker.worker
        completed = []
        first.finished.connect(lambda: completed.append(True))
        dialog.kind.setCurrentIndex(dialog.kind.findData("custom"))
        dialog.base_url.setText("https://example.invalid/v1/models")
        dialog.picker.fetch()
        wait_for(app, lambda: dialog.picker.worker is None)
        assert "404" in dialog.picker.status.text()
        dialog.model_id.setEditText("private-model")
        release.set()
        wait_for(app, lambda: completed)
        assert first.key == ""
        assert dialog.model_id.currentText() == "private-model"
        assert dialog.model_id.findText("stale-model") == -1
        assert calls == [("openai", "fixture-Key-A"), ("custom", "")]
        value, connection, key = dialog.updated_registry(saved)
        assert not key and connection.base_url == "https://example.invalid/v1"
        assert value.models[-1].model_id == "private-model"
        assert value.reply == (value.models[-1].id,)
    finally:
        release.set()
        dialog.close()
        dialog.deleteLater()


def test_accounts_with_same_endpoint_and_model_keep_distinct_keys(app, saved, monkeypatch, tmp_path):
    env = tmp_path / ".env.local"
    monkeypatch.setattr(registry, "ENV_FILE", env)
    monkeypatch.setattr(routes, "ENV_FILE", env)
    monkeypatch.setattr(registry, "REGISTRY_FILE", tmp_path / "model_registry.json")
    value = saved
    for i, stage in enumerate(("reply", "vision")):
        dialog = ui.ProviderDialog(registry=value)
        try:
            dialog.model_id.setEditText("shared-model")
            dialog.key.setText(f"fake-account-{i}")
            assert dialog.model_id.currentText() == "shared-model"
            dialog.usage.setCurrentIndex(i)
            value, connection, key = dialog.updated_registry(value)
            registry.save_provider_key(connection.id, key, connection.kind, connection.base_url)
            assert stage in dialog.selected_stages()
        finally:
            dialog.close()
            dialog.deleteLater()
    registry.save_registry(value)
    assert len({p.name for p in value.providers}) == 3
    assert value.reply != value.vision
    assert "fake-account-" not in registry.REGISTRY_FILE.read_text(encoding="utf-8")
    assert routes.load_route_key(value.reply[0], "openai", providers.OPENAI_URL) == "fake-account-0"
    assert routes.load_route_key(value.vision[0], "openai", providers.OPENAI_URL) == "fake-account-1"
    assert not registry.load_provider_key(value.providers[-1].id, "custom", providers.OPENAI_URL)
    edited = ui.ProviderDialog(value.providers[-1], registry=value)
    try:
        assert not edited.key.text()
        assert edited._source()[1] == "fake-account-1"
        edited.kind.setCurrentIndex(edited.kind.findData("custom"))
        edited.base_url.setText("https://other.example/v1")
        assert edited._source()[1] == ""
        edited.key.setText("retyped")
        edited.base_url.setText("https://replacement.example/v1")
        assert edited._source()[1] == ""
    finally:
        edited.close()
        edited.deleteLater()


def test_adding_just_a_connection_leaves_runtime_assignments_untouched(page, monkeypatch):
    store, store_key = Mock(), Mock()
    monkeypatch.setattr(ui, "save_registry", store)
    monkeypatch.setattr(ui, "save_provider_key", store_key)

    def only_connection(dialog):
        dialog.key.setText("fixture-only")
        assert dialog.save_button.text() == "保存连接"
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(ui.ProviderDialog, "exec", only_connection)
    before = page.registry
    page.add_provider()
    assert len(page.registry.providers) == 2
    assert page.registry.models == before.models
    assert page.registry.reply == before.reply
    assert not page.registry.vision
    store.assert_called_once_with(page.registry)
    store_key.assert_called_once()
    ui.persist_registry.assert_not_called()
    assert page._selected_provider().kind == "openai"


def test_task_drafts_and_quick_switch_reuse_saved_models(page):
    page.assignment_boxes[0].setEditText("not-yet-saved")
    page.stages.setCurrentRow(1)
    box = page.assignment_providers[0]
    box.setCurrentIndex(box.findData("local"))
    page.assignment_boxes[0].setEditText("vision-only")
    page.save_function_assignment()
    assert page.registry.reply == ("my_chat",)
    assert page.registry.vision == (page.registry.models[-1].id,)
    page.stages.setCurrentRow(0)
    assert page.assignment_boxes[0].currentText() == "not-yet-saved"
    page._open_connections()
    assert page.connection_tabs.currentIndex() == 0
    page.providers.setCurrentRow(1)
    page.quick_picker.box.setEditText("vision-only")
    page.quick_reply.click()
    page.tabs.setCurrentIndex(0)
    assert page.assignment_boxes[0].currentText() == "vision-only"
    assert page.registry.reply == page.registry.vision
    assert len(page.registry.models) == 2
    page.assignment_boxes[0].setEditText("demo-chat")
    page.save_function_assignment()
    assert page.registry.reply == ("my_chat",)
    assert page.registry.models[0].name == "本地别名"
    assert len(page.registry.models) == 2


def test_incomplete_or_duplicate_task_does_not_save(page):
    page._show_next_candidate()
    box = page.assignment_providers[1]
    box.setCurrentIndex(box.findData("local"))
    page.save_function_assignment()
    ui.persist_registry.assert_not_called()
    assert "模型 ID" in page.feedback.text()
    page.assignment_boxes[1].setEditText("demo-chat")
    page.save_function_assignment()
    ui.persist_registry.assert_not_called()
    assert "只能选择一次" in page.feedback.text()
    page.assignment_boxes[1].setEditText("spare")
    page.save_function_assignment()
    ui.persist_registry.assert_called_once()
    assert len(page.registry.reply) == 2
    page.stages.setCurrentRow(1)
    page.stages.setCurrentRow(0)
    assert page.assignment_boxes[1].currentText() == "spare"


def test_primary_replacement_keeps_only_unaffected_backups_and_efforts(saved):
    sub = ProviderConnection("sub", "订阅", subscription.PROVIDER, subscription.BASE_URL)
    a = RegisteredModel("suba", "A", sub.id, "gpt-6.2-sol")
    b = RegisteredModel("subb", "B", sub.id, "gpt-6-astra")
    base = replace(saved, providers=saved.providers + (sub,), models=(*saved.models, a, b),
                   reply=(a.id, "my_chat", b.id),
                   stage_efforts={"reply": {a.id: "low", b.id: "high"}}).validated()
    value = base.with_primary("reply", "my_chat")
    assert value.reply == ("my_chat", b.id)
    assert value.stage_efforts == {"reply": {b.id: "high"}}
    assert base.reply[0] == a.id
    with pytest.raises(ValueError):
        base.with_primary("vision", a.id)
    disabled = RegisteredModel("disabled", "Disabled", "local", "off", enabled=False)
    with pytest.raises(ValueError, match="停用"):
        replace(saved, models=(*saved.models, disabled)).with_model("local", "off")


def test_page_reuses_catalog_without_fetch_or_registering_all_models(app, page, monkeypatch):
    fetch = Mock(return_value=["hidden", "Bright-Model", "vision-alternative"])
    monkeypatch.setattr(model_catalog, "list_models", fetch)
    picker = page.assignment_pickers[0]
    picker.fetch_button.click()
    wait_for(app, lambda: picker.worker is None)
    assert page.assignment_boxes[0].currentText() == "demo-chat"
    assert page.assignment_boxes[0].completer().filterMode() == Qt.MatchFlag.MatchContains
    page._open_connections()
    page.providers.setCurrentRow(1)
    assert page.quick_picker.box.findText("Bright-Model") >= 0
    page.tabs.setCurrentIndex(0)
    assert page.assignment_boxes[0].findText("vision-alternative") >= 0
    fetch.assert_called_once()
    assert len(page.registry.models) == 1
    ui.persist_registry.assert_not_called()


def test_enter_in_editable_search_never_submits_a_fragment(app, saved):
    dialog = ui.ProviderDialog(registry=saved)
    dialog.show()
    try:
        app.processEvents()
        dialog.key.setText("sample-key")
        dialog.picker.configure(catalog=["demo-chat", "demo-vision"])
        box = dialog.model_id
        box.setFocus()
        QTest.keyClicks(box.lineEdit(), "chat")
        app.processEvents()
        assert box.completer().completionCount() == 1
        popup = box.completer().popup()
        QTest.keyClick(popup, Qt.Key.Key_Down)
        QTest.keyClick(popup, Qt.Key.Key_Return)
        assert box.currentText() == "demo-chat"
        assert dialog.isVisible()
        box.setEditText("manual")
        QTest.keyClick(box.lineEdit(), Qt.Key.Key_Return)
        assert dialog.isVisible()
        dialog.save_button.click()
        assert dialog.result() == QDialog.DialogCode.Accepted
    finally:
        dialog.close()
        dialog.deleteLater()


def test_immediate_catalog_results_survive_deferred_worker_deletion(app, saved, monkeypatch):
    dialog = ui.ProviderDialog(registry=saved)
    dialog.show()
    dialog.key.setText("dummy-key")
    picker = dialog.picker
    try:
        for index in range(10):
            entry = f"model-{index}"
            monkeypatch.setattr(model_catalog, "list_models", Mock(return_value=[entry]))
            picker.fetch_button.click()
            deadline = time.monotonic() + 2
            while picker.worker is not None and time.monotonic() < deadline:
                # qWait delivers queued callbacks and deferred deletes, like app.exec().
                QTest.qWait(5)
            assert picker.worker is None and picker.fetch_button.isEnabled()
            assert picker.box.itemText(0) == entry
            assert not picker.box.currentText()
            picker.box.hidePopup()
    finally:
        dialog.close()
        dialog.deleteLater()
