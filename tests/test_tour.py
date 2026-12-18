"""Guided tour: config handed to the browser script and the behaviours the script must keep (it runs in a Streamlit iframe)."""
import json
import re

from gauge.server import tour


def _script(steps=None, tour_id="gauge", nonce=0):
    cfg = {"id": tour_id, "steps": steps or [{"title": "t", "body": "b"}], "nonce": nonce, "delay": 700}
    return tour._JS.replace("__CFG__", json.dumps(cfg))


def test_seen_flag_is_per_app_and_keeps_legacy_key():
    js = _script()
    assert '"-tour-seen"' in js           # <app>-tour-seen
    assert '"tour-seen-" + cfg.id' in js  # visitors who finished the old tour are not shown the new one


def test_not_reshown_after_finish_or_skip():
    js = _script()
    # both Skip and Done and Esc go through finish(), which stores the flag
    assert re.search(r"function finish\(\)\s*\{[^}]*setItem\(seenKey", js)
    assert "bSkip.onclick = finish" in js and "ev.key === \"Escape\"" in js


def test_dialog_is_accessible():
    js = _script()
    for needle in ('role="dialog"', 'aria-modal="true"', "aria-labelledby", 'aria-live="polite"', "ev.key === \"Tab\""):
        assert needle in js
    assert "restore" in js.lower() or "opener" in js  # focus goes back where it was


def test_keyboard_arrows_and_enter_does_not_hijack_buttons():
    js = _script()
    assert "ArrowRight" in js and "ArrowLeft" in js
    assert '"Enter"' not in js


def test_phone_layout_docks_card_to_bottom():
    assert "@media (max-width:600px)" in _script()
    assert "bottom:" in _script()


def test_reduced_motion_disables_animation_and_smooth_scroll():
    js = _script()
    assert "prefers-reduced-motion:reduce" in js
    assert "behavior: \"smooth\"" not in js


def test_no_new_dependencies_or_network():
    js = _script()
    assert "http://" not in js and "https://" not in js and "fetch(" not in js


def test_run_tour_default_and_button_replay(monkeypatch):
    sent = {}
    monkeypatch.setattr(tour.components, "html", lambda html, height=0: sent.update(html=html, height=height))
    monkeypatch.setattr(tour.st, "session_state", {"tour_nonce": 3})
    tour.run_tour("gauge", [{"title": "a", "body": "b"}])
    assert '"nonce": 3' in sent["html"] and sent["height"] == 0


def test_optional_and_phone_steps_supported():
    js = _script()
    assert "st.optional" in js and "sel_phone" in js and "body_phone" in js


def test_dashboard_tour_targets_exist_in_markup():
    import pathlib
    src = pathlib.Path(tour.__file__).with_name("dashboard.py").read_text()
    assert '".g-read"' in src and '".g-charts"' in src and "stVegaLiteChart" not in src
    assert len(re.findall(r'\{"sel"|\{"title"', src[src.index("run_tour("):])) >= 4
