"""Storage on PostgreSQL, as in production. Set GAUGE_TEST_PG to a throwaway database to run it."""
import os
import uuid

import pytest

from gauge.store import Base, Store

from test_server_hardening import make_run

URL = os.environ.get("GAUGE_TEST_PG")
pytestmark = pytest.mark.skipif(not URL, reason="GAUGE_TEST_PG is not set")


def test_store_on_postgres():
    store, suite = Store(URL), f"pg-{uuid.uuid4().hex[:8]}"
    run = make_run(suite=suite, passed=1, total=2)
    run.cases[0].output = "null byte \x00 and ünïcode"
    run_id = store.save(run)
    assert store.find(run) == run_id and store.find(make_run(suite=suite, commit="other")) is None
    again = Store.to_result(store.baseline(suite))
    assert again.summary.passed == 1 and [c.case_id for c in again.cases] == ["0", "1"]
    store.save(make_run(suite=suite, branch=None, passed=2))
    assert store.branches(suite) == ["", "main"] and suite in store.suites()
    assert len(store.list_runs(suite, "")) == 1 and len(store.list_runs(suite)) == 2


def test_the_schema_is_created_once():
    Store(URL)
    assert set(Base.metadata.tables) == {"runs", "case_results"}
    Store(URL)
