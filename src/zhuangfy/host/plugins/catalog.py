"""Static inventory. No plugin imports, entry-point execution or auto-installation."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import json
from pathlib import Path
import re

from zhuangfy.sdk import SDK_VERSION, Data
from ..events import freeze, valid_id

BUILTINS = Path(__file__).resolve().parents[2] / "builtin_plugins/catalog"
PERMISSION = {"command": "command.register", "event": "event.subscribe",
              "behavior": "behavior.register", "tool": "tool.register",
              "adapter": "adapter.register"}
_ID = re.compile(r"[a-z][a-z0-9_]*(?:[.-][a-z0-9_]+)*")
_MAX_MANIFEST = 16_384
_MAX_CONFIG = 65_536
type Component = tuple[str, str]


class Invalid(ValueError):
    """Only fixed diagnostics may be projected into status output."""


def require(condition, code: str):
    if not condition:
        raise Invalid(code)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate_field")
        result[key] = value
    return result


def checked_path(path: Path):
    # Check before resolve() to reject aliases, including Windows junctions.
    require(".." not in path.parts, "path_traversal")
    for part in (path, *path.parents):
        require(not part.is_symlink() and not part.is_junction(), "linked_path")


def read_object(path: Path, limit=_MAX_CONFIG) -> dict:
    try:
        checked_path(path)
        require(path.is_file(), "missing_file")
        with path.open("rb") as stream:
            raw = stream.read(limit + 1)
        require(len(raw) <= limit, "file_too_large")
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
        require(type(data) is dict, "expected_object")
        return data
    except Invalid:
        raise
    except OSError:
        raise Invalid("file_unavailable") from None
    except (ValueError, RecursionError):
        raise Invalid("bad_json") from None


def _identifier(value):
    return type(value) is str and len(value) <= 80 and _ID.fullmatch(value) is not None


def _names(items, field_name, valid=_identifier):
    require(type(items) is list and all(map(valid, items)), "invalid_" + field_name)
    require(len(items) == len(set(items)), "duplicate_" + field_name)
    return tuple(items)


def _permission(name) -> bool:
    return type(name) is str and (
        name in PERMISSION.values() or name in {"task.spawn", "tool.model"}
        or (name.startswith("tool.call.") and _identifier(name[10:])))


@dataclass(frozen=True, slots=True)
class Manifest:
    id: str
    name: str
    version: str
    requires: tuple[str, ...]
    permissions: frozenset[str]
    components: tuple[Component, ...]


def read_manifest(folder: Path) -> Manifest:
    checked_path(folder)
    require(folder.is_dir(), "invalid_directory")
    data = read_object(folder / "plugin.json", _MAX_MANIFEST)
    require(data.keys() == {"manifest_version", "sdk_version", "id", "name", "version",
                            "requires", "entry", "permissions", "components"}, "manifest_fields")
    for key, version in (("manifest_version", 1), ("sdk_version", SDK_VERSION)):
        require(type(data[key]) is int and data[key] == version, "invalid_" + key)
    require(_identifier(data["id"]) and data["id"] == folder.name, "id_directory_mismatch")
    require(valid_id(data["name"]) and valid_id(data["version"]), "invalid_metadata")
    require(data["entry"] == "plugin.py", "invalid_entry")
    entry = folder / "plugin.py"
    checked_path(entry)
    require(entry.is_file() and entry.resolve().parent == folder.resolve(), "missing_entry")
    dependencies = _names(data["requires"], "dependency")
    permissions = frozenset(_names(data["permissions"], "permission", _permission))
    components = []
    require(type(data["components"]) is list, "invalid_components")
    for item in data["components"]:
        require(type(item) is dict and item.keys() == {"kind", "name"}, "component_fields")
        kind, name = item["kind"], item["name"]
        require(type(kind) is str and kind in PERMISSION and _identifier(name), "invalid_component")
        require((kind, name) not in components, "duplicate_component")
        components.append((kind, name))
    require(sum(kind == "behavior" for kind, name in components) <= 1, "multiple_engines")
    return Manifest(folder.name, data["name"], data["version"], dependencies, permissions,
                    tuple(components))


@dataclass(frozen=True, slots=True, repr=False)
class Rule:
    enabled: bool
    trusted_source: str
    grants: frozenset[str]
    settings: Data
    sources: tuple[str, ...]
    scopes: tuple[str, ...]
    require_identity: bool


@dataclass(frozen=True, slots=True)
class Config:
    plugins: dict[str, Rule]
    engine: str | None
    tools_enabled: bool
    ambiguous: bool

    @classmethod
    def parse(cls, config: dict) -> Config:
        require(type(config) is dict and config.keys() <= {
            "plugins", "engine", "tools_enabled"}, "config_fields")
        plugins = config.get("plugins", {})
        require(type(plugins) is dict, "invalid_plugins")
        tools_enabled = config.get("tools_enabled", False)
        require(type(tools_enabled) is bool, "invalid_tools_flag")
        rules = {}
        for name, raw in plugins.items():
            require(_identifier(name) and type(raw) is dict and raw.keys() <= {
                "enabled", "trusted_source", "grants", "settings", "sources", "scopes",
                "require_identity"}, "rule_fields")
            enabled = raw.get("enabled", False)
            source = raw.get("trusted_source", "")
            identity = raw.get("require_identity", False)
            require(type(enabled) is bool and type(identity) is bool and type(source) is str,
                    "invalid_rule")
            grants = _names(raw.get("grants", []), "grant", _permission)
            sources = _names(raw.get("sources", ["console"]), "source", valid_id)
            scopes = _names(raw.get("scopes", ["private"]), "scope",
                            lambda value: value in ("private", "group"))
            try:
                settings = freeze(raw.get("settings", {}), limit=_MAX_CONFIG)
            except (TypeError, ValueError, RecursionError):
                raise Invalid("invalid_settings") from None
            rules[name] = Rule(enabled, source, frozenset(grants), settings, sources,
                               scopes, identity)
        engine = config.get("engine")
        ambiguous = engine is not None and not _identifier(engine)
        return cls(rules, None if ambiguous else engine, tools_enabled, ambiguous)


@dataclass(slots=True)
class Item:
    folder: Path
    source: str
    rule: Rule | None
    manifest: Manifest | None = None
    state: str = "eligible"
    reason: str = ""
    count: int = 0
    errors: int = 0

    @property
    def id(self) -> str:
        return self.folder.name

    def mark(self, state: str, reason: str = ""):
        self.state, self.reason = state, reason

    def public(self):
        manifest = self.manifest
        return {"id": self.id, "source": self.source, "enabled": bool(self.rule and self.rule.enabled),
                "state": self.state, "reason": self.reason,
                "manifest_version": 1 if manifest else None,
                "sdk_version": SDK_VERSION if manifest else None,
                "entry": "plugin.py" if manifest else None,
                "version": manifest.version if manifest else None,
                "name": manifest.name if manifest else None,
                "requires": list(manifest.requires) if manifest else [],
                "permissions": sorted(manifest.permissions) if manifest else [],
                "components": [{"kind": k, "name": n} for k, n in manifest.components] if manifest else [],
                "count": self.count, "errors": self.errors}


def _inspect(item: Item, config: Config):
    try:
        manifest = item.manifest = read_manifest(item.folder)
        rule = item.rule
        if not rule or not rule.enabled:
            item.mark("disabled", "not_enabled")
            return
        expected = "builtin" if item.source == "builtin" else str(item.folder.resolve(strict=True))
        require(rule.trusted_source == expected, "untrusted_source")
        require(item.source == "builtin" or "adapter.register" not in manifest.permissions,
                "builtin_adapter_only")
        require(manifest.permissions <= rule.grants, "insufficient_grants")
        require(all(PERMISSION[kind] in manifest.permissions for kind, _ in manifest.components),
                "undeclared_registration")
        if (not config.tools_enabled and manifest.components
                and all(kind == "tool" for kind, _ in manifest.components)):
            item.mark("disabled", "tools_disabled")
            return
        if any(kind == "behavior" for kind, _ in manifest.components):
            if config.ambiguous:
                item.mark("blocked", "ambiguous_engine")
            elif item.id != config.engine:
                item.mark("disabled", "engine_not_selected")
    except Invalid as exc:
        item.mark("blocked", str(exc))
    except (OSError, ValueError, RuntimeError):
        item.mark("blocked", "unreadable_path")


def _order(items: list[Item]) -> list[Item]:
    # Kahn's algorithm by layer. Resolve missing dependencies before cycles.
    pending = {item.id: item for item in items if item.state == "eligible"}
    ordered = []
    ready = set()
    while pending:
        missing, level = [], []
        for name, item in sorted(pending.items()):
            needs = set(item.manifest.requires) - ready
            if not needs:
                level.append(name)
            elif needs.difference(pending):
                missing.append(name)
        if not (level or missing):
            for item in pending.values():
                item.mark("blocked", "dependency_cycle_or_downstream")
            break
        for name in missing:
            pending.pop(name).mark("blocked", "dependency_unavailable")
        for name in level:
            ordered.append(pending.pop(name))
            ready.add(name)
    return ordered


def discover(config: Config, *, builtins: bool, extensions: Path | None):
    roots = []
    if builtins:
        roots.append(("builtin", BUILTINS))
    if extensions is not None:
        roots.append(("external", Path(extensions).absolute()))
    items = []
    for source, root in roots:
        try:
            checked_path(root)
            require(root.is_dir(), "root_missing")
            for path in sorted(root.iterdir()):
                if not path.is_dir() and not path.is_symlink() and not path.is_junction():
                    continue
                if path.name == "__pycache__" or path.name.startswith("."):
                    continue
                item = Item(path, source, config.plugins.get(path.name))
                items.append(item)
                _inspect(item, config)
        except (Invalid, OSError) as exc:
            error = Item(root, source, None)
            error.mark("blocked", str(exc) if isinstance(exc, Invalid) else "root_unavailable")
            items.append(error)
    counts = Counter(item.id for item in items)
    for item in items:
        if counts[item.id] > 1:
            item.mark("blocked", "duplicate_id")
    for name, rule in sorted(config.plugins.items()):
        if rule.enabled and name not in counts:
            missing = Item(Path(name), "missing", rule)
            missing.mark("blocked", "not_found")
            items.append(missing)
    return items, _order(items)
