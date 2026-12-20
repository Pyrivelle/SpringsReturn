from contextlib import closing
from io import BytesIO

import pytest

from zhuangfy.llm import chatgpt_subscription as sub
from zhuangfy.llm.providers import LlmSettings, ModelRequestError
from zhuangfy.llm import routes


def test_subscription_selected_only_for_desktop_reply(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert not sub.desktop_model()
    with pytest.raises(ValueError):
        sub.save_desktop_selection(True, "gpt-test")
    with closing(sub._db()) as db, db:
        sub._write(db, "grant", {"fixture": True})
    sub.save_desktop_selection(True, "gpt-test")
    monkeypatch.setattr(routes, "chat", lambda settings, *_a, **_k: settings.provider)
    assert routes.invoke_stage("reply", LlmSettings(), "key", [], "test",
                               desktop_reply=True, routes=routes.ModelRoutes()) == sub.PROVIDER
    assert routes.invoke_stage("reply", LlmSettings(), "key", [], "test",
                               routes=routes.ModelRoutes()) == "siliconflow"
    sub.disconnect()
    assert not sub.desktop_model()
    assert not sub.connected()


def test_subscription_reply_requires_complete_stream(monkeypatch):
    def request(path, timeout, body):
        assert path == "/responses"
        assert body == {"model": "gpt-test", "store": False, "stream": True,
                        "input": [{"role": "developer", "content": "test"}]}
        return BytesIO(b'data: {"type":"response.output_text.delta","delta":"ok"}\n'
                       b'data: {"type":"response.completed"}\n')
    monkeypatch.setattr(sub, "_model_request", request)
    assert sub.reply("gpt-test", [{"role": "system", "content": "test"}], 5) == "ok"
    monkeypatch.setattr(sub, "_model_request", lambda *_: BytesIO(
        b'data: {"type":"response.output_text.delta","delta":"partial"}\n'))
    with pytest.raises(ModelRequestError):
        sub.reply("gpt-test", [], 5)


def test_saved_effort_reaches_desktop_responses_payload(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    with closing(sub._db()) as db, db:
        sub._write(db, "grant", {"fixture": True})
        sub._write(db, "desktop_reply", {"enabled": True, "model": "gpt-6.2-sol"})
    assert sub.desktop_selection() == (True, "gpt-6.2-sol", "")

    requests = []

    def request(path, timeout, body):
        assert path == "/responses"
        requests.append(body)
        return BytesIO(b'data: {"type":"response.output_text.delta","delta":"ok"}\n'
                       b'data: {"type":"response.completed"}\n')

    monkeypatch.setattr(sub, "_model_request", request)
    assert routes.invoke_stage("reply", LlmSettings(), "", [], "Test", desktop_reply=True, routes=routes.ModelRoutes()) == "ok"
    assert "reasoning" not in requests[-1]
    sub.save_desktop_selection(True, "gpt-6.2-sol", "high")
    assert routes.invoke_stage("reply", LlmSettings(), "", [], "Test", desktop_reply=True, routes=routes.ModelRoutes()) == "ok"
    assert requests[-1]["reasoning"] == {"effort": "high"}

    with pytest.raises(ValueError, match="推理等级"):
        sub.save_desktop_selection(True, "gpt-6.2-sol", "none")
    assert sub.desktop_selection() == (True, "gpt-6.2-sol", "high")
    sub.save_desktop_selection(True, "gpt-6-luna", "none")
    assert routes.invoke_stage("reply", LlmSettings(), "", [], "Test", desktop_reply=True, routes=routes.ModelRoutes()) == "ok"
    assert requests[-1]["reasoning"] == {"effort": "none"}


def test_registered_subscription_reply_is_shared_and_keeps_candidate_order(monkeypatch, tmp_path):
    from zhuangfy.llm.model_registry import ModelRegistry, ProviderConnection, RegisteredModel

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    default = LlmSettings()
    registry = ModelRegistry(
        (ProviderConnection("existing", "Existing", default.provider, default.base_url),
         ProviderConnection("subscription", "ChatGPT", sub.PROVIDER, sub.BASE_URL)),
        (RegisteredModel("existing_model", "Existing", "existing", default.model),
         RegisteredModel("sol", "Sol", "subscription", "gpt-6.2-sol", reasoning_effort="high")),
        planner=("existing_model",), reply=("existing_model", "sol"))
    path = tmp_path / "routes.json"
    routes.save_routes(registry.materialize(routes.ModelRoutes()), path)
    config = routes.load_routes(path)
    assert config.reply.candidates[1].reasoning_effort == "high"
    monkeypatch.setattr(routes, "load_route_key", lambda *_: "fixture")
    monkeypatch.setattr(sub, "desktop_selection", lambda: (True, "gpt-6-luna", "none"))
    attempts = []

    def chat(settings, *_args, **kwargs):
        attempts.append((settings.provider, settings.model, kwargs.get("reasoning_effort")))
        if settings.provider != sub.PROVIDER:
            raise ModelRequestError("test failure")
        return "reply"

    monkeypatch.setattr(routes, "chat", chat)
    for desktop in (False, True):
        attempts.clear()
        assert routes.invoke_stage("reply", default, "", [], "Test",
                                   desktop_reply=desktop, routes=config) == "reply"
        assert attempts == [(default.provider, default.model, None),
                            (sub.PROVIDER, "gpt-6.2-sol", "high")]

    from dataclasses import replace
    with pytest.raises(ValueError, match="只可分配给 Reply"):
        replace(registry, vision=("sol",)).validated()


@pytest.mark.parametrize("planner_format", ["auto", "json_schema", "prompt"])
def test_subscription_planner_format_and_repair(monkeypatch, planner_format):
    candidate = routes.ModelCandidate("sol", sub.PROVIDER, sub.BASE_URL, "gpt-6.2-sol",
                                      planner_format=planner_format, reasoning_effort="high")
    config = routes.ModelRoutes(planner=routes.StagePolicy(candidates=(candidate,)))
    requests = []
    schema = {"type": "object", "properties": {"action": {"type": "string"}},
              "required": ["action"], "additionalProperties": False}

    def request(path, timeout, body):
        import json

        assert path == "/responses"
        requests.append(body)
        result = "not-json" if len(requests) == 1 else '{"action":"reply"}'
        event = json.dumps({"type": "response.output_text.delta", "delta": result})
        return BytesIO(f'data: {event}\ndata: {{"type":"response.completed"}}\n'.encode())

    monkeypatch.setattr(sub, "_model_request", request)
    assert routes.invoke_stage("planner", LlmSettings(), "", [], "Return a JSON object", routes=config,
                               planner_schema=schema, response_validator=lambda text: text.startswith("{")) == '{"action":"reply"}'
    assert len(requests) == 2
    for body in requests:
        assert body["reasoning"] == {"effort": "high"}
        assert all(entry["role"] != "system" for entry in body["input"])
        if planner_format == "auto":
            assert body["text"]["format"] == {"type": "json_object"}
        elif planner_format == "json_schema":
            assert body["text"]["format"] == {"type": "json_schema", "name": "planner_decision_v3",
                                              "strict": True, "schema": schema}
        else:
            assert "text" not in body
