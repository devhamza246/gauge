"""The line homelab reads to warn on Slack when the server's own Claude key stops working."""
import json
import sys

import pytest

anthropic = pytest.importorskip("anthropic")   # the `live` extra
import httpx2 as httpx   # the HTTP client the Anthropic SDK uses
from gauge import SpendCap
from gauge.server import live
from gauge.server.service_status import report, state_of

SERVER_KEY = "sk-ant-SERVER-0123456789abcdefghijkl"
VISITOR_KEY = "sk-ant-VISITOR-9876543210zyxwvutsrqp"
LOW_CREDIT = "Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing."
SPEND_LIMIT = "You have reached your specified API usage limits. You will regain access on 2027-01-01."
ANSWER = {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
          "content": [{"type": "text", "text": '{"category": "billing", "priority": "high"}'}],
          "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 300, "output_tokens": 12}}


@pytest.mark.parametrize("status, message, state", [
    (401, "invalid x-api-key", "key"), (403, "forbidden", "key"), (400, "API key not valid", "key"),
    (402, "", "credit"), (400, LOW_CREDIT, "credit"), (400, SPEND_LIMIT, "credit"),
    (404, "model: claude-old", "model"),
    (400, "max_tokens is too large", None), (429, "rate limit", None), (529, "overloaded", None), (None, "timeout", None)])
def test_state_of_names_only_problems_someone_must_fix(status, message, state):
    assert state_of(status, message) == state


def test_report_writes_one_plain_line_and_nothing_without_a_state(capfd):
    report("claude", None)
    report("claude", "ok")
    err = capfd.readouterr().err                                      # Windows ends the line with \\r\\n
    assert err.endswith("\n") and err.splitlines() == ['HOMELAB_ALERT {"service": "claude", "state": "ok"}']


@pytest.fixture
def api(monkeypatch):
    """The real SDK, so the errors look exactly as they do in production; only the network is replaced."""
    state = {"status": 200, "message": "", "answers": 0, "sent": 0}
    real = anthropic.Anthropic

    def handler(request):
        state["sent"] += 1
        if state["status"] == 200 or state["sent"] <= state["answers"]:
            return httpx.Response(200, json=ANSWER)
        return httpx.Response(state["status"], json={"type": "error", "error": {"type": "x", "message": state["message"]}})

    def factory(**kw):
        return real(**{**kw, "max_retries": 0}, http_client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr(anthropic, "Anthropic", factory)
    return state


@pytest.fixture
def cfg(tmp_path):
    return live.LiveConfig(cap=SpendCap(0.01, tmp_path / "ledger.json"), server_key=SERVER_KEY)


def lines(capfd):
    return [json.loads(line.removeprefix("HOMELAB_ALERT ")) for line in capfd.readouterr().err.splitlines()
            if line.startswith("HOMELAB_ALERT ")]


@pytest.mark.parametrize("status, message, state", [
    (200, "", "ok"), (401, "invalid x-api-key", "key"), (400, LOW_CREDIT, "credit"), (400, SPEND_LIMIT, "credit"),
    (404, "model: claude-haiku-5-5", "model")])
def test_a_shared_run_reports_the_state_of_the_servers_key(cfg, api, capfd, status, message, state):
    api.update(status=status, message=message)
    live.run_live(cfg, "198.51.100.1")
    assert lines(capfd) == [{"service": "claude", "state": state}]


def test_credit_that_runs_out_midway_is_reported_not_hidden_by_earlier_answers(cfg, api, capfd):
    api.update(status=400, message=LOW_CREDIT, answers=5)
    live.run_live(cfg, "198.51.100.1")
    assert lines(capfd) == [{"service": "claude", "state": "credit"}]


@pytest.mark.parametrize("status, message", [(429, "rate limit"), (529, "Overloaded")])
def test_problems_that_pass_by_themselves_are_not_reported(cfg, api, capfd, status, message):
    api.update(status=status, message=message)
    live.run_live(cfg, "198.51.100.1")
    assert lines(capfd) == []


@pytest.mark.parametrize("status", [200, 401])
def test_a_visitors_own_key_is_never_reported(cfg, api, capfd, status):
    api.update(status=status, message="invalid x-api-key")
    live.run_live(cfg, "198.51.100.1", byok_key=VISITOR_KEY)
    assert api["sent"] == 20 and lines(capfd) == []


def test_a_run_stopped_by_our_own_cap_before_any_answer_reports_nothing(tmp_path, api, capfd):
    from gauge.models import CaseResult, RunResult
    run = RunResult(suite="s", cases=[CaseResult(case_id="1", error="BudgetExceeded: cap", error_kind="budget")])
    live.report_claude(run)
    assert lines(capfd) == []


@pytest.mark.parametrize("status, message", [(401, "invalid x-api-key"), (400, LOW_CREDIT)])
def test_a_problem_with_the_shared_key_is_not_blamed_on_the_visitor(cfg, api, status, message):
    api.update(status=status, message=message)
    shared = live.run_live(cfg, "198.51.100.1")
    assert shared.kind == "unavailable" and "your own key" in shared.message
    assert "rejected" not in shared.message and "credit" not in shared.message


def test_a_visitor_still_hears_that_their_own_key_was_refused(cfg, api):
    api.update(status=401, message="invalid x-api-key")
    own = live.run_live(cfg, "198.51.100.1", byok_key=VISITOR_KEY)
    assert own.kind == "bad_key" and "rejected that key" in own.message


@pytest.mark.parametrize("status, message, state", [(200, "", "ok"), (401, "invalid x-api-key", "key")])
def test_the_daily_run_reports_too(api, capfd, tmp_path, monkeypatch, status, message, state):
    monkeypatch.syspath_prepend(str(live.examples_dir() / "support_live"))
    monkeypatch.setenv("GAUGE_LIVE_STATE", str(tmp_path / "state.json"))
    monkeypatch.setenv("GAUGE_LIVE_LEDGER", str(tmp_path / "spend.json"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", SERVER_KEY)
    monkeypatch.delenv("GAUGE_SERVER", raising=False)
    sys.modules.pop("run_daily", None)
    import run_daily
    from support_live import app
    monkeypatch.setattr(app, "_client", None)
    api.update(status=status, message=message)
    run_daily.run_once()
    assert lines(capfd) == [{"service": "claude", "state": state}]
