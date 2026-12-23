"""The dashboard's "run it yourself" feature: shared allowance, bring-your-own-key, limits, key hygiene."""
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

anthropic = pytest.importorskip("anthropic")   # the `live` extra
from gauge import BudgetExceeded, SpendCap
from gauge.server import live

SERVER_KEY = "sk-ant-SERVER-0123456789abcdefghijkl"
VISITOR_KEY = "sk-ant-VISITOR-9876543210zyxwvutsrqp"


class FakeMessages:
    def __init__(self, calls, api_key, error=None):
        self._calls, self.api_key, self.error = calls, api_key, error

    def create(self, **kwargs):
        self._calls.append((self.api_key, kwargs))
        if self.error:
            raise RuntimeError(self.error.format(key=self.api_key))
        return NS(model="claude-haiku-5-5", stop_reason="end_turn",
                  content=[NS(type="text", text='{"category": "billing", "priority": "high"}')],
                  usage=NS(input_tokens=300, output_tokens=12))


@pytest.fixture
def fake_api(monkeypatch):
    state = {"calls": [], "created": [], "error": None}

    def factory(api_key=None, **kw):
        state["created"].append(api_key)
        return NS(messages=FakeMessages(state["calls"], api_key, state["error"]))

    monkeypatch.setattr(anthropic, "Anthropic", factory)
    return state


@pytest.fixture
def cfg(tmp_path):
    return live.LiveConfig(cap=SpendCap(0.01, tmp_path / "ledger.json"), server_key=SERVER_KEY)


def everything(tmp_path, outcome):
    """All the text a leaked key could be hiding in: the ledger, the lock file and the outcome."""
    parts = [outcome.message, repr(outcome.detail), outcome.run.model_dump_json() if outcome.run else ""]
    parts += [p.read_text(encoding="utf-8", errors="replace") for p in tmp_path.iterdir() if p.is_file()]
    return "\n".join(parts)


def test_shared_run_uses_the_server_key_and_the_cap(cfg, fake_api):
    outcome = live.run_live(cfg, "203.0.113.7")
    assert outcome.kind == "ok" and outcome.mode == "shared" and len(fake_api["calls"]) == 20
    assert set(fake_api["created"]) == {SERVER_KEY}
    assert outcome.run.source == "visitor-run" and outcome.run.summary.total == 20
    assert cfg.cap.spent_today == pytest.approx(20 * (300 * 0.10 + 12 * 0.50) / 1e6)


def test_shared_runs_are_limited_per_visitor_per_day(cfg, fake_api):
    for _ in range(cfg.shared_runs_per_visitor):
        assert live.run_live(cfg, "198.51.100.1").ok
    calls = len(fake_api["calls"])
    third = live.run_live(cfg, "198.51.100.1")
    assert third.kind == "limit" and "free live runs" in third.message and len(fake_api["calls"]) == calls
    assert live.run_live(cfg, "198.51.100.2").ok                     # another visitor is unaffected


def test_exhausted_allowance_is_explained_and_sends_nothing(tmp_path, fake_api):
    cfg = live.LiveConfig(cap=SpendCap(0.01, tmp_path / "l.json"), server_key=SERVER_KEY)
    cfg.cap.settle(cfg.cap.reserve(0.0099), 0.0099)                  # the day's money is nearly gone
    outcome = live.run_live(cfg, "198.51.100.1")
    assert outcome.kind == "allowance" and "your own key" in outcome.message and fake_api["calls"] == []


def test_allowance_running_out_midway_gives_a_partial_run(tmp_path, fake_api):
    cfg = live.LiveConfig(cap=SpendCap(0.0008, tmp_path / "l.json"), server_key=SERVER_KEY)
    outcome = live.run_live(cfg, "198.51.100.1")
    assert outcome.kind == "partial" and outcome.ok and 0 < len(fake_api["calls"]) < 20
    assert outcome.detail["not_run"] == 20 - len(fake_api["calls"])
    assert cfg.cap.spent_today <= 0.0008


