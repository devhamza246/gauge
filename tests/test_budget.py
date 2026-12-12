"""SpendCap: a hard daily cap enforced before a call is sent, kept across restarts in a ledger."""
import json
from types import SimpleNamespace as NS

import pytest

import support_live.app as live_app
from gauge import BudgetExceeded, SpendCap, run_suite, wrap_anthropic
from gauge.budget import worst_case_cost
from gauge.compare import compare
from gauge.tracing import capture

from test_runner_compare import GOOD, _run

LIVE = live_app.__file__.replace("app.py", "gauge.yml")


class FakeMessages:
    def __init__(self, reply='{"category": "billing", "priority": "high"}', tokens=(300, 12), fail=False):
        self.calls, self.reply, self.tokens, self.fail = [], reply, tokens, fail

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise ConnectionError("network down")
        return NS(model="claude-haiku-5-5", stop_reason="end_turn", content=[NS(type="text", text=self.reply)],
                  usage=NS(input_tokens=self.tokens[0], output_tokens=self.tokens[1]))


def _client(cap, **kw):
    fake = FakeMessages(**kw)
    return wrap_anthropic(NS(messages=fake), cap=cap), fake


def _ask(client):
    return client.messages.create(model="claude-haiku-5-5", max_tokens=200, system="s",
                                  messages=[{"role": "user", "content": "hello"}])


def test_worst_case_is_an_upper_bound_and_unknown_models_are_refused():
    worst = worst_case_cost("claude-haiku-5-5", {"messages": [{"role": "user", "content": "x" * 300}]}, 200)
    typical = (300 / 4 + 20) * 0.10 / 1e6 + 200 * 0.50 / 1e6   # ~4 chars per token, all 200 output tokens used
    assert worst > typical
    with pytest.raises(BudgetExceeded, match="no price"):
        worst_case_cost("mystery-model", "hi", 10)


def test_cap_settles_to_the_real_cost_and_persists(tmp_path):
    ledger = tmp_path / "spend.json"
    client, fake = _client(SpendCap(0.01, ledger))
    with capture() as calls:
        _ask(client)
    real = calls[0].cost_usd
    assert real == pytest.approx(300 * 0.10 / 1e6 + 12 * 0.50 / 1e6)
    again = SpendCap(0.01, ledger)                       # a restart reads the day's spend back
    assert again.spent_today == pytest.approx(real)
    assert list(json.loads(ledger.read_text(encoding="utf-8"))["spend"].values()) == [pytest.approx(real)]


def test_call_that_could_cross_the_cap_is_never_sent(tmp_path):
    one_call = worst_case_cost("claude-haiku-5-5", {"system": "s", "messages": [{"role": "user", "content": "hello"}]}, 200)
    client, fake = _client(SpendCap(one_call * 2.5, tmp_path / "l.json"))
    _ask(client)
    _ask(client)                                         # settled spend is far below the reservations
    cap_hit_after = len(fake.calls)
    spent = SpendCap(1, tmp_path / "l.json").spent_today
    assert spent < one_call * 2.5
    tight, fake2 = _client(SpendCap(one_call * 0.5, tmp_path / "t.json"))
    with pytest.raises(BudgetExceeded, match="daily cap"):
        _ask(tight)
    assert fake2.calls == [] and cap_hit_after == 2


def test_failed_call_keeps_its_worst_case_and_missing_max_tokens_is_refused(tmp_path):
    cap = SpendCap(1.0, tmp_path / "l.json")
    client, _ = _client(cap, fail=True)
    with pytest.raises(ConnectionError):
        _ask(client)
    assert cap.spent_today == pytest.approx(
        worst_case_cost("claude-haiku-5-5", {"system": "s", "messages": [{"role": "user", "content": "hello"}]}, 200))
    with pytest.raises(BudgetExceeded, match="max_tokens"):
        client.messages.create(model="claude-haiku-5-5", messages=[])


def test_spend_resets_on_a_new_utc_day(tmp_path, monkeypatch):
    import gauge.budget as budget
    cap = SpendCap(1.0, tmp_path / "l.json")
    cap.settle(cap.reserve(0.4), 0.4)
    monkeypatch.setattr(budget, "_today", lambda: "2099-01-01")
    assert cap.spent_today == 0.0 and cap.remaining == 1.0


@pytest.fixture
def fake_live(monkeypatch, tmp_path):
    """The live example app with a fake Anthropic client behind the real cap."""
    holder = {}

    def make(cap_usd):
        live_app._client = None
        fake = FakeMessages()
        monkeypatch.setattr(live_app, "make_client",
                            lambda: wrap_anthropic(NS(messages=fake), cap=SpendCap(cap_usd, tmp_path / "live.json")))
        holder["fake"] = fake
        return fake
    yield make
    live_app._client = None


def test_live_example_runs_under_the_cap(fake_live):
    fake = fake_live(0.01)
    run = run_suite(LIVE)
    assert run.summary.total == 20 and len(fake.calls) == 20
    sent = fake.calls[0]
    assert sent["model"] == "claude-haiku-5-5" and sent["max_tokens"] == 200
    assert sent["output_config"]["format"]["type"] == "json_schema"
    billing = [c for c in run.cases if "billing" in c.tags]
    assert billing and all(c.scores[0].passed for c in billing)     # valid JSON from the structured output
    assert run.summary.cost_usd == pytest.approx(20 * (300 * 0.10 + 12 * 0.50) / 1e6)


def test_cap_stops_the_live_run_and_the_gate_reports_it_as_not_evaluated(fake_live):
    one_call = worst_case_cost("claude-haiku-5-5", {"system": "x" * 400, "messages": [{"role": "user", "content": "x" * 80}]}, 200)
    fake = fake_live(one_call * 3)
    run = run_suite(LIVE)
    stopped = [c for c in run.cases if c.error_kind == "budget"]
    assert stopped and len(fake.calls) + len(stopped) == 20 and len(fake.calls) < 20
    assert all("daily cap" in c.error for c in stopped)
    verdict = compare(run, run.model_copy(update={"cases": [c.model_copy(update={"passed": True, "error": None,
                                                                                   "error_kind": None})
                                                             for c in run.cases]}))
    assert any("spend cap was reached" in r for r in verdict.reasons)
    assert not any(c.error_kind == "budget" for c in verdict.new_failures)


def test_budget_error_kind_in_the_runner(tmp_path):
    (tmp_path / "capped.py").write_text(
        "from gauge import BudgetExceeded\n"
        "def app(q):\n    try:\n        raise BudgetExceeded('daily cap reached')\n"
        "    except BudgetExceeded as exc:\n        raise RuntimeError('wrapped') from exc\n")
    from test_runner_compare import write_suite
    run = run_suite(write_suite(tmp_path, "capped:app"))
    assert {c.error_kind for c in run.cases} == {"budget"}               # found through the exception chain
    assert compare(run, _run(tmp_path, GOOD)).new_failures == []
