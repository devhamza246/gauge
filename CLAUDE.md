# gauge
Purpose: Eval harness and CI regression gate for LLM apps (`gauge` CLI, pytest plugin, GitHub Action, live dashboard).
Stack: Python 3.10+, Streamlit dashboard (static/ + CSS), Docker.

## Commands
- Install: `pip install -e ".[server,live,dev]"`
- Run: `gauge ci -c gauge.yml`; dashboard via docker compose
- Test: `pytest -q` (CI matrix: Python 3.10 and 3.12)
- Lint/format: none configured
- Single test: `pytest tests/<file>.py::<test> -q`

## Conventions
- Gauge is a dependency of relay, scoutline and scoutline-outreach (installed from git main); keep the CLI and config format backward compatible.
- Examples/demo with a deliberately bad prompt (PR 1) is intentional; don't "fix" it.
- Deploy is manual on the server: image rebuild needed (Dockerfile copies .streamlit and static/).

## Never
- Break the `gauge ci` exit-code contract or baseline file format without updating the three dependents.
- Commit API keys or recorded results containing secrets.

Superpowers rules from the workspace CLAUDE.md apply here too.
