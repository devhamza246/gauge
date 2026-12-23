"""Regression-gate behaviour: missing cases, unscored cases, timeouts, cost from zero, latency noise."""
import time
from pathlib import Path

import yaml

from gauge import run_suite
from gauge.compare import compare, render_markdown, report_marker
from gauge.models import Thresholds

from test_runner_compare import GOOD, _run, write_suite


def test_deleting_baseline_cases_fails_the_gate(tmp_path):
    base = _run(tmp_path, GOOD)
    cur = base.model_copy(deep=True)
    cur.cases = [c for c in cur.cases if c.case_id != "c"]
    verdict = compare(cur, base)
    assert not verdict.passed and verdict.missing == ["c"]
    assert any("missing from this run" in r for r in verdict.reasons)
    assert compare(cur, base, Thresholds(max_missing_cases=1)).passed


def test_deleting_failing_cases_cannot_raise_the_pass_rate_past_the_gate(tmp_path):
    base = _run(tmp_path, {**GOOD, "3+3": "7"})          # b fails on the baseline
    cur = base.model_copy(deep=True)
    cur.cases = [c for c in cur.cases if c.passed]       # the PR "fixes" it by deleting b
    assert not compare(cur, base).passed


def _judge_suite(tmp_path: Path, app: str) -> Path:
    cfg = write_suite(tmp_path, app, scorers="[{type: llm_judge, rubric: 'is correct'}]")
    cfg.write_text(cfg.read_text() + "judge: {provider: anthropic, mode: replay, cassette: empty.jsonl}\n")
    return cfg


def test_judge_cassette_miss_is_a_setup_problem_not_a_regression(tmp_path):
    base = _run(tmp_path, GOOD)
    (tmp_path / "echo_app.py").write_text("def app(q):\n    return 'new output ' + q\n")
    cur = run_suite(_judge_suite(tmp_path, "echo_app:app"))
    assert all(c.error_kind == "scorer" for c in cur.cases)

    verdict = compare(cur, base)
    assert not verdict.passed                              # quality is unknown, so the gate still fails
    assert verdict.new_failures == [] and len(verdict.unscored) == 3
    assert any("could not be scored" in r and "re-record" in r for r in verdict.reasons)
    assert not any("pass rate fell" in r for r in verdict.reasons)

    md = render_markdown(cur, verdict)
    assert "Cases that could not be evaluated" in md and "no recorded judge response" in md
    assert "Cases that passed on the baseline and now fail" not in md


def test_partly_unscored_run_compares_pass_rate_on_scored_cases(tmp_path):
    base = _run(tmp_path, GOOD)
    (tmp_path / "half.py").write_text(
        "from gauge.judge import JudgeError\nfrom gauge.models import ScoreResult\n"
        "def score(case, output, ctx):\n"
        "    if case.id == 'c':\n        raise JudgeError('judge reply was malformed')\n"
        "    return ScoreResult(name='half', passed=True)\n")
    (tmp_path / "id_app.py").write_text("def app(q):\n    return q\n")
    cur = run_suite(write_suite(tmp_path, "id_app:app", scorers="[{type: python, path: 'half:score'}]"))
    verdict = compare(cur, base)
    assert [c.case_id for c in verdict.unscored] == ["c"] and verdict.new_failures == []
    assert len(verdict.reasons) == 1 and "could not be scored" in verdict.reasons[0]
    assert "re-record" not in verdict.reasons[0]           # not a cassette miss: no misleading hint


def test_app_errors_are_kind_app(tmp_path):
    (tmp_path / "boom2.py").write_text("def app(q):\n    raise RuntimeError('kaput')\n")
    run = run_suite(write_suite(tmp_path, "boom2:app"))
    assert {c.error_kind for c in run.cases} == {"app"}
    base = _run(tmp_path, GOOD)
    verdict = compare(run, base)
    assert len(verdict.new_failures) == 3 and verdict.unscored == []


def test_timeout_s_fails_a_hung_case_without_stalling_the_run(tmp_path):
    (tmp_path / "slow.py").write_text(
        "import time\ndef app(q):\n    if q == '3+3':\n        time.sleep(30)\n    return {'2+2': '4', 'capital of France': 'paris'}[q]\n")
    cfg = write_suite(tmp_path, "slow:app")
    cfg.write_text(cfg.read_text() + "timeout_s: 0.3\n")
    t0 = time.perf_counter()
    run = run_suite(cfg)
    assert time.perf_counter() - t0 < 5
    slow = next(c for c in run.cases if c.case_id == "b")
    assert not slow.passed and slow.error_kind == "app" and "did not return within 0.3s" in slow.error
    assert run.summary.passed == 2


