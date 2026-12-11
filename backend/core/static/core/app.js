// Invoice-to-Cash v3 motion: reveals, counters, rail tilt, smooth page
// transitions (View Transitions API + fallback), guided walkthrough.
// Content is visible without JS; everything stands down for reduced motion.
(function () {
  "use strict";
  var reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var fine = window.matchMedia("(pointer: fine)").matches;

  /* ---------- entrance reveals ---------- */
  var blocks = document.querySelectorAll(
    ".main > section, .main > .card, .main > .table-wrap, .main > nav.filters," +
    ".hero-copy > *, .rail-stage, .stats, .features, .login-side > *, .login-card"
  );
  if (reduced || !("IntersectionObserver" in window)) {
    blocks.forEach(function (el) { el.classList.add("in"); });
  } else {
    blocks.forEach(function (el, i) {
      el.classList.add("reveal");
      el.style.setProperty("--d", Math.min(i, 8));
    });
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); }
      });
    }, { threshold: 0.06, rootMargin: "0px 0px -3% 0px" });
    blocks.forEach(function (el) { io.observe(el); });
    setTimeout(function () { blocks.forEach(function (el) { el.classList.add("in"); }); }, 1800);
  }

  /* ---------- animated counters (data-count="73" data-suffix=" days") ---------- */
  document.querySelectorAll("[data-count]").forEach(function (el) {
    var target = parseFloat(el.getAttribute("data-count"));
    var suffix = el.getAttribute("data-suffix") || "";
    var prefix = el.getAttribute("data-prefix") || "";
    if (reduced || isNaN(target)) { el.textContent = prefix + target + suffix; return; }
    var start = null, dur = 1300;
    function frame(t) {
      if (!start) start = t;
      var p = Math.min((t - start) / dur, 1);
      var eased = 1 - Math.pow(1 - p, 4);
      el.textContent = prefix + Math.round(target * eased) + suffix;
      if (p < 1) requestAnimationFrame(frame);
    }
    var cio = new IntersectionObserver(function (es) {
      if (es[0].isIntersecting) { requestAnimationFrame(frame); cio.disconnect(); }
    }, { threshold: 0.4 });
    cio.observe(el);
  });

  /* ---------- rail card tilt (lerped, pointer-fine only) ---------- */
  var card = document.querySelector("[data-tilt]");
  if (card && fine && !reduced) {
    var stage = card.parentElement, tx = -6, ty = 3, cx = -6, cy = 3, raf = null;
    function tick() {
      cx += (tx - cx) * 0.1; cy += (ty - cy) * 0.1;
      card.style.transform = "rotateY(" + cx.toFixed(2) + "deg) rotateX(" + cy.toFixed(2) + "deg)";
      if (Math.abs(tx - cx) > 0.02 || Math.abs(ty - cy) > 0.02) raf = requestAnimationFrame(tick);
      else raf = null;
    }
    function kick() { if (!raf) raf = requestAnimationFrame(tick); }
    stage.addEventListener("mousemove", function (e) {
      var r = stage.getBoundingClientRect();
      tx = -6 + ((e.clientX - r.left) / r.width - 0.5) * 10;
      ty = 3 - ((e.clientY - r.top) / r.height - 0.5) * 8;
      kick();
    });
    stage.addEventListener("mouseleave", function () { tx = -6; ty = 3; kick(); });
  }

  /* ---------- smooth page transitions ---------- */
  var bar = document.createElement("div");
  bar.className = "progress"; bar.setAttribute("aria-hidden", "true");
  document.body.appendChild(bar);
  var supportsVT = "startViewTransition" in document;
  document.addEventListener("click", function (e) {
    var a = e.target.closest("a[href]");
    if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var url;
    try { url = new URL(a.href, location.href); } catch (_) { return; }
    if (url.origin !== location.origin || a.target === "_blank") return;
    if (url.pathname === location.pathname && url.hash) return; // in-page anchor
    bar.classList.add("on");
    if (!supportsVT && !reduced) {
      e.preventDefault();
      document.body.classList.add("leaving");
      setTimeout(function () { location.href = url.href; }, 190);
    }
    // With View Transitions, @view-transition in CSS handles cross-document
    // animation natively; the progress bar covers the network wait.
  });
  window.addEventListener("pageshow", function () {
    bar.classList.remove("on");
    document.body.classList.remove("leaving");
  });

  /* ---------- submit loading feedback ---------- */
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function () {
      var btn = form.querySelector("button[type=submit]");
      if (!btn || btn.disabled) return;
      btn.disabled = true;
      btn.innerHTML = '<span class="spin" aria-hidden="true"></span> Working…';
    });
  });

  /* ---------- guided walkthrough ---------- */
  var STEPS = [
    { sel: "[data-tour='kpis']", title: "Your money, at a glance",
      body: "Outstanding, overdue, collected this month and days-sales-outstanding — the four numbers that tell you if buyers are financing themselves with your cash." },
    { sel: "[data-tour='ageing']", title: "Where the money is stuck",
      body: "Ageing buckets show how late each rupee is. Anything past 45 days breaks the MSMED payment mandate — those invoices escalate first." },
    { sel: "[data-tour='risk']", title: "Buyer risk, with reasons",
      body: "Every buyer gets an explainable score. No black box: each point names the behaviour that cost it, so you know who to chase and who to trust." },
    { sel: "[data-tour='extract']", title: "Add an invoice",
      body: "Paste invoice text and the LangChain service extracts GSTIN, taxes and totals with per-field confidence — audited against a gold eval set in CI." },
    { sel: "[data-tour='review']", title: "Review queue",
      body: "Extractions the system refuses to trust land here. You compare source vs fields and approve — a human always has the last word on money." },
    { sel: "[data-tour='recon']", title: "Reconciliation",
      body: "Bank and UPI credits are matched to invoices by amount, UTR, payer name and date, each with reasons and confidence. Nothing applies without your confirmation." },
    { sel: "[data-tour='followups']", title: "Follow-ups that never auto-send",
      body: "The agent drafts escalating reminders, polite nudge to Samadhaan-ready notice. Drafts wait for your approval, every time. That is the whole rail: invoice in, cash out." }
  ];
  var KEY = "itc-tour-done-v3";
  var veil, spot, cardEl, idx = 0, lastFocus = null;

  function visibleTarget(sel) {
    var els = document.querySelectorAll(sel);
    for (var i = 0; i < els.length; i++) {
      var r = els[i].getBoundingClientRect();
      if (r.width > 0 && r.height > 0 && getComputedStyle(els[i]).display !== "none") return els[i];
    }
    return null;
  }
  function buildTour() {
    veil = document.createElement("div"); veil.className = "tour-veil";
    spot = document.createElement("div"); spot.className = "tour-spot";
    cardEl = document.createElement("div"); cardEl.className = "tour-card";
    cardEl.setAttribute("role", "dialog"); cardEl.setAttribute("aria-modal", "true");
    cardEl.setAttribute("aria-label", "Product walkthrough");
    veil.appendChild(spot); veil.appendChild(cardEl);
    document.body.appendChild(veil);
    veil.addEventListener("click", function (e) { if (e.target === veil) endTour(); });
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", place);
  }
  function onKey(e) {
    if (!veil || !veil.classList.contains("on")) return;
    if (e.key === "Escape") endTour();
    if (e.key === "ArrowRight") next();
    if (e.key === "ArrowLeft") prev();
    if (e.key === "Tab") { // keep focus inside the card
      var f = cardEl.querySelectorAll("button");
      var first = f[0], last = f[f.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }
  }
  function render() {
    var s = STEPS[idx];
    var dots = STEPS.map(function (_, i) {
      return '<i class="' + (i <= idx ? "done" : "") + '"></i>';
    }).join("");
    cardEl.innerHTML =
      '<div class="step-no">Walkthrough · ' + (idx + 1) + " of " + STEPS.length + "</div>" +
      "<h2>" + s.title + "</h2><p>" + s.body + "</p>" +
      '<div class="tour-dots" aria-hidden="true">' + dots + "</div>" +
      '<div class="tour-actions">' +
      '<button type="button" class="tour-skip" data-act="skip">Skip tour</button>' +
      '<span class="spacer"></span>' +
      (idx > 0 ? '<button type="button" class="btn btn-sm" data-act="back">Back</button>' : "") +
      '<button type="button" class="btn btn-primary btn-sm" data-act="next">' +
      (idx === STEPS.length - 1 ? "Finish" : "Next") + "</button></div>";
    cardEl.querySelectorAll("button").forEach(function (b) {
      b.addEventListener("click", function () {
        var act = b.getAttribute("data-act");
        if (act === "next") next(); else if (act === "back") prev(); else endTour();
      });
    });
    var primary = cardEl.querySelector("[data-act='next']");
    if (primary) primary.focus({ preventScroll: true });
    place();
  }
  function place() {
    if (!veil || !veil.classList.contains("on")) return;
    var target = visibleTarget(STEPS[idx].sel);
    if (!target) { // step target missing on this page: centre card, no spotlight
      spot.style.opacity = "0";
      cardEl.style.left = "50%"; cardEl.style.top = "50%";
      cardEl.style.transform = "translate(-50%,-50%)";
      return;
    }
    spot.style.opacity = "1";
    target.scrollIntoView({ block: "center", behavior: reduced ? "auto" : "smooth" });
    setTimeout(function () {
      var r = target.getBoundingClientRect(), pad = 10;
      spot.style.left = (r.left - pad) + "px";
      spot.style.top = (r.top - pad) + "px";
      spot.style.width = (r.width + pad * 2) + "px";
      spot.style.height = (r.height + pad * 2) + "px";
      if (window.innerWidth > 820) {
        cardEl.style.transform = "none";
        var cw = 380, ch = cardEl.offsetHeight || 260;
        var left = Math.min(Math.max(r.left, 16), window.innerWidth - cw - 16);
        var top = r.bottom + 22;
        if (top + ch > window.innerHeight - 16) top = Math.max(r.top - ch - 22, 16);
        cardEl.style.left = left + "px";
        cardEl.style.top = top + "px";
      } else {
        cardEl.style.transform = "none"; // CSS bottom-sheet takes over
      }
    }, reduced ? 30 : 380);
  }
  function next() { if (idx < STEPS.length - 1) { idx++; render(); } else endTour(); }
  function prev() { if (idx > 0) { idx--; render(); } }
  function startTour() {
    if (!veil) buildTour();
    lastFocus = document.activeElement;
    idx = 0;
    veil.classList.add("on");
    render();
  }
  function endTour() {
    if (veil) veil.classList.remove("on");
    try { localStorage.setItem(KEY, "1"); } catch (_) {}
    if (lastFocus && lastFocus.focus) lastFocus.focus({ preventScroll: true });
  }
  window.itcTour = startTour;
  document.querySelectorAll("[data-tour-launch]").forEach(function (b) {
    b.addEventListener("click", startTour);
  });
  // First visit to the dashboard: auto-start once.
  if (document.querySelector("[data-tour='kpis']")) {
    var seen = false;
    try { seen = !!localStorage.getItem(KEY); } catch (_) {}
    if (!seen) setTimeout(startTour, reduced ? 400 : 900);
  }
})();
