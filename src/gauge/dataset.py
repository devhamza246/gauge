"""Dataset and suite loading. Datasets are YAML (list or ``cases:`` key) or JSONL, one case per line."""
from __future__ import annotations

import difflib
import json
import sys
from pathlib import Path

import yaml

from .models import Case, Suite, Thresholds


class DatasetError(ValueError):
    pass


def load_cases(path: str | Path) -> list[Case]:
    p = Path(path)
    if not p.is_file():
        raise DatasetError(f"dataset not found: {p}")
    text = p.read_text(encoding="utf-8")
    if p.suffix.lower() in (".jsonl", ".ndjson"):
        raw = []
        for number, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                raw.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise DatasetError(f"{p}:{number}: invalid JSON ({exc.msg})") from exc
    else:
        data = yaml.safe_load(text)
        raw = data.get("cases") if isinstance(data, dict) else data
    if not isinstance(raw, list):
        raise DatasetError(f"{p}: expected a list of cases")
    cases: list[Case] = []
    seen: set[str] = set()
    for index, item in enumerate(raw, 1):
        try:
            case = Case.model_validate(item)
        except Exception as exc:
            raise DatasetError(f"{p}: case #{index} is invalid: {exc}") from exc
        if case.id in seen:
            raise DatasetError(f"{p}: duplicate case id {case.id!r}")
        seen.add(case.id)
        cases.append(case)
    return cases


def _check_keys(raw: object, path: Path) -> None:
    """A misspelled setting must not be ignored: a gate that silently loses a limit passes what it should block."""
    if not isinstance(raw, dict):
        return
    limits = raw.get("thresholds")
    for name in limits if isinstance(limits, dict) else ():
        if name not in Thresholds.model_fields:
            close = difflib.get_close_matches(str(name), Thresholds.model_fields, n=1)
            hint = f"did you mean {close[0]!r}?" if close else f"known: {sorted(Thresholds.model_fields)}"
            raise DatasetError(f"{path}: unknown threshold {name!r}; {hint}")
    for name in raw:
        if name in Suite.model_fields:
            continue
        close = difflib.get_close_matches(str(name), Suite.model_fields, n=1)
        if close:
            raise DatasetError(f"{path}: unknown setting {name!r}; did you mean {close[0]!r}?")
        print(f"warning: {path}: ignoring unknown setting {name!r}", file=sys.stderr)


def load_suite(path: str | Path) -> Suite:
    p = Path(path)
    if not p.is_file():
        raise DatasetError(f"suite config not found: {p}")
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise DatasetError(f"{p}: invalid YAML: {exc}") from exc
    _check_keys(raw, p)
    try:
        return Suite.model_validate(raw)
    except Exception as exc:
        raise DatasetError(f"{p}: invalid suite config: {exc}") from exc
