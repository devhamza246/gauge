"""The "run it yourself" panel of the dashboard (Streamlit). Logic lives in ``live.py``."""
from __future__ import annotations

import streamlit as st
from html import escape

from . import live, theme
from .scroll import RESULT_KEY, scroll_to_result

CONTAINER_KEY = "live_run"


@st.cache_resource
def _config() -> live.LiveConfig:
    return live.LiveConfig.from_env()


def _visitor_ip() -> str:
    """Cloudflare's header first (it overwrites anything a visitor sends), then the proxy chain, then the
    session, so a visitor with no usable address still gets a (weaker) limit of their own."""
    try:
        headers = st.context.headers
        for name in ("cf-connecting-ip", "x-forwarded-for", "x-real-ip"):
            value = headers.get(name)
            if value:
                return value.split(",")[0].strip()
    except Exception:
        pass
    return "session:" + str(st.session_state.setdefault("_live_session", __import__("uuid").uuid4().hex))


def _take_key() -> None:
    """Form-submit callback. Moves the key out of the widget (blanking it) into a one-shot slot that the
    next script run pops, so it is never left in the session's state after the run it was entered for."""
    st.session_state["_live_pending"] = (st.session_state.get("live_key") or "").strip()
    st.session_state["live_key"] = ""
    st.session_state["_live_go"] = True


def _show(outcome: live.Outcome) -> None:
    if outcome.message:
        (st.warning if outcome.ok else st.error)(outcome.message)
    run = outcome.run
    if not run:
        return
    s = run.summary
    who = "your key" if outcome.mode == "byok" else "the shared allowance"
    st.caption(f"Live run on Claude Haiku 5.5 using {who}. This run is shown only to you and is not saved.")
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Pass rate", f"{s.pass_rate:.0%}", f"{s.passed}/{s.total} cases", delta_color="off")
    m2.metric("Cost of this run", f"${s.cost_usd:.5f}")
    m3.metric("Slowest (p95)", f"{s.latency_p95_ms:.0f} ms")
    m4.metric("Took", f"{s.duration_s:.1f} s")
    failing = [c for c in run.cases if not c.passed and c.error_kind != "budget"]
    if not failing:
        st.success("Every case that ran matched its label.")
    for case in failing:
        with st.expander(f"{case.case_id} · expected {case.expected} · got {case.output if not case.error else '(error)'}"):
            rows = [("Input", case.input), ("Expected", case.expected), ("Got", case.output if case.error is None else "(error) " + str(case.error))]
            theme.html('<dl class="g-case">' + "".join(f"<dt>{k}</dt><dd>{escape(str(v))}</dd>" for k, v in rows) + "</dl>")
            for score in case.scores:
                theme.html(f"<p>{theme.mark(score.passed)}<code>{escape(score.name)}</code> {escape(str(score.reason))}</p>")


def live_section(suite: str) -> None:
    """Draw the panel under the charts when the live suite is selected."""
    if suite != live.SUITE:
        return
    with st.container(key=CONTAINER_KEY, border=True):
        st.subheader("Run it yourself, live")
        ok, why = live.available()
        if not ok:
            st.info(f"Live runs are not available here: {why}.")
            return
        cfg = _config()
        st.write("Run the 20 support tickets through a real model (Claude Haiku 5.5) right now and see which "
                 "ones it gets wrong. It takes about 10 seconds and costs a tenth of a cent.")
        if cfg.server_key:
            left = cfg.cap.remaining
            st.caption(f"Free: {cfg.shared_runs_per_visitor} runs per visitor per day from a shared allowance "
                       f"(${left:.4f} of today's ${cfg.cap.limit_usd:.4f} left). Or paste your own Anthropic key: it is "
                       "used for this run only, never stored or logged, and does not touch the allowance.")
        else:
            st.caption("Paste your own Anthropic key to run. It is used for this run only and never stored or logged.")
        with st.form("live_form", clear_on_submit=True, border=False):
            st.text_input("Your Anthropic API key (optional)", type="password", placeholder="sk-ant-…",
                          autocomplete="off", key="live_key")
            st.form_submit_button("Run the 20 cases live", type="primary", on_click=_take_key)
        if st.session_state.pop("_live_go", False):
            key = st.session_state.pop("_live_pending", "")
            with st.spinner("Running 20 live cases on Claude Haiku 5.5…"):
                outcome = live.run_live(cfg, _visitor_ip(), key or None)
            key = ""
            st.session_state["live_outcome"] = outcome
            fresh = True
        else:
            fresh = False
        outcome = st.session_state.get("live_outcome")
        if outcome:
            with st.container(key=RESULT_KEY):
                _show(outcome)
            if fresh:
                scroll_to_result()  # only right after a run, not on every rerun of the page
