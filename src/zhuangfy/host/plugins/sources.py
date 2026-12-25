"""Private Python namespaces for a staged update. Never mutate a live shared module."""
from __future__ import annotations

from importlib import import_module
from importlib.machinery import PathFinder, SourceFileLoader
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
from types import ModuleType


class _SourceLoader(SourceFileLoader):
    def get_code(self, fullname):
        # Updating a short helper within one second can leave a valid-looking stale pyc.
        return compile(self.get_data(self.path), self.path, "exec", dont_inherit=True)


class Sources:
    def __init__(self, name: str):
        self.name = name
        self.packages = [name]

    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith(self.name + "."):
            return None
        spec = PathFinder.find_spec(fullname, path, target)
        if spec and isinstance(spec.loader, SourceFileLoader):
            spec.loader = _SourceLoader(fullname, spec.origin)
        return spec

    def attach(self):
        # Only this owner's relative imports resolve through this finder.
        sys.meta_path.insert(0, self)

    def bundle(self, package: str, files: tuple[str, ...], shared: tuple[str, ...] = ()):
        """Built-ins only. Import a short, explicit list in dependency order under a fresh sibling name."""
        origin = import_module(package)
        root = Path(origin.__file__).parent.resolve()
        name = package.rpartition(".")[0] + "." + self.name + "_" + package.split(".")[-1]
        if name in sys.modules:
            raise ImportError("duplicate private package")
        module = ModuleType(name)
        module.__package__ = name
        module.__path__ = []
        self.packages.append(name)
        sys.modules[name] = module
        for child in shared:
            dependency = import_module(package + "." + child)
            sys.modules[name + "." + child] = dependency
            setattr(module, child, dependency)
        for child in files:
            path = (root / (child + ".py")).resolve(strict=True)
            if not child.isidentifier() or path.parent != root:
                raise ImportError("invalid private source")
            key = name + "." + child
            spec = spec_from_file_location(key, path, loader=_SourceLoader(key, str(path)))
            submodule = module_from_spec(spec)
            sys.modules[key] = submodule
            setattr(module, child, submodule)
            spec.loader.exec_module(submodule)
        return module

    def close(self):
        if self in sys.meta_path:
            sys.meta_path.remove(self)
        for key in list(sys.modules):
            if any(key == name or key.startswith(name + ".") for name in self.packages):
                sys.modules.pop(key, None)