def test_timeout_keeps_tracing_and_app_exceptions(tmp_path):
    (tmp_path / "traced.py").write_text(
        "from gauge import observe\n"
        "@observe(model='claude-haiku-5-5')\n"
        "def llm(q):\n    return 'paris', {'input_tokens': 7, 'output_tokens': 3}\n"
        "def app(q):\n    if q == '2+2':\n        raise ValueError('bad input')\n    return llm(q)[0]\n")
    cfg = write_suite(tmp_path, "traced:app")
    cfg.write_text(cfg.read_text() + "timeout_s: 5\n")
    run = run_suite(cfg)
    by_id = {c.case_id: c for c in run.cases}
    assert by_id["c"].passed and by_id["c"].input_tokens == 7       # calls made in the timed thread are captured
    assert by_id["a"].error.startswith("ValueError: bad input")


def test_case_cost_counts_app_calls_only(tmp_path):
    (tmp_path / "costly.py").write_text(
        "from gauge import observe\nfrom gauge.models import ScoreResult\nfrom gauge.tracing import record_call\n"
        "@observe(model='claude-haiku-5-5')\n"
        "def app(q):\n    return 'x', {'input_tokens': 1000, 'output_tokens': 10}\n"
        "def score(case, output, ctx):\n"
        "    record_call(model='claude-haiku-5-5', input_tokens=100_000, purpose='judge')\n"
        "    return ScoreResult(name='s', passed=True)\n")
    run = run_suite(write_suite(tmp_path, "costly:app", scorers="[{type: python, path: 'costly:score'}]"))
    assert abs(run.cases[0].cost_usd - 0.000105) < 1e-12             # 1000 in at $0.10/1M + 10 out at $0.50/1M
    assert abs(run.summary.judge_cost_usd - 0.03) < 1e-9             # 3 cases x 100k judge tokens


def test_cost_rising_from_zero_fails(tmp_path):
    base = _run(tmp_path, GOOD)
    assert base.summary.cost_usd == 0
    cur = base.model_copy(deep=True)
    cur.summary.cost_usd = 0.02
    verdict = compare(cur, base)
    assert not verdict.passed and any("from $0" in r for r in verdict.reasons)
    assert compare(base.model_copy(deep=True), base).passed           # still $0: fine


def test_latency_needs_an_absolute_rise_too(tmp_path):
    base = _run(tmp_path, GOOD)
    base.summary.latency_p95_ms = 10.0
    cur = base.model_copy(deep=True)
    cur.summary.latency_p95_ms = 40.0                                 # +300% but only 30 ms: noise
    assert compare(cur, base).passed
    cur.summary.latency_p95_ms = 400.0
    assert any("latency" in r for r in compare(cur, base).reasons)
    assert compare(cur, base, Thresholds(min_latency_increase_ms=1000)).passed


def test_latency_is_not_compared_across_environments(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)   # this test also runs on GitHub Actions
    base = _run(tmp_path, GOOD)
    assert base.environment == "local"
    base.summary.latency_p95_ms = 100.0
    cur = base.model_copy(deep=True)
    cur.environment = "github-actions"
    cur.summary.latency_p95_ms = 5000.0
    verdict = compare(cur, base)
    assert verdict.passed and any("latency not compared" in n for n in verdict.notes)
    assert "latency not compared" in render_markdown(cur, verdict)
    base.environment = None                                           # unknown: compared as before
    assert not compare(cur, base).passed


def test_environment_is_recorded_from_github_actions(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert _run(tmp_path, GOOD).environment == "github-actions"


def test_report_starts_with_a_per_suite_marker(tmp_path):
    run = _run(tmp_path, GOOD)
    md = render_markdown(run, compare(run, run))
    assert md.splitlines()[0] == report_marker("t") == "<!-- gauge-report:t -->"
    assert report_marker("evil -->suite") == "<!-- gauge-report:evil suite -->"


def test_action_updates_only_its_own_comment():
    action = yaml.safe_load((Path(__file__).resolve().parents[1] / "action.yml").read_text(encoding="utf-8"))
    steps = {s.get("name"): s for s in action["runs"]["steps"]}
    script = steps["Comment on the pull request"]["run"]
    assert "--edit-last" not in script
    assert 'marker="$(head -n 1 "$report")"' in script and "-X PATCH" in script
    # inputs reach shell scripts through env vars, never pasted into the script text
    for step in action["runs"]["steps"]:
        assert "${{ inputs." not in step.get("run", "")
