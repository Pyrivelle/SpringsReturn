"""Non-sensitive model failures carried between transport, provider and routing."""
from __future__ import annotations


class ModelRequestError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "other", status: int | None = None,
                 retryable: bool = False, phase: str = ""):
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.retryable = retryable
        self.phase = phase
