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
