"""Look of the dashboard: a measuring-instrument sheet (vellum paper, ink, tape-measure yellow) and the SVG readouts.

Streamlit's own widgets are restyled by ``CSS``; the reading, the scale and the run charts are small hand-written SVG,
because a metric is an instrument here, not a card. Everything is plain text in, plain HTML out: no scripts, no remote assets
(the font is served from ``static/`` by Streamlit's static serving, see ``.streamlit/config.toml``).
"""
from __future__ import annotations

from html import escape

import streamlit as st

CSS = """
<style>
@font-face{font-family:"Archivo";src:url("app/static/archivo.woff2") format("woff2");font-weight:100 900;font-stretch:62% 125%;font-display:swap}
:root{--paper:#ECEFF0;--sheet:#F6F8F8;--ink:#16212B;--graphite:#55626D;--rule:#B9C3C9;--tape:#F2B705;--pass:#0B7A5C;--fail:#C2392B}
html,body,.stApp,[data-testid="stAppViewContainer"]{font-family:"Archivo",system-ui,-apple-system,"Segoe UI",sans-serif;color:var(--ink)}
.stApp{background:var(--paper)}
[data-testid="stHeader"]{background:var(--paper);}
@media (max-width:1024px),(pointer:coarse){html .stApp button[data-testid^="stBaseButton"],html .stApp button[role="tab"],html .stApp button[data-testid="stExpandSidebarButton"],html .stApp button[data-testid="stMainMenuButton"]{min-height:44px;min-width:44px;}}
[data-testid="stMainBlockContainer"],.block-container{max-width:1180px;padding-top:2.2rem}
p,li,label,[data-testid="stMarkdownContainer"]{font-family:inherit}
:focus-visible{outline:3px solid var(--ink)!important;outline-offset:2px}

/* ---- masthead ---- */
.g-mast{display:flex;align-items:center;gap:1.1rem;flex-wrap:wrap;margin:0 0 .4rem}
[data-testid="stMarkdownContainer"] h1.g-word{font-family:"Archivo",sans-serif;padding:0;font-stretch:125%;font-weight:800;font-size:3.2rem;line-height:.9;letter-spacing:-.02em;margin:0}
.g-mast svg{flex:none}
[data-testid="stMarkdownContainer"] p.g-tag{font-size:1rem;color:var(--graphite);max-width:46rem;line-height:1.35;margin:0 0 .15rem}

/* ---- headings: each section opens like a title block on a drawing sheet ---- */
[data-testid="stMainBlockContainer"] h2,[data-testid="stMainBlockContainer"] h3{font-family:"Archivo",sans-serif;font-stretch:112%;font-weight:700;
  font-size:1.05rem;letter-spacing:0;border-top:2px solid var(--ink);padding:.7rem 0 .2rem;margin-top:1.6rem}
[data-testid="stExpanderDetails"] h4{font-stretch:100%;font-size:.95rem;font-weight:700;margin:0 0 .3rem;padding:0}

/* ---- the reading ---- */
.g-read{display:grid;grid-template-columns:minmax(0,1.55fr) minmax(0,1fr);gap:0;border-top:2px solid var(--ink);border-bottom:1px solid var(--rule);margin:1.2rem 0 .4rem}
.g-main{padding:1rem 2rem 1.2rem 0}
[data-testid="stMarkdownContainer"] p.g-label{font-size:.9rem;color:var(--graphite);margin:0}
.g-big{font-stretch:125%;font-weight:700;font-size:clamp(3.6rem,9vw,6.4rem);line-height:1;letter-spacing:-.03em;font-variant-numeric:tabular-nums;margin:.15rem 0 .1rem}
.g-big small{font-size:.38em;font-stretch:100%;font-weight:600;letter-spacing:0;margin-left:.08em;color:var(--graphite)}
[data-testid="stMarkdownContainer"] p.g-delta{font-size:.95rem;font-variant-numeric:tabular-nums;margin:0}
.up-good,.down-good{color:var(--pass)}.up-bad,.down-bad{color:var(--fail)}.flat{color:var(--graphite)}
.g-delta b{font-weight:700}
.g-scale{display:block;width:100%;height:auto;margin-top:1rem;overflow:visible}
.g-scale text{font-family:"Archivo",sans-serif;font-size:13px;fill:var(--graphite);font-variant-numeric:tabular-nums}
.g-side{border-left:1px solid var(--rule)}
.g-row{display:grid;grid-template-columns:1fr auto;align-items:baseline;gap:0 1rem;padding:.95rem 0 .95rem 1.6rem;border-bottom:1px solid var(--rule)}
.g-row:last-child{border-bottom:0}
.g-row .g-label{grid-column:1}
.g-val{font-stretch:112%;font-weight:600;font-size:1.9rem;line-height:1.05;font-variant-numeric:tabular-nums;text-align:right}
[data-testid="stMarkdownContainer"] .g-row p.g-delta{grid-column:1 / -1;text-align:right;font-size:.85rem}
[data-testid="stMarkdownContainer"] p.g-meta{font-size:.9rem;color:var(--graphite);margin:.3rem 0 0}
.g-meta code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:.85em;background:none;padding:0;color:var(--ink)}

/* ---- run charts ---- */
.g-charts{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:1.6rem;margin:.6rem 0 0}
.g-chart h4{font-stretch:100%;font-size:.95rem;font-weight:600;margin:0 0 .1rem;padding:0}
[data-testid="stMarkdownContainer"] .g-chart p.g-label{margin-bottom:.4rem}
.g-chart svg{display:block;width:100%;height:auto;overflow:visible}
.g-chart text{font-family:"Archivo",sans-serif;font-size:13px;fill:var(--graphite);font-variant-numeric:tabular-nums}

/* ---- widgets ---- */
[data-testid="stSidebar"]{background:#DDE3E6;border-right:1px solid var(--rule)}
[data-testid="stSidebar"] [data-testid="stSidebarContent"]{padding-top:.5rem}
[data-baseweb="select"]>div,[data-testid="stTextInput"] input{background:var(--sheet)!important;border:1px solid var(--ink)!important;border-radius:0!important}
.stButton>button,[data-testid="stFormSubmitButton"]>button{border-radius:0;border:1.5px solid var(--ink);background:var(--sheet);color:var(--ink);font-weight:600;font-family:inherit}
.stButton>button:hover,[data-testid="stFormSubmitButton"]>button:hover{background:var(--ink);color:var(--paper);border-color:var(--ink)}
button[kind="primary"],button[data-testid="stBaseButton-primary"],button[data-testid="stBaseButton-primaryFormSubmit"]{background:var(--tape)!important;color:var(--ink)!important;border:1.5px solid var(--ink)!important}
button[kind="primary"]:hover,button[data-testid="stBaseButton-primary"]:hover,button[data-testid="stBaseButton-primaryFormSubmit"]:hover{background:var(--ink)!important;color:var(--tape)!important}
[data-testid="stExpander"]{border:0;background:transparent}
[data-testid="stExpander"] details{border:0;border-top:1px solid var(--rule);border-bottom:1px solid var(--rule);border-radius:0;background:transparent}
[data-testid="stExpander"] summary{padding:.7rem .1rem}
[data-testid="stExpander"] summary:hover{background:rgba(22,33,43,.05)}
[data-testid="stExpander"]+[data-testid="stExpander"] details{border-top:0}
[data-testid="stExpanderDetails"]{padding:.4rem .1rem 1rem}
[data-testid="stMetric"]{border-top:1px solid var(--ink);padding-top:.5rem}
[data-testid="stMetricValue"]{font-stretch:112%;font-weight:600;font-variant-numeric:tabular-nums}
[data-testid="stMetricLabel"]{color:var(--graphite)}
[data-testid="stCode"] pre,pre{border-radius:0}
[data-testid="stAlert"]{border-radius:0;border:1px solid var(--ink);background:var(--sheet);color:var(--ink)}
.st-key-live_run{margin-top:1.8rem;background:var(--sheet);border:1px solid var(--ink)!important;border-left:8px solid var(--tape)!important;border-radius:0!important;padding:.4rem .8rem .8rem}
.st-key-live_run h3{border-top:0!important;margin-top:.2rem!important}

/* ---- case detail ---- */
.g-mark{display:inline-block;min-width:2.9rem;text-align:center;font-weight:700;font-size:.8rem;padding:.05rem .4rem;margin-right:.5rem;border:1.5px solid currentColor}
.g-mark.pass{color:var(--pass)}.g-mark.fail{color:var(--fail)}
.g-case{display:grid;grid-template-columns:5.5rem minmax(0,1fr);gap:.35rem 1rem;margin:.2rem 0 .8rem}
.g-case dt{color:var(--graphite);font-size:.9rem}.g-case dd{margin:0;overflow-wrap:anywhere}

@media (max-width:820px){
  .g-read{grid-template-columns:1fr}.g-main{padding-right:0}
  .g-side{border-left:0;border-top:1px solid var(--rule)}.g-row{padding-left:0}
  .g-charts{grid-template-columns:1fr;gap:1.6rem}
  [data-testid="stMarkdownContainer"] h1.g-word{font-family:"Archivo",sans-serif;padding:0;font-size:2.4rem}
}
</style>
"""


