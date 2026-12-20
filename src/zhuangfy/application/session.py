"""Small local text host. Each trusted client owns an independent, ephemeral session."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from uuid import uuid4

from ..agent_v2.tools import build_builtin_registry
from .decision import TurnPolicy
from .delivery import DeliveryProgress, DeliveryReceipt
from .turn import TurnCoordinator, TurnInput, TurnContext, reply_guidance


@dataclass(frozen=True, slots=True)
class Draft:
    turn_id: str
    text: str


class TextSession:
    """No desktop identity, private memory, external plugins or transport access."""
    def __init__(self, settings, key, *, planner, invoke):
        self._settings = settings
        self._key = key
        self._planner = planner
        self._invoke = invoke
        self._history = []
        self._pending = None
        self._busy = False
        self.session_id = uuid4().hex

    async def prepare(self, message: str) -> Draft:
        if self._pending or self._busy:
            raise RuntimeError("The previous turn is still pending")
        if not message.strip():
            raise ValueError("Empty message")
        self._busy = True
        try:
            request = TurnInput.capture(uuid4().hex, message, self._history)
            turn = TurnCoordinator(request, TurnContext("chat"))
            policy = TurnPolicy("private", allow_tools=True)
            tools = turn.select_tools(build_builtin_registry(), policy, discover=True)
            result = await turn.decide(self._planner, self._settings, self._key, tools, policy)
            plan = reply_guidance(result)
            brief = turn.brief(self._settings.system_prompt, plan_text=plan.prompt(),
                               scene="", emotion="")
            text = await asyncio.to_thread(turn.generate, self._invoke, self._settings, self._key,
                                           brief=brief, feedback=result.tool_feedback())
            if not isinstance(text, str) or not text.strip():
                raise ValueError("Empty generated reply")
            draft = Draft(request.turn_id, text)
            self._pending = (message, draft, DeliveryProgress(draft.turn_id, self.session_id))
            return draft
        finally:
            self._busy = False

    def finish(self, receipt: DeliveryReceipt) -> bool:
        if self._pending is None:
            return False
        message, draft, delivery = self._pending
        accepted = delivery.record(receipt)
        self._pending = None
        if accepted:
            self._history.extend([{"role": "user", "content": message},
                                  {"role": "assistant", "content": draft.text}])
            self._history = self._history[-12:]
        return accepted
