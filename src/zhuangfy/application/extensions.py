"""Optional main-chat tools. Never import a directory just because it exists."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import sqlite3

from ..host.plugins.catalog import BUILTINS, Invalid, checked_path, read_manifest, read_object
from ..observability.activity_log import log_event

MEMORY = "memory.dreaming"
CHANNELS = ["desktop", "voice", "qq"]


def rule(source: str, grants: list[str], **settings):
    return {"enabled": True, "trusted_source": source, "grants": grants, "sources": CHANNELS,
            "scopes": ["private"], "require_identity": True, "settings": settings}


@dataclass
class Extensions:
    primary: str
    database: Path
    plugins: dict = field(default_factory=dict)
    calls: dict = field(default_factory=dict)
    root: Path | None = None
    book: object | None = None

    def open_book(self):
        if self.book is None:
            from ..memory.store import Book
            self.book = Book(self.database, self.primary)
        return self.book

    def bind(self, store):
        def clear(db, room):
            if room == self.primary and self.database.with_suffix(".memory.sqlite3").is_file():
                from ..memory.store import clear_attached
                clear_attached(db, room, self.open_book().path)

        store.on_clear = clear
        if self.database.with_suffix(".memory.sqlite3").is_file():
            self.open_book()
            if self.enabled():
                self.plugins[MEMORY] = rule("builtin", ["tool.register", "task.spawn"],
                                            database=str(self.database), primary=self.primary)
                self.calls.update(memory_context=MEMORY, memory_search=MEMORY)
        config = self.database.with_name("tools.json")
        if config.is_file():
            try:
                self._configure_tools(config)
            except (Invalid, OSError, TypeError, ValueError, RuntimeError):
                log_event("插件", "未加载", "请检查本机工具清单、目录绑定和授权")
        return self

    def enabled(self):
        try:
            return bool(self.book and self.book.policy().enabled)
        except (sqlite3.Error, OSError, ValueError):
            return False

    def _configure_tools(self, path):
        # Only explicitly trusted single-purpose tool packages. No commands,
        # callbacks, background jobs, adapters, or ambiguous providers.
        config = read_object(path, 32768)
        if set(config) != {"root", "plugins"} or not isinstance(config["plugins"], dict):
            raise ValueError
        root = Path(config["root"])
        checked_path(root)
        if not root.is_absolute() or not root.is_dir() or not config["plugins"]:
            raise ValueError
        reserved = {d.name for d in BUILTINS.iterdir() if d.is_dir()}
        if any(d.is_dir() and d.name in reserved for d in root.iterdir()):
            raise ValueError
        rules, names = {}, {}
        registered = {"memory_context", "memory_search"}
        for name, policy in config["plugins"].items():
            if (not isinstance(policy, dict) or set(policy) != {"trusted_source", "tools"}
                    or not isinstance(policy["tools"], list) or not policy["tools"]
                    or Path(name).name != name or name in reserved):
                raise ValueError
            folder = root / name
            if folder.resolve().parent != root.resolve() or str(folder.resolve()) != policy["trusted_source"]:
                raise ValueError
            manifest = read_manifest(folder)
            if (manifest.permissions != {"tool.register"} or manifest.requires
                    or any(kind != "tool" for kind, _ in manifest.components)):
                raise ValueError
            declared = {key for _, key in manifest.components}
            if registered & declared:
                raise ValueError
            registered.update(declared)
            for tool in policy["tools"]:
                if (tool not in declared or tool in names or len(names) >= 12
                        or "." in tool or len(tool) > 64):
                    raise ValueError
                names[tool] = name
            rules[name] = rule(policy["trusted_source"], ["tool.register"])
        self.root = root
        self.plugins.update(rules)
        self.calls.update(names)

    def allow(self, session, plugin, kind, name):
        if kind not in ("tool", "call"):
            return True
        provider = self.calls.get(name)
        return (session.session_id == session.identity == self.primary and session.scope == "private"
                and provider is not None and plugin == ("direct.chat" if kind == "call" else provider)
                and (provider != MEMORY or self.enabled()))

    def unchanged(self) -> bool:
        """A code-only reload cannot silently add a model tool or use a revoked trust record."""
        fresh = Extensions(self.primary, self.database)
        try:
            fresh._configure_tools(self.database.with_name("tools.json"))
        except (Invalid, OSError, TypeError, ValueError, RuntimeError):
            return False
        return (fresh.root == self.root and
                fresh.calls == {k: v for k, v in self.calls.items() if v != MEMORY}
                and fresh.plugins == {k: v for k, v in self.plugins.items() if k != MEMORY})
