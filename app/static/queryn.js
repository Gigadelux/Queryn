/* Queryn engine — tiny client glue (no build step).
 *
 * 1. Modal: any [data-modal-src] button loads that URL into the shared <dialog>.
 * 2. Live progress: a #progress card with data-live="1" opens an EventSource on
 *    /jobs/<id>/stream and updates the bar *in place*, so the CSS width
 *    transition animates instead of the element being swapped every tick.
 *    Falls back to HTMX polling if SSE isn't available.
 */
(function () {
  "use strict";

  // ---- modal ---------------------------------------------------------------
  function modal() { return document.getElementById("modal"); }

  function openModal(url) {
    const dlg = modal();
    if (!dlg || !window.htmx) return;
    htmx.ajax("GET", url, { target: "#modal-body", swap: "innerHTML" }).then(function () {
      if (!dlg.open) dlg.showModal();
      const first = dlg.querySelector("select, input:not([type=hidden]), button.btn-primary");
      if (first) first.focus();
    });
  }

  document.addEventListener("click", function (e) {
    const opener = e.target.closest("[data-modal-src]");
    if (opener) { e.preventDefault(); openModal(opener.getAttribute("data-modal-src")); return; }
    if (e.target.closest("[data-modal-close]")) { const d = modal(); if (d) d.close(); }
  });

  document.addEventListener("click", function (e) {
    const d = modal();
    if (d && e.target === d) d.close();          // click on the backdrop
  });

  // Fragments can ask for the modal: <div data-open-modal> after a swap.
  document.addEventListener("htmx:afterSwap", function (e) {
    if (e.detail.target && e.detail.target.id === "modal-body") {
      const d = modal();
      if (d && !d.open) d.showModal();
    }
  });

  // ---- live progress ---------------------------------------------------------
  const TERMINAL = ["done", "failed", "cancelled", "interrupted"];

  function setText(root, key, value) {
    root.querySelectorAll('[data-bind="' + key + '"]').forEach(function (el) {
      el.textContent = value;
    });
  }

  function refresh(selector, url) {
    const el = document.querySelector(selector);
    if (el && window.htmx) htmx.ajax("GET", url, { target: selector, swap: "outerHTML" });
  }

  function attach(card) {
    if (!card || card.dataset.attached === "1") return;
    card.dataset.attached = "1";
    const jobId = card.dataset.job;
    if (card.dataset.live !== "1") return;

    let lastStatus = card.dataset.status;
    let lastPhase = card.dataset.phase;
    let lastMsg = null;

    function apply(p) {
      const bar = card.querySelector(".bar > span");
      if (bar) bar.style.width = p.pct + "%";
      setText(card, "pct", p.pct + "%");
      ["rows_done", "rows_total", "rate", "eta", "cost", "cos", "phase", "batch_size"]
        .forEach(function (k) { setText(card, k, p[k]); });
      const msg = card.querySelector('[data-bind="message"]');
      if (msg && p.message) { msg.textContent = p.message; msg.hidden = false; }

      card.querySelectorAll(".phases .phase").forEach(function (li, i) {
        li.className = "phase phase-" + (p.steps[i] || "pending");
      });

      if (p.message && p.message !== lastMsg) {
        const log = card.querySelector(".log ul");
        if (log) {
          const li = document.createElement("li");
          li.innerHTML = '<span class="mono faint"></span> <span class="badge badge-sm"></span> ';
          li.children[0].textContent = new Date().toTimeString().slice(0, 8);
          li.children[1].textContent = p.phase;
          li.appendChild(document.createTextNode(p.message));
          log.prepend(li);
          while (log.children.length > 40) log.lastChild.remove();
        }
        lastMsg = p.message;
      }

      if (p.status !== lastStatus) {
        card.className = card.className.replace(/status-\S+/, "status-" + p.status);
        setText(document, "job_status", p.status);
        document.querySelectorAll("[data-status-badge]").forEach(function (b) {
          b.className = "badge badge-" + p.status;
        });
        refresh("#dock", "/jobs/" + jobId + "/dock");
        lastStatus = p.status;
      }
      if (p.phase !== lastPhase) { lastPhase = p.phase; }
    }

    function poll() {
      // Fallback: re-render the fragment every 2 s while the job is live.
      const timer = setInterval(function () {
        const cur = document.getElementById("progress");
        if (!cur || TERMINAL.indexOf(cur.dataset.status) !== -1) { clearInterval(timer); return; }
        refresh("#progress", "/jobs/" + jobId + "/progress");
      }, 2000);
    }

    if (!window.EventSource) { poll(); return; }
    const es = new EventSource("/jobs/" + jobId + "/stream");
    let failures = 0;
    es.addEventListener("progress", function (ev) {
      failures = 0;
      try { apply(JSON.parse(ev.data)); } catch (err) { /* ignore a bad frame */ }
    });
    es.addEventListener("end", function () {
      es.close();
      refresh("#progress", "/jobs/" + jobId + "/progress");   // final sparkline + log
      refresh("#dock", "/jobs/" + jobId + "/dock");
    });
    es.onerror = function () {
      failures += 1;
      if (failures > 3) { es.close(); poll(); }
    };
  }

  function scan() { attach(document.getElementById("progress")); }
  document.addEventListener("DOMContentLoaded", scan);
  document.addEventListener("htmx:afterSettle", scan);
})();
