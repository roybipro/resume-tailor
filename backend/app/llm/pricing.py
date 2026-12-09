"""Estimated LLM cost per run, from a static price table.

Prices for ``claude-haiku-5-5`` were checked against the official pricing page
(https://platform.claude.com/docs/en/about-claude/pricing) on 2026-12-08. A request whose
prompt (input plus cache reads and writes) exceeds 100K tokens pays the long-context prices
for all of its tokens. Re-check the page when prices or models change.

Policy for models not in the table: ``None`` (cost unknown), never a guess. Ollama and the fake
provider are local/offline and are absent from the table on purpose, so they also yield ``None``
("not billed" is not the same as "free of compute"; the column stays NULL instead of 0.0).
"""

from dataclasses import dataclass
from decimal import Decimal

from app.llm.base import Usage


@dataclass(frozen=True)
class Price:
    """USD per million tokens."""

    input: Decimal
    output: Decimal
    cache_write: Decimal
    cache_read: Decimal


PRICES: dict[str, Price] = {
    "claude-haiku-5-5": Price(
        input=Decimal("0.10"),
        output=Decimal("0.50"),
        cache_write=Decimal("0.125"),
        cache_read=Decimal("0.01"),
    ),
}

# Prompts over this many tokens are billed at LONG_CONTEXT_PRICES (where a model has them).
LONG_CONTEXT_THRESHOLD = 100_000
LONG_CONTEXT_PRICES: dict[str, Price] = {
    "claude-haiku-5-5": Price(
        input=Decimal("0.50"),
        output=Decimal("2.50"),
        cache_write=Decimal("0.625"),
        cache_read=Decimal("0.05"),
    ),
}

_MILLION = Decimal(1_000_000)


def estimate_cost_usd(model: str, usage: Usage) -> Decimal | None:
    """Estimated USD for ``usage`` on ``model``; ``None`` if the model has no listed price.

    Anthropic reports ``input_tokens`` excluding cache reads/writes, so the four buckets are
    disjoint and simply summed."""
    price = PRICES.get(model)
    if price is None:
        return None
    prompt_tokens = (
        usage.input_tokens + usage.cache_creation_input_tokens + usage.cache_read_input_tokens
    )
    if prompt_tokens > LONG_CONTEXT_THRESHOLD:
        price = LONG_CONTEXT_PRICES.get(model, price)
    total = (
        price.input * usage.input_tokens
        + price.output * usage.output_tokens
        + price.cache_write * usage.cache_creation_input_tokens
        + price.cache_read * usage.cache_read_input_tokens
    ) / _MILLION
    return total.quantize(Decimal("0.000001"))


def telemetry_fields(model: str, usage: Usage | None) -> dict[str, object]:
    """``RunRecord`` keyword arguments for ``usage`` (``None`` = nothing was spent/known)."""
    usage = usage or Usage()
    return {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cache_write_tokens": usage.cache_creation_input_tokens,
        "cache_read_tokens": usage.cache_read_input_tokens,
        "est_cost_usd": estimate_cost_usd(model, usage),
    }
