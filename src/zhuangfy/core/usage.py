"""Local token counts for a single turn, independent of model transport and UI."""
from __future__ import annotations

from dataclasses import dataclass, field
import json


# Store only finite labels. Account names, model route IDs and URLs never enter the receipt.
STAGES = {"planner": "Planner", "replyer": "Replyer", "reply": "回复",
          "vision": "识图", "tool": "工具续答"}
CHANNELS = {"chatgpt_subscription": "ChatGPT 订阅", "openai": "OpenAI API",
            "custom": "兼容接口", "siliconflow": "硅基流动", "deepseek": "DeepSeek",
            "kimi_cn": "Kimi 中国", "kimi_global": "Kimi 国际", "hachimi": "哈基米 API",
            "unknown": "通道未记录"}


def valid_count(n: object) -> bool:
    return type(n) is int and 0 <= n <= 2**63 - 1


@dataclass(frozen=True, slots=True)
class TokenUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    partial: bool = False
    cache_write_tokens: int | None = None

    @property
    def reported(self) -> bool:
        return any(n is not None for n in (self.input_tokens, self.output_tokens,
                                            self.cached_tokens, self.cache_write_tokens))

    @property
    def cache_hit_rate(self) -> float | None:
        """Fraction of input tokens reused, not the percentage of requests with hits."""
        if self.partial or not self.input_tokens or self.cached_tokens is None:
            return None
        return self.cached_tokens / self.input_tokens


@dataclass(frozen=True, slots=True)
class CallUsage:
    """One generation, including unsuccessful attempts with no reported counts."""

    stage: str
    provider: str
    usage: TokenUsage

    @staticmethod
    def dump(calls: tuple[CallUsage, ...]) -> str:
        if not calls:
            return ""
        rows = []
        for call in calls:
            if call.stage not in STAGES or call.provider not in CHANNELS:
                return ""
            u = call.usage
            rows.append([call.stage, call.provider, u.input_tokens, u.output_tokens,
                         u.cached_tokens, u.cache_write_tokens])
        return json.dumps(rows, separators=(",", ":"))

    @staticmethod
    def read(raw: str) -> tuple[CallUsage, ...]:
        if not isinstance(raw, str) or not raw or len(raw) > 32768:
            return ()
        try:
            rows = json.loads(raw)
            if not isinstance(rows, list) or len(rows) > 256:
                return ()
            result = []
            for row in rows:
                if not isinstance(row, list) or len(row) != 6:
                    return ()
                step, provider, n, out, read, write = row
                if (step not in STAGES or provider not in CHANNELS
                        or any(v is not None and not valid_count(v) for v in (n, out, read, write))
                        or n is not None and (read or 0) + (write or 0) > n):
                    return ()
                result.append(CallUsage(step, provider, TokenUsage(n, out, read, cache_write_tokens=write)))
            return tuple(result)
        except (ValueError, TypeError, RecursionError):
            return ()


@dataclass(slots=True)
class UsageSummary:
    """Sum available fields independently. Cache percentages use paired counts only."""

    count: int = 0
    reported: int = 0
    inputs: int = 0
    outputs: int = 0
    reads: int = 0
    writes: int = 0
    coverage: dict[str, int] = field(default_factory=dict)
    rated_inputs: int = 0
    rated_reads: int = 0

    def add(self, usage: TokenUsage) -> None:
        self.count += 1
        self.reported += int(usage.reported)
        for key, n in (("inputs", usage.input_tokens), ("outputs", usage.output_tokens),
                       ("reads", usage.cached_tokens), ("writes", usage.cache_write_tokens)):
            if n is not None:
                setattr(self, key, getattr(self, key) + n)
                self.coverage[key] = self.coverage.get(key, 0) + 1
        if usage.cache_hit_rate is not None:
            self.rated_inputs += usage.input_tokens
            self.rated_reads += usage.cached_tokens

    @property
    def rate(self) -> float | None:
        return self.rated_reads / self.rated_inputs if self.rated_inputs else None


@dataclass(slots=True)
class DailyUsage:
    turns: int = 0
    reported_turns: int = 0
    total: UsageSummary = field(default_factory=UsageSummary)
    stages: dict[tuple[str, str], UsageSummary] = field(default_factory=dict)

    def add_turn(self, total: TokenUsage, calls: tuple[CallUsage, ...]) -> None:
        self.turns += 1
        self.reported_turns += int(total.reported or any(c.usage.reported for c in calls))
        if not calls:
            # v1–v6 stored at most a single combined subtotal. Never infer the historical route.
            self.total.add(total)
            self.stages.setdefault(("", "unknown"), UsageSummary()).add(total)
        for call in calls:
            self.total.add(call.usage)
            self.stages.setdefault((call.stage, call.provider), UsageSummary()).add(call.usage)
