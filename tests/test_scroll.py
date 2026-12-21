"""Auto-scroll to a finished live run: the browser script's contract and its wiring (runs in a Streamlit iframe)."""
from gauge.server import live_ui, scroll


def test_script_targets_result_and_focuses_without_scrolling():
    js = scroll.SCRIPT.replace("__SEL__", scroll.RESULT_SELECTOR)
    assert ".st-key-live_result" in js
    assert "scrollIntoView" in js and "preventScroll: true" in js
    assert 'setAttribute("tabindex", "-1")' in js


def test_respects_reduced_motion_and_user_scroll():
    js = scroll.SCRIPT
    assert "prefers-reduced-motion: reduce" in js and 'reduce ? "auto" : "smooth"' in js
    for ev in ("wheel", "touchstart", "keydown", "mousedown"):
        assert f'"{ev}"' in js


def test_noop_when_already_visible_and_clears_fixed_header():
    js = scroll.SCRIPT
    assert "already on screen" in js
    assert "scrollMarginTop" in js and "84" in js  # opaque 60px header must not clip the target


def test_no_network():
    assert "http://" not in scroll.SCRIPT and "fetch(" not in scroll.SCRIPT


def test_scroll_to_result_embeds_zero_height(monkeypatch):
    sent = {}
    monkeypatch.setattr(scroll.components, "html", lambda html, height=0: sent.update(html=html, height=height))
    scroll.scroll_to_result()
    assert sent["height"] == 0 and "__SEL__" not in sent["html"] and ".st-key-live_result" in sent["html"]


def test_live_ui_scrolls_only_after_a_fresh_run():
    import inspect
    src = inspect.getsource(live_ui.live_section)
    assert src.count("scroll_to_result()") == 1
    assert "st.container(key=RESULT_KEY)" in src
