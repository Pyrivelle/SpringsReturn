"""Provider connections, reusable models, and their task assignments.

The registry is local metadata. Secrets remain in .env.local; the existing
model_routes.json remains the runtime route format for chat/QQ/voice workers.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from uuid import uuid4

from . import chatgpt_subscription as subscription
from .providers import ENV_FILE, ROOT, LlmSettings, load_settings
from zhuangfy.paths import Paths
from .routes import (IDENTIFIER, MAX_ROUTES, STAGES, ModelCandidate,
                     ModelRoutes, StagePolicy, load_routes, save_routes)

REGISTRY_FILE = ROOT / "model_registry.json"
MAX_PROVIDERS = 12
MAX_MODELS = 40


@dataclass(frozen=True)
class ProviderConnection:
    id: str
    name: str
    kind: str
    base_url: str

    def validated(self) -> "ProviderConnection":
        if not IDENTIFIER.fullmatch(self.id):
            raise ValueError("供应商标识符只能使用小写字母、数字和下划线")
        if not self.name.strip() or len(self.name) > 60:
            raise ValueError("请填写供应商名称")
        checked = LlmSettings(self.kind, self.base_url, "validation-model").validated()
        return ProviderConnection(self.id, self.name.strip(), self.kind, checked.base_url)


@dataclass(frozen=True)
class RegisteredModel:
    id: str                 # Stable, unique local identifier used by routes.
    name: str               # Display name in the UI.
    provider_id: str
    model_id: str           # Actual ID sent to the API.
    enabled: bool = True
    thinking: str = "auto"  # auto preserves the provider's current behavior.
    reasoning_effort: str = ""
    image_input: bool | None = None

    def validated(self) -> "RegisteredModel":
        if not IDENTIFIER.fullmatch(self.id):
            raise ValueError("模型标识符只能使用小写字母、数字和下划线，最多 40 字符")
        if not self.name.strip() or len(self.name) > 80:
            raise ValueError("请填写模型名称")
        if not IDENTIFIER.fullmatch(self.provider_id):
            raise ValueError("模型引用了无效供应商")
        if not self.model_id.strip() or len(self.model_id) > 200 or not self.model_id.isprintable():
            raise ValueError("请填写有效的模型 ID，最多 200 个字符")
        if type(self.enabled) is not bool:
            raise ValueError("模型启用状态无效")
        if self.thinking not in {"auto", "enabled", "disabled"}:
            raise ValueError("模型思考模式无效")
        if self.image_input is not None and type(self.image_input) is not bool:
            raise ValueError("图片输入设置无效")
        return RegisteredModel(self.id, self.name.strip(), self.provider_id,
                               self.model_id.strip(), self.enabled, self.thinking, self.reasoning_effort,
                               self.image_input)


@dataclass(frozen=True)
class ModelRegistry:
    providers: tuple[ProviderConnection, ...]
    models: tuple[RegisteredModel, ...]
    planner: tuple[str, ...]
    reply: tuple[str, ...]
    vision: tuple[str, ...] = ()
    memory: str = ""
    stage_efforts: dict[str, dict[str, str]] = field(default_factory=dict)

    def with_model(self, provider_id: str, model_id: str) -> tuple["ModelRegistry", RegisteredModel]:
        """Remember only a chosen API model, scoped to one connection/account."""
        model_id = model_id.strip()
        if not any(p.id == provider_id for p in self.providers):
            raise ValueError("请先选择供应商连接")
        matches = [item for item in self.models
                   if item.provider_id == provider_id and item.model_id == model_id]
        for item in matches:
            if item.enabled:
                return self, item
        if matches:
            raise ValueError("这个模型已停用，请在供应商与账号中编辑并启用")
        if len(self.models) >= MAX_MODELS:
            raise ValueError(f"已保存 {MAX_MODELS} 个模型，请先删除不再使用的模型")
        name = model_id.rsplit("/", 1)[-1] or model_id
        model = RegisteredModel("model_" + uuid4().hex[:16], name[:80], provider_id, model_id).validated()
        return replace(self, models=self.models + (model,)), model

    def with_primary(self, stage: str, identifier: str) -> "ModelRegistry":
        """Replace just the first choice. Do not turn the old account into a fallback."""
        if stage not in ("reply", "vision"):
            raise ValueError("请选择回复或识图")
        backups = tuple(name for name in getattr(self, stage)[1:] if name != identifier)
        assigned = (identifier, *backups)
        efforts = dict(self.stage_efforts)
        kept = {name: effort for name, effort in efforts.pop(stage, {}).items() if name in assigned}
        if kept:
            efforts[stage] = kept
        return replace(self, **{stage: assigned}, stage_efforts=efforts).validated()

    def validated(self) -> "ModelRegistry":
        if len(self.providers) > MAX_PROVIDERS or len(self.models) > MAX_MODELS:
            raise ValueError("供应商或模型数量超过上限")
        providers = {p.id: p.validated() for p in self.providers}
        models = {m.id: m.validated() for m in self.models}
        if len(providers) != len(self.providers) or len(models) != len(self.models):
            raise ValueError("供应商或模型标识符不能重复")
        for model in models.values():
            if model.provider_id not in providers:
                raise ValueError(f"模型 {model.id} 引用了不存在的供应商")
            provider = providers[model.provider_id]
            LlmSettings(provider.kind, provider.base_url, model.model_id).validated()
            if model.reasoning_effort and (provider.kind != subscription.PROVIDER or
                    model.reasoning_effort not in subscription.reasoning_levels(model.model_id)):
                raise ValueError(f"{model.id} 的推理等级无效")
            if model.thinking != "auto" and provider.kind not in {"deepseek", "siliconflow"}:
                raise ValueError(f"{model.id} 的供应商尚不支持手动思考开关")
        for stage in STAGES:
            ids = getattr(self, stage)
            if len(ids) > MAX_ROUTES or len(set(ids)) != len(ids):
                raise ValueError(f"{stage} 最多分配 {MAX_ROUTES} 个不同模型")
            if any(name not in models or not models[name].enabled for name in ids):
                raise ValueError(f"{stage} 引用了不存在或未启用的模型")
            if stage == "vision" and any(providers[models[name].provider_id].kind == subscription.PROVIDER for name in ids):
                raise ValueError("ChatGPT 订阅模型只可分配给 Reply 或 Planner")
        if not isinstance(self.stage_efforts, dict):
            raise ValueError("任务推理等级格式无效")
        for stage, efforts in self.stage_efforts.items():
            if stage not in {"reply", "planner"} or not isinstance(efforts, dict):
                raise ValueError("任务推理等级仅适用于回复和 Planner")
            for name, effort in efforts.items():
                model = models.get(name)
                if (name not in getattr(self, stage) or model is None or
                        providers[model.provider_id].kind != subscription.PROVIDER or
                        not isinstance(effort, str) or
                        (effort and effort not in subscription.reasoning_levels(model.model_id))):
                    raise ValueError(f"{stage} 的模型 {name} 推理等级无效")
        if not self.reply:
            raise ValueError("回复至少需要一个启用模型")
        if self.memory and (self.memory not in models or not models[self.memory].enabled):
            raise ValueError("记忆整理引用了不存在或未启用的模型")
        if self.memory and providers[models[self.memory].provider_id].kind == subscription.PROVIDER:
            raise ValueError("ChatGPT 订阅模型只可分配给 Reply 或 Planner")
        return self

    def materialize(self, previous: ModelRoutes) -> ModelRoutes:
        self.validated()
        providers = {item.id: item for item in self.providers}
        models = {item.id: item for item in self.models}
        policies = {}
        for stage in STAGES:
            old = previous.for_stage(stage)
            candidates = []
            for name in getattr(self, stage):
                model = models[name]
                provider = providers[model.provider_id]
                effort = self.stage_efforts.get(stage, {}).get(name, model.reasoning_effort)
                matching = next((item for item in old.candidates if
                                 (item.id, item.provider, item.base_url, item.model) ==
                                 (model.id, provider.kind, provider.base_url, model.model_id)), None)
                candidates.append(ModelCandidate(model.id, provider.kind,
                                                 provider.base_url, model.model_id,
                                                 thinking=model.thinking,
                                                 planner_format=matching.planner_format if matching else "auto",
                                                 reasoning_effort=effort, image_input=model.image_input))
            policies[stage] = StagePolicy(
                tuple(candidates), old.retries, old.retry_delay,
                old.timeout, old.total_timeout)
        return ModelRoutes(**policies).validated()


def _initial_registry(*, active_only: bool = False) -> ModelRegistry:
    """Import existing routes without changing either legacy settings file."""
    routes = load_routes(stages=("reply", "vision")) if active_only else load_routes()
    providers: list[ProviderConnection] = []
    models: list[RegisteredModel] = []
    by_endpoint: dict[tuple[str, str], str] = {}
    assignments: dict[str, tuple[str, ...]] = {}
    stage_efforts: dict[str, dict[str, str]] = {}

    def add_model(identifier: str, kind: str, url: str, model_id: str,
                  enabled: bool = True, thinking: str = "auto", reasoning_effort: str = "",
                  image_input: bool | None = None) -> str:
        endpoint = (kind, url)
        provider_id = by_endpoint.get(endpoint)
        if provider_id is None:
            provider_id = f"provider_{len(providers) + 1}"
            from .providers import PROVIDERS
            providers.append(ProviderConnection(provider_id, PROVIDERS.get(kind, kind),
                                                kind, url))
            by_endpoint[endpoint] = provider_id
        existing = next((m for m in models if m.id == identifier), None)
        if existing:
            if (existing.provider_id, existing.model_id, existing.enabled, existing.thinking) != (
                    provider_id, model_id, enabled, thinking):
                raise ValueError("同一模型标识符在旧路由中指向不同模型")
            return identifier
        models.append(RegisteredModel(identifier, model_id.rsplit("/", 1)[-1],
                                      provider_id, model_id,
                                      enabled, thinking, reasoning_effort, image_input))
        return identifier

    for stage in STAGES:
        names = []
        for candidate in routes.for_stage(stage).candidates:
            identifier = add_model(candidate.id, candidate.provider,
                                   candidate.base_url, candidate.model,
                                   candidate.enabled, candidate.thinking, candidate.reasoning_effort,
                                   candidate.image_input)
            if candidate.enabled:
                names.append(identifier)
                if candidate.provider == subscription.PROVIDER:
                    registered = next(model for model in models if model.id == identifier)
                    if candidate.reasoning_effort != registered.reasoning_effort:
                        stage_efforts.setdefault(stage, {})[identifier] = candidate.reasoning_effort
        assignments[stage] = tuple(names)
    if not assignments["reply"] or (not active_only and not assignments["planner"]):
        fallback = load_settings()
        identifier = "default_chat"
        add_model(identifier, fallback.provider, fallback.base_url, fallback.model)
        for stage in (("reply",) if active_only else ("planner", "reply")):
            if not assignments[stage]:
                assignments[stage] = (identifier,)
    memory = ""
    return ModelRegistry(tuple(providers), tuple(models), assignments["planner"],
                         assignments["reply"], assignments["vision"], memory, stage_efforts).validated()


def load_registry(path: Path | None = None, *, active_only: bool = False) -> ModelRegistry:
    path = Paths.current().settings_source(path or REGISTRY_FILE)
    if not path.is_file():
        return _initial_registry(active_only=active_only)
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise ValueError("模型管理配置版本无效")
    if active_only:
        # Leave dormant assignments in the read-only source. They cannot block
        # a model deletion or be silently re-enabled by this desktop.
        raw["planner"], raw["memory"] = [], ""
        if isinstance(raw.get("stage_efforts"), dict):
            raw["stage_efforts"].pop("planner", None)
    return ModelRegistry(
        tuple(ProviderConnection(**p) for p in raw["providers"]),
        tuple(RegisteredModel(**m) for m in raw["models"]),
        tuple(raw.get("planner", ())), tuple(raw.get("reply", ())),
        tuple(raw.get("vision", ())), str(raw.get("memory", "")),
        raw.get("stage_efforts", {}),
    ).validated()


def save_registry(value: ModelRegistry, path: Path | None = None) -> None:
    path = path or REGISTRY_FILE
    value.validated()
    raw = {"version": 1, "providers": [asdict(p) for p in value.providers],
           "models": [{key: v for key, v in asdict(m).items() if v is not None} for m in value.models],
           **{stage: list(getattr(value, stage)) for stage in STAGES},
           "memory": value.memory}
    if value.stage_efforts:
        raw["stage_efforts"] = value.stage_efforts
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    try:
        temporary.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def provider_key_name(identifier: str) -> str:
    if not IDENTIFIER.fullmatch(identifier):
        raise ValueError("无效供应商标识符")
    return "ZHUANGFY_PROVIDER_" + identifier.upper() + "_API_KEY"


def _secret_target(kind: str, base_url: str) -> str:
    return hashlib.sha256((kind + "\0" + base_url.rstrip("/")).encode("utf-8")).hexdigest()[:32]


def load_provider_key(identifier: str, kind: str, base_url: str) -> str:
    name = provider_key_name(identifier)
    values = {}
    try:
        source = Paths.current().secret_source(ENV_FILE, name)
        for line in source.read_text(encoding="utf-8-sig").splitlines():
            key, separator, value = line.partition("=")
            if separator:
                values[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        return ""
    return values.get(name, "") if values.get(name + "_TARGET") == _secret_target(kind, base_url) else ""


def save_provider_key(identifier: str, secret: str, kind: str, base_url: str) -> None:
    name = provider_key_name(identifier)
    value = secret.strip()
    if not value or "\n" in value or "\r" in value:
        raise ValueError("API Key 不能为空且不能包含换行")
    target = _secret_target(kind, base_url)
    ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []
    lines = [line for line in lines if line.partition("=")[0].strip() not in
             {name, name + "_TARGET"}]
    lines.extend((name + "=" + value, name + "_TARGET=" + target))
    temporary = ENV_FILE.with_suffix(".tmp")
    try:
        temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(temporary, ENV_FILE)
    finally:
        temporary.unlink(missing_ok=True)


def save_assignments(value: ModelRegistry) -> None:
    """Persist the local catalog and routes only."""
    routes = value.materialize(load_routes(stages=("reply", "vision")))
    save_registry(value)
    save_routes(routes)
