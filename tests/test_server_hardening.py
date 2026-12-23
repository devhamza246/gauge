"""Upload validation, read-only tokens, the server baseline, and the daily run's budget and retries."""
import datetime as dt
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gauge import BudgetExceeded, SpendCap
from gauge.models import CaseResult, RunResult, RunSummary
from gauge.store import Store

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
NOW = dt.datetime.now(dt.timezone.utc)


def make_run(passed=1, total=2, **kw):
    kw = {"suite": "s", "branch": "main", "commit": "abc", "started_at": NOW.isoformat(), **kw}
    cases = [CaseResult(case_id=str(i), passed=i < passed) for i in range(total)]
    return RunResult(cases=cases, summary=RunSummary(total=total, passed=passed, failed=total - passed,
                                                     pass_rate=passed / total), **kw)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("GAUGE_DB", f"sqlite:///{tmp_path / 'h.db'}")
    monkeypatch.setenv("GAUGE_TOKEN", "write-secret")
    monkeypatch.delenv("GAUGE_PUBLIC_READ", raising=False)
    monkeypatch.delenv("GAUGE_READ_TOKEN", raising=False)
    import gauge.server.api as api
    api._store = None
    yield TestClient(api.app, raise_server_exceptions=False)
    api._store = None


def post(client, run, token="write-secret"):
    return client.post("/api/runs", json=run.model_dump(mode="json"), headers={"authorization": f"Bearer {token}"})


# ---- uploads -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("bad", [{"started_at": "not-a-date"}, {"suite": "x" * 121}, {"suite": ""}, {"branch": "b" * 201}])
def test_invalid_uploads_are_422_not_500(client, bad):
    assert post(client, make_run(**bad)).status_code == 422


def test_counts_are_taken_from_the_cases_not_the_claimed_summary(client):
    run = make_run(passed=1, total=2)
    run.summary.pass_rate, run.summary.passed, run.summary.total = 7, 99, 99
    run_id = post(client, run).json()["id"]
    got = client.get(f"/api/runs/{run_id}", headers={"authorization": "Bearer write-secret"}).json()["summary"]
    assert (got["total"], got["passed"], got["failed"], got["pass_rate"]) == (2, 1, 1, 0.5)


def test_uploading_the_same_run_twice_stores_it_once(client):
    run = make_run()
    first, second = post(client, run).json()["id"], post(client, run).json()["id"]
    assert first == second
    later = make_run(started_at=(NOW - dt.timedelta(hours=1)).isoformat())
    assert post(client, later).json()["id"] != first


def test_a_future_dated_run_cannot_stay_the_baseline(tmp_path):
    store = Store(f"sqlite:///{tmp_path / 'f.db'}")
    store.save(make_run(started_at="2099-01-01T00:00:00+00:00", commit="future"))
    assert Store.to_result(store.baseline("s")).started_at < "2099"
    store.save(make_run(started_at=None, commit="next"))
    assert store.baseline("s").commit == "next"


def test_a_read_token_can_read_but_not_upload(client, monkeypatch):
    monkeypatch.setenv("GAUGE_READ_TOKEN", "read-secret")
    read = {"authorization": "Bearer read-secret"}
    assert client.get("/api/suites", headers=read).status_code == 200
    assert post(client, make_run(), token="read-secret").status_code == 401
    monkeypatch.setenv("GAUGE_READ_TOKEN", "")
    assert client.get("/api/suites", headers={"authorization": "Bearer "}).status_code == 401


def test_branch_list_covers_branches_older_than_the_page(tmp_path):
    store = Store(f"sqlite:///{tmp_path / 'b.db'}")
    store.save(make_run(branch="old", started_at="2026-01-01T00:00:00+00:00"))
    store.save(make_run(branch=None))
    assert store.branches("s") == ["", "old"]
    assert [r.branch for r in store.list_runs("s", "", limit=5)] == [None]
    assert [r.branch for r in store.list_runs("s", "old", limit=1)] == ["old"]


# ---- the shared allowance ----------------------------------------------------------------------------------

