"""The gate must never go green because something was misconfigured, missing or crashed."""
import json

import httpx
import pytest

from gauge import run_suite
from gauge.cli import main
from gauge.compare import compare, render_markdown
from gauge.dataset import DatasetError
from gauge.judge import JudgeError
from gauge.models import Case, CaseResult, RunResult, RunSummary, ScorerSpec

from test_runner_compare import GOOD, _run, write_suite
from test_scorers import fake_judge, score


@pytest.fixture
def good_cfg(tmp_path):
    name = "good_app_" + tmp_path.name.replace("-", "_")
    (tmp_path / f"{name}.py").write_text(f"def app(q):\n    return {GOOD!r}[q]\n")
    return write_suite(tmp_path, f"{name}:app")


@pytest.fixture
def crash_cfg(tmp_path):
    name = "crash_app_" + tmp_path.name.replace("-", "_")
    (tmp_path / f"{name}.py").write_text("def app(q):\n    raise RuntimeError('down')\n")
    return write_suite(tmp_path, f"{name}:app")


# ---- baselines ---------------------------------------------------------------------------------------------

def test_ci_with_a_named_but_missing_baseline_is_a_setup_error(good_cfg, tmp_path, capsys):
    typo = str(tmp_path / "typo.json")
    assert main(["ci", "-c", str(good_cfg), "--baseline", typo]) == 2
    assert "typo.json" in capsys.readouterr().err
    assert main(["ci", "-c", str(good_cfg), "--baseline", typo, "--allow-missing-baseline"]) == 0


def test_ci_first_run_without_the_default_baseline_still_works(good_cfg, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["ci", "-c", str(good_cfg)]) == 0
    assert main(["ci", "-c", str(good_cfg), "--baseline", "gauge-baseline.json"]) == 0   # what the Action passes


def test_compare_command_with_a_missing_baseline_is_a_setup_error(tmp_path):
    results = tmp_path / "r.json"
    results.write_text(_run(tmp_path, GOOD).model_dump_json())
    assert main(["compare", "--results", str(results), "--baseline", str(tmp_path / "nope.json")]) == 2
    assert main(["compare", "--results", str(results)]) == 0


def test_a_run_where_every_case_crashed_never_passes(crash_cfg, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["ci", "-c", str(crash_cfg)]) == 1
    run = run_suite(crash_cfg)
    assert any("every case crashed" in r for r in compare(run, run).reasons)


def test_baseline_refuses_a_run_with_errors(crash_cfg, tmp_path, capsys):
    out = tmp_path / "b.json"
    assert main(["baseline", "-c", str(crash_cfg), "--out", str(out)]) == 2
    assert not out.exists() and "3 case(s)" in capsys.readouterr().err
    assert main(["baseline", "-c", str(crash_cfg), "--out", str(out), "--allow-errors"]) == 0 and out.exists()


# ---- server problems are not regressions -------------------------------------------------------------------

def test_unreachable_server_does_not_fail_a_passing_gate(good_cfg, tmp_path, capsys):
    base = tmp_path / "b.json"
    assert main(["baseline", "-c", str(good_cfg), "--out", str(base)]) == 0
    assert main(["ci", "-c", str(good_cfg), "--baseline", str(base), "--server", "http://127.0.0.1:9"]) == 0
    assert "could not upload" in capsys.readouterr().err


def test_baseline_fetch_failure_is_exit_2(good_cfg, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["ci", "-c", str(good_cfg), "--server", "http://127.0.0.1:9"]) == 2
    assert "could not fetch the baseline" in capsys.readouterr().err
    monkeypatch.setattr(httpx, "get", lambda url, **kw: httpx.Response(401, request=httpx.Request("GET", url)))
    assert main(["ci", "-c", str(good_cfg), "--server", "http://x"]) == 2


# ---- config typos ------------------------------------------------------------------------------------------

def test_unknown_threshold_is_rejected_with_a_hint(good_cfg):
    good_cfg.write_text(good_cfg.read_text() + "thresholds: {min_pass_rat: 0.9}\n")
    with pytest.raises(DatasetError, match="min_pass_rat.*min_pass_rate"):
        run_suite(good_cfg)


def test_misspelled_section_is_rejected_but_unrelated_keys_only_warn(good_cfg, capsys):
    text = good_cfg.read_text()
    good_cfg.write_text(text + "treshold: {min_pass_rate: 0.9}\n")
    with pytest.raises(DatasetError, match="treshold.*thresholds"):
        run_suite(good_cfg)
    good_cfg.write_text(text + "owner: support team\n")
    assert run_suite(good_cfg).summary.passed == 3
    assert "owner" in capsys.readouterr().err


@pytest.mark.parametrize("scorer,message", [
    ("{type: contains, value: [x]}", "value"),
    ("{type: field_match, treshold: 0.5}", "treshold"),
    ("{type: exact_macth}", "exact_macth"),
    ("{type: not_contains}", "values"),
])
def test_bad_scorer_config_stops_the_run_before_any_call(good_cfg, scorer, message):
    good_cfg.write_text(good_cfg.read_text().replace("[{type: exact_match}]", f"[{scorer}]"))
    with pytest.raises(ValueError, match=message):
        run_suite(good_cfg)


