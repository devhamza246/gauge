"""Scorer registry. A scorer is ``fn(case, output, ctx) -> ScoreResult`` where ``ctx`` is a ScoreContext."""
from __future__ import annotations

import difflib
import importlib
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from ..judge import Judge
from ..models import Case, ScoreResult, ScorerSpec


@dataclass
class ScoreContext:
    spec: ScorerSpec
    judge: Judge | None = None
    retrieved: list[str] | None = None   # context the app actually used (RAG), if it reported any
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def params(self) -> dict[str, Any]:
        return self.spec.params


Scorer = Callable[[Case, Any, ScoreContext], ScoreResult]
REGISTRY: dict[str, Scorer] = {}


def register(name: str) -> Callable[[Scorer], Scorer]:
    def deco(fn: Scorer) -> Scorer:
        REGISTRY[name] = fn
        return fn
    return deco


# Parameters each built-in scorer reads. A typo here would otherwise be ignored and could turn a failure into a pass.
PARAMS: dict[str, set[str]] = {
    "exact_match": {"normalize"}, "contains": {"values", "any", "case_sensitive"}, "not_contains": {"values"},
    "regex": {"pattern"}, "json_schema": {"schema"}, "field_match": {"fields", "threshold"}, "max_length": {"chars"},
    "llm_judge": {"rubric", "model", "min_score"}, "rag_faithfulness": {"threshold", "model"},
}


def did_you_mean(name: str, known: Iterable[str]) -> str:
    close = difflib.get_close_matches(name, list(known), n=1)
    return f"; did you mean {close[0]!r}?" if close else f"; known: {sorted(known)}"


def validate_spec(spec: ScorerSpec) -> None:
    """Reject a misconfigured scorer before the run starts, instead of scoring every case wrongly."""
    if spec.type == "python":
        if not spec.params.get("path"):
            raise ValueError("a python scorer needs `path: module:function`")
        return
    get_scorer(spec)
    known = PARAMS.get(spec.type)
    for name in spec.params if known is not None else ():
        if name not in known:
            raise ValueError(f"scorer {spec.label!r}: unknown parameter {name!r}{did_you_mean(name, known)}")
    if spec.type == "not_contains" and not spec.params.get("values"):
        raise ValueError(f"scorer {spec.label!r}: not_contains needs `values`, or it can never fail")


def load_python_scorer(path: str) -> Scorer:
    module_name, _, attr = path.partition(":")
    if not attr:
        raise ValueError(f"python scorer must be 'module:function', got {path!r}")
    return getattr(importlib.import_module(module_name), attr)


def get_scorer(spec: ScorerSpec) -> Scorer:
    if spec.type == "python":
        return load_python_scorer(spec.params["path"])
    if spec.type not in REGISTRY:
        raise ValueError(f"unknown scorer type {spec.type!r}{did_you_mean(spec.type, [*REGISTRY, 'python'])}")
    return REGISTRY[spec.type]


from . import deterministic, llm  # noqa: E402,F401  (registers the built-in scorers)
