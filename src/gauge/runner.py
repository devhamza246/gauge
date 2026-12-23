"""Run a suite: execute the app on every case in parallel, trace its LLM calls, score the output."""
from __future__ import annotations

import asyncio
import contextvars
import importlib
import inspect
import json
import math
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .budget import BudgetExceeded
from .dataset import load_cases, load_suite
from .judge import Judge
from .models import Case, CaseResult, RunResult, RunSummary, ScoreResult, ScorerSpec, Suite
from .pricing import set_pricing
from .scorers import ScoreContext, get_scorer, validate_spec
from .tracing import cancel_scope, capture


@dataclass
class AppOutput:
    """Return this from your app when scorers need more than the answer text (e.g. retrieved RAG passages)."""
    output: Any
    context: list[str] | None = None  # None: not reported; []: the app looked and found nothing


def load_app(path: str) -> Callable[[Any], Any]:
    module_name, _, attr = path.partition(":")
    if not attr:
        raise ValueError(f"`app` must be 'module:function', got {path!r}")
    return getattr(importlib.import_module(module_name), attr)


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(0, min(len(ordered) - 1, math.ceil(pct / 100 * len(ordered)) - 1))
    return ordered[rank]


def environment() -> str:
    return "github-actions" if os.environ.get("GITHUB_ACTIONS") == "true" else "local"


def git_info() -> dict[str, str | None]:
    def run(*args: str) -> str | None:
        try:
            out = subprocess.run(["git", *args], capture_output=True, text=True, timeout=10)
            return out.stdout.strip() or None if out.returncode == 0 else None
        except Exception:
            return None
    pr = None
    ref = os.environ.get("GITHUB_REF", "")
    if ref.startswith("refs/pull/"):
        pr = ref.split("/")[2]
    # On a pull request GITHUB_SHA is a temporary merge commit; the branch's own commit is in the event.
    pull: dict[str, Any] = {}
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        pull = event.get("pull_request") or {}
    except (KeyError, OSError, ValueError, AttributeError):
        pass
    return {
        "commit": (pull.get("head") or {}).get("sha") or os.environ.get("GITHUB_SHA") or run("rev-parse", "HEAD"),
        "branch": os.environ.get("GITHUB_HEAD_REF") or os.environ.get("GITHUB_REF_NAME") or run("rev-parse", "--abbrev-ref", "HEAD"),
        "message": pull.get("title") or run("log", "-1", "--pretty=%s"),
        "pr": pr,
    }


def _score_case(case: Case, output: Any, suite_scorers: list[ScorerSpec], judge: Judge | None,
                retrieved: list[str] | None) -> list[ScoreResult]:
    results: list[ScoreResult] = []
    for spec in case.scorers or suite_scorers:
        ctx = ScoreContext(spec=spec, judge=judge, retrieved=retrieved)
        results.append(get_scorer(spec)(case, output, ctx))
    return results


def _caused_by(exc: BaseException, kind: type) -> bool:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, kind):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


class AppTimeout(TimeoutError):
    pass


_loop: asyncio.AbstractEventLoop | None = None
_loop_lock = threading.Lock()


def _event_loop() -> asyncio.AbstractEventLoop:
    """One background loop for every async app call, so an app's async client is never used from two loops."""
    global _loop
    with _loop_lock:
        if _loop is None:
            _loop = asyncio.new_event_loop()
            threading.Thread(target=_loop.run_forever, name="gauge-async", daemon=True).start()
        return _loop


async def _finish(awaitable: Any) -> Any:
    return await awaitable


def _invoke(app: Callable[[Any], Any], value: Any, box: dict[str, Any]) -> Any:
    result = app(value)
    if inspect.isawaitable(result):  # an `async def` app
        box["future"] = asyncio.run_coroutine_threadsafe(_finish(result), _event_loop())
        return box["future"].result()
    return result


def _call_app(app: Callable[[Any], Any], value: Any, timeout_s: float) -> Any:
    """Call the app with a time limit. An async app is cancelled when it runs out of time. Python cannot
    kill a thread, so a hung sync app is left in a daemon thread (it cannot keep the process alive), but wrapped
    clients refuse to send any further call for it."""
    box: dict[str, Any] = {}
    if not timeout_s or timeout_s <= 0:
        return _invoke(app, value, box)
    cancelled = threading.Event()
    with cancel_scope(cancelled):
        ctx = contextvars.copy_context()  # so LLM calls made by the app are still captured for this case

    def target() -> None:
        try:
            box["value"] = ctx.run(_invoke, app, value, box)
        except BaseException as exc:  # re-raised in the caller's thread
            box["error"] = exc

    worker = threading.Thread(target=target, name="gauge-app", daemon=True)
    worker.start()
    worker.join(timeout_s)
    if worker.is_alive():
        cancelled.set()
        if "future" in box:
            box["future"].cancel()
        raise AppTimeout(f"the app did not return within {timeout_s:g}s (timeout_s in gauge.yml)")
    if "error" in box:
        raise box["error"]
    return box["value"]