def test_held_back_money_is_only_available_to_the_other_user_of_the_ledger(tmp_path):
    ledger = tmp_path / "l.json"
    visitors, daily = SpendCap(0.01, ledger, hold_back=0.003), SpendCap(0.01, ledger)
    assert visitors.remaining == pytest.approx(0.007) and daily.remaining == pytest.approx(0.01)
    visitors.settle(visitors.reserve(0.007), 0.007)
    with pytest.raises(BudgetExceeded):
        visitors.reserve(0.0001)
    daily.settle(daily.reserve(0.003), 0.003)
    with pytest.raises(BudgetExceeded):
        daily.reserve(0.0001)


def test_visitors_cannot_use_up_the_daily_runs_share(monkeypatch, tmp_path):
    from gauge.server import live
    monkeypatch.setenv("GAUGE_LIVE_DAILY_CAP_USD", "0.01")
    monkeypatch.setenv("GAUGE_LIVE_LEDGER", str(tmp_path / "l.json"))
    assert live.LiveConfig.from_env().cap.remaining == pytest.approx(0.007)


def test_one_ipv6_network_is_one_visitor(tmp_path):
    from gauge.server.live import visitor_id
    cap = SpendCap(0.01, tmp_path / "l.json")
    assert visitor_id(cap, "2001:db8:1:2::1") == visitor_id(cap, "2001:db8:1:2:ffff::9")
    assert visitor_id(cap, "2001:db8:1:2::1") != visitor_id(cap, "2001:db8:1:3::1")
    assert visitor_id(cap, "::ffff:203.0.113.7") == visitor_id(cap, "203.0.113.7")
    assert visitor_id(cap, "session:abc") != visitor_id(cap, "session:abd")


# ---- the daily run -----------------------------------------------------------------------------------------

@pytest.fixture
def daily(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(EXAMPLES / "support_live"))
    sys.modules.pop("run_daily", None)
    import run_daily
    monkeypatch.setenv("GAUGE_LIVE_STATE", str(tmp_path / "state.json"))
    monkeypatch.setenv("GAUGE_SERVER", "http://gauge")
    log = {"runs": 0, "uploads": [], "upload_ok": True, "slept": [], "result": lambda: make_run(passed=2)}

    def run_suite(_):
        log["runs"] += 1
        return log["result"]()

    def push(run, server, token):
        log["uploads"].append(run.message)
        return "id" if log["upload_ok"] else None

    class Stop(Exception):
        pass

    def sleep(seconds):
        log["slept"].append(seconds)
        if len(log["slept"]) >= log.get("stop_after", 1):
            raise Stop

    monkeypatch.setattr(run_daily, "run_suite", run_suite)
    monkeypatch.setattr(run_daily, "_push", push)
    monkeypatch.setattr(run_daily.time, "sleep", sleep)
    log.update(module=run_daily, Stop=Stop, state=lambda: json.loads((tmp_path / "state.json").read_text()))
    return log


def _loop(daily, iterations):
    daily["slept"].clear()
    daily["stop_after"] = iterations
    with pytest.raises(daily["Stop"]):
        daily["module"].loop()


def test_a_failed_upload_is_retried_without_paying_for_the_run_again(daily):
    daily["upload_ok"] = False
    _loop(daily, 1)
    assert daily["runs"] == 1 and daily["slept"][0] <= 3600
    daily["upload_ok"] = True
    _loop(daily, 1)                                             # also survives a restart: the run was saved
    assert daily["runs"] == 1 and len(daily["uploads"]) == 2 and daily["state"]()["outcome"] == "uploaded"
    assert daily["slept"][0] > 60


def test_a_crashed_run_is_retried_a_limited_number_of_times(daily):
    def boom():
        raise RuntimeError("network down")
    daily["result"] = boom
    _loop(daily, 6)
    assert daily["runs"] == daily["module"].MAX_ATTEMPTS
    assert daily["state"]()["outcome"] == "crashed"


def test_a_successful_day_runs_once(daily):
    _loop(daily, 3)
    assert daily["runs"] == 1 and len(daily["uploads"]) == 1


def test_a_run_from_the_old_state_file_counts_as_done(daily, tmp_path):
    (tmp_path / "state.json").write_text(json.dumps({"last_run": NOW.date().isoformat(), "outcome": "uploaded"}))
    _loop(daily, 1)
    assert daily["runs"] == 0
