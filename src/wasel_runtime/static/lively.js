// WASEL operations pages: the lively style, step B (lively plan L2, L3, L5, L7).
// Every page works without this script. It asks /operations/pulse every 10 seconds while the
// tab is visible and moves only what really changed. It never builds HTML from data: it sets
// text, or swaps in parts of the page the server made and escaped. Anything that needs a
// person ("needs you") is never given a motion class. Motion stops when the computer asks for
// reduced motion or the Calm switch is on.
(() => {
  "use strict";
  const ASK_EVERY = 10000;
  const root = document.documentElement;
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)");
  const remember = {
    get(key) {
      try { return window.localStorage.getItem(key); } catch (e) { return null; }
    },
    set(key, value) {
      try { window.localStorage.setItem(key, value); } catch (e) { /* not kept */ }
    },
  };
  const still = () => root.classList.contains("calm") || reduce.matches;
  if (remember.get("wasel-calm") === "1") root.classList.add("calm");

  // The top bar: whether the agent is working, and the Calm switch.
  const bar = document.querySelector(".topbar");
  let agent = null;
  if (bar) {
    agent = document.createElement("span");
    agent.className = "agent";
    agent.setAttribute("role", "status");
    agent.dataset.working = "false";
    const beat = document.createElement("span");
    beat.className = "beat";
    beat.setAttribute("aria-hidden", "true");
    const words = document.createElement("span");
    words.className = "words";
    words.textContent = "Agent idle";
    agent.append(beat, words);
    const calm = document.createElement("button");
    calm.type = "button";
    calm.className = "calm-switch";
    calm.textContent = "Calm";
    calm.title = "Stop all motion on these pages (remembered on this browser)";
    const showCalm = () => calm.setAttribute("aria-pressed", String(root.classList.contains("calm")));
    showCalm();
    calm.addEventListener("click", () => {
      root.classList.toggle("calm");
      remember.set("wasel-calm", root.classList.contains("calm") ? "1" : "0");
      showCalm();
    });
    bar.append(agent, calm);
  }
  function setWorking(on) {
    if (!agent) return;
    agent.dataset.working = String(Boolean(on));
    agent.querySelector(".words").textContent = on ? "Agent working" : "Agent idle";
  }

  // Live times: "5 min ago" after a waiting-since time, "in 12 min" after a next check.
  function ago(ms) {
    const minutes = Math.round(Math.abs(ms) / 60000);
    if (minutes < 1) return "under a minute";
    if (minutes < 60) return minutes + " min";
    const hours = Math.floor(minutes / 60);
    if (hours < 48) return hours + " h " + (minutes % 60) + " min";
    return Math.floor(hours / 24) + " days";
  }
  function liveTimes() {
    const now = Date.now();
    document.querySelectorAll("time[data-rel]").forEach((time) => {
      const at = Date.parse(time.getAttribute("datetime"));
      if (Number.isNaN(at)) return;
      let rel = time.nextElementSibling;
      if (!rel || !rel.classList.contains("rel")) {
        rel = document.createElement("span");
        rel.className = "rel";
        time.after(rel);
      }
      const diff = at - now;
      let text;
      if (time.dataset.rel === "until") text = diff > 0 ? "in " + ago(diff) : "due now";
      else text = diff < 0 ? ago(diff) + " ago" : "just now";
      rel.textContent = " (" + text + ")";
    });
  }

  // Counters tick from the old number to the new one; never from zero on load.
  function tick(element, from, to) {
    element.dataset.value = String(to);
    if (still() || from === to) { element.textContent = String(to); return; }
    const start = performance.now();
    const step = (now) => {
      const part = Math.min(1, (now - start) / 600);
      element.textContent = String(Math.round(from + (to - from) * part));
      if (part < 1) window.requestAnimationFrame(step);
    };
    window.requestAnimationFrame(step);
  }

  function mark(element, name) {
    if (!element || element.closest(".needs-you")) return; // needs you stays still
    element.classList.add(name);
    window.setTimeout(() => element.classList.remove(name), still() ? 6000 : 1800);
  }

  function places(part) {
    const found = new Map();
    part.querySelectorAll("[data-case]").forEach((el) => {
      found.set(el.dataset.case + "|" + el.tagName, {
        rect: el.getBoundingClientRect(),
        step: el.dataset.step,
      });
    });
    return found;
  }

  let waiting = null;
  function busy(part) {
    const active = document.activeElement;
    return active && active !== document.body && part.contains(active);
  }

  // Swap one part for the server's new copy, then move what changed.
  function swap(selector, fresh) {
    const old = document.querySelector(selector);
    const next = fresh.querySelector(selector);
    if (!old || !next) return false;
    if (busy(old)) return true; // someone is using it; offer "show" instead
    const before = places(old);
    const counts = new Map();
    old.querySelectorAll("[data-count] .n").forEach((n) => {
      counts.set(n.parentElement.dataset.count, Number(n.dataset.value));
    });
    const seen = new Set();
    old.querySelectorAll("[data-event]").forEach((li) => seen.add(li.dataset.event));
    const lines = old.querySelectorAll("ol.timeline > li").length;
    old.replaceWith(next);

    next.querySelectorAll("[data-count] .n").forEach((n) => {
      const name = n.parentElement.dataset.count;
      const to = Number(n.dataset.value);
      if (counts.has(name) && counts.get(name) !== to) {
        tick(n, counts.get(name), to);
        mark(n.parentElement, "changed");
      }
    });
    next.querySelectorAll("[data-case]").forEach((el) => {
      if (el.closest(".needs-you") || el.classList.contains("needs-you")) return;
      const was = before.get(el.dataset.case + "|" + el.tagName);
      if (!was) { mark(el, "arrived"); return; }
      if (was.step !== undefined && was.step !== el.dataset.step) mark(el, "advanced");
      if (still()) return;
      const now = el.getBoundingClientRect();
      const dx = was.rect.left - now.left;
      const dy = was.rect.top - now.top;
      if ((dx || dy) && el.animate) {
        el.animate(
          [{ transform: `translate(${dx}px, ${dy}px)` }, { transform: "none" }],
          { duration: 550, easing: "ease-out" },
        );
      }
    });
    next.querySelectorAll("[data-event]").forEach((li) => {
      if (seen.size && !seen.has(li.dataset.event)) mark(li, "arrived");
    });
    next.querySelectorAll("ol.timeline > li").forEach((li, n) => {
      if (n >= lines) mark(li, "arrived");
    });
    return false;
  }

  const PARTS = [".counts", ".pipeline", "#cases", "#activity", "ol.timeline"];
  async function refresh() {
    let html;
    try {
      const reply = await fetch(window.location.href, { cache: "no-store" });
      if (!reply.ok) return;
      html = await reply.text();
    } catch (e) { return; }
    const fresh = new DOMParser().parseFromString(html, "text/html");
    let held = false;
    PARTS.forEach((selector) => { held = swap(selector, fresh) || held; });
    liveTimes();
    if (held) offer();
    else if (waiting) { waiting.remove(); waiting = null; }
  }
  function offer() {
    if (waiting) return;
    waiting = document.createElement("p");
    waiting.className = "updated-note";
    waiting.setAttribute("role", "status");
    const show = document.createElement("button");
    show.type = "button";
    show.textContent = "Updated — show";
    show.addEventListener("click", () => {
      if (document.activeElement) document.activeElement.blur();
      refresh();
    });
    waiting.append(show);
    const heading = document.querySelector("h1");
    if (heading) heading.after(waiting);
  }

  // Service targets: a target turning from missed or at risk to met is a real change seen
  // between two asks; its section gets a short highlight.
  let targets = null;
  function targetsChanged(now) {
    if (!now) return;
    if (targets) {
      Object.keys(now).forEach((key) => {
        if (now[key] === "met" && targets[key] && targets[key] !== "met") {
          mark(document.getElementById("targets"), "changed");
        }
      });
    }
    targets = now;
  }

  let signature = null;
  let asking = false;
  async function ask() {
    if (document.hidden || asking) return;
    asking = true;
    try {
      const reply = await fetch("/operations/pulse", { cache: "no-store" });
      if (!reply.ok) return;
      const pulse = await reply.json();
      setWorking(pulse.working);
      targetsChanged(pulse.targets);
      if (signature !== null && pulse.signature !== signature) await refresh();
      signature = pulse.signature;
    } catch (e) {
      /* the next ask tries again */
    } finally {
      asking = false;
    }
  }

  liveTimes();
  window.setInterval(liveTimes, 30000);
  window.setInterval(ask, ASK_EVERY);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) ask(); });
  ask();
})();
