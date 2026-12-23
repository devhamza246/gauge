"""LLM-backed scorers. They need a configured Judge; use cassettes to keep CI free and deterministic."""
from __future__ import annotations

import json
import math
from typing import Any

from ..judge import JudgeError, parse_json_reply
from ..models import Case, ScoreResult
from . import ScoreContext, register

JUDGE_SYSTEM = (
    "You are a strict, consistent evaluator of an AI system's output. Judge only against the rubric. "
    "Reply with a single JSON object and nothing else: "
    '{"pass": true|false, "score": <number 0 to 1>, "reason": "<one short sentence>"}'
)

FAITHFULNESS_SYSTEM = (
    "You check whether an answer is faithful to the provided context. Split the answer into its distinct factual "
    "claims. A claim is supported only if the context states it or directly implies it; general knowledge does not "
    "count. Reply with a single JSON object and nothing else: "
    '{"claims": [{"claim": "<text>", "supported": true|false}], "reason": "<one short sentence>"}'
)


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, default=str)


def _need_judge(ctx: ScoreContext) -> None:
    if ctx.judge is None:
        raise JudgeError("this scorer needs a judge: add a `judge:` section to gauge.yml")


def _verdict(value: Any, name: str) -> bool:
    """A judge's yes/no. Text such as "false" is truthy in Python, so read it as the word it is."""
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "false"):
        return text == "true"
    raise JudgeError(f"judge reply has {name}={value!r}, expected true or false")


@register("llm_judge")
def llm_judge(case: Case, output: Any, ctx: ScoreContext) -> ScoreResult:
    _need_judge(ctx)
    rubric = ctx.params.get("rubric") or case.rubric
    if not rubric:
        return ScoreResult(name=ctx.spec.label, passed=False, reason="no `rubric` on the scorer or the case",
                           required=ctx.spec.required)
    user = f"Rubric:\n{rubric}\n\nInput:\n{_text(case.input)}\n\n"
    if case.expected is not None:
        user += f"Reference answer:\n{_text(case.expected)}\n\n"
    user += f"Output to judge:\n{_text(output)}"
    reply = parse_json_reply(ctx.judge.ask(JUDGE_SYSTEM, user, model=ctx.params.get("model")))
    verdict = _verdict(reply.get("pass", False), "pass")
    try:
        score = float(reply.get("score", 1.0 if verdict else 0.0))
    except (TypeError, ValueError):
        score = math.nan
    if not 0.0 <= score <= 1.0:  # also false for NaN
        raise JudgeError(f"judge reply has score={reply.get('score')!r}, expected a number from 0 to 1")
    passed = verdict and score >= float(ctx.params.get("min_score", 0.0))
    return ScoreResult(name=ctx.spec.label, passed=passed, score=score,
                       reason=str(reply.get("reason", ""))[:300], required=ctx.spec.required)


@register("rag_faithfulness")
def rag_faithfulness(case: Case, output: Any, ctx: ScoreContext) -> ScoreResult:
    """Fraction of the answer's claims supported by the context. Uses the passages the app reported it
    retrieved (AppOutput.context); if the app reported none at all, the case's reference `context`."""
    _need_judge(ctx)
    if ctx.retrieved is not None and not ctx.retrieved:
        return ScoreResult(name=ctx.spec.label, passed=False, reason="the app retrieved nothing to support its answer",
                           required=ctx.spec.required)
    passages = ctx.retrieved or case.context
    if not passages:
        return ScoreResult(name=ctx.spec.label, passed=False,
                           reason="no context: the app must return AppOutput(context=[...]) or the case needs `context`",
                           required=ctx.spec.required)
    user = "Context:\n" + "\n---\n".join(passages) + f"\n\nAnswer to check:\n{_text(output)}"
    reply = parse_json_reply(ctx.judge.ask(FAITHFULNESS_SYSTEM, user, model=ctx.params.get("model")))
    claims = reply.get("claims") or []
    if not isinstance(claims, list) or not all(isinstance(c, dict) for c in claims):
        raise JudgeError("judge reply has malformed claims")
    if not claims:
        return ScoreResult(name=ctx.spec.label, passed=False, reason="judge returned no claims",
                           required=ctx.spec.required)
    supported = [c for c in claims if _verdict(c.get("supported", False), "supported")]
    score = len(supported) / len(claims)
    unsupported = [str(c.get("claim", ""))[:80] for c in claims if c not in supported]
    return ScoreResult(
        name=ctx.spec.label, passed=score >= float(ctx.params.get("threshold", 0.8)), score=score,
        reason=(f"{len(supported)}/{len(claims)} claims supported" +
                (f"; unsupported: {unsupported}" if unsupported else "")),
        required=ctx.spec.required)
