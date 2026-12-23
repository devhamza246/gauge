"""Ingest and query API. Writes need GAUGE_TOKEN. Reads need it too, or the optional read-only GAUGE_READ_TOKEN,
unless GAUGE_PUBLIC_READ=1: stored runs contain full prompts and outputs, which may include customer data, so
they are private by default."""
from __future__ import annotations

import hmac
import os

from fastapi import Depends, FastAPI, Header, HTTPException

from ..models import RunResult
from ..store import CaseRow, RunRow, Store, run_time

app = FastAPI(title="Gauge", version="0.1.0")
_store: Store | None = None


def store() -> Store:
    global _store
    if _store is None:
        _store = Store(os.environ.get("GAUGE_DB", "sqlite:///gauge.db"))
    return _store


def _token_ok(authorization: str | None, variable: str = "GAUGE_TOKEN") -> bool:
    expected = os.environ.get(variable, "")
    if not expected or not authorization or not authorization.lower().startswith("bearer "):
        return False
    return hmac.compare_digest(authorization[7:].strip(), expected)


def require_write(authorization: str | None = Header(default=None)) -> None:
    if not _token_ok(authorization):
        raise HTTPException(status_code=401, detail="a valid bearer token is required to upload runs")


def require_read(authorization: str | None = Header(default=None)) -> None:
    if os.environ.get("GAUGE_PUBLIC_READ", "0") == "1":
        return
    if not _token_ok(authorization) and not _token_ok(authorization, "GAUGE_READ_TOKEN"):
        raise HTTPException(status_code=401, detail="a valid bearer token is required")


def _summary(row: RunRow) -> dict:
    return {
        "id": row.id, "suite": row.suite, "commit": row.commit, "branch": row.branch, "pr": row.pr,
        "message": row.message, "source": row.source, "created_at": row.created_at.isoformat(),
        "total": row.total, "passed": row.passed, "pass_rate": row.pass_rate, "cost_usd": row.cost_usd,
        "judge_cost_usd": row.judge_cost_usd, "latency_p50_ms": row.latency_p50_ms,
        "latency_p95_ms": row.latency_p95_ms, "duration_s": row.duration_s,
        "environment": row.environment, "gate": row.gate,
    }


@app.get("/healthz")
def healthz() -> dict:
    store().suites()  # touches the database
    return {"status": "ok"}


def _check_upload(run: RunResult) -> None:
    """Reject what the database would refuse or the baseline logic could not read."""
    def reject(detail: str) -> None:
        raise HTTPException(status_code=422, detail=detail)

    if not run.cases:
        reject("a run needs at least one case")
    if not run.suite.strip():
        reject("a run needs a suite name")
    for name in ("suite", "commit", "branch", "pr", "source", "environment"):
        limit = RunRow.__table__.c[name].type.length
        if len(getattr(run, name) or "") > limit:
            reject(f"`{name}` is longer than {limit} characters")
    longest = CaseRow.__table__.c.case_id.type.length
    if any(len(c.case_id) > longest for c in run.cases):
        reject(f"a case id is longer than {longest} characters")
    try:
        run_time(run.started_at)
    except ValueError:
        reject("`started_at` is not an ISO 8601 date")


@app.post("/api/runs", dependencies=[Depends(require_write)])
def upload(run: RunResult) -> dict:
    _check_upload(run)
    s = run.summary  # the counts decide what the gate sees, so take them from the cases, not from the claim
    s.total, s.passed = len(run.cases), sum(c.passed for c in run.cases)
    s.failed, s.pass_rate = s.total - s.passed, s.passed / s.total
    return {"id": store().find(run) or store().save(run)}


@app.get("/api/suites", dependencies=[Depends(require_read)])
def suites() -> list[str]:
    return store().suites()


@app.get("/api/runs", dependencies=[Depends(require_read)])
def runs(suite: str | None = None, branch: str | None = None, limit: int = 100) -> list[dict]:
    return [_summary(r) for r in store().list_runs(suite, branch or None, min(max(limit, 1), 500))]


@app.get("/api/runs/{run_id}", dependencies=[Depends(require_read)])
def run_detail(run_id: str) -> dict:
    row = store().get(run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="run not found")
    return Store.to_result(row).model_dump(mode="json")


@app.get("/api/baseline", dependencies=[Depends(require_read)])
def baseline(suite: str, branch: str = "main") -> dict:
    row = store().baseline(suite, branch)
    if row is None:
        raise HTTPException(status_code=404, detail="no baseline run for this suite and branch")
    return Store.to_result(row).model_dump(mode="json")