def inject() -> None:
    st.markdown(CSS, unsafe_allow_html=True)


def html(markup: str) -> None:
    """Render hand-built HTML. Lines are joined so Markdown never reads indentation as a code block."""
    st.markdown("".join(line.strip() for line in markup.splitlines()), unsafe_allow_html=True)


def mark(passed: bool) -> str:
    return f'<span class="g-mark {"pass" if passed else "fail"}">{"pass" if passed else "fail"}</span>'


def masthead() -> None:
    glyph = ('<svg width="44" height="44" viewBox="0 0 44 44" aria-hidden="true"><rect x="1" y="1" width="42" height="42" fill="#F2B705" stroke="#16212B" stroke-width="2"/>'
             + "".join(f'<line x1="{x}" x2="{x}" y1="43" y2="{43 - (22 if i % 5 == 0 else 12)}" stroke="#16212B" stroke-width="2"/>'
                       for i, x in enumerate(range(5, 43, 4)))
             + "</svg>")
    html(f'<div class="g-mast">{glyph}<h1 class="g-word">Gauge</h1></div>'
         '<p class="g-tag">Every change is regression-tested; quality, cost and latency are visible per commit.</p>')


def _delta(cur: float, prev: float | None, fmt, unit: str, higher_is_better: bool) -> str:
    if prev is None:
        return '<p class="g-delta flat">First run on this branch</p>'
    d = cur - prev
    if abs(d) < 1e-12:
        return f'<p class="g-delta flat">No change from the previous run</p>'
    good = (d > 0) == higher_is_better
    cls = f"{'up' if d > 0 else 'down'}-{'good' if good else 'bad'}"
    return f'<p class="g-delta {cls}"><b>{"+" if d > 0 else "-"}{fmt(abs(d))}{unit}</b> from the previous run</p>'


