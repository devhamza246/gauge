"""Guided tour for Streamlit apps: dims the page, highlights real widgets one by one and explains each in a popup.

    from tour import run_tour
    run_tour("askbase", [{"sel": '[data-testid="stSidebar"]', "title": "...", "body": "..."}, ...])

A step targets an element by CSS selector `sel`, optionally narrowed with `text` (the first matching element whose text contains it).
A step with no match is shown centred, so a missing widget never breaks the tour; mark it "optional": True to skip it instead.
A step may also carry "sel_phone" / "body_phone", used at 600px wide or less. It starts by itself on a visitor's first visit
(remembered in the browser's localStorage) and again whenever st.session_state["tour_nonce"] changes (the "Take the tour" button).
Nothing is sent anywhere: it is plain DOM code running in the visitor's browser.
"""
from __future__ import annotations

import json

import streamlit as st
import streamlit.components.v1 as components

_JS = r"""
<script>
(function () {
  const cfg = __CFG__;
  let P; try { P = window.parent; P.document.body; } catch (e) { return; }
  const D = P.document;
  const seenKey = cfg.id + "-tour-seen";
  let seen = false;
  try { seen = !!(P.localStorage.getItem(seenKey) || P.localStorage.getItem("tour-seen-" + cfg.id)); } catch (e) {}
  const nonceKey = "__tourNonce_" + cfg.id;
  const manual = cfg.nonce && P[nonceKey] !== cfg.nonce;
  P[nonceKey] = cfg.nonce;
  if (!manual && (seen || D.getElementById("tour-root"))) return;
  if (D.getElementById("tour-root")) D.getElementById("tour-root").remove();
  if (D.getElementById("tour-css")) D.getElementById("tour-css").remove();

  const opener = D.activeElement;
  const css = D.createElement("style"); css.id = "tour-css";
  css.textContent = `
  #tour-root{position:fixed;inset:0;z-index:2147483000;pointer-events:none;font-family:Archivo,system-ui,-apple-system,Segoe UI,sans-serif}
  #tour-block{position:fixed;inset:0;pointer-events:auto}
  #tour-hole{position:fixed;border-radius:0;box-shadow:0 0 0 9999px rgba(22,33,43,.66),0 0 0 3px #F2B705;transition:top .25s ease,left .25s ease,width .25s ease,height .25s ease;pointer-events:none}
  #tour-card{position:fixed;width:min(340px,calc(100vw - 24px));background:#F6F8F8;color:#16212B;border-radius:0;border:2px solid #16212B;border-left:8px solid #F2B705;padding:16px 16px 12px;
    box-shadow:6px 6px 0 rgba(22,33,43,.35);pointer-events:auto;line-height:1.45;box-sizing:border-box}
  #tour-card h4{margin:0 0 6px;font-size:16px}
  #tour-card p{margin:0 0 12px;font-size:14px;color:#2B3944}
  #tour-dots{display:flex;gap:4px;margin:0 0 10px}
  #tour-dots i{flex:1;height:3px;background:#C9D1D6}
  #tour-dots i.on{background:#F2B705}
  #tour-bar{display:flex;align-items:center;gap:8px}
  #tour-bar .n{flex:1;font-size:12px;color:#55626D}
  #tour-card button{font:inherit;font-size:13px;border-radius:0;padding:6px 12px;min-height:36px;border:1.5px solid #16212B;background:#F6F8F8;color:#16212B;font-weight:600;cursor:pointer}
  #tour-card button.p{background:#F2B705;border-color:#16212B;color:#16212B}
  #tour-card button:focus-visible{outline:3px solid #16212B;outline-offset:2px}
  #tour-card button.s{border:none;background:none;color:#55626D;text-decoration:underline;padding:6px 4px}
  #tour-live{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
  @keyframes tour-in{from{opacity:0;transform:translateY(8px)}}
  #tour-card{animation:tour-in .28s cubic-bezier(.22,1,.36,1) backwards}
  @media (max-width:600px){#tour-card{left:8px!important;right:8px;top:auto!important;bottom:8px;width:auto;padding:14px 14px 10px}#tour-card button{min-height:44px;padding:8px 14px}}
  @media (prefers-reduced-motion:reduce){#tour-hole{transition:none}#tour-card{animation:none}}`;
  D.head.appendChild(css);

  const root = D.createElement("div"); root.id = "tour-root";
  root.innerHTML = '<div id="tour-block"></div><div id="tour-hole"></div><div id="tour-live" aria-live="polite"></div>' +
    '<div id="tour-card" role="dialog" aria-modal="true" aria-labelledby="tour-title" aria-describedby="tour-body">' +
    '<div id="tour-dots" aria-hidden="true"></div><h4 id="tour-title"></h4><p id="tour-body"></p><div id="tour-bar">' +
    '<span class="n"></span><button class="s" type="button">Skip</button><button class="b" type="button">Back</button>' +
    '<button class="p" type="button">Next</button></div></div>';
  D.body.appendChild(root);
  const hole = root.querySelector("#tour-hole"), card = root.querySelector("#tour-card"), live = root.querySelector("#tour-live");
  const h4 = card.querySelector("h4"), para = card.querySelector("p"), num = card.querySelector(".n"), dots = card.querySelector("#tour-dots");
  const bSkip = card.querySelector(".s"), bBack = card.querySelector(".b"), bNext = card.querySelector(".p");
  let steps = cfg.steps, i = 0;
  const isPhone = () => P.innerWidth <= 600;

  function find(step) {
    const sel = isPhone() && step.sel_phone ? step.sel_phone : step.sel;  // phone may need another target (e.g. the sidebar is collapsed)
    if (!sel) return null;
    const all = Array.from(D.querySelectorAll(sel));
    const hit = step.text ? all.find(e => (e.textContent || "").toLowerCase().includes(step.text.toLowerCase())) : all[0];
    return hit || null;
  }
  function scroller(el) {
    for (let n = el.parentElement; n && n !== D.body; n = n.parentElement) {
      const oy = P.getComputedStyle(n).overflowY;
      if ((oy === "auto" || oy === "scroll") && n.scrollHeight > n.clientHeight) return n;
    }
    return null;
  }
  function finish() {
    try { P.localStorage.setItem(seenKey, "1"); } catch (e) {}
    root.remove(); css.remove(); D.removeEventListener("keydown", onKey, true);
    P.removeEventListener("resize", onResize);
    try { if (opener && opener.isConnected && opener.focus) opener.focus({preventScroll: true}); } catch (e) {}  // restore focus
  }
  function onKey(ev) {
    if (ev.key === "Escape") { ev.preventDefault(); finish(); }
    else if (ev.key === "ArrowRight") { ev.preventDefault(); go(1); }
    else if (ev.key === "ArrowLeft") { ev.preventDefault(); go(-1); }
    else if (ev.key === "Tab") {  // focus trap: Tab cycles inside the card
      const f = Array.from(card.querySelectorAll("button")).filter(b => b.style.visibility !== "hidden");
      const at = f.indexOf(D.activeElement);
      ev.preventDefault();
      f[(at + (ev.shiftKey ? -1 : 1) + f.length) % f.length].focus();
    }
  }
  function onResize() { if (D.getElementById("tour-root")) show(); }
  function show() {
    const step = steps[i], el = find(step);
    h4.textContent = step.title; para.textContent = isPhone() && step.body_phone ? step.body_phone : step.body;
    num.textContent = "Step " + (i + 1) + " of " + steps.length;
    Array.from(dots.children).forEach((d, k) => d.className = k <= i ? "on" : "");
    live.textContent = "Step " + (i + 1) + " of " + steps.length + ": " + step.title + ". " + para.textContent;
    bBack.style.visibility = i === 0 ? "hidden" : "visible";
    bNext.textContent = i === steps.length - 1 ? "Done" : "Next";
    const vw = P.innerWidth, vh = P.innerHeight, phone = isPhone();
    const cw = card.offsetWidth || 340, ch = card.offsetHeight || 160;
    root.querySelector("#tour-block").style.background = "transparent";
    if (el) {
      const sc = scroller(el);
      el.scrollIntoView({block: phone ? "start" : "center", behavior: "auto"});
      if (phone && sc) sc.scrollTop = Math.max(0, sc.scrollTop - 76);  // clear the fixed header; the docked card owns the bottom
      const r = el.getBoundingClientRect(), pad = 6;
      const top = Math.max(4, r.top - pad), left = Math.max(4, r.left - pad);
      const floor = phone ? vh - ch - 20 : vh - 4;  // keep the spotlight clear of a docked card
      hole.style.display = "block";
      hole.style.top = top + "px"; hole.style.left = left + "px";
      hole.style.width = Math.min(vw - left - 4, r.width + pad * 2) + "px";
      hole.style.height = Math.max(24, Math.min(floor - top, r.height + pad * 2)) + "px";
      if (!phone) {
        let cy = r.bottom + 14; if (cy + ch > vh - 8) cy = Math.max(8, r.top - ch - 14);
        if (cy < 8 || cy + ch > vh - 8) cy = Math.max(8, vh - ch - 12);
        let cx = Math.min(Math.max(12, r.left), vw - cw - 12);
        if (r.width < vw * 0.4 && r.right + cw + 24 < vw) {  // a narrow target (e.g. in the sidebar): put the card beside it
          cx = r.right + 20; cy = Math.min(Math.max(8, r.top + r.height / 2 - ch / 2), vh - ch - 8);
        }
        card.style.top = cy + "px"; card.style.left = cx + "px";
      }
    } else {
      hole.style.display = "none";
      root.querySelector("#tour-block").style.background = "rgba(22,33,43,.66)";
      if (!phone) { card.style.top = Math.max(12, (vh - ch) / 2) + "px"; card.style.left = Math.max(12, (vw - cw) / 2) + "px"; }
    }
    bNext.focus({preventScroll: true});
  }
  function go(d) { const n = i + d; if (n < 0) return; if (n >= steps.length) return finish(); i = n; show(); }
  bSkip.onclick = finish; bBack.onclick = () => go(-1); bNext.onclick = () => go(1);
  D.addEventListener("keydown", onKey, true);
  P.addEventListener("resize", onResize);
  function start() {
    steps = cfg.steps.filter(st => !st.optional || find(st));  // an optional step is skipped when its widget is not on the page
    dots.innerHTML = steps.map(() => "<i></i>").join("");
    show();
  }
  setTimeout(start, cfg.delay || 700);
})();
</script>
"""


def run_tour(tour_id: str, steps: list[dict], delay_ms: int = 700) -> None:
    """Inject the tour. Call once per script run, after the widgets it points at have been drawn."""
    cfg = {"id": tour_id, "steps": steps, "nonce": st.session_state.get("tour_nonce", 0), "delay": delay_ms}
    components.html(_JS.replace("__CFG__", json.dumps(cfg)), height=0)


def tour_button(label: str = "Take the tour") -> None:
    """A sidebar/page button that restarts the tour."""
    if st.button(label, use_container_width=True, key="tour_btn"):
        st.session_state["tour_nonce"] = st.session_state.get("tour_nonce", 0) + 1
        st.rerun()