def test_python_scorers_keep_free_form_parameters(tmp_path):
    (tmp_path / "free_scorer.py").write_text(
        "from gauge.models import ScoreResult\ndef s(case, out, ctx):\n"
        "    return ScoreResult(name='s', passed=ctx.params['anything'] == 1)\ndef app(q):\n    return q\n")
    cfg = write_suite(tmp_path, "free_scorer:app", scorers="[{type: python, path: 'free_scorer:s', anything: 1}]")
    assert run_suite(cfg).summary.passed == 3


def test_field_match_refuses_a_field_the_case_has_no_label_for():
    case = Case(id="a", input="x", expected={"category": "billing"})
    with pytest.raises(ValueError, match="categroy"):
        score({"type": "field_match", "fields": ["categroy"]}, case, {"category": "WRONG"})


def test_contains_treats_a_plain_string_as_one_value():
    case = Case(id="a", input="x")
    assert not score({"type": "contains", "values": "refund"}, case, "nerf dud").passed
    assert score({"type": "contains", "values": "refund"}, case, "a Refund").passed
    assert score({"type": "not_contains", "values": "bad"}, case, "a b d").passed


# ---- judge replies -----------------------------------------------------------------------------------------

def test_judge_booleans_sent_as_text_are_read_as_booleans():
    case = Case(id="a", input="q", rubric="r", context=["doc"])
    assert not score({"type": "llm_judge"}, case, "o", judge=fake_judge('{"pass": "false", "score": 1}')).passed
    assert score({"type": "llm_judge"}, case, "o", judge=fake_judge('{"pass": "True", "score": 1}')).passed
    claims = json.dumps({"claims": [{"claim": "x", "supported": "false"}]})
    assert score({"type": "rag_faithfulness"}, case, "o", judge=fake_judge(claims)).score == 0


@pytest.mark.parametrize("reply", ['{"pass": "maybe"}', '{"pass": true, "score": 9}', '{"pass": true, "score": NaN}'])
def test_malformed_judge_verdicts_are_errors_not_passes(reply):
    with pytest.raises(JudgeError):
        score({"type": "llm_judge"}, Case(id="a", input="q", rubric="r"), "o", judge=fake_judge(reply))


def test_empty_retrieval_is_not_judged_against_the_reference_context(tmp_path):
    case = Case(id="a", input="q", context=["GOLD"])
    ok = fake_judge('{"claims": [{"claim": "x", "supported": true}]}')
    r = score({"type": "rag_faithfulness"}, case, "ans", judge=ok, retrieved=[])
    assert not r.passed and "retrieved nothing" in r.reason
    assert score({"type": "rag_faithfulness"}, case, "ans", judge=ok, retrieved=None).passed
    from gauge import AppOutput
    assert AppOutput("answer").context is None                   # not reported is different from empty


def test_judge_retries_rate_limits(monkeypatch):
    from gauge import judge
    replies = [httpx.Response(429, headers={"retry-after": "1"}), httpx.Response(529),
               httpx.Response(200, json={"content": [{"text": "hi"}], "usage": {}})]
    waits = []
    monkeypatch.setattr(judge.httpx, "post", lambda *a, **k: replies.pop(0))
    monkeypatch.setattr(judge.time, "sleep", waits.append)
    assert judge.anthropic_provider("k")("m", "s", "u").text == "hi"
    assert len(waits) == 2 and waits[0] == 1
    replies[:] = [httpx.Response(500)] * 10
    with pytest.raises(JudgeError, match="500"):
        judge.anthropic_provider("k")("m", "s", "u")


# ---- comparison and report ---------------------------------------------------------------------------------

def _costed(n, total):
    cases = [CaseResult(case_id=str(i), passed=True, cost_usd=total / n) for i in range(n)]
    return RunResult(suite="s", cases=cases, summary=RunSummary(total=n, passed=n, pass_rate=1, cost_usd=total))


def test_adding_cases_at_the_same_unit_cost_is_not_a_cost_regression():
    assert compare(_costed(13, 0.013), _costed(10, 0.010)).passed
    assert any("cost" in r for r in compare(_costed(13, 0.026), _costed(10, 0.010)).reasons)


def test_report_neutralises_model_output():
    base, cur = _costed(1, 0.1), _costed(1, 0.1)
    evil = "hi @octocat `x` </details> <img src=https://e/x.png>\n\n# big [a](https://e)"
    case = cur.cases[0]
    case.passed, case.output, case.input, case.case_id = False, evil, evil, "<b>id</b>"
    base.cases[0].case_id = "<b>id</b>"
    from gauge.models import LLMCall
    case.calls = [LLMCall(prompt="a\n```\n@octocat\n```")]
    md = render_markdown(cur, compare(cur, base))
    got = next(line for line in md.splitlines() if "**got:**" in line)
    assert got.startswith("- **got:** ``") and got.endswith("``") and "# big" in got     # one inert code span
    assert "<b>id</b>" not in md and "````text" in md


def test_pull_request_runs_record_the_branch_commit(tmp_path, monkeypatch):
    from gauge.runner import git_info
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"title": "Better prompt", "head": {"sha": "a" * 40}}}))
    monkeypatch.setenv("GITHUB_SHA", "b" * 40)
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    info = git_info()
    assert info["commit"] == "a" * 40 and info["message"] == "Better prompt"
    event.write_text("{}")
    assert git_info()["commit"] == "b" * 40


def test_scorer_spec_model_stays_open_for_stored_runs():
    assert ScorerSpec(type="contains", anything=1).params == {"anything": 1}
