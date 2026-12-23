"""Cost accuracy, cap coverage of the whole client, async apps and cancellation of timed-out cases."""
import asyncio
import time
from types import SimpleNamespace as NS

import pytest

from gauge import SpendCap, observe, run_suite, wrap_anthropic, wrap_openai
from gauge.budget import worst_case_cost
from gauge.pricing import cost_usd, price_for, set_pricing
from gauge.tracing import UntrackedCall, capture

from test_runner_compare import write_suite

MSGS = [{"role": "user", "content": "hi"}]


@pytest.fixture(autouse=True)
def _reset_pricing():
    yield
    set_pricing({})


# ---- prices ------------------------------------------------------------------------------------------------

def test_longest_matching_price_wins():
    set_pricing({"gpt-5": {"input": 10, "output": 10}, "gpt-5-mini": {"input": 1, "output": 1}})
    assert price_for("gpt-5-mini-2026-01-01")["input"] == 1 and price_for("gpt-5-2026")["input"] == 10


def test_built_in_prices_do_not_guess_for_other_versions():
    assert price_for("claude-opus-5-6")["input"] == 4 and price_for("claude-opus-5")["input"] == 5
    assert price_for("claude-opus-5-9") is None


def test_haiku_costs_more_above_100k_prompt_tokens():
    assert cost_usd("claude-haiku-5-5", 100_000, 0) == pytest.approx(0.01)
    assert cost_usd("claude-haiku-5-5", 100_001, 1000) == pytest.approx(0.0500005 + 0.0025)
    assert cost_usd("claude-haiku-5-5", 1, 0, cache_read=100_000) == pytest.approx(5e-7 + 0.005)   # counts towards the tier


def test_cache_tokens_are_priced_and_recorded(tmp_path):
    usage = NS(input_tokens=10, output_tokens=1, cache_creation_input_tokens=50_000, cache_read_input_tokens=20_000)
    fake = NS(messages=NS(create=lambda **k: NS(model="claude-haiku-5-5", content=[], usage=usage)))
    cap = SpendCap(1.0)
    with capture() as calls:
        wrap_anthropic(fake, cap=cap).messages.create(model="claude-haiku-5-5", max_tokens=10, messages=MSGS)
    expected = (10 * 0.10 + 1 * 0.50 + 50_000 * 0.125 + 20_000 * 0.01) / 1e6
    assert calls[0].cost_usd == pytest.approx(expected) and cap.spent_today == pytest.approx(expected)
    assert (calls[0].cache_write_tokens, calls[0].cache_read_tokens) == (50_000, 20_000)


def test_custom_prices_without_cache_rates_use_the_standard_multipliers():
    set_pricing({"m": {"input": 1.0, "output": 1.0}})
    assert cost_usd("m", 0, 0, cache_write=1_000_000) == pytest.approx(1.25)
    assert cost_usd("m", 0, 0, cache_read=1_000_000) == pytest.approx(0.1)


def test_cli_names_models_without_a_price(tmp_path, capsys):
    from gauge.cli import main
    (tmp_path / "noprice.py").write_text(
        "from gauge import record_call\ndef app(q):\n    record_call(model='mystery', input_tokens=5, output_tokens=5)\n    return q\n")
    main(["run", "-c", str(write_suite(tmp_path, "noprice:app"))])
    assert "no price for mystery" in capsys.readouterr().err


# ---- the cap -----------------------------------------------------------------------------------------------

def test_worst_case_includes_tools_and_multiple_choices():
    plain = worst_case_cost("claude-haiku-5-5", {"messages": MSGS}, 100)
    client_cost = []

    class Cap(SpendCap):
        def reserve(self, amount):
            client_cost.append(amount)
            return super().reserve(amount)

    fake = NS(messages=NS(create=lambda **k: NS(content=[], usage=None)))
    wrap_anthropic(fake, cap=Cap(1.0)).messages.create(model="claude-haiku-5-5", max_tokens=100, messages=MSGS,
                                                       tools=[{"name": "t", "description": "x" * 3000}])
    assert client_cost[0] > plain + 900 * 0.10 / 1e6


