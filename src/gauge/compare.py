"""Compare a run with a baseline and render the verdict (pass or regression) as markdown."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import escape

from .models import CaseResult, RunResult, Thresholds


@dataclass
class Verdict:
    passed: bool
    reasons: list[str] = field(default_factory=list)       # why it failed
    notes: list[str] = field(default_factory=list)         # checks that were skipped, and why
    new_failures: list[CaseResult] = field(default_factory=list)
    unscored: list[CaseResult] = field(default_factory=list)  # could not be scored: a setup problem
    fixed: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)       # baseline cases absent from this run
    baseline: RunResult | None = None


NOT_EVALUATED = ("scorer", "budget")  # error kinds that say nothing about quality


def _scored_pass_rate(run: RunResult) -> float | None:
    """Pass rate over the cases that could be scored, so a setup problem is not also read as a quality drop.
    None when no case could be scored."""
    if not run.cases:
        return run.summary.pass_rate
    scored = [c for c in run.cases if c.error_kind not in NOT_EVALUATED]
    return (sum(c.passed for c in scored) / len(scored)) if scored else None


def compare(current: RunResult, baseline: RunResult | None, thresholds: Thresholds | None = None) -> Verdict:
    t = thresholds or current.thresholds
    verdict = Verdict(passed=True, baseline=baseline)
    cs = current.summary
    verdict.unscored = [c for c in current.cases if c.error_kind in NOT_EVALUATED]
    unscorable = [c for c in verdict.unscored if c.error_kind == "scorer"]
    over_budget = [c for c in verdict.unscored if c.error_kind == "budget"]
    if unscorable:
        replay_miss = any("no recorded judge response" in (c.error or "") for c in unscorable)
        verdict.reasons.append(
            f"{len(unscorable)} case(s) could not be scored, so their quality is unknown"
            + ("; the judge cassette has no reply for their new output: re-record it with "
               "`gauge baseline --judge-mode auto` (needs an API key) and commit the cassette" if replay_miss else "")
            + ". This is a setup problem, not a measured quality drop")
    if over_budget:
        verdict.reasons.append(
            f"{len(over_budget)} case(s) were not run because the spend cap was reached, so their quality is "
            "unknown. This is a budget limit, not a measured quality drop")
    if current.cases and all(c.error_kind == "app" for c in current.cases):
        verdict.reasons.append(f"every case crashed, so nothing was measured; first error: {_clip(current.cases[0].error, 160)}")
    current_rate = _scored_pass_rate(current)
    if t.min_pass_rate is not None and current_rate is not None and current_rate < t.min_pass_rate:
        verdict.reasons.append(f"pass rate {current_rate:.1%} is below the required minimum {t.min_pass_rate:.1%}")
    if baseline is None:
        verdict.passed = not verdict.reasons
        return verdict

    bs = baseline.summary
    drop = bs.pass_rate - current_rate if current_rate is not None else 0.0
    if drop > t.max_pass_rate_drop + 1e-9:
        verdict.reasons.append(
            f"pass rate fell {drop * 100:.1f} points ({bs.pass_rate:.1%} to {current_rate:.1%}"
            + (", unscored cases excluded" if verdict.unscored else "")
            + f"); limit is {t.max_pass_rate_drop * 100:.1f}")
    base_by_id = {c.case_id: c for c in baseline.cases}
    cur_by_id = {c.case_id: c for c in current.cases}
    for case_id, case in cur_by_id.items():
        before = base_by_id.get(case_id)
        if case.error_kind in NOT_EVALUATED:
            continue
        if before and before.passed and not case.passed:
            verdict.new_failures.append(case)
        elif before and not before.passed and case.passed:
            verdict.fixed.append(case_id)
    verdict.missing = [i for i in base_by_id if i not in cur_by_id]
    if len(verdict.new_failures) > t.max_new_failures:
        verdict.reasons.append(
            f"{len(verdict.new_failures)} case(s) that passed on the baseline now fail; limit is {t.max_new_failures}")
    if len(verdict.missing) > t.max_missing_cases:
        verdict.reasons.append(
            f"{len(verdict.missing)} baseline case(s) are missing from this run (deleted or renamed); "
            f"limit is {t.max_missing_cases}. If that is intended, regenerate the baseline in the same change")
    # Per case, so adding cases to the dataset is not read as the app getting more expensive.
    before_each, now_each = bs.cost_usd / max(bs.total, 1), cs.cost_usd / max(cs.total, 1)
    if before_each > 0 and now_each / before_each - 1 > t.max_cost_increase + 1e-9:
        verdict.reasons.append(
            f"cost rose {now_each / before_each - 1:.0%} per case "
            f"(${bs.cost_usd:.4f} for {bs.total} to ${cs.cost_usd:.4f} for {cs.total}); limit is {t.max_cost_increase:.0%}")
    elif bs.cost_usd <= 0 and cs.cost_usd > 1e-9:
        verdict.reasons.append(
            f"cost rose from $0 to ${cs.cost_usd:.4f}: the baseline had no cost, so any cost exceeds the "
            f"{t.max_cost_increase:.0%} limit. If the new cost is expected, regenerate the baseline")
    if baseline.environment and current.environment and baseline.environment != current.environment:
        verdict.notes.append(
            f"latency not compared: the baseline was recorded on `{baseline.environment}` and this run on "
            f"`{current.environment}`. Regenerate the baseline there to gate latency")
    elif bs.latency_p95_ms > 0:
        rise_ms = cs.latency_p95_ms - bs.latency_p95_ms
        if rise_ms / bs.latency_p95_ms > t.max_latency_increase + 1e-9 and rise_ms >= t.min_latency_increase_ms:
            verdict.reasons.append(
                f"p95 latency rose {rise_ms / bs.latency_p95_ms:.0%} "
                f"({bs.latency_p95_ms:.0f} ms to {cs.latency_p95_ms:.0f} ms); limit is {t.max_latency_increase:.0%} "
                f"and at least {t.min_latency_increase_ms:.0f} ms")
    verdict.passed = not verdict.reasons
    return verdict


def report_marker(suite: str) -> str:
    """First line of every report: lets the GitHub Action find and update its own PR comment for this suite."""
    return f"<!-- gauge-report:{suite.replace('-->', '')} -->"


def _clip(value: object, n: int = 400) -> str:
    text = value if isinstance(value, str) else repr(value)
    text = text.replace("\r", "")
    return text if len(text) <= n else text[:n] + "..."


def _code(value: object, n: int = 400) -> str:
    """Untrusted text (model output, inputs) as one inert Markdown code span: no mentions, links or HTML."""
    text = " ".join(_clip(value, n).split()) or "(empty)"
    fence = "`" * (max((len(run) for run in re.findall("`+", text)), default=0) + 1)
    pad = " " if text[0] == "`" or text[-1] == "`" else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def render_markdown(current: RunResult, verdict: Verdict, max_cases: int = 10) -> str:
    cs = current.summary
    status = "PASSED" if verdict.passed else "REGRESSION DETECTED"
    icon = "✅" if verdict.passed else "❌"
    lines = [report_marker(current.suite), f"## {icon} Gauge: {current.suite}: {status}", ""]
    lines.append("| | This run | Baseline |")
    lines.append("|---|---|---|")
    b = verdict.baseline.summary if verdict.baseline else None
    def cell(fmt: str, attr: str) -> str:
        return fmt.format(getattr(b, attr)) if b else "n/a"
    lines.append(f"| Pass rate | {cs.pass_rate:.1%} ({cs.passed}/{cs.total}) | "
                 f"{(f'{b.pass_rate:.1%} ({b.passed}/{b.total})') if b else 'n/a'} |")
    lines.append(f"| Cost | ${cs.cost_usd:.4f} | {cell('${:.4f}', 'cost_usd')} |")
    lines.append(f"| Latency p50 / p95 | {cs.latency_p50_ms:.0f} / {cs.latency_p95_ms:.0f} ms | "
                 f"{(f'{b.latency_p50_ms:.0f} / {b.latency_p95_ms:.0f} ms') if b else 'n/a'} |")
    lines.append(f"| Tokens in / out | {cs.input_tokens} / {cs.output_tokens} | "
                 f"{(f'{b.input_tokens} / {b.output_tokens}') if b else 'n/a'} |")
    if current.commit:
        lines.append(f"\nCommit `{current.commit[:10]}`" + (f" on {_code(current.branch)}" if current.branch else ""))
    if verdict.baseline is None:
        lines.append("\n_No baseline yet: this run only checks absolute limits. Commit a baseline to enable the regression gate._")
    if verdict.reasons:
        lines.append("\n**Why it failed**")
        lines.extend(f"- {r}" for r in verdict.reasons)
    if verdict.notes:
        lines.append("")
        lines.extend(f"_Note: {n}._" for n in verdict.notes)
    if verdict.unscored:
        lines.append(f"\n**Cases that could not be evaluated** ({len(verdict.unscored)}; setup problem or spend cap, "
                     "not a quality result)")
        for case in verdict.unscored[:max_cases]:
            lines.append(f"- {_code(case.case_id)}: {_code(case.error, 240)}")
        if len(verdict.unscored) > max_cases:
            lines.append(f"- …and {len(verdict.unscored) - max_cases} more.")
    failing = verdict.new_failures or ([c for c in current.cases if not c.passed and c.error_kind not in NOT_EVALUATED]
                                       if verdict.baseline is None else [])
    if failing:
        title = "Cases that passed on the baseline and now fail" if verdict.new_failures else "Failing cases"
        lines.append(f"\n**{title}** ({len(failing)})")
        for case in failing[:max_cases]:
            lines.append(f"\n<details><summary><code>{escape(case.case_id)}</code>"
                         + (f" · {escape(', '.join(case.tags))}" if case.tags else "") + "</summary>\n")
            lines.append(f"- **input:** {_code(case.input, 300)}")
            if case.expected is not None:
                lines.append(f"- **expected:** {_code(case.expected, 300)}")
            lines.append(f"- **got:** {_code(case.output) if case.error is None else '(error) ' + _code(case.error)}")
            for s in case.scores:
                lines.append(f"- {'✅' if s.passed else '❌'} {_code(s.name)}: {_code(s.reason, 240)}")
            app_calls = [c for c in case.calls if c.purpose == "app"]
            if app_calls:
                call = app_calls[0]
                lines.append(f"- **trace:** {call.model}, {call.input_tokens} in / {call.output_tokens} out tokens, "
                             f"{call.latency_ms:.0f} ms, ${call.cost_usd:.5f}")
                if call.prompt:
                    prompt = _clip(call.prompt, 600)
                    fence = "`" * max(3, max((len(run) for run in re.findall("`+", prompt)), default=0) + 1)
                    lines.append(f"\n{fence}text\n{prompt}\n{fence}")
            lines.append("\n</details>")
        if len(failing) > max_cases:
            lines.append(f"\n…and {len(failing) - max_cases} more.")
    if verdict.fixed:
        lines.append(f"\nFixed since the baseline: {', '.join(_code(i) for i in verdict.fixed[:10])}")
    if verdict.missing:
        lines.append(f"\nBaseline cases missing from this run: {', '.join(_code(i) for i in verdict.missing[:10])}")
    return "\n".join(lines) + "\n"
