"""Database upgrades: an existing database gains the new columns, keeps its runs, and matches the models."""
import os
import threading
import uuid

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text

from gauge.cli import main
from gauge.store import Base, Store

from test_fail_closed import good_cfg  # noqa: F401  (fixture)
from test_server_hardening import client, make_run, post  # noqa: F401  (client is a fixture)

PG = os.environ.get("GAUGE_TEST_PG")

# The tables exactly as `create_all` made them before migrations existed.
LEGACY = ["""CREATE TABLE runs (id VARCHAR(36) NOT NULL PRIMARY KEY, suite VARCHAR(120) NOT NULL, "commit" VARCHAR(64),
 branch VARCHAR(200), pr VARCHAR(20), message TEXT, source VARCHAR(40) NOT NULL, created_at {when} NOT NULL,
 total INTEGER NOT NULL, passed INTEGER NOT NULL, pass_rate FLOAT NOT NULL, cost_usd FLOAT NOT NULL,
 judge_cost_usd FLOAT NOT NULL, input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
 latency_p50_ms FLOAT NOT NULL, latency_p95_ms FLOAT NOT NULL, duration_s FLOAT NOT NULL, errors INTEGER NOT NULL,
 thresholds JSON NOT NULL)""",
          """CREATE TABLE case_results (id {serial} PRIMARY KEY, run_id VARCHAR(36) NOT NULL,
 case_id VARCHAR(200) NOT NULL, passed BOOLEAN NOT NULL, score FLOAT NOT NULL, latency_ms FLOAT NOT NULL,
 cost_usd FLOAT NOT NULL, error TEXT, data JSON NOT NULL,
 FOREIGN KEY(run_id) REFERENCES runs (id) ON DELETE CASCADE)""",
          *(f'CREATE INDEX ix_runs_{c} ON runs ("{c}")' for c in ("suite", "commit", "branch", "created_at")),
          *(f"CREATE INDEX ix_case_results_{c} ON case_results ({c})" for c in ("run_id", "case_id")),
          """INSERT INTO runs VALUES ('old-run', 'legacy', 'c0', 'main', NULL, 'm', 'gauge', '2026-12-01 10:00:00', 1, 1, 1.0,
 0.0, 0.0, 0, 0, 0.0, 0.0, 0.0, 0, '{{}}')""",
          """INSERT INTO case_results (run_id, case_id, passed, score, latency_ms, cost_usd, data)
 VALUES ('old-run', 'k', true, 1.0, 0.0, 0.0, '{{"case_id": "k", "passed": true}}')"""]


@pytest.fixture(params=["sqlite", "postgres"])
def url(request, tmp_path):
    if request.param == "sqlite":
        yield f"sqlite:///{tmp_path / 'm.db'}"
        return
    if not PG:
        pytest.skip("GAUGE_TEST_PG is not set")
    name = f"m_{uuid.uuid4().hex[:10]}"
    admin = create_engine(PG.replace("postgresql://", "postgresql+psycopg://", 1), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"CREATE DATABASE {name}"))
    yield PG.rsplit("/", 1)[0] + "/" + name
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
    admin.dispose()


def _legacy(url):
    engine = create_engine(url.replace("postgresql://", "postgresql+psycopg://", 1))
    pg = url.startswith("postgresql")
    with engine.begin() as c:
        for statement in LEGACY:
            c.exec_driver_sql(statement.format(when="TIMESTAMP WITH TIME ZONE" if pg else "DATETIME",
                                                 serial="SERIAL" if pg else "INTEGER NOT NULL"))
    engine.dispose()


def _matches_models(store):
    with store.engine.connect() as c:
        return compare_metadata(MigrationContext.configure(c), Base.metadata) == []


def test_new_database_matches_the_models(url):
    store = Store(url)
    assert _matches_models(store) and "alembic_version" in inspect(store.engine).get_table_names()


def test_existing_database_is_upgraded_and_keeps_its_runs(url):
    _legacy(url)
    store = Store(url)
    assert _matches_models(store)
    old = Store.to_result(store.get("old-run"))
    assert old.cases[0].case_id == "k" and old.environment is None and old.gate is None
    assert store.baseline("legacy").id == "old-run"
    store.save(make_run(suite="legacy"))
    assert len(Store(url).list_runs("legacy")) == 2                      # opening it again changes nothing


def test_a_database_upgraded_by_a_newer_version_still_opens(url):
    store = Store(url)
    run_id = store.save(make_run())
    with store.engine.begin() as c:
        c.execute(text("UPDATE alembic_version SET version_num = '9999'"))
    assert Store(url).get(run_id) is not None                            # an image rolled back after an upgrade


def test_several_services_can_start_at_once(url):
    if url.startswith("sqlite"):
        pytest.skip("SQLite is single-user")
    _legacy(url)
    errors = []

    def start():
        try:
            Store(url).suites()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=start) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []


def test_a_failed_main_run_does_not_become_the_baseline(url):
    store = Store(url)
    good = store.save(make_run(passed=2, gate="passed", commit="good", started_at="2026-12-01T00:00:00+00:00"))
    store.save(make_run(passed=0, gate="failed", commit="bad", started_at="2026-12-02T00:00:00+00:00"))
    assert store.baseline("s").id == good
    accepted = store.save(make_run(passed=1, commit="accepted", started_at="2026-12-03T00:00:00+00:00"))
    assert store.baseline("s").id == accepted                            # `gauge run --server` accepts a new level
    store.save(make_run(suite="only-bad", passed=0, gate="failed"))
    assert store.baseline("only-bad") is not None                        # comparing with something beats no gate


def test_environment_and_gate_survive_the_server(client):  # noqa: F811
    auth = {"authorization": "Bearer write-secret"}
    run_id = post(client, make_run(environment="github-actions", gate="passed")).json()["id"]
    got = client.get(f"/api/runs/{run_id}", headers=auth).json()
    assert got["environment"] == "github-actions" and got["gate"] == "passed"
    bad = make_run().model_dump(mode="json") | {"gate": "maybe"}
    assert client.post("/api/runs", json=bad, headers=auth).status_code == 422


def test_ci_records_its_verdict(good_cfg, tmp_path, monkeypatch):  # noqa: F811
    from gauge import cli
    sent = []
    monkeypatch.setattr(cli, "_push", lambda run, server, token: sent.append(run.gate))
    base = tmp_path / "b.json"
    assert main(["baseline", "-c", str(good_cfg), "--out", str(base)]) == 0
    assert main(["ci", "-c", str(good_cfg), "--baseline", str(base)]) == 0
    base.write_text(base.read_text().replace('"case_id": "a"', '"case_id": "gone"'))
    assert main(["ci", "-c", str(good_cfg), "--baseline", str(base)]) == 1
    assert sent == ["passed", "failed"]
