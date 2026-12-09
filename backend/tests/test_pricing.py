from decimal import Decimal

from app.core.telemetry import RunRecord
from app.llm.base import Usage
from app.llm.pricing import LONG_CONTEXT_PRICES, PRICES, estimate_cost_usd, telemetry_fields


def test_known_model_cost_is_sum_of_buckets() -> None:
    price = PRICES["claude-haiku-5-5"]
    usage = Usage(20_000, 20_000, 20_000, 20_000)
    expected = (price.input + price.output + price.cache_write + price.cache_read) / 50
    assert estimate_cost_usd("claude-haiku-5-5", usage) == expected
    assert estimate_cost_usd("claude-haiku-5-5", Usage()) == Decimal("0")


def test_prompt_over_100k_tokens_uses_long_context_prices() -> None:
    long = LONG_CONTEXT_PRICES["claude-haiku-5-5"]
    # 60K input + 50K cache read = 110K prompt tokens: every bucket pays the long-context rate.
    usage = Usage(60_000, 10_000, 0, 50_000)
    expected = (long.input * 60_000 + long.output * 10_000 + long.cache_read * 50_000) / 1_000_000
    assert estimate_cost_usd("claude-haiku-5-5", usage) == expected.quantize(Decimal("0.000001"))
    # Exactly 100K stays on the base rate.
    base = PRICES["claude-haiku-5-5"]
    assert estimate_cost_usd("claude-haiku-5-5", Usage(100_000, 0)) == base.input / 10


def test_unknown_fake_and_ollama_models_have_no_cost() -> None:
    usage = Usage(1000, 1000)
    for model in ("fake-1", "llama3.1:8b", "", "claude-future-9"):
        assert estimate_cost_usd(model, usage) is None


def test_telemetry_fields_feed_run_record() -> None:
    fields = telemetry_fields("claude-haiku-5-5", Usage(10, 20, 30, 40))
    run = RunRecord(kind="k", prompt_version="v", provider="p", model="m", **fields)  # type: ignore[arg-type]
    assert (run.cache_write_tokens, run.cache_read_tokens) == (30, 40)
    assert run.est_cost_usd is not None and run.est_cost_usd > 0
    none = telemetry_fields("fake-1", None)
    assert none["input_tokens"] == 0 and none["est_cost_usd"] is None
