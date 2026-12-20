"""Central path definitions, preserving existing local data until migration.

The legacy SenseVoice directory stays the default runtime location while it
exists. A caller can opt into a separate data directory explicitly. No files
are copied or silently relocated by this module.
"""

from __future__ import annotations

import os
import sys
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


_RESOURCE_KEYS = frozenset({
    "models", "samples", "gpt_sovits", "voice_training", "snowluma", "character_skill",
    "settings", "memory_service",
})
_READ_THROUGH = frozenset({
    "gpt_sovits_settings.json", "qq_settings.json", "llm_settings.json",
    "model_routes.json", "model_registry.json", "cognition_settings.json",
})


@dataclass(frozen=True)
class Paths:
    project_root: Path
    environment: Mapping[str, str]

    @staticmethod
    def source_root() -> Path | None:
        module = Path(__file__).resolve()
        return module.parents[2] if module.parents[1].name == "src" else None

    @classmethod
    def current(cls) -> "Paths":
        root = cls.source_root()
        if root is None:
            # Installed core wheels have no desktop checkout or writable site-packages.
            root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "SpringsReturn"
        return cls(root, os.environ)

    @property
    def legacy_root(self) -> Path:
        return self.project_root / "SenseVoice"

    def linked_directory(self, key: str) -> Path | None:
        """Explicit, checkout-local links. Installed cores never discover them."""
        if key not in _RESOURCE_KEYS:
            raise ValueError("Unknown external directory")
        if (self.source_root() is None or self.environment.get("ZHUANGFY_TEST_ISOLATION") == "1"
                or (self.environment is os.environ and
                    ("unittest.__main__" in sys.modules or "pytest" in sys.modules))):
            return None
        file = self.project_root / "config" / "local_paths.json"
        if not file.is_file():
            return None
        data = json.loads(file.read_text(encoding="utf-8-sig"))
        if (not isinstance(data, dict) or type(data.get("version")) is not int
                or data["version"] != 1 or set(data) - _RESOURCE_KEYS - {"version"}):
            raise ValueError("Invalid config/local_paths.json")
        if key not in data:
            return None
        value = data[key]
        if not isinstance(value, str) or not Path(value).is_absolute():
            raise ValueError(f"Absolute local path required for {key}")
        return Path(value).resolve()

    def _resource(self, key: str, variable: str, default: Path) -> Path:
        override = self.environment.get(variable, "").strip()
        if override:
            return Path(override).expanduser().resolve()
        return self.linked_directory(key) or default

    @property
    def linked_settings(self) -> Path | None:
        # A new/relocated profile must not inherit another profile's identity.
        if self.environment.get("ZHUANGFY_DATA_DIR", "").strip() or self.storage_root:
            return None
        return self.linked_directory("settings")

    def settings_source(self, local: Path) -> Path:
        """Resolve an input only. Save functions always keep the original local path."""
        if local.name not in _READ_THROUGH or local.exists() or local.parent != self.data_root:
            return local
        previous = self.linked_settings
        return previous / local.name if previous else local

    def secret_source(self, local: Path, name: str) -> Path:
        """Keep each named secret and its endpoint binding in the same file."""
        if local != self.data_root / ".env.local":
            return local
        previous = self.linked_settings
        if not previous:
            return local
        if local.is_file():
            for line in local.read_text(encoding="utf-8-sig").splitlines():
                key, sep, _ = line.partition("=")
                if sep and key.strip() in {name, name + "_TARGET"}:
                    return local
        return previous / ".env.local"

    @property
    def skills_root(self) -> Path:
        # Never load code from the writable user data directory.
        packaged = self.project_root / "plugins" / "skills"
        return packaged if packaged.exists() else self.legacy_root / "skills"

    @property
    def storage_root(self) -> Path | None:
        setting = self.project_root / "storage_location.json"
        if not setting.is_file():
            return None
        value = json.loads(setting.read_text(encoding="utf-8"))
        if value.get("version") != 1 or not isinstance(value.get("path"), str):
            raise ValueError("Invalid storage location setting")
        location = Path(value["path"]).expanduser()
        if not location.is_absolute():
            raise ValueError("Storage location must be absolute")
        return location.resolve()

    @property
    def project_data_root(self) -> Path:
        storage = self.storage_root
        return storage / "data" if storage else self.project_root / "data"

    @property
    def data_root(self) -> Path:
        override = self.environment.get("ZHUANGFY_DATA_DIR", "").strip()
        if override:
            return Path(override).expanduser().resolve()
        storage = self.storage_root
        if storage:
            return storage / "legacy"
        if self.legacy_root.is_dir():
            return self.legacy_root
        return self.project_root / "data"

    @property
    def resources_root(self) -> Path:
        local = self.project_root / "resources"
        installed = Path(sys.prefix) / "share" / "springsreturn" / "resources"
        if not local.exists() and installed.is_dir():
            return installed
        return local

    @property
    def persona_root(self) -> Path:
        modern = self.resources_root / "personas"
        return modern if modern.is_dir() else self.legacy_root / "persona_packs"

    @property
    def images_root(self) -> Path:
        modern = self.resources_root / "images"
        return modern if modern.is_dir() else self.legacy_root / "assets"

    @property
    def models_root(self) -> Path:
        return self._resource("models", "ZHUANGFY_MODELS_DIR", self.data_root / "models")

    @property
    def samples_root(self) -> Path:
        return self._resource("samples", "ZHUANGFY_SAMPLES_DIR", self.data_root / "samples")

    @property
    def character_skill_root(self) -> Path:
        return self._resource("character_skill", "ZHUANGFY_CHARACTER_SKILL_DIR",
                              self.project_root.parent / "zhuang-fangyi-skill")

    @property
    def conversation_root(self) -> Path:
        return self.data_root / "conversation_data"

    @property
    def memory_root(self) -> Path:
        return self.data_root / "memory_data"

    def config_file(self, filename: str) -> Path:
        if Path(filename).name != filename:
            raise ValueError("Configuration name must be a filename")
        return self.data_root / filename

    @property
    def gpt_sovits_root(self) -> Path:
        return self._resource("gpt_sovits", "ZHUANGFY_GPT_SOVITS_DIR",
                              self.project_root.parent / "GPT-SoVITS")

    @property
    def snowluma_root(self) -> Path:
        container = self._resource("snowluma", "ZHUANGFY_SNOWLUMA_DIR",
                                   self.project_root.parent / "SnowLuma")
        if (container / "index.mjs").is_file():
            return container
        deployments = sorted(
            (path for path in container.glob("v*") if (path / "index.mjs").is_file()),
            reverse=True,
        )
        return deployments[0] if deployments else container

    @property
    def voice_training_root(self) -> Path:
        return self._resource("voice_training", "ZHUANGFY_VOICE_TRAINING_DIR",
                              self.project_root.parent / "zhaungfyvoice")
