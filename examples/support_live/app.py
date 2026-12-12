"""The support-triage app on a real model: Claude Haiku 5.5, same prompt as the simulated example.

Every call goes through ``gauge.wrap_anthropic`` with a ``SpendCap``: a call that could take the day's spend
over the cap is refused before it is sent. Configure with environment variables:

    ANTHROPIC_API_KEY           the key (or any credential the Anthropic SDK resolves)
    GAUGE_LIVE_DAILY_CAP_USD    hard daily cap in USD (default 0.01)
    GAUGE_LIVE_LEDGER           where the day's spend is kept (default live-spend.json)
"""
import contextlib
import contextvars
import json
import os
import threading

from gauge import SpendCap, wrap_anthropic
from support_bot.prompts import TRIAGE_SYSTEM

MODEL = "claude-haiku-5-5"
MAX_TOKENS = 200  # a two-field JSON reply needs ~20; the cap reserves this much output per call

SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": ["billing", "technical", "account", "shipping"]},
        "priority": {"type": "string", "enum": ["low", "medium", "high"]},
    },
    "required": ["category", "priority"],
    "additionalProperties": False,
}

_lock = threading.Lock()
_client = None
_override: contextvars.ContextVar = contextvars.ContextVar("support_live_client", default=None)


def make_client():
    import anthropic  # imported here so the rest of Gauge does not need the SDK installed

    cap = SpendCap(float(os.environ.get("GAUGE_LIVE_DAILY_CAP_USD", "0.01")),
                   ledger=os.environ.get("GAUGE_LIVE_LEDGER", "live-spend.json"))
    return wrap_anthropic(anthropic.Anthropic(max_retries=2, timeout=30.0), cap=cap)


@contextlib.contextmanager
def use_client(replacement):
    """Use ``replacement`` for every call made inside the block (and in threads that copy the context, as
    the runner's do). The dashboard uses this to run the suite with a visitor's own key."""
    token = _override.set(replacement)
    try:
        yield
    finally:
        _override.reset(token)


def client():
    """The client for this call: a ``use_client`` override, else one per process (and so one spend ledger)."""
    override = _override.get()
    if override is not None:
        return override
    global _client
    with _lock:
        if _client is None:
            _client = make_client()
        return _client


def triage(ticket: str):
    response = client().messages.create(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        system=TRIAGE_SYSTEM,
        messages=[{"role": "user", "content": ticket}],
        thinking={"type": "disabled"},  # a two-label classification gains nothing from thinking
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
    )
    if response.stop_reason == "refusal":
        return "(the model declined to answer)"
    text = next((block.text for block in response.content if block.type == "text"), "")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text
