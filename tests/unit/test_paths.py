"""Path policy remains predictable before any user data is moved."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from zhuangfy.paths import Paths


class PathsTests(unittest.TestCase):
    def test_voice_training_uses_checkout_paths_and_separate_settings(self):
        import runpy
        script = Path(__file__).resolve().parents[2] / "SenseVoice/tools/train_zhuangfy_v2pro.py"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = {
                "ZHUANGFY_GPT_SOVITS_DIR": str(root / "engine"),
                "ZHUANGFY_VOICE_TRAINING_DIR": str(root / "voice"),
                "ZHUANGFY_DATA_DIR": str(root / "new-profile"),
            }
            with patch.dict("os.environ", config), patch.object(sys, "path", sys.path.copy()), \
                    patch.dict(sys.modules, {"yaml": Mock(), "imageio_ffmpeg": Mock()}):
                tool = runpy.run_path(str(script))
            self.assertEqual(tool["ENGINE"], root / "engine")
            self.assertEqual(tool["DATA"], root / "voice/prepared")
            self.assertEqual(tool["SETTINGS_FILE"], root / "new-profile/gpt_sovits_settings.json")
            self.assertFalse(list(root.iterdir()))

    def test_download_supports_cached_and_new_models_outside_checkout(self):
        from io import BytesIO
        import runpy
        legacy = Path(__file__).resolve().parents[2] / "SenseVoice"
        with patch.object(sys, "path", [str(legacy), *sys.path]):
            tool = runpy.run_path(str(legacy / "download_models.py"))
        with tempfile.TemporaryDirectory() as directory, \
                patch("urllib.request.urlopen", return_value=BytesIO(b"fixture")) as fetch:
            path = Path(directory) / "external" / "test.onnx"
            tool["fetch"](path, "https://example.invalid", None)
            self.assertEqual(path.read_bytes(), b"fixture")
            tool["fetch"](path, "https://example.invalid", tool["sha256"](path))
            fetch.assert_called_once()

    def test_skills_follow_the_checkout_not_the_data_override(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "profile"
            (config / "skills").mkdir(parents=True)
            paths = Paths(root, {"ZHUANGFY_DATA_DIR": str(config)})
            self.assertEqual(paths.skills_root, root / "SenseVoice" / "skills")
            (root / "plugins" / "skills").mkdir(parents=True)
            self.assertEqual(paths.skills_root, root / "plugins" / "skills")

    def test_installed_core_does_not_import_a_dashboard_from_user_data(self):
        from zhuangfy.bootstrap import enable_legacy_imports
        with tempfile.TemporaryDirectory() as directory, patch.object(Paths, "source_root", return_value=None), \
                patch.dict("os.environ", {"LOCALAPPDATA": directory}):
            root = Path(directory) / "SpringsReturn"
            legacy = root / "SenseVoice"
            legacy.mkdir(parents=True)
            (legacy / "dashboard.py").write_text("raise AssertionError()", encoding="utf8")
            self.assertEqual(Paths.current().project_root, root)
            with self.assertRaises(RuntimeError):
                enable_legacy_imports()
            self.assertNotIn(str(legacy), sys.path)

    def test_existing_runtime_data_stays_in_legacy_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / "SenseVoice").mkdir()
            paths = Paths(project, {})
            self.assertEqual(paths.config_file("qq_settings.json"), project / "SenseVoice" / "qq_settings.json")
            self.assertEqual(paths.memory_root, project / "SenseVoice" / "memory_data")
            self.assertEqual(paths.models_root, project / "SenseVoice" / "models")
            self.assertEqual(paths.gpt_sovits_root, project.parent / "GPT-SoVITS")

    def test_new_checkout_uses_data_directory_and_explicit_override(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            self.assertEqual(Paths(project, {}).data_root, project / "data")
            custom = project / "private-data"
            self.assertEqual(Paths(project, {"ZHUANGFY_DATA_DIR": str(custom)}).data_root, custom)

    def test_resource_paths_prefer_new_layout_and_reject_config_traversal(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / "resources" / "personas").mkdir(parents=True)
            (project / "resources" / "images").mkdir(parents=True)
            paths = Paths(project, {})
            self.assertEqual(paths.persona_root, project / "resources" / "personas")
            self.assertEqual(paths.images_root, project / "resources" / "images")
            with self.assertRaises(ValueError):
                paths.config_file("../outside.json")

    def test_snowluma_versioned_deployment_and_explicit_engine_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            project = parent / "ZhuangFY"
            project.mkdir()
            deployment = parent / "SnowLuma" / "v2.0.3"
            deployment.mkdir(parents=True)
            (deployment / "index.mjs").write_text("", encoding="utf-8")
            self.assertEqual(Paths(project, {}).snowluma_root, deployment)
            custom = parent / "engines" / "GPT-SoVITS"
            paths = Paths(project, {"ZHUANGFY_GPT_SOVITS_DIR": str(custom)})
            self.assertEqual(paths.gpt_sovits_root, custom)


if __name__ == "__main__":
    unittest.main()
