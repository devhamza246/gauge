"""Motion in the dashboard theme: pure CSS/SVG, reduced-motion safe, no scripts."""
import re

import pandas as pd

from gauge.server import theme


def _reading_html(prev=True):
    captured = []
    orig = theme.html
    theme.html = captured.append
    try:
        latest = {"pass rate": 0.9, "passed": 18, "total": 20, "cost ($)": 0.01, "p95 (ms)": 900.0}
        before = {"pass rate": 0.8, "passed": 16, "total": 20, "cost ($)": 0.02, "p95 (ms)": 800.0} if prev else None
        theme.reading(latest, before, "meta")
    finally:
        theme.html = orig
    return "".join(captured)


def test_css_has_reduced_motion_block_that_disables_animation():
    css = theme.CSS
    m = re.search(r"@media \(prefers-reduced-motion:\s*reduce\)\{(.*?)\}\s*\n", css, re.S)
    assert m, "missing prefers-reduced-motion block"
    assert "animation:none" in m.group(1) and "transition:none" in m.group(1)


def test_css_animates_only_transform_opacity_or_svg_stroke():
    props = set(re.findall(r"transition:\s*([a-z-]+)", theme.CSS))
    assert props <= {"transform", "opacity", "background", "color", "border-color", "background-color", "none"}


def test_scale_band_and_needle_are_animatable_and_in_sync():
    out = _reading_html()
    assert 'class="g-fill"' in out and 'class="g-needle"' in out
    assert re.search(r'class="g-needle"[^>]*style="--from:-?[\d.]+px"', out)


def test_no_scripts_in_markup():
    assert "<script" not in _reading_html() and "<script" not in theme.CSS


def test_charts_have_line_draw_dot_pop_and_bar_grow():
    df = pd.DataFrame({"when": pd.to_datetime(["2026-12-01", "2026-12-02", "2026-12-03"]),
                       "pass rate": [0.8, 0.85, 0.9], "cost ($)": [0.01, 0.02, 0.015], "p95 (ms)": [800.0, 900.0, 850.0]})
    captured = []
    orig = theme.html
    theme.html = captured.append
    try:
        theme.charts(df)
    finally:
        theme.html = orig
    out = "".join(captured)
    assert 'class="g-line"' in out and 'pathLength="1"' in out
    assert out.count('class="g-dot"') == 6 and out.count('class="g-bar"') == 3
    assert 'style="--i:2"' in out


def test_regression_delta_is_flagged():
    d = theme._delta(0.8, 0.9, lambda v: f"{v:.1f}", "", True)
    assert "g-delta" in d and "down-bad" in d


def _bars_html(values):
    n = len(values)
    df = pd.DataFrame({"when": pd.date_range("2026-12-12", periods=n), "pass rate": [0.75] * n,
                       "cost ($)": values, "p95 (ms)": [900.0] * n})
    captured, orig = [], theme.html
    theme.html = captured.append
    try:
        theme.charts(df)
    finally:
        theme.html = orig
    return "".join(captured)


def test_cost_bars_are_slim_with_gaps_and_headroom():
    out = _bars_html([0.001] * 6)
    bars = re.findall(r'<rect class="g-bar"[^>]*x="([\d.]+)" y="([\d.]+)" width="([\d.]+)"', out)
    assert len(bars) == 6
    widths = [float(w) for _, _, w in bars]
    xs = [float(x) for x, _, _ in bars]
    assert max(widths) <= 12, "bars must be slim, not slabs"
    assert xs[1] - xs[0] >= 2 * widths[0], "gap between bars at least one bar width"
    grid_top = min(float(y) for y in re.findall(r'<line x1="54" x2="[\d.]+" y1="([\d.]+)"', out))
    assert min(float(y) for _, y, _ in bars) > grid_top, "tallest bar must stay below the top gridline"


def test_past_bars_are_muted_and_latest_is_tape_yellow():
    out = _bars_html([0.001, 0.002, 0.0015])
    fills = re.findall(r'class="g-bar"[^>]*fill="(#[0-9A-F]{6})"', out)
    assert fills[-1] == "#F2B705" and set(fills[:-1]) == {"#55626D"}


def test_masthead_clears_streamlit_header_and_does_not_clip_title():
    css = theme.CSS
    pad = float(re.search(r'\.block-container\{max-width:1180px;padding-top:([\d.]+)rem', css).group(1))
    assert pad >= 5, "main padding must clear the 60px fixed Streamlit header"
    lh = float(re.search(r'h1\.g-word\{[^}]*line-height:([\d.]+)', css).group(1))
    assert lh >= 1.05


def test_constant_cost_does_not_blow_up_the_axis():
    out = _bars_html([0.0000733] * 5)
    assert "$1.0" not in out and "$0.000073" in out
    heights = [float(h) for h in re.findall(r'class="g-bar"[^>]*height="([\d.]+)"', out)]
    assert min(heights) > 60, "constant bars should stand tall, not sit as stubs on a $1 axis"
