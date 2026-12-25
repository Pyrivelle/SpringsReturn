"""One direct reply, optionally augmented with host-authorized context and a read tool."""
import asyncio
from pathlib import Path

from zhuangfy.application.background import run_blocking
from zhuangfy.application.group_turn import followup_for, for_event, shared_for
from zhuangfy.core.contact import Contact
from zhuangfy.core.transcript import Transcript
from zhuangfy.llm import direct, group
from zhuangfy.observability.activity_log import log_event
from zhuangfy.sdk import Denied, EngineResult, PluginContext, Request


def stage_reload(bundle):
    # Keep route clients and the SDK shared. This engine owns both public prompt stages.
    global direct, group
    updated = bundle("zhuangfy.llm", ("group", "group_planner", "web_search", "direct"),
                     ("chatgpt_subscription", "providers", "routes", "usage", "tools"))
    direct, group = updated.direct, updated.group


class DirectChat:
    def register(self, ctx: PluginContext):
        self.config = ctx.settings
        ctx.engines.register("direct", self.prepare)

    async def start(self):
        self.store = Transcript(Path(self.config["database"]))

    async def prepare(self, request: Request) -> EngineResult:
        event = request.event
        try:
            text, image = self.store.pending_input(event.event_id, event.session_id, event.source)
        except KeyError:
            raise Denied() from None
        if text != event.payload["text"]:
            raise Denied()
        personal = (event.session_id == self.config["primary"]
                    or (event.source != "qq" and self.store.is_local(event.session_id)))
        if request.scope == "group" and personal:
            raise Denied()
        cue = event.payload.get("group_cue", "")
        if (cue or "group_context" in event.payload) and (
                event.source != "qq" or request.scope != "group"
                or (cue and (image is not None or cue not in group.CUES))):
            raise Denied()
        # Only the host-authenticated scope identifies a group. In particular,
        # a message's text, presence of history or sender cannot select it.
        extras = {"in_group": True} if request.scope == "group" else {}
        turn = for_event(event)
        if turn is not None:
            if request.scope != "group" or event.source != "qq" or not cue:
                raise Denied()
            extras["group_turn"] = turn
        elif cue in ("at", "revisit", "watch"):
            raise Denied()
        if request.scope == "private" and event.session_id == self.config["primary"]:
            if self.config.get("bound_owner") is True:
                extras["bound_owner"] = True
            shared = shared_for(event)
            care = followup_for(event)
            if shared:
                extras["shared_context"] = shared
            elif care and any(t.name == "memory_search" for t in request.tools.definitions):
                extras["followup"] = care
            contact = Contact.read(self.store.options(), event.session_id)
            if contact.in_chat:
                extras["contact_name"] = contact.name
            if self.config.get("memory") and any(t.name == "memory_search" for t in request.tools.definitions):
                try:
                    async with asyncio.timeout(2):
                        recalled = await request.tools.call("memory_context", {})
                    if recalled.text:
                        extras["memory"] = recalled.text
                except Exception as exc:
                    log_event("记忆", "自动联想跳过", type(exc).__name__)
            if request.tools.definitions and not shared and not care:
                extras["tools"] = request.tools.definitions
        # Hosted search is a provider capability, not an SDK function. Do not
        # grant it to a QQ sender on the strength of a name or prompt.
        if (request.scope == "private" and personal and event.source in ("desktop", "qq")
                and not extras.get("shared_context") and not extras.get("followup")
                and self.store.options().get("native_web_search") is True):
            extras["web_search"] = True
        result = await run_blocking(direct.respond, self.store, event, personal=personal, image=image, **extras)
        if isinstance(result, direct.Quiet):
            if not cue:
                raise Denied()
            self.store.quiet_group(event.event_id, result.model)
            return EngineResult("wait")
        if isinstance(result, direct.PendingTool):
            evidence = await result.call.execute(request.tools)
            result = await run_blocking(result.finish, self.store, event, evidence)

        def finish(accepted: bool) -> bool:
            return self.store.settle(event.event_id, accepted=accepted,
                                     text=result.text, model=result.model, earlier_topic=result.earlier_topic)

        return EngineResult("reply", result.text, finish)

    async def stop(self):
        self.store = None


def create_plugin():
    return DirectChat()
