"""Keep offline tests out of the checkout's local accounts, histories and timers."""
from pathlib import Path
import tempfile
from unittest.mock import patch

import pytest

from zhuangfy.paths import Paths


def pytest_configure(config):
    tmp = tempfile.TemporaryDirectory(prefix="springsreturn-tests-", ignore_cleanup_errors=True)
    config.add_cleanup(tmp.cleanup)
    root = Path(tmp.name)
    (root / "data").mkdir()
    env = pytest.MonkeyPatch()
    config.add_cleanup(env.undo)
    env.setenv("ZHUANGFY_DATA_DIR", str(root / "data"))
    env.setenv("LOCALAPPDATA", str(root / "local"))
    env.setenv("ZHUANGFY_TEST_ISOLATION", "1")
    env.setenv("QT_QPA_PLATFORM", "offscreen")
    for name in ("ZHUANGFY_MEMORY_DESKTOP", "ZHUANGFY_MEMORY_QQ", "ZHUANGFY_MEMORY_ADMIN_UI",
                 "ZHUANGFY_EVENT_PORT", "ZHUANGFY_EVENT_TOKEN"):
        env.delenv(name, raising=False)
    # Paths constructed explicitly by storage tests retain their own root.
    checkout = Path(__file__).resolve().parent
    original = Paths.storage_root.fget
    def storage(self):
        return root if self.project_root == checkout else original(self)
    override = patch.object(Paths, "storage_root", property(storage))
    override.start()
    config.add_cleanup(override.stop)
