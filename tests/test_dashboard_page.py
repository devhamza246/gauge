"""The whole dashboard page, run headless against a real database."""
import datetime as dt
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest

import gauge.server
from gauge.models import CaseResult, RunResult, RunSummary
from gauge.server import theme
from gauge.store import Store

PAGE = str(Path(gauge.server.__file__).with_name("dashboard.py"))


def _run(minute_second, reason, cost=0.00097):
    started = dt.datetime(2026, 12, 1, 10, 0, minute_second, tzinfo=dt.timezone.utc).isoformat()
    return RunResult(suite="demo", commit="abcdef1234", branch="main", started_at=started,
                     cases=[CaseResult(case_id="c1", input=reason, passed=False)],
                     summary=RunSummary(total=1, failed=1, cost_usd=cost))


def test_runs_in_the_same_minute_can_both_be_opened(tmp_path, monkeypatch):
    import streamlit as st
    st.cache_resource.clear()
    url = f"sqlite:///{tmp_path / 'd.db'}"
    store = Store(url)
    store.save(_run(1, "first run input"))
    store.save(_run(2, "second run input", cost=0.00098))
    monkeypatch.setenv("GAUGE_DB", url)
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception, at.exception
    picker = next(s for s in at.selectbox if s.label == "Run")
    assert len(picker.options) == 2
    seen = set()
    for index in range(2):
        next(s for s in at.selectbox if s.label == "Run").select_index(index).run()
        page = " ".join(m.value for m in at.markdown)
        seen |= {text for text in ("first run input", "second run input") if text in page}
    assert seen == {"first run input", "second run input"}
    st.cache_resource.clear()


def test_small_cost_changes_are_not_shown_as_zero():
    assert "$0.000010" in theme.money(0.00001) and theme.money(0.0123) == "$0.0123" and theme.money(0) == "$0.0000"