def test_expired_reservations_are_booked_not_forgotten(tmp_path):
    cap = SpendCap(1.0, tmp_path / "l.json", inflight_ttl_s=0.05)
    ticket = cap.reserve(0.5)
    time.sleep(0.1)
    assert cap.spent_today == pytest.approx(0.5) and cap.remaining == pytest.approx(0.5)
    cap.settle(ticket, 0.1)                                      # a very late answer is not added on top
    assert cap.spent_today == pytest.approx(0.5)


def test_real_anthropic_client_cannot_slip_past_the_cap():
    anthropic = pytest.importorskip("anthropic")
    client = wrap_anthropic(anthropic.Anthropic(api_key="x"), cap=SpendCap(0.0))
    from gauge import BudgetExceeded
    ask = dict(model="claude-haiku-5-5", max_tokens=5, messages=MSGS)
    for route in (client.messages.create, client.messages.parse, client.with_options(timeout=1).messages.create,
                  client.copy().messages.create, client.beta.messages.create):
        with pytest.raises(BudgetExceeded):
            route(**ask)
    for blocked in (lambda: client.messages.batches, lambda: client.post, lambda: client.with_raw_response,
                    lambda: client.messages.with_raw_response, lambda: client.beta.agents):
        with pytest.raises(UntrackedCall):
            blocked()
    assert client.api_key == "x" and client.models and client.messages.count_tokens     # free, so allowed
    assert wrap_anthropic(anthropic.Anthropic(api_key="x")).messages.batches              # no cap: untouched


def test_openai_parse_is_traced_and_other_routes_are_blocked_under_a_cap():
    reply = NS(model="gpt-x", usage=NS(prompt_tokens=5, completion_tokens=2), choices=[NS(message=NS(content="p"))])
    raw = NS(chat=NS(completions=NS(create=lambda **k: reply, parse=lambda **k: reply)), responses=NS(create=lambda **k: 1))
    with capture() as calls:
        wrap_openai(raw).chat.completions.parse(model="gpt-x", messages=MSGS)
    assert calls[0].output == "p"
    with pytest.raises(UntrackedCall):
        wrap_openai(raw, cap=SpendCap(1.0)).responses


# ---- async and cancellation --------------------------------------------------------------------------------

def test_observe_records_the_result_of_an_async_function():
    @observe(model="claude-haiku-5-5")
    async def f(x):
        await asyncio.sleep(0.02)
        return "answer", {"input_tokens": 7, "output_tokens": 3}

    with capture() as calls:
        assert asyncio.run(f("q"))[0] == "answer"
    assert calls[0].output == "answer" and calls[0].input_tokens == 7 and calls[0].latency_ms >= 15


def test_async_apps_are_awaited_traced_and_timed(tmp_path):
    (tmp_path / "aapp.py").write_text(
        "import asyncio\nfrom gauge import record_call\nleft = []\n"
        "async def app(q):\n"
        "    await asyncio.sleep(0.01)\n"
        "    record_call(model='claude-haiku-5-5', input_tokens=9)\n"
        "    if q == '3+3':\n        await asyncio.sleep(1.2)\n        left.append(q)\n"
        "    return {'2+2': '4', 'capital of France': 'paris'}.get(q)\n")
    cfg = write_suite(tmp_path, "aapp:app")
    cfg.write_text(cfg.read_text() + "timeout_s: 0.5\n")
    run = run_suite(cfg)
    by_id = {c.case_id: c for c in run.cases}
    assert by_id["a"].passed and by_id["c"].passed and by_id["a"].input_tokens == 9
    assert "did not return" in by_id["b"].error
    time.sleep(1.0)
    import aapp
    assert aapp.left == []                                       # the timed-out coroutine was cancelled


def test_a_timed_out_app_cannot_send_more_calls(tmp_path):
    (tmp_path / "lateapp.py").write_text(
        "import time\nfrom types import SimpleNamespace as NS\nfrom gauge import wrap_anthropic\nsent = []\n"
        "def create(**k):\n    sent.append(1)\n    return NS(model='m', content=[], usage=None)\n"
        "client = wrap_anthropic(NS(messages=NS(create=create)))\n"
        "def app(q):\n    time.sleep(0.4)\n    client.messages.create(model='m', max_tokens=1, messages=[])\n    return q\n")
    cfg = write_suite(tmp_path, "lateapp:app")
    cfg.write_text(cfg.read_text() + "timeout_s: 0.1\n")
    run_suite(cfg)
    time.sleep(0.6)
    import lateapp
    assert lateapp.sent == []
