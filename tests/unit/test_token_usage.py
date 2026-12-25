"""Only provider-reported token counters may enter the conversation timeline."""
from io import BytesIO

import pytest

from zhuangfy.core.usage import TokenUsage
from zhuangfy.llm.providers import _read_completion_stream
from zhuangfy.llm.usage import UsageCollector, read_usage


@pytest.mark.parametrize("raw,expected", [
    ({"prompt_tokens": 1024, "completion_tokens": 42, "total_tokens": 1066,
      "prompt_tokens_details": {"cached_tokens": 768, "cache_write_tokens": 128},
      "completion_tokens_details": {"reasoning_tokens": 10}}, TokenUsage(1024, 42, 768, cache_write_tokens=128)),
    ({"input_tokens": 500, "output_tokens": 80,
      "input_tokens_details": {"cached_tokens": 100}}, TokenUsage(500, 80, 100)),
    ({"prompt_cache_hit_tokens": 64, "prompt_cache_miss_tokens": 128,
      "prompt_tokens": 192, "completion_tokens": 33}, TokenUsage(192, 33, 64)),
    ({"prompt_tokens": 20, "completion_tokens": 5}, TokenUsage(20, 5)),
    ({"prompt_tokens": 20, "completion_tokens": 5,
      "prompt_tokens_details": {"cached_tokens": 21}}, TokenUsage(20, 5)),
    ({"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0}, TokenUsage(0, 0, 0)),
    ({"input_tokens": False, "output_tokens": -2, "cached_tokens": 1.5}, TokenUsage()),
    ({"prompt_tokens": "100", "output_tokens": 2**72, "input_tokens_details": "bad"}, TokenUsage()),
    ({"total_tokens": 95}, TokenUsage()),
    (None, TokenUsage()),
    ([], TokenUsage()),
])
def test_parse_only_valid_counters(raw, expected):
    assert read_usage(raw) == expected


def test_cache_hit_rate_uses_total_input_and_distinguishes_unreported_from_zero():
    assert TokenUsage(1000, 30).cache_hit_rate is None
    assert TokenUsage(0, 0, 0).cache_hit_rate is None
    assert TokenUsage(1000, 20, 0).cache_hit_rate == 0.0
    assert TokenUsage(1000, 42, 1000).cache_hit_rate == 1.0
    assert TokenUsage(0, 0, 0).reported
    assert not TokenUsage().reported
    calls = UsageCollector()
    calls.record({"input_tokens": 300, "output_tokens": 20, "cached_tokens": 0})
    calls.record({"input_tokens": 900, "output_tokens": 40, "cached_tokens": 900})
    assert calls.total().cache_hit_rate == .75
    calls.record({"input_tokens": 100, "output_tokens": 20})
    assert calls.total() == TokenUsage(1300, 80)
    assert calls.total().cache_hit_rate is None


def test_missing_usage_does_not_make_partial_totals_look_complete():
    calls = UsageCollector()
    calls.record(None)
    assert not calls.total().reported
    calls.record({"prompt_tokens": 200, "completion_tokens": 10, "prompt_cache_hit_tokens": 20})
    assert calls.total() == TokenUsage(200, 10, 20, partial=True)
    assert calls.total().cache_hit_rate is None


def test_chat_completions_stream_counts_the_final_usage_once():
    usage = UsageCollector()
    stream = BytesIO(
        b'data: {"choices":[{"delta":{"content":"ok"}}],"usage":null}\n'
        b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":50}}\n'
        b'data: {"choices":[],"usage":{"prompt_tokens":50,"completion_tokens":2,'
        b'"prompt_tokens_details":{"cached_tokens":10}}}\n'
        b'data: [DONE]\n')
    assert _read_completion_stream(stream, usage) == ("ok", "")
    assert usage.total() == TokenUsage(50, 2, 10)


def test_cache_writes_use_actual_counts_not_input_minus_reads_or_retention_metadata():
    for value, expected in ((None, None), (False, None), (200, 200), (0, 0), (-3, None), (201, None)):
        details = {"cached_tokens": 800, "cache_write_tokens": value,
                   "cache_write_tokens_details": {"ttl_30m_tokens": 200, "ttl_12h_tokens": 0}}
        result = read_usage({"input_tokens": 1000, "output_tokens": 10, "input_tokens_details": details})
        assert result == TokenUsage(1000, 10, 800, cache_write_tokens=expected)
    assert read_usage({"input_tokens": 250, "cache_write_tokens": 30}).cache_write_tokens == 30


def test_breakdown_distinguishes_failed_attempts_resumed_tools_and_mixed_fields():
    from zhuangfy.core.usage import CallUsage, DailyUsage
    collector = UsageCollector()
    collector.stage("vision").attempt("custom")
    first = collector.stage("reply").attempt("chatgpt_subscription")
    first.record({"input_tokens": 200, "output_tokens": 20, "cached_tokens": 0, "cache_write_tokens": 0})
    first.continuation().record({"input_tokens": 800, "output_tokens": 20, "cached_tokens": 500})
    assert collector.total() == TokenUsage(1000, 40, 500, partial=True)
    assert [(c.stage, c.provider) for c in collector.calls] == [
        ("vision", "custom"), ("reply", "chatgpt_subscription"), ("tool", "chatgpt_subscription")]
    assert CallUsage.read(CallUsage.dump(collector.calls)) == collector.calls
    report = DailyUsage()
    report.add_turn(collector.total(), collector.calls)
    assert report.total.inputs == 1000 and report.total.rate == .5
    assert report.total.count == 3 and report.total.reported == 2
    assert report.total.coverage["writes"] == 1 and report.total.writes == 0
    for raw in ("[]", "{}", '[[1,2,3]]', '[["planner","secret",1,1,1,0]]',
                '[["planner","openai",100,4,80,30]]', '[["reply","custom",false,6,0,0]]'):
        assert not CallUsage.read(raw)
