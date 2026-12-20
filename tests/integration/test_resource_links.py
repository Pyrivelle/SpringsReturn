"""Linked local resources keep their own identity and leave user data in place."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from zhuangfy.paths import Paths
from zhuangfy.llm import model_registry, routes
from zhuangfy.speech import gpt_sovits
import memory_startup
import qq_bridge


class ResourceLinkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "app"
        self.old = Path(tmp.name) / "old"
        self.local = self.root / "SenseVoice"
        self.data = self.old / "data"
        self.settings = self.old / "settings"
        for directory in (self.local, self.data, self.settings, self.root / "config"):
            directory.mkdir(parents=True)
        self.file = self.root / "config/local_paths.json"
        self.links = dict(version=1, settings=str(self.settings),
                          memory_service=str(self.data), models=str(self.old / "models"),
                          samples=str(self.old / "samples"), snowluma=str(self.old / "SnowLuma"),
                          character_skill=str(self.old / "skill"),
                          gpt_sovits=str(self.old / "tts"), voice_training=str(self.old / "voices"))
        self.file.write_text(json.dumps(self.links), encoding="utf8")
        self.paths = Paths(self.root, {})
        claim = patch.object(Paths, "current", return_value=self.paths)
        claim.start()
        self.addCleanup(claim.stop)

    def test_resources_and_env_precedence(self):
        self.assertEqual(self.paths.models_root, self.old / "models")
        self.assertEqual(self.paths.samples_root, self.old / "samples")
        self.assertEqual(self.paths.gpt_sovits_root, self.old / "tts")
        self.assertEqual(self.paths.voice_training_root, self.old / "voices")
        self.assertEqual(self.paths.character_skill_root, self.old / "skill")
        deployment = self.old / "SnowLuma/v2.0.3"
        deployment.mkdir(parents=True)
        (deployment / "index.mjs").touch()
        self.assertEqual(self.paths.snowluma_root, deployment)
        env = Paths(self.root, {"ZHUANGFY_MODELS_DIR": str(self.root / "override")})
        self.assertEqual(env.models_root, self.root / "override")
        self.assertEqual(self.paths.data_root, self.local)
        self.assertEqual(self.paths.project_data_root, self.root / "data")
        self.assertEqual(self.paths.conversation_root, self.local / "conversation_data")
        self.assertEqual(self.paths.skills_root, self.local / "skills")

    def test_links_are_opt_in_and_never_import_another_plugin_or_policy(self):
        for name in ("skills_settings.json", "owner_link.json", "qq_identity.json",
                     "autonomy_settings.json", "proactive_settings.json", ".env.local"):
            (self.settings / name).touch()
            self.assertEqual(self.paths.settings_source(self.local / name), self.local / name)
        self.assertIsNone(Paths(self.root, {"ZHUANGFY_DATA_DIR": str(self.local)}).linked_settings)
        self.assertIsNone(Paths(self.root, {"ZHUANGFY_TEST_ISOLATION": "1"}).linked_settings)
        with patch.object(Paths, "source_root", return_value=None):
            self.assertIsNone(self.paths.linked_settings)
        self.file.write_text('{"version":1,"models":"../not-absolute"}', encoding="utf8")
        with self.assertRaises(ValueError):
            _ = self.paths.models_root
        self.file.unlink()
        self.assertIsNone(self.paths.linked_settings)

    def test_speech_profile_is_read_through_local_save_never_changes_source(self):
        ref = self.old / "reference.wav"
        ref.touch()
        src = self.settings / "gpt_sovits_settings.json"
        dest = self.local / src.name
        gpt_sovits.save_settings(gpt_sovits.SpeechSettings(
            engine="gpt_sovits", reference_audio=str(ref), reference_text="sample"), src)
        before = src.read_bytes()
        self.assertEqual(gpt_sovits.load_settings(dest).engine, "gpt_sovits")
        self.assertFalse(dest.exists())
        gpt_sovits.save_settings(gpt_sovits.SpeechSettings(), dest)
        self.assertEqual(gpt_sovits.load_settings(dest).engine, "system")
        self.assertEqual(src.read_bytes(), before)

    def test_model_keys_keep_endpoint_binding_and_local_overrides(self):
        local = self.local / ".env.local"
        secret = self.settings / local.name
        url = "http://127.0.0.1:12345/v1"
        with patch.object(model_registry, "ENV_FILE", secret), patch.object(routes, "ENV_FILE", secret):
            model_registry.save_provider_key("sample", "test-one", "custom", url)
            routes.save_route_key("test_route", "test-two", "custom", url)
        before = secret.read_bytes()
        with patch.object(model_registry, "ENV_FILE", local), patch.object(routes, "ENV_FILE", local), \
             patch.object(model_registry, "REGISTRY_FILE", self.local / "model_registry.json"):
            self.assertEqual(model_registry.load_provider_key("sample", "custom", url), "test-one")
            self.assertEqual(model_registry.load_provider_key("sample", "custom", url + "x"), "")
            self.assertEqual(routes.load_route_key("test_route", "custom", url), "test-two")
            self.assertEqual(routes.load_route_key("test_route", "custom", url + "x"), "")
            model_registry.save_provider_key("sample", "test-three", "custom", url)
            self.assertEqual(model_registry.load_provider_key("sample", "custom", url), "test-three")
            self.assertEqual(routes.load_route_key("test_route", "custom", url), "test-two")
        self.assertEqual(secret.read_bytes(), before)
        self.assertNotIn("test-two", local.read_text(encoding="utf8"))

    def test_qq_token_and_identity_cannot_follow_a_different_account(self):
        url = "ws://127.0.0.1:3011/"
        (self.settings / "qq_settings.json").write_text(json.dumps({
            "ws_url": url, "allowed_private_ids": [42]}), encoding="utf8")
        (self.settings / ".env.local").write_text("SNOWLUMA_ACCESS_TOKEN=example\n", encoding="utf8")
        q = qq_bridge.QqSettings.load(self.local / "qq_settings.json")
        self.assertEqual(q.ws_url, url)
        self.assertEqual(q.allowed_private_ids, {42})
        with patch.object(qq_bridge, "ROOT", self.local):
            self.assertEqual(qq_bridge.load_snowluma_token(url), "example")
            self.assertEqual(qq_bridge.load_snowluma_token("ws://127.0.0.1:3001/"), "")
        with self.assertRaises(ValueError):
            qq_bridge.verified_login({"user_id": 88})
        (self.settings / "qq_identity.json").write_text('{"bot_id":88}', encoding="utf8")
        for invalid in (9, 0, True, None, "bad"):
            with self.assertRaises(ValueError):
                qq_bridge.verified_login({"user_id": invalid})
        self.assertEqual(qq_bridge.verified_login({"user_id": "88"}), 88)
        with qq_bridge.single_instance():
            self.assertTrue((self.settings / ".qq_bridge.lock").is_file())
            with self.assertRaises(SystemExit):
                with qq_bridge.single_instance():
                    pass

    def test_memory_attaches_without_launch_or_local_database(self):
        (self.data / "memory_runtime.json").write_text(json.dumps(dict(
            enabled=True, desktop_enabled=True, desktop_user_id="test", qq_enabled=False)), encoding="utf8")
        (self.settings / ".env.local").write_text(
            "ZHUANGFY_MEMORY_TOKEN=" + "a"*36 + "\nZHUANGFY_MEMORY_ADMIN_TOKEN=" + "b"*36,
            encoding="utf8")
        with patch.dict(os.environ, {"ZHUANGFY_MEMORY_ADMIN_UI": "",
                                     "ZHUANGFY_MEMORY_URL": "http://127.0.0.1:9999"}), \
                patch("memory_startup.subprocess.run") as start:
            self.assertEqual(memory_startup.ensure_memory_startup(), "")
            self.assertEqual(os.environ["ZHUANGFY_MEMORY_URL"], "http://127.0.0.1:8769")
            self.assertEqual(os.environ["ZHUANGFY_MEMORY_DESKTOP"], "1")
            self.assertEqual(os.environ["ZHUANGFY_MEMORY_QQ"], "0")
            self.assertEqual(os.environ["ZHUANGFY_MEMORY_DESKTOP_USER_ID"], "test")
            start.assert_not_called()
        self.assertFalse((self.root / "data").exists())

    def test_synthesis_timeout_comes_from_provider(self):
        from io import BytesIO
        from zhuangfy.speech.synthesis import GPTSoVITS, synthesize_wav
        sample = self.old / "reference.wav"
        sample.touch()
        provider = GPTSoVITS(gpt_sovits.SpeechSettings(
            engine="gpt_sovits", reference_audio=str(sample), reference_text="sample"))
        spec = provider.request("hello")
        self.assertEqual(spec.timeout_seconds, 120)
        data = b"RIFF0000WAVE"
        response = BytesIO(data)
        response.headers = {}
        with patch("urllib.request.urlopen", return_value=response) as request:
            self.assertEqual(synthesize_wav(provider, "hello"), data)
            self.assertEqual(request.call_args.kwargs["timeout"], spec.timeout_seconds)
