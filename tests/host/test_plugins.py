"""Only isolated, disposable SDK consumers are used here."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from zhuangfy.host import Host
from zhuangfy.host.plugins.catalog import Invalid, read_object


# The import marker proves that static decisions happen before Python execution.
SOURCE = '''
import asyncio
from pathlib import Path
from zhuangfy.sdk import CommandResult, EngineResult
base = Path(__file__).parent
trace = base.parent / "trace.txt"

def log(action):
    with trace.open("a", encoding="utf8") as stream:
        print(base.name, action, file=stream)

log("import")

class Example:
    def register(self, ctx):
        self.ctx = ctx
        for component in COMPONENTS:
            port = {"command":ctx.commands, "behavior":ctx.engines, "event":ctx.events, "tool":ctx.tools}
            port[component["kind"]].register(component["name"], getattr(self, component["kind"]))

    async def start(self):
        log("start")

    async def stop(self):
        log("stop")

    async def command(self, request):
        return CommandResult(self.ctx.settings.get("word", "ok"))

    async def behavior(self, request):
        return EngineResult("wait")

    async def event(self, event):
        self.ctx.count()

    async def tool(self, request):
        log("executed")
        return CommandResult(request.arguments["answer"])

def create_plugin():
    return Example()
'''


class PluginCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.rules = {}
        self.config = {"plugins": self.rules}

    def add(self, name, *components, requires=(), extra=(), code=SOURCE, parent=None):
        folder = (parent or self.root) / name
        folder.mkdir(parents=True)
        perms = {"command": "command.register", "event": "event.subscribe",
                 "tool": "tool.register", "behavior": "behavior.register"}
        grants = sorted({perms[k] for k, n in components} | set(extra))
        entries = [{"kind": k, "name": v} for k, v in components]
        manifest = dict(manifest_version=1, sdk_version=1, id=name, name="test", version="1.0",
                        entry="plugin.py", requires=list(requires), permissions=grants,
                        components=entries)
        (folder/"plugin.json").write_text(json.dumps(manifest), encoding="utf8")
        (folder/"plugin.py").write_text("COMPONENTS = " + repr(entries) + "\n" + code, encoding="utf8")
        self.rules[name] = {"enabled": True, "trusted_source": str(folder), "grants": grants}
        return folder

    def edit(self, name, **values):
        file = self.root / name / "plugin.json"
        raw = json.loads(file.read_text(encoding="utf8"))
        file.write_text(json.dumps(raw | values), encoding="utf8")

    def host(self, **kwargs):
        host = Host(self.config, extensions=self.root, **kwargs)
        self.addAsyncCleanup(host.close)
        return host

    def log(self):
        trace = self.root / "trace.txt"
        return trace.read_text(encoding="utf8").splitlines() if trace.is_file() else []

    @staticmethod
    def states(h):
        return {item["id"]:item for item in h.status()["plugins"]}

    @staticmethod
    async def send(h, text="/go", **overrides):
        fields = dict(session_id="one", source="console", payload={"text": text}) | overrides
        return await asyncio.wait_for(h.submit(h.event(**fields)), 2)


class Reload(PluginCase):
    async def test_change_code_and_relative_helper_leave_other_owners_alone(self):
        code = "from .words import word\n" + SOURCE.replace('self.ctx.settings.get("word", "ok")', "word")
        folder = self.add("one", ("command", "go"), code=code)
        helper = folder / "words.py"
        helper.write_text('word = "v1"', encoding="utf8")
        self.add("other", ("command", "elsewhere"))
        h = self.host()
        await h.start()
        self.assertEqual((await self.send(h)).text, "v1")
        old = h._plugins._owners["one"].module_name
        untouched = h._plugins._owners["other"]
        for version in ("v2", "v3"):
            helper.write_text(f'word = "{version}"', encoding="utf8")
            self.edit("one", version=version)
            self.assertEqual(await h.reload_plugin("one"), "updated")
            self.assertEqual(self.states(h)["one"]["version"], version)
            self.assertIs(h._plugins._owners["other"], untouched)
            self.assertEqual((await self.send(h)).text, version)
            self.assertNotIn(old, sys.modules)
            self.assertNotIn(old + ".words", sys.modules)
            old = h._plugins._owners["one"].module_name
        self.assertEqual(self.log().count("other start"), 1)
        self.assertEqual(self.log().count("one stop"), 2)
        await h.close()
        self.assertFalse(any(getattr(obj, "name", "") == old for obj in sys.meta_path))
        self.assertEqual(await h.reload_plugin("one"), "not_running")

    async def test_bad_code_start_failure_or_contract_change_preserves_live_binding(self):
        folder = self.add("one", ("command", "go"))
        h = self.host()
        await h.start()
        original = h._plugins.registry[("command", "go")]
        entry = folder / "plugin.py"
        code = entry.read_text(encoding="utf8")
        before = tuple(sys.meta_path)
        entry.write_text("bad syntax", encoding="utf8")
        self.assertEqual(await h.reload_plugin("one"), "load_failed")
        entry.write_text(code.replace('log("start")', "raise RuntimeError()"), encoding="utf8")
        self.assertEqual(await h.reload_plugin("one"), "start_failed")
        self.edit("one", permissions=["command.register", "task.spawn"])
        self.assertEqual(await h.reload_plugin("one"), "contract_changed")
        self.assertEqual(await h.reload_plugin("missing"), "not_running")
        self.assertEqual(tuple(sys.meta_path), before)
        self.assertIs(original, h._plugins.registry[("command", "go")])
        self.assertEqual((await self.send(h)).text, "ok")

    async def test_pending_delivery_background_and_dependencies_are_not_replaced(self):
        code = SOURCE.replace('EngineResult("wait")', 'EngineResult("reply","draft",lambda accepted: accepted)')
        self.add("engine", ("behavior", "chat"), code=code)
        self.config["engine"] = "engine"
        self.add("dep", ("event", "read"))
        self.add("client", ("command", "use"), requires=("dep",))
        self.add("worker", ("event", "count"), extra=("task.spawn",))
        h = self.host()
        await h.start()
        for name in ("worker", "client", "dep"):
            self.assertEqual(await h.reload_plugin(name), "restart_required")
        draft = await self.send(h, "test", target="dest")
        self.assertIsNotNone(draft.ticket)
        self.assertEqual(await h.reload_plugin("engine"), "busy")
        self.assertTrue(h.finish(draft.ticket, target="dest", accepted=True))
        self.assertEqual(await h.reload_plugin("engine"), "updated")

    async def test_started_turn_during_staging_abandons_candidate(self):
        folder = self.add("one", ("command", "go"), code=SOURCE.replace(
            'return CommandResult(self.ctx.settings', 'await asyncio.sleep(.25)\n        return CommandResult(self.ctx.settings'))
        h = self.host()
        await h.start()
        file = folder / "plugin.py"
        file.write_text(file.read_text(encoding="utf8").replace('log("start")', 'await asyncio.sleep(.12)'),
                        encoding="utf8")
        update = asyncio.create_task(h.reload_plugin("one"))
        await asyncio.sleep(.03)
        sending = asyncio.create_task(self.send(h))
        self.assertEqual(await update, "busy")
        self.assertEqual((await sending).text, "ok")
        self.assertEqual(await h.reload_plugin("one"), "updated")


class Discovery(PluginCase):
    async def test_static_invalid_untrusted_and_disabled_never_import(self):
        for name, bad in {
            "sdk": {"sdk_version": 2}, "bool": {"manifest_version": True},
            "entry": {"entry": "../plugin.py"}, "ident": {"id": "someone.else"},
            "requires": {"requires": [1]}, "unknown": {"extra": 1},
            "dup": {"permissions": ["command.register"] * 2},
            "weird": {"components": [{"kind": [], "name": "go"}]},
            "extra": {"permissions": ["filesystem.write"]},
            "multiple": {"components": [{"kind":"command", "name":"go"}]*2},
        }.items():
            self.add(name)
            self.edit(name, **bad)
        for name, content in (("bad", "{"), ("big", " "*17000), ("duplicate", '{"a":1,"a":2}')):
            (self.add(name)/"plugin.json").write_text(content, encoding="utf8")
        self.add("disabled")
        self.rules["disabled"]["enabled"] = False
        self.add("wrong")
        self.rules["wrong"]["trusted_source"] = "builtin"
        self.add("untrusted")
        self.rules["untrusted"]["trusted_source"] = str(self.root/"disabled")
        self.add("insufficient", ("command", "go"))
        self.rules["insufficient"]["grants"] = []
        self.add("available", ("command", "works"))
        h = self.host()
        items = {p["id"]:p for p in h.inspect()}
        self.assertEqual(items["available"]["state"], "eligible")
        self.assertEqual(items["disabled"]["state"], "disabled")
        self.assertEqual(items["insufficient"]["reason"], "insufficient_grants")
        self.assertEqual(items["wrong"]["reason"], "untrusted_source")
        self.assertEqual(items["bad"]["reason"], "bad_json")
        self.assertEqual(items["big"]["reason"], "file_too_large")
        self.assertEqual(items["duplicate"]["reason"], "duplicate_field")
        self.assertEqual(items["entry"]["reason"], "invalid_entry")
        self.assertEqual(items["sdk"]["reason"], "invalid_sdk_version")
        self.assertEqual(set(items), set(self.rules))
        self.assertEqual(self.log(), [])
        await h.start()
        self.assertEqual(self.log(), ["available import", "available start"])
        for name, item in self.states(h).items():
            if name not in ("available", "disabled"):
                self.assertEqual(item["state"], "blocked", name)
                self.assertTrue(item["reason"])

    async def test_duplicate_ids_block_both_sources_and_dependents(self):
        builtin = self.root/"_builtin"
        builtin.mkdir()
        self.add("collision", parent=builtin)
        self.add("collision")
        self.rules["collision"]["trusted_source"] = "builtin"
        self.add("consumer", requires=["collision"])
        with patch("zhuangfy.host.plugins.catalog.BUILTINS", builtin):
            h = self.host(builtins=True)
            await h.start()
        duplicates = [p for p in h.status()["plugins"] if p["id"] == "collision"]
        self.assertEqual({p["source"] for p in duplicates}, {"external", "builtin"})
        self.assertTrue(all(p["reason"] == "duplicate_id" for p in duplicates))
        self.assertEqual(self.states(h)["consumer"]["state"], "blocked")
        self.assertFalse(self.log())

    async def test_directory_link_not_followed(self):
        with tempfile.TemporaryDirectory() as tmp:
            destination = self.add("linked", parent=Path(tmp).resolve())
            link = self.root/"linked"
            try:
                link.symlink_to(destination, target_is_directory=True)
            except OSError:
                if sys.platform != "win32":
                    raise
                import _winapi
                _winapi.CreateJunction(str(destination), str(link))
            h = self.host()
            await h.start()
            self.assertEqual(self.states(h)["linked"]["reason"], "linked_path")
            self.assertFalse((destination.parent/"trace.txt").exists())

    async def test_no_loader_on_bad_host_config(self):
        self.add("demo")
        self.rules["demo"]["enabled"] = "true"
        with self.assertRaises(Invalid):
            await self.host().start()
        with self.assertRaises(Invalid):
            read_object(self.root/"absent.json")
        self.assertFalse(self.log())

    async def test_dependencies_conflicts_reverse_stop(self):
        self.add("last", requires=["aa", "zz"])
        self.add("zz", requires=["middle"])
        self.add("middle", requires=["base"])
        self.add("aa", requires=["base"])
        self.add("base", ("command", "go"))
        self.add("conflict", ("command","go"))
        self.add("orphan", requires=["unknown"])
        self.add("cycle.a", requires=["cycle.b"])
        self.add("cycle.b", requires=["cycle.a"])
        self.add("downstream", requires=["cycle.a"])
        h = self.host()
        await h.start()
        self.assertEqual((await self.send(h)).text, "ok")
        states = self.states(h)
        self.assertEqual(states["conflict"]["reason"], "component_conflict")
        self.assertEqual(states["orphan"]["reason"], "dependency_unavailable")
        self.assertEqual(states["downstream"]["state"], "blocked")
        await h.close()
        order = ["base", "aa", "middle", "zz", "last"]
        self.assertEqual([line.split()[0] for line in self.log() if line.endswith("start")], order)
        self.assertEqual([line.split()[0] for line in self.log() if line.endswith("stop")], order[::-1])
        self.assertFalse(any("cycle" in line or "conflict" in line for line in self.log()))


class Lifecycle(PluginCase):
    async def test_failed_registration_and_start_rollback(self):
        self.add("denied", ("command","bad"), code=SOURCE.replace(
            "self.ctx = ctx", "self.ctx = ctx\n        ctx.tools.register('extra', self.tool)"))
        self.add("missing", ("command", "missing"), code=SOURCE.replace(
            "in COMPONENTS:", "in []:"))
        self.add("live", ("command","go"))
        self.add("error", code='raise RuntimeError("hidden import failure")')
        self.add("bad.start", ("command","half"), extra=["task.spawn"], code=SOURCE.replace(
            'log("start")', '''async def task():
            try:
                await asyncio.Event().wait()
            finally:
                log("cancel")
        self.ctx.spawn(task())
        await asyncio.sleep(0)
        raise RuntimeError("hidden failure")'''))
        self.add("depends", requires=["bad.start"])
        self.add("late", code=SOURCE.replace('log("start")', 'await asyncio.Event().wait()'))
        self.add("bad.stop", code=SOURCE.replace('log("stop")', 'raise RuntimeError("private")'))
        h = self.host(lifecycle_timeout=0.05)
        await h.start()
        items = self.states(h)
        self.assertEqual(items["denied"]["reason"], "registration_denied")
        self.assertEqual(items["missing"]["reason"], "register_failed")
        self.assertEqual(items["bad.start"]["reason"], "start_failed")
        self.assertEqual(items["depends"]["reason"], "dependency_failed")
        self.assertEqual(items["late"]["reason"], "start_timeout")
        self.assertEqual(items["error"]["reason"], "load_failed")
        self.assertNotIn("depends import", self.log())
        self.assertIn("bad.start cancel", self.log())
        self.assertIn("bad.start stop", self.log())
        self.assertEqual(h.status()["tasks"], 0)
        self.assertEqual((await self.send(h, "/half")).status, "unhandled")
        self.assertEqual((await self.send(h, "/bad")).status, "unhandled")
        self.assertEqual((await self.send(h)).text, "ok")
        await h.close()
        self.assertNotIn("hidden", json.dumps(h.status()))
        self.assertEqual(self.states(h)["bad.stop"]["reason"], "stop_failed")
        self.assertIn("live stop", self.log())
        self.assertFalse(h._plugins.registry)

    async def test_inflight_work_released_before_stop_and_restart(self):
        source = SOURCE.replace('log("start")', '''async def background():
            try:
                await asyncio.Event().wait()
            finally:
                log("drained")
        self.ctx.spawn(background())''').replace(
            'return CommandResult(self.ctx.settings.get("word", "ok"))',
            '''try:
            log("dispatch")
            await asyncio.Event().wait()
        finally:
            log("finished")''')
        self.add("worker", ("command", "go"), code=source, extra=["task.spawn"])
        h = self.host()
        await h.start()
        task = asyncio.create_task(self.send(h))
        async with asyncio.timeout(1):
            while "worker dispatch" not in self.log():
                await asyncio.sleep(0)
        self.assertEqual(h.status()["tasks"], 2)
        await h.close()
        self.assertEqual((await task).status, "cancelled")
        self.assertEqual(self.log()[-3:], ["worker finished", "worker drained", "worker stop"])
        self.assertEqual(h.status()["tasks"], 0)
        self.rules["worker"]["enabled"] = False
        await h.start()
        self.assertEqual((await self.send(h)).status, "unhandled")
        await h.close()
        self.assertEqual(self.log().count("worker import"), 1)
        self.assertFalse([n for n in sys.modules if n.startswith("_springs_plugin_")])

    async def test_snapshot_private_config_and_read_only_observation(self):
        self.add("go", ("command", "go"))
        self.rules["go"]["settings"] = {"word":"mine"}
        self.add("good", ("event","watch"), code=SOURCE.replace(
            "self.ctx.count()", '''assert "word" not in self.ctx.settings
        self.ctx.count()'''))
        self.add("bad", ("event","throw"), code=SOURCE.replace(
            "self.ctx.count()", 'event.payload["text"] = "replace"'))
        self.add("slow", ("event","slow"), code=SOURCE.replace(
            "self.ctx.count()", "await asyncio.Event().wait()"))
        h = self.host(observer_timeout=0.03)
        await h.start()
        self.rules["go"]["settings"]["word"] = "changed"
        self.assertEqual((await self.send(h, "/go private words")).text, "mine")
        self.assertEqual(self.states(h)["good"]["count"], 1)
        self.assertEqual(self.states(h)["bad"]["errors"], 1)
        self.assertEqual(self.states(h)["slow"]["errors"], 1)
        status = json.dumps(h.status())
        for private in ("mine", "changed", "private words", str(self.root)):
            self.assertNotIn(private, status)
        await h.close()
        await h.start()
        self.assertEqual((await self.send(h)).text, "changed")


class Authority(PluginCase):
    async def test_faulty_finish_is_consumed_once_and_does_not_break_commands(self):
        source = SOURCE.replace('return EngineResult("wait")', '''def finish(accepted):
            log("finish")
            raise RuntimeError("private error")
        return EngineResult("reply", "answer", finish)''')
        self.add("faulty", ("behavior", "draft"), code=source)
        self.add("live", ("command", "go"))
        self.config["engine"] = "faulty"
        h = self.host()
        await h.start()
        reply = await self.send(h, "hello")
        self.assertEqual(reply.action, "reply")
        for _ in range(2):
            self.assertFalse(h.finish(reply.ticket, target="one", accepted=True))
        self.assertEqual(self.log().count("faulty finish"), 1)
        self.assertEqual(self.states(h)["faulty"]["errors"], 1)
        self.assertEqual(h.status()["pending"], 0)
        self.assertEqual((await self.send(h)).text, "ok")
        self.assertNotIn("private error", json.dumps(h.status()))

    async def test_source_scope_identity_and_dynamic_policy_recheck(self):
        use = SOURCE.replace('return CommandResult(self.ctx.settings.get("word", "ok"))',
                             'return await request.tools.call("read", {"answer": "allowed"})')
        self.add("provider", ("tool", "read"))
        self.add("caller", ("command", "go"), extra=["tool.call.read"], code=use)
        self.add("no.permission", ("command", "refused"), code=use)
        self.add("fallback", ("behavior", "default"))
        self.config.update(engine="fallback", tools_enabled=True)
        enabled = False
        def policy(session, owner, kind, name):
            if kind in ("tool", "call"):
                return enabled and session.identity == "trusted" and session.session_id == "one"
            return True
        h = self.host(policy=policy)
        await h.start()
        self.assertEqual((await self.send(h, identity="trusted")).status, "denied")
        enabled = True
        for fields in ({}, {"identity":"other"}, {"identity":"trusted", "scope":"group"},
                       {"identity":"trusted", "source":"impostor"},
                       {"identity":"trusted", "session_id":"two"}):
            result = await self.send(h, **fields)
            self.assertEqual(result.status, "denied")
            self.assertFalse(result.action)
        self.assertEqual((await self.send(h, "/refused", identity="trusted")).status, "denied")
        self.assertNotIn("provider executed", self.log())
        self.assertEqual((await self.send(h, identity="trusted")).text, "allowed")
        self.assertEqual(self.log().count("provider executed"), 1)
        await h.close()
        self.config["tools_enabled"] = False
        await h.start()
        self.assertEqual((await self.send(h, identity="trusted")).status, "denied")
        self.assertEqual(self.log().count("provider executed"), 1)

    async def test_stale_or_delegated_tool_port_cannot_execute(self):
        self.config["tools_enabled"] = True
        self.add("provider", ("tool","read"))
        self.add("caller", ("command","go"), extra=["tool.call.read"], code=SOURCE.replace(
            'return CommandResult(self.ctx.settings.get("word", "ok"))',
            '''if not hasattr(self, "old"):
            self.old = request.tools
            return await asyncio.create_task(self.old.call("read", {"answer":"stale"}))
        return await self.old.call("read", {"answer":"stale"})'''))
        h = self.host()
        await h.start()
        for _ in range(2):
            self.assertEqual((await self.send(h, identity="actor")).status, "denied")
        self.assertNotIn("provider executed", self.log())

    async def test_engine_selected_explicitly_and_cannot_claim_receipt(self):
        self.add("a", ("behavior", "alpha"))
        self.add("b", ("behavior", "beta"), code=SOURCE.replace(
            'return EngineResult("wait")', 'return EngineResult("stop")'))
        self.add("tool", ("command","go"))
        self.add("fake", ("command","ack"), code=SOURCE.replace(
            'return CommandResult(self.ctx.settings.get("word", "ok"))',
            'return {"delivered": True}'))
        h = self.host()
        await h.start()
        self.assertEqual((await self.send(h, "ordinary")).status, "unhandled")
        self.assertEqual((await self.send(h, "/ack")).status, "failed")
        self.assertFalse(h.status()["pending"])
        self.assertNotIn("a import", self.log())
        self.config["engine"] = ["a", "b"]
        await h.close()
        await h.start()
        self.assertEqual((await self.send(h, "ordinary")).status, "denied")
        self.assertEqual((await self.send(h)).text, "ok")
        for name, action in [("a", "wait"), ("b", "stop")]:
            await h.close()
            self.config["engine"] = name
            await h.start()
            self.assertEqual((await self.send(h)).text, "ok")
            self.assertEqual((await self.send(h, "/goes")).action, action)
            self.assertEqual((await self.send(h, "watch", kind="observation")).status, "unhandled")
            self.assertEqual((await self.send(h, "normal")).action, action)