def test_byok_uses_the_visitors_key_and_never_the_shared_cap(cfg, fake_api, tmp_path):
    outcome = live.run_live(cfg, "198.51.100.1", byok_key=f"  {VISITOR_KEY}  ")
    assert outcome.kind == "ok" and outcome.mode == "byok" and len(fake_api["calls"]) == 20
    assert set(fake_api["created"]) == {VISITOR_KEY}
    assert cfg.cap.spent_today == 0.0 and cfg.cap.remaining == pytest.approx(0.01)
    assert outcome.run.summary.cost_usd > 0
    assert VISITOR_KEY not in everything(tmp_path, outcome)


def test_byok_works_even_when_the_shared_allowance_is_gone_or_off(tmp_path, fake_api):
    cfg = live.LiveConfig(cap=SpendCap(0.01, tmp_path / "l.json"), server_key=None)
    assert live.run_live(cfg, "198.51.100.1").kind == "unavailable"
    assert live.run_live(cfg, "198.51.100.1", byok_key=VISITOR_KEY).ok
    cfg2 = live.LiveConfig(cap=SpendCap(0.01, tmp_path / "l2.json"), server_key=SERVER_KEY)
    cfg2.cap.settle(cfg2.cap.reserve(0.0099), 0.0099)
    assert live.run_live(cfg2, "198.51.100.1").kind == "allowance"
    assert live.run_live(cfg2, "198.51.100.1", byok_key=VISITOR_KEY).ok


@pytest.mark.parametrize("bad", ["hello", "sk-ant-short", "sk-ant-" + "x" * 30 + " y", "sk-ant-" + "x" * 400, "sk-ant-\x00" + "x" * 30])
def test_malformed_keys_are_rejected_before_anything_is_sent(cfg, fake_api, bad):
    outcome = live.run_live(cfg, "198.51.100.1", byok_key=bad)
    assert outcome.kind == "invalid_key" and fake_api["created"] == [] and fake_api["calls"] == []


def test_a_rejected_key_gets_a_friendly_message_and_is_scrubbed(cfg, fake_api, tmp_path):
    fake_api["error"] = "401 authentication_error: invalid x-api-key {key}"
    outcome = live.run_live(cfg, "198.51.100.1", byok_key=VISITOR_KEY)
    assert outcome.kind == "bad_key" and "rejected that key" in outcome.message and outcome.run is None
    assert VISITOR_KEY not in everything(tmp_path, outcome)


def test_errors_that_echo_the_key_are_scrubbed_from_the_run(cfg, fake_api, tmp_path):
    fake_api["error"] = "upstream hiccup for key {key}"
    outcome = live.run_live(cfg, "198.51.100.1", byok_key=VISITOR_KEY)
    assert outcome.kind == "error" and VISITOR_KEY not in everything(tmp_path, outcome)


def test_busy_server_says_so_and_releases_slots(cfg, fake_api, monkeypatch):
    monkeypatch.setattr(live, "_slots", threading.BoundedSemaphore(1))
    assert live._slots.acquire(blocking=False)
    assert live.run_live(cfg, "198.51.100.1").kind == "busy" and fake_api["calls"] == []
    live._slots.release()
    assert live.run_live(cfg, "198.51.100.1").ok
    assert live._slots.acquire(blocking=False)                       # the run released its slot
    live._slots.release()


def test_visitors_are_hashed_with_a_secret_kept_in_the_ledger(tmp_path):
    a, b = SpendCap(0.01, tmp_path / "a.json"), SpendCap(0.01, tmp_path / "b.json")
    ident = live.visitor_id(a, "203.0.113.7")
    assert ident == live.visitor_id(SpendCap(0.01, tmp_path / "a.json"), "203.0.113.7")   # stable across restarts
    assert ident != live.visitor_id(a, "203.0.113.8") and ident != live.visitor_id(b, "203.0.113.7")
    assert "203.0.113.7" not in (tmp_path / "a.json").read_text(encoding="utf-8") and "203" not in ident


def test_the_live_example_is_not_a_gauge_dependency():
    assert live.available()[0]


# ---- the cap, shared between processes ---------------------------------------------------------------------