def _scale(rate: float, prev: float | None) -> str:
    """A 0 to 100 ruler. The yellow band is the latest pass rate; the tick above it is the previous run."""
    w, x0 = 640, 1
    x = lambda v: x0 + (w - 2) * v / 100  # noqa: E731
    out = [f'<svg class="g-scale" viewBox="0 0 {w} 70" role="img" aria-label="Pass rate {rate * 100:.1f} percent on a 0 to 100 scale">',
           f'<rect x="{x0}" y="22" width="{x(rate * 100) - x0:.1f}" height="16" fill="#F2B705"/>',
           f'<rect x="{x0}" y="22" width="{w - 2}" height="16" fill="none" stroke="#16212B" stroke-width="1.5"/>']
    for v in range(0, 101, 2):
        major = v % 10 == 0
        out.append(f'<line x1="{x(v):.1f}" x2="{x(v):.1f}" y1="38" y2="{38 + (13 if major else 6)}" stroke="#16212B" stroke-width="{1.5 if major else 1}"/>')
        if major:
            out.append(f'<text x="{x(v):.1f}" y="66" text-anchor="{"start" if v == 0 else "end" if v == 100 else "middle"}">{v}</text>')
    if prev is not None:
        out.append(f'<path d="M{x(prev * 100):.1f} 20 l-5 -9 h10 z" fill="#55626D"/><title>Previous run {prev * 100:.1f}</title>')
    out.append(f'<line x1="{x(rate * 100):.1f}" x2="{x(rate * 100):.1f}" y1="8" y2="42" stroke="#16212B" stroke-width="3"/></svg>')
    return "".join(out)


def reading(latest: dict, prev: dict | None, meta: str) -> None:
    """The headline: latest pass rate on a ruler, with cases, cost and p95 alongside."""
    p = prev
    pr = p["pass rate"] if p is not None else None
    rows = [
        ("Cases passed", f'{int(latest["passed"])}<span style="color:var(--graphite);font-weight:400"> / {int(latest["total"])}</span>',
         _delta(latest["passed"], None if p is None else p["passed"], lambda v: f"{v:.0f}", "", True)),
        ("Cost per run", f'${latest["cost ($)"]:.4f}',
         _delta(latest["cost ($)"], None if p is None else p["cost ($)"], lambda v: f"${v:.4f}", "", False)),
        ("Latency p95", f'{latest["p95 (ms)"]:.0f} ms',
         _delta(latest["p95 (ms)"], None if p is None else p["p95 (ms)"], lambda v: f"{v:.0f}", " ms", False)),
    ]
    side = "".join(f'<div class="g-row"><p class="g-label">{label}</p><div class="g-val">{val}</div>{delta}</div>' for label, val, delta in rows)
    html(f'<div class="g-read"><div class="g-main"><p class="g-label">Pass rate, latest run</p>'
         f'<div class="g-big">{latest["pass rate"] * 100:.1f}<small>%</small></div>'
         f'{_delta(latest["pass rate"] * 100, None if pr is None else pr * 100, lambda v: f"{v:.1f}", " pts", True)}'
         f'{_scale(latest["pass rate"], pr)}</div><div class="g-side">{side}</div></div>'
         f'<p class="g-meta">{meta}</p>')