def run_case(case: Case, app: Callable[[Any], Any], suite: Suite, judge: Judge | None) -> CaseResult:
    result = CaseResult(case_id=case.id, tags=case.tags, input=case.input, expected=case.expected)
    start = time.perf_counter()
    with capture() as calls:
        try:
            raw = _call_app(app, case.input, suite.timeout_s)
        except Exception as exc:  # the app failed or timed out: a failed case, never a crashed run
            result.latency_ms = (time.perf_counter() - start) * 1000
            result.error = f"{type(exc).__name__}: {exc}"[:500]
            # A spend cap that stopped the call is not a quality result: the case was not evaluated.
            result.error_kind = "budget" if _caused_by(exc, BudgetExceeded) else "app"
        else:
            result.latency_ms = (time.perf_counter() - start) * 1000
            retrieved = None
            if isinstance(raw, AppOutput):
                retrieved, raw = raw.context, raw.output
            result.output = raw
            try:
                result.scores = _score_case(case, raw, suite.scorers, judge, retrieved)
            except Exception as exc:  # could not score (e.g. no recorded judge reply): a setup problem
                result.error = f"{type(exc).__name__}: {exc}"[:500]
                result.error_kind = "scorer"
        result.calls = list(calls)
    app_calls = [c for c in result.calls if c.purpose == "app"]
    result.cost_usd = sum(c.cost_usd for c in app_calls)
    result.input_tokens = sum(c.input_tokens for c in app_calls)
    result.output_tokens = sum(c.output_tokens for c in app_calls)
    required = [s for s in result.scores if s.required]
    result.passed = result.error is None and bool(result.scores) and all(s.passed for s in required)
    result.score = (sum(s.score for s in result.scores) / len(result.scores)) if result.scores else 0.0
    return result


def summarize(results: list[CaseResult], duration_s: float) -> RunSummary:
    latencies = [r.latency_ms for r in results]
    passed = sum(1 for r in results if r.passed)
    judge_cost = sum(c.cost_usd for r in results for c in r.calls if c.purpose == "judge")
    return RunSummary(
        total=len(results), passed=passed, failed=len(results) - passed,
        errors=sum(1 for r in results if r.error), pass_rate=(passed / len(results)) if results else 0.0,
        cost_usd=sum(r.cost_usd for r in results), judge_cost_usd=judge_cost,
        input_tokens=sum(r.input_tokens for r in results), output_tokens=sum(r.output_tokens for r in results),
        latency_p50_ms=percentile(latencies, 50), latency_p95_ms=percentile(latencies, 95), duration_s=duration_s)


def run_suite(config_path: str | Path, *, only_tags: list[str] | None = None, limit: int | None = None,
              judge_mode: str | None = None) -> RunResult:
    config_path = Path(config_path).resolve()
    base = config_path.parent
    suite = load_suite(config_path)
    set_pricing(suite.pricing)
    cases = load_cases(base / suite.dataset)
    if only_tags:
        cases = [c for c in cases if set(only_tags) & set(c.tags)]
    if limit:
        cases = cases[:limit]
    # Make the app importable relative to the suite file, like pytest's rootdir.
    for entry in (str(base), str(base.parent)):
        if entry not in sys.path:
            sys.path.insert(0, entry)
    app = load_app(suite.app)
    for spec in [*suite.scorers, *(s for c in cases for s in c.scorers or [])]:
        validate_spec(spec)
    judge_cfg = dict(suite.judge)
    if judge_mode:
        judge_cfg["mode"] = judge_mode
    judge = Judge.from_config(judge_cfg, base) if judge_cfg else None

    started = datetime.now(timezone.utc)
    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=max(1, suite.concurrency)) as pool:
        futures = [pool.submit(contextvars.copy_context().run, run_case, c, app, suite, judge) for c in cases]
        results = [f.result() for f in futures]
    duration = time.perf_counter() - t0
    info = git_info()
    return RunResult(
        suite=suite.name, commit=info["commit"], branch=info["branch"], pr=info["pr"], message=info["message"],
        started_at=started.isoformat(), environment=environment(), summary=summarize(results, duration),
        thresholds=suite.thresholds, cases=results)
