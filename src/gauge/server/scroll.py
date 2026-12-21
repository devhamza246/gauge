"""Bring a freshly finished live run into view (smooth, unless the visitor asked for reduced motion)."""
from __future__ import annotations

import streamlit.components.v1 as components

RESULT_KEY = "live_result"
RESULT_SELECTOR = ".st-key-" + RESULT_KEY

# Runs in the zero-height component iframe and reaches the page through window.parent (same origin).
# No-ops when the result is already on screen; stops as soon as the visitor scrolls, taps or presses a key;
# focus moves to the result without scrolling so keyboard and screen-reader users land there.
# Streamlit scrolls an inner container, not the window, hence scrollIntoView; the margin clears the 60px opaque header.
SCRIPT = """<script>
(function () {
  var P = window.parent, D = P.document, tries = 0, stopped = false, focused = false, TOP = 84;
  var reduce = P.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var stop = function () { stopped = true; };
  ["wheel", "touchstart", "keydown", "mousedown"].forEach(function (t) { P.addEventListener(t, stop, {once: true, passive: true}); });
  function go() {
    if (stopped || tries++ > 12) return;
    var el = D.querySelector("__SEL__");
    if (el) {
      el.style.scrollMarginTop = TOP + "px";
      var r = el.getBoundingClientRect(), vh = P.innerHeight;
      var visible = tries === 1 && r.top >= 72 && r.top < vh * 0.6;  // already on screen: leave the page alone
      if (!visible && Math.abs(r.top - TOP) > 12) el.scrollIntoView({block: "start", behavior: reduce ? "auto" : "smooth"});
      if (!focused) { focused = true; el.setAttribute("tabindex", "-1"); el.focus({preventScroll: true}); }
      if (visible) return;
    }
    setTimeout(go, 250);  // the page keeps growing while the result renders, so re-aim a few times
  }
  setTimeout(go, 150);
})();
</script>"""


def scroll_to_result() -> None:
    components.html(SCRIPT.replace("__SEL__", RESULT_SELECTOR), height=0)