RING = ' stroke="#16212B" stroke-width="1.5"'


def _series(title: str, caption: str, values: list[float], labels: list[str], fmt, kind: str, floor: float | None = None, ceil: float | None = None) -> str:
    W, H, L, R, T, B = 340, 150, 44, 8, 10, 24
    lo = min(values) if floor is None else floor
    hi = max(values) if ceil is None else ceil
    if hi - lo < 1e-12:
        lo, hi = lo - 1, hi + 1
    if kind == "bars":
        lo = 0.0
    pad = 0 if kind == "bars" or floor is not None else (hi - lo) * 0.12
    lo2, hi2 = (lo if kind == "bars" else lo - pad), hi + pad
    if ceil is not None:
        hi2 = min(hi2, ceil)
    sx = lambda i: L + (W - L - R) * (i + 0.5) / len(values)  # noqa: E731
    sy = lambda v: T + (H - T - B) * (1 - (v - lo2) / (hi2 - lo2))  # noqa: E731
    svg = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{escape(title)}: {escape(fmt(values[0]))} on {escape(labels[0])} to {escape(fmt(values[-1]))} on {escape(labels[-1])}">']
    for v in (lo2, (lo2 + hi2) / 2, hi2):
        svg.append(f'<line x1="{L}" x2="{W - R}" y1="{sy(v):.1f}" y2="{sy(v):.1f}" stroke="#B9C3C9" stroke-width="1"/>'
                   f'<text x="{L - 6}" y="{sy(v) + 4:.1f}" text-anchor="end">{escape(fmt(v))}</text>')
    n = len(values)
    if kind == "bars":
        bw = max(3.0, min(22.0, (W - L - R) / n * 0.62))
        for i, v in enumerate(values):
            last = i == n - 1
            svg.append(f'<rect x="{sx(i) - bw / 2:.1f}" y="{sy(v):.1f}" width="{bw:.1f}" height="{sy(lo2) - sy(v):.1f}" fill="{"#F2B705" if last else "#16212B"}"'
                       f'{RING if last else ""}><title>{escape(labels[i])}: {escape(fmt(v))}</title></rect>')
    else:
        pts = " ".join(f"{sx(i):.1f},{sy(v):.1f}" for i, v in enumerate(values))
        svg.append(f'<polyline points="{pts}" fill="none" stroke="#16212B" stroke-width="2" stroke-linejoin="round"/>')
        for i, v in enumerate(values):
            last = i == n - 1
            svg.append(f'<circle cx="{sx(i):.1f}" cy="{sy(v):.1f}" r="{5 if last else 3}" fill="{"#F2B705" if last else "#16212B"}"'
                       f'{RING if last else ""}><title>{escape(labels[i])}: {escape(fmt(v))}</title></circle>')
    svg.append(f'<text x="{L}" y="{H - 4}">{escape(labels[0])}</text><text x="{W - R}" y="{H - 4}" text-anchor="end">{escape(labels[-1])}</text></svg>')
    return f'<div class="g-chart"><h4>{escape(title)}</h4><p class="g-label">{escape(caption)}</p>{"".join(svg)}</div>'


def charts(df) -> None:
    """Pass rate, cost and p95 per run, oldest to newest. ``df`` has the dashboard's columns, sorted by time."""
    labels = [f"{w:%b %d}" for w in df["when"]]
    html('<div class="g-charts">'
         + _series("Pass rate", "Oldest to newest run, in percent", [v * 100 for v in df["pass rate"]], labels, lambda v: f"{v:.0f}", "line", floor=max(0, int((min(df["pass rate"]) * 100 - 2) // 10 * 10)), ceil=100)
         + _series("Cost per run", "US dollars", list(df["cost ($)"]), labels, lambda v: f"${v:.4f}", "bars")
         + _series("Latency p95", "Milliseconds", list(df["p95 (ms)"]), labels, lambda v: f"{v:.0f}", "line")
         + "</div>")
