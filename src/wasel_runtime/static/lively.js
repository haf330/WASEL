// WASEL operations pages: the lively style, steps B and C (lively plan L2, L3, L5, L7).
// Every page works without this script. It asks /operations/pulse every 10 seconds while the
// tab is visible and moves only what really changed. It never builds HTML from data: it sets
// text, or swaps in parts of the page the server made and escaped. Anything that needs a
// person ("needs you") is never given a motion class. Motion stops when the computer asks for
// reduced motion or the Calm switch is on.
(() => {
  "use strict";
  const ASK_EVERY = 10000;
  const root = document.documentElement;
  const sidebar = document.querySelector(".admin-sidebar");
  if (sidebar) {
    const menu = sidebar.querySelector(".admin-menu");
    const links = sidebar.querySelector(".admin-links");
    sidebar.dataset.collapsible = "";
    menu.hidden = false;
    menu.addEventListener("click", () => {
      menu.setAttribute("aria-expanded", String(menu.getAttribute("aria-expanded") !== "true"));
    });
    links.addEventListener("click", (event) => {
      if (event.target.closest("a")) {
        if (menu.getAttribute("aria-expanded") === "true" && menu.getClientRects().length) {
          menu.focus({ preventScroll: true });
        }
        menu.setAttribute("aria-expanded", "false");
      }
    });
    const page = links.querySelector("a[aria-current='page']");
    const sections = page?.parentElement.querySelectorAll(".admin-sections a");
    if (sections?.length) {
      const updateLocation = () => {
        const target = document.getElementById(window.location.hash.slice(1));
        // Older deep links (like #change-requests) still select their enclosing section.
        const section = Array.from(sections).find((link) =>
          document.getElementById(link.hash.slice(1))?.contains(target));
        for (const link of [page, ...sections]) link.removeAttribute("aria-current");
        (section || page).setAttribute("aria-current", section ? "location" : "page");
      };
      updateLocation();
      window.addEventListener("hashchange", updateLocation);
    }
  }
  // The case page's timeline filter (owner, 2026-12-02). The choice sits on the section, so
  // the live refresh that swaps the list keeps it.
  const timeline = document.getElementById("timeline");
  const filter = timeline && timeline.querySelector(".tl-filter");
  if (filter) {
    filter.hidden = false;
    filter.addEventListener("click", (event) => {
      const button = event.target.closest("button[data-show]");
      if (!button) return;
      timeline.dataset.show = button.dataset.show;
      filter.querySelectorAll("button").forEach((other) => {
        other.setAttribute("aria-pressed", String(other === button));
      });
    });
  }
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
  const onHome = document.body.classList.contains("operations-home");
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
  function setWorking(on, watching) {
    if (!agent) return;
    watching = onHome && watching;
    agent.dataset.working = String(Boolean(on));
    agent.dataset.watching = String(Boolean(watching));
    agent.querySelector(".words").textContent = on ? "Agent working"
      : watching ? "Agent watching" : "Agent idle";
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
  function liveTimes(waitsOnly = false) {
    if (document.hidden) return;
    const now = Date.now();
    document.querySelectorAll(waitsOnly ? "time[data-wait]" : "time[data-rel]").forEach((time) => {
      const at = Date.parse(time.getAttribute("datetime"));
      if (Number.isNaN(at)) return;
      const diff = at - now;
      if (waitsOnly && (diff > 0 || diff < -61000)) return;
      let rel = time.nextElementSibling;
      if (!rel || !rel.classList.contains("rel")) {
        rel = document.createElement("span");
        rel.className = "rel";
        time.after(rel);
      }
      let text;
      if (time.dataset.rel === "until") text = diff > 0 ? "in " + ago(diff) : "due now";
      else if (time.hasAttribute("data-wait") && diff <= 0 && diff > -60000) {
        text = Math.floor(-diff / 1000) + " s ago";
      }
      else text = diff < 0 ? ago(diff) + " ago" : "just now";
      const shown = " (" + text + ")";
      if (rel.textContent !== shown) rel.textContent = shown;
    });
    if (waitsOnly) return;
    document.querySelectorAll(".pipeline [data-due]").forEach((dot) => {
      const start = Date.parse(dot.dataset.start);
      const due = Date.parse(dot.dataset.due);
      const progress = due <= start ? 1 : Math.min(1, Math.max(0, (now - start) / (due - start)));
      if (Number.isFinite(progress)) dot.style.setProperty("--due-offset", (8 * progress) + "px");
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

  function mark(element, name, ms) {
    if (!element || element.closest(".needs-you")) return; // needs you stays still
    element.classList.add(name);
    window.setTimeout(() => element.classList.remove(name), ms || (still() ? 6000 : 1800));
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
  // A part someone is using: focus inside it, or typed or changed form fields.
  function busy(part) {
    const active = document.activeElement;
    if (active && active !== document.body && part.contains(active)) return true;
    return Array.from(part.querySelectorAll("input, textarea, select")).some((field) => {
      if (field.type === "hidden") return false;
      if (field.tagName === "SELECT") {
        return Array.from(field.options).some((o) => o.selected !== o.defaultSelected);
      }
      if (field.type === "checkbox" || field.type === "radio") {
        return field.checked !== field.defaultChecked;
      }
      return field.value !== field.defaultValue;
    });
  }

  // Swap one part for the server's new copy, then move what changed.
  function swap(selector, fresh, force) {
    const old = document.querySelector(selector);
    const next = fresh.querySelector(selector);
    if (!old || !next) return false;
    if (!force && busy(old)) return true; // someone is using it; offer "show" instead
    const before = places(old);
    const counts = new Map();
    old.querySelectorAll("[data-count] .n").forEach((n) => {
      counts.set(n.parentElement.dataset.count, Number(n.dataset.value));
    });
    const seen = new Set();
    old.querySelectorAll("[data-event]").forEach((li) => seen.add(li.dataset.event));
    const lines = old.querySelectorAll("ol.timeline li.ev").length;
    old.replaceWith(next);

    next.querySelectorAll("[data-count] .n").forEach((n) => {
      const name = n.parentElement.dataset.count;
      const to = Number(n.dataset.value);
      if (counts.has(name) && counts.get(name) !== to) {
        const from = counts.get(name);
        tick(n, from, to);
        mark(n.parentElement, "changed");
        if (name === "Day streak" && to > from) mark(n, "bump", 900);
        if (name === "Day streak" && to === 0 && from > 0) {
          const note = document.createElement("span");
          note.className = "reset";
          note.textContent = "Streak reset";
          n.parentElement.append(note);
        }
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
    next.querySelectorAll("ol.timeline li.ev").forEach((li, n) => {
      if (n >= lines) mark(li, "arrived");
    });
    return false;
  }

  const PARTS = [
    ".counts", "#overview-metrics", "#case-route", "#system-status", "#system-queues", "#cases", "#activity",
    ".case-detail .case-head .state", ".case-detail .stages",
    ".case-detail [aria-labelledby='now-title']", "ol.timeline",
    "#release-banner", "#part-release", "#part-targets", "#part-test-results",
  ];
  const pause = (ms) => new Promise((done) => window.setTimeout(done, ms));

  // Step C: a closing case glows with a check mark, its dot glides to "Closed today", and then
  // it leaves the list. About one second; it never covers anything else.
  async function closing(fresh) {
    if (still()) return;
    const lane = document.querySelector(".pipeline li:last-child");
    let any = false;
    fresh.forEach((event) => {
      if (event.kind !== "closed" || !event.case_id) return;
      document.querySelectorAll("[data-case]").forEach((el) => {
        if (el.dataset.case !== event.case_id) return;
        if (el.classList.contains("needs-you") || el.closest(".needs-you")) return;
        any = true;
        if (el.classList.contains("dot") && lane && el.animate) {
          const from = el.getBoundingClientRect();
          const to = lane.getBoundingClientRect();
          el.animate(
            [
              { transform: "none", opacity: 1 },
              {
                transform: `translate(${to.left + 16 - from.left}px, ${to.top + 30 - from.top}px)`,
                opacity: 0.2,
              },
            ],
            { duration: 850, easing: "cubic-bezier(.77,0,.175,1)", fill: "forwards" },
          );
        } else {
          el.classList.add("closing");
        }
      });
    });
    if (any) await pause(900);
  }

  // Step C: a release, a saved test run or a target turning met gets a short highlight.
  // A part left as it was (someone is using it) gets its moment when "show" is pressed.
  function moments(fresh, targetMet, held) {
    const moment = (id) => {
      if (held.has("#" + id)) return false;
      mark(document.getElementById(id), "moment", 2600);
      return true;
    };
    const later = fresh.filter((event) => {
      if (event.kind === "release") return !moment("part-release");
      if (event.kind === "run") return !moment("part-test-results");
      return false;
    });
    return { news: later, targetMet: Boolean(targetMet) && !moment("part-targets") };
  }

  let owed = { news: [], targetMet: false };
  async function refresh(news, targetMet, force) {
    await closing(news || []);
    let html;
    try {
      const reply = await fetch(window.location.href, { cache: "no-store" });
      if (!reply.ok) return;
      html = await reply.text();
    } catch (e) { return; }
    const fresh = new DOMParser().parseFromString(html, "text/html");
    const held = new Set(PARTS.filter((selector) => swap(selector, fresh, force)));
    liveTimes();
    const left = moments((news || []).concat(owed.news), targetMet || owed.targetMet, held);
    owed = left;
    if (held.size) offer();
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
      refresh([], false, true);
    });
    waiting.append(show);
    const heading = document.querySelector("h1");
    if (heading) heading.after(waiting);
  }

  // Service targets: a target turning from missed or at risk to met is a real change seen
  // between two asks; its section is refreshed and gets a short highlight.
  let targets = null;
  function targetMet(now) {
    if (!now) return false;
    const met = Boolean(targets) && Object.keys(now).some(
      (key) => now[key] === "met" && targets[key] && targets[key] !== "met",
    );
    const changed = Boolean(targets) && JSON.stringify(now) !== JSON.stringify(targets);
    targets = now;
    return met ? "met" : changed;
  }

  let signature = null;
  let shown = null;
  let asking = false;
  async function ask() {
    if (document.hidden || asking) return;
    asking = true;
    try {
      const reply = await fetch("/operations/pulse", { cache: "no-store" });
      if (!reply.ok) return;
      const pulse = await reply.json();
      setWorking(pulse.working, pulse.watching);
      const target = targetMet(pulse.targets);
      const fresh = shown ? pulse.events.filter((event) => !shown.has(event.id)) : [];
      shown = new Set(pulse.events.map((event) => event.id));
      if ((signature !== null && pulse.signature !== signature) || target) {
        await refresh(fresh, target === "met");
      }
      signature = pulse.signature;
    } catch (e) {
      /* the next ask tries again */
    } finally {
      asking = false;
    }
  }

  liveTimes();
  if (onHome) window.setInterval(() => liveTimes(true), 1000);
  window.setInterval(liveTimes, 30000);
  window.setInterval(ask, ASK_EVERY);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) ask(); });
  ask();
})();
