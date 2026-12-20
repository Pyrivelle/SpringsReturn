"""Delivery evidence is scoped to a turn and target, never inferred from generation."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal, Protocol


@dataclass(frozen=True, slots=True)
class DeliveryReceipt:
    turn_id: str
    target: str
    confirmed: int
    total: int
    status: Literal["accepted", "rejected", "uncertain"]

    def __post_init__(self):
        if (type(self.total) is not int or type(self.confirmed) is not int
                or not self.turn_id or not self.target or self.status not in
                ("accepted", "rejected", "uncertain") or self.total < 1
                or not 0 <= self.confirmed <= self.total
                or (self.status == "accepted") != (self.confirmed == self.total)):
            raise ValueError("Inconsistent delivery receipt")


class DeliveryProgress:
    """Single-owner state, one per logical turn. Confirmed counts are cumulative."""
    def __init__(self, turn_id: str, target: str, total: int = 1):
        if not turn_id or not target or type(total) is not int or total < 1:
            raise ValueError("Invalid delivery target")
        self.turn_id = turn_id
        self.target = target
        self.total = total
        self.confirmed = 0
        self.uncertain = False
        self._displaying = False
        self.accepted: DeliveryReceipt | None = None

    def record(self, receipt: DeliveryReceipt) -> bool:
        """True only for the first complete acknowledgement of this exact turn."""
        if (receipt.turn_id, receipt.target, receipt.total) != (self.turn_id, self.target, self.total):
            raise ValueError("Receipt belongs to a different turn or target")
        if self.confirmed == self.total or receipt.confirmed < self.confirmed:
            return False
        self.confirmed = receipt.confirmed
        self.uncertain = receipt.status == "uncertain"
        if self.confirmed == self.total:
            self.accepted = receipt
            return True
        return False

    def display(self, turn_id: str, target: str, render: Callable[[], None]) -> bool:
        """Commit only after the UI callback returns, even for reentrant signals."""
        if self.accepted or self._displaying:
            return False
        if (turn_id, target, 1) != (self.turn_id, self.target, self.total):
            return False
        self._displaying = True
        try:
            render()
            return self.record(DeliveryReceipt(turn_id, target, 1, 1, "accepted"))
        finally:
            self._displaying = False


class ReplyMemory(Protocol):
    def complete_reply(self, identity, *, conversation_id: str, entry_id: str,
                       reply_id: str, content: str): ...


def commit_reply(client: ReplyMemory, identity, reference: dict,
                 receipt: DeliveryReceipt | None, text: str) -> None:
    """Only a transport-confirmed assistant turn may be linked to captured input."""
    if receipt is None or receipt.status != "accepted":
        raise ValueError("No confirmed delivery")
    client.complete_reply(identity, conversation_id=reference["conversation_id"],
                          entry_id=reference["entry_id"], reply_id=receipt.turn_id,
                          content=text)
