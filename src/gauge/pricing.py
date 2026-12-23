"""Token pricing in USD per million tokens. Override or extend per suite via ``pricing:`` in gauge.yml.

Each entry needs ``input`` and ``output``. Optional keys: ``cache_write``, ``cache_write_1h`` and ``cache_read``
(default: 1.25x, 2x and 0.1x the input price), and ``long_over`` + ``long_input`` + ``long_output`` for models
that charge more once a prompt is over ``long_over`` tokens.
"""
from __future__ import annotations

import re

# https://platform.claude.com/docs/en/about-claude/pricing, checked 2026-12-23; always overridable.
DEFAULT_PRICING: dict[str, dict[str, float]] = {
    "claude-fable-5-2": {"input": 8.00, "output": 40.00, "cache_read": 0.20},
    "claude-fable-5-1": {"input": 10.00, "output": 50.00, "cache_read": 0.25},
    "claude-opus-5-6": {"input": 4.00, "output": 20.00, "cache_read": 0.20},
    "claude-opus-5-5": {"input": 4.00, "output": 20.00, "cache_read": 0.20},
    "claude-opus-5": {"input": 5.00, "output": 25.00},
    "claude-sonnet-5-6": {"input": 2.00, "output": 10.00, "cache_read": 0.10},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_read": 0.10},
    "claude-sonnet-5": {"input": 2.00, "output": 10.00},
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "long_over": 100_000, "long_input": 0.50, "long_output": 2.50},
    "claude-haiku-4-5": {"input": 1.00, "output": 5.00},
}

_DATED = re.compile(r"[-@](\d{6,}.*|latest)")  # "claude-haiku-5-5-20261101" is the same model, "claude-opus-5-9" is not
_overrides: dict[str, dict[str, float]] = {}


def set_pricing(overrides: dict[str, dict[str, float]] | None) -> None:
    _overrides.clear()
    _overrides.update(overrides or {})


def price_for(model: str) -> dict[str, float] | None:
    if model in _overrides:
        return _overrides[model]
    prefixes = [key for key in _overrides if model.startswith(key)]
    if prefixes:
        return _overrides[max(prefixes, key=len)]  # "gpt-5-mini-..." is gpt-5-mini, not gpt-5
    if model in DEFAULT_PRICING:
        return DEFAULT_PRICING[model]
    return next((v for k, v in DEFAULT_PRICING.items() if model.startswith(k) and _DATED.fullmatch(model[len(k):])), None)


def cost_usd(model: str, input_tokens: int, output_tokens: int, *, cache_write: int = 0, cache_write_1h: int = 0,
             cache_read: int = 0) -> float:
    """Cost of one call. ``input_tokens`` are the uncached ones, as the Anthropic API reports them."""
    price = price_for(model)
    if not price:
        return 0.0
    base, out = price["input"], price["output"]
    scale = 1.0
    if price.get("long_over") and input_tokens + cache_write + cache_write_1h + cache_read > price["long_over"]:
        scale = price.get("long_input", base) / base if base else 1.0
        out = price.get("long_output", out)
    prompt = (input_tokens * base + cache_write * price.get("cache_write", 1.25 * base)
              + cache_write_1h * price.get("cache_write_1h", 2 * base) + cache_read * price.get("cache_read", 0.1 * base))
    return (prompt * scale + output_tokens * out) / 1_000_000
