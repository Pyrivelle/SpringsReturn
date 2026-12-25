"""Collect only provider-reported counts for one direct chat turn."""
from __future__ import annotations

from ..core.usage import CHANNELS, CallUsage, TokenUsage, valid_count


def _count(*values: object) -> int | None:
    # Ignore malformed metadata. In particular, false is not a reported zero.
    return next((n for n in values if valid_count(n)), None)


def _details(value: object, name: str = "cached_tokens") -> object:
    return value.get(name) if isinstance(value, dict) else None


def read_usage(raw: object) -> TokenUsage:
    """Normalize Chat Completions, Responses and compatible API counters."""
    if not isinstance(raw, dict):
        return TokenUsage()
    inputs = _count(raw.get("prompt_tokens"), raw.get("input_tokens"))
    outputs = _count(raw.get("completion_tokens"), raw.get("output_tokens"))
    cached = _count(_details(raw.get("prompt_tokens_details")),
                    _details(raw.get("input_tokens_details")),
                    raw.get("prompt_cache_hit_tokens"), raw.get("cached_tokens"))
    if inputs is not None and cached is not None and cached > inputs:
        cached = None
    written = _count(_details(raw.get("prompt_tokens_details"), "cache_write_tokens"),
                     _details(raw.get("input_tokens_details"), "cache_write_tokens"),
                     raw.get("cache_write_tokens"))
    if inputs is not None and written is not None and written + (cached or 0) > inputs:
        written = None
    return TokenUsage(inputs, outputs, cached, cache_write_tokens=written)


class UsageCollector:
    """Owned by one respond() call. A request contributes at most one final usage."""

    def __init__(self, *, stage: str = "reply", calls: list[CallUsage] | None = None) -> None:
        self._calls = calls if calls is not None else []
        self._stage = stage
        self._provider = "unknown"
        self._pending: int | None = None

    @property
    def calls(self) -> tuple[CallUsage, ...]:
        return tuple(self._calls)

    def stage(self, name: str) -> UsageCollector:
        # Scoped views share one turn, not mutable stage labels. A resumed tool
        # or a fallback therefore cannot relabel an earlier call.
        return UsageCollector(stage=name, calls=self._calls)

    def attempt(self, provider: str) -> UsageCollector:
        request = self.stage(self._stage)
        request._provider = provider if provider in CHANNELS else "unknown"
        request._pending = len(self._calls)
        self._calls.append(CallUsage(request._stage, request._provider, TokenUsage()))
        return request

    def continuation(self) -> UsageCollector:
        return self.stage("tool").attempt(self._provider)

    def record(self, raw: object) -> None:
        entry = CallUsage(self._stage, self._provider, read_usage(raw))
        if self._pending is not None:
            self._calls[self._pending] = entry
            self._pending = None
        else:
            self._calls.append(entry)

    def total(self) -> TokenUsage:
        # Keep known subtotals when another stage omitted usage entirely. For
        # mixed providers, don't count a missing cache detail as a cache miss.
        reported = [call.usage for call in self._calls if call.usage.reported]
        if not reported:
            return TokenUsage()

        def total_field(field: str) -> int | None:
            values = [getattr(call, field) for call in reported]
            return None if None in values else _count(sum(values))

        return TokenUsage(total_field("input_tokens"), total_field("output_tokens"),
                          total_field("cached_tokens"), partial=len(reported) != len(self._calls),
                          cache_write_tokens=total_field("cache_write_tokens"))
