"""Streamlit dashboard: pass rate, cost and latency per commit, plus failing cases with their traces."""
from __future__ import annotations

import os
from html import escape

import pandas as pd
import streamlit as st

from gauge.server import page_head, theme
from gauge.server.live_ui import live_section
from gauge.server.tour import run_tour, tour_button
from gauge.store import Store

st.set_page_config(page_title=page_head.TITLE, page_icon=":material/straighten:", layout="wide")
theme.inject()


@st.cache_resource
def get_store() -> Store:
    return Store(os.environ.get("GAUGE_DB", "sqlite:///gauge.db"))


with st.spinner("Loading runs…"):
    store = get_store()
theme.masthead()

with st.expander("What is this? (short version)", expanded=False):
    g1, g2, g3 = st.columns(3)
    g1.markdown("#### What it is")
    g1.write("A test harness for AI features. You write a set of example questions with expected answers; Gauge runs your AI app against "
             "them on every code change and records the pass rate, cost and speed of each run.")
    g2.markdown("#### Problem it solves")
    g2.write("Changing a prompt or swapping a model can quietly make answers worse, and nobody notices until a customer does. Gauge turns "
             "\"it feels fine\" into a number per commit and can fail a pull request when quality drops.")
    g3.markdown("#### How to read this page")
    g3.write("Top row: the latest run versus the one before (green is better). Charts: the trend across runs. Pick a run at the bottom to see "
             "each failing case with the exact prompt, the output, and why it failed. Use the sidebar to switch suite or branch.")
    st.caption("To use it on your own project: `pip install` Gauge, add a dataset file, run `gauge run`, and add the GitHub Action "
               "(see the README). Judges that grade free-text answers use an LLM and are checked against 20 human-labelled examples.")

suites = store.suites()
if not suites:
    st.info("No runs yet. Upload one with `gauge run --server ...` or `gauge import`.")
    st.stop()

with st.sidebar:
    tour_button()
    # Land on the real-model suite when there is one: it is the one with the live "run it yourself" panel.
    suite = st.selectbox("Suite", suites, index=suites.index("support-bot-live") if "support-bot-live" in suites else 0)
    branches = ["(all)"] + [b or "(none)" for b in store.branches(suite)]
    branch = st.selectbox("Branch", branches, index=branches.index("main") if "main" in branches else 0)
    st.caption("Reads from the Gauge database; uploads need an ingest token.")

rows = store.list_runs(suite=suite, branch={"(all)": None, "(none)": ""}.get(branch, branch), limit=300)
if not rows:
    st.warning("No runs for this selection.")
    st.stop()

df = pd.DataFrame([{
    "when": r.created_at, "commit": (r.commit or "-")[:8], "branch": r.branch or "-", "message": r.message or "",
    "pass rate": r.pass_rate, "passed": r.passed, "total": r.total, "cost ($)": r.cost_usd,
    "judge cost ($)": r.judge_cost_usd, "p50 (ms)": r.latency_p50_ms, "p95 (ms)": r.latency_p95_ms, "id": r.id,
} for r in rows]).sort_values("when")

latest = df.iloc[-1]
prev = df.iloc[-2] if len(df) > 1 else None
theme.reading(latest, prev, f"Latest run <code>{escape(latest['commit'])}</code> on {escape(latest['branch'])}"
              + (f": {escape(latest['message'])}" if latest["message"] else "") + f", {latest['when']:%b %d %H:%M}")

df["run #"] = range(1, len(df) + 1)
st.subheader("Trend across runs")
theme.charts(df)

live_section(suite)

st.subheader("Runs")
st.dataframe(
    df.drop(columns=["run #", "id"]).sort_values("when", ascending=False), use_container_width=True, hide_index=True,
    column_config={
        "when": st.column_config.DatetimeColumn("when", format="MMM D, HH:mm"),
        "pass rate": st.column_config.NumberColumn("pass rate", format="percent"),
        "cost ($)": st.column_config.NumberColumn("cost ($)", format="$%.4f"),
        "judge cost ($)": st.column_config.NumberColumn("judge cost ($)", format="$%.4f"),
        "p50 (ms)": st.column_config.NumberColumn("p50 (ms)", format="%.0f"),
        "p95 (ms)": st.column_config.NumberColumn("p95 (ms)", format="%.0f"),
    })

st.subheader("Failing cases and traces")
# The run number keeps labels unique: two runs can share a commit, minute and pass rate.
options = {f"#{r['run #']} · {r['commit']} · {r['when']:%Y-%m-%d %H:%M} · {r['pass rate']:.1%}": r["id"] for _, r in df.sort_values("when", ascending=False).iterrows()}
chosen = st.selectbox("Run", list(options))
run = Store.to_result(store.get(options[chosen]))
failing = [c for c in run.cases if not c.passed]
st.write(f"{len(failing)} failing of {len(run.cases)} cases")
for case in failing[:50]:
    with st.expander(f"{case.case_id}  ·  {', '.join(case.tags)}"):
        got = case.output if case.error is None else "(error) " + str(case.error)
        rows = [("Input", case.input)] + ([("Expected", case.expected)] if case.expected is not None else []) + [("Got", got)]
        theme.html('<dl class="g-case">' + "".join(f"<dt>{k}</dt><dd>{escape(str(v))}</dd>" for k, v in rows) + "</dl>")
        for s in case.scores:
            theme.html(f"<p>{theme.mark(s.passed)}<code>{escape(s.name)}</code> {escape(str(s.reason))}</p>")
        for call in case.calls:
            st.caption(f"{call.purpose} call · {call.model} · {call.input_tokens} in / {call.output_tokens} out · "
                       f"{call.latency_ms:.0f} ms · ${call.cost_usd:.5f}")
            if call.prompt:
                st.code(str(call.prompt)[:1500], language="text")

run_tour("gauge", [
    {"title": "Welcome to Gauge", "body": "Gauge tests an AI feature against a fixed set of examples on every code change, so you can see whether "
     "a change made answers better or worse. This tour explains what you are looking at. Use Next, or press Esc to skip."},
    {"sel": ".g-read", "title": "Pass rate at a glance",
     "body": "The big number is the share of test cases that passed on the latest run. The side rows show cases passed, cost and "
     "slowest-response time, each compared with the previous run."},
    {"sel": ".g-charts", "title": "Trends across runs",
     "body": "Did quality drop, or cost and latency creep up, after a change? Each point is one run, oldest to newest."},
    {"sel": ".st-key-live_run", "optional": True, "title": "Run it yourself",
     "body": "On the real-model suite you can run the 20 tickets live right now. Use the free shared allowance, or paste your own "
     "Anthropic key: it is used for that run only and never stored. Your run is shown only to you."},
    {"sel": '[data-testid="stDataFrame"]', "title": "Every run",
     "body": "The commit, branch, pass rate and cost of each run. A pull request can be blocked automatically when the pass rate falls."},
    {"sel": '[data-testid="stMain"] [data-testid="stSelectbox"]', "title": "Inspect a failure",
     "body": "Pick a run to see each failing case: the input, the expected answer, what the AI said, and exactly why it failed."},
    {"sel": '[data-testid="stSidebar"]', "sel_phone": '[data-testid="stExpandSidebarButton"]', "title": "Suite and branch pickers",
     "body": "Switch between test suites and branches here, or replay this tour with the button at the top.",
     "body_phone": "Open this menu to switch between test suites and branches, or to replay this tour."},
])