def test_reservations_in_flight_count_across_instances_and_expire(tmp_path):
    ledger = tmp_path / "l.json"
    a, b = SpendCap(1.0, ledger, inflight_ttl_s=0.2), SpendCap(1.0, ledger, inflight_ttl_s=0.2)
    a.reserve(0.7)
    assert b.remaining == pytest.approx(0.3)
    with pytest.raises(BudgetExceeded):
        b.reserve(0.5)
    time.sleep(0.3)                                                  # the holder crashed: its hold is booked as spent
    assert b.remaining == pytest.approx(0.3) and b.spent_today == pytest.approx(0.7)


def test_concurrent_reservations_never_exceed_the_cap(tmp_path):
    ledger = tmp_path / "l.json"
    wins = []

    def worker():
        cap = SpendCap(1.0, ledger)
        for _ in range(10):
            try:
                cap.settle(cap.reserve(0.1), 0.1)
                wins.append(1)
            except BudgetExceeded:
                pass

    threads = [threading.Thread(target=worker) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(wins) == 10 and SpendCap(1.0, ledger).spent_today == pytest.approx(1.0)


def test_two_processes_share_one_cap(tmp_path):
    ledger = tmp_path / "l.json"
    code = ("import sys; from gauge import SpendCap, BudgetExceeded\n"
            "cap = SpendCap(1.0, sys.argv[1]); n = 0\n"
            "for _ in range(10):\n"
            "    try: cap.settle(cap.reserve(0.1), 0.1); n += 1\n"
            "    except BudgetExceeded: pass\n"
            "print(n)\n")
    procs = [subprocess.Popen([sys.executable, "-c", code, str(ledger)], stdout=subprocess.PIPE, text=True)
             for _ in range(4)]
    wins = sum(int(p.communicate(timeout=60)[0]) for p in procs)
    assert wins == 10 and SpendCap(1.0, ledger).spent_today == pytest.approx(1.0)


def test_claim_counts_uses_per_day(tmp_path):
    cap = SpendCap(1.0, tmp_path / "l.json")
    assert [cap.claim("k", 2) for _ in range(3)] == [1, 2, None] and cap.uses("k") == 2


# ---- the Streamlit panel -----------------------------------------------------------------------------------

def _panel():
    from gauge.server.live_ui import live_section
    live_section("support-bot-live")


def test_panel_runs_with_a_pasted_key_and_leaves_no_trace(cfg, fake_api, tmp_path, monkeypatch):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest
    from gauge.server import live_ui
    monkeypatch.setattr(live_ui, "_config", lambda: cfg)

    at = AppTest.from_function(_panel, default_timeout=60).run()
    assert not at.exception and at.text_input[0].proto.type == 1      # type=password
    assert "Free: 2 runs per visitor" in at.caption[0].value and at.button[0].label == "Run the 20 cases live"

    at.text_input[0].set_value(VISITOR_KEY)
    at.button[0].click().run()
    assert not at.exception, at.exception
    assert len(fake_api["calls"]) == 20 and set(fake_api["created"]) == {VISITOR_KEY}
    assert any("your key" in c.value for c in at.caption)
    labels = [m.label for m in at.metric]
    assert "Pass rate" in labels and "Cost of this run" in labels

    leaked = [k for k, v in at.session_state.items() if VISITOR_KEY in repr(v)]
    assert leaked == [] and at.session_state["live_key"] == ""
    assert VISITOR_KEY not in everything(tmp_path, live.Outcome("ok"))


def test_panel_shared_run_and_limit_messages(cfg, fake_api, monkeypatch):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest
    from gauge.server import live_ui
    monkeypatch.setattr(live_ui, "_config", lambda: cfg)
    at = AppTest.from_function(_panel, default_timeout=60).run()
    for _ in range(cfg.shared_runs_per_visitor):
        at.button[0].click().run()
        assert not at.exception and any("shared allowance" in c.value for c in at.caption)
    at.button[0].click().run()
    assert any("free live runs" in e.value for e in at.error)


def test_panel_only_appears_on_the_live_suite(cfg, monkeypatch):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest
    from gauge.server import live_ui
    monkeypatch.setattr(live_ui, "_config", lambda: cfg)

    def other():
        from gauge.server.live_ui import live_section
        live_section("askbase-benchmark")

    at = AppTest.from_function(other).run()
    assert not at.exception and len(at.button) == 0 and len(at.text_input) == 0
