// A page's guided tour (owner, 2026-12-04), the same idea as the Playground's: the page dims
// and one part at a time is lit, with a card that says what it is for. The steps come from the
// page (`tours.py`). Shown once per page on this browser, replayed from "Take the tour". A step
// whose part is missing is skipped; the dimmed page cannot be clicked; focus stays in the card;
// Escape closes it and focus returns to where it was. Text only, never HTML.
(() => {
  const source = document.querySelector("script[data-tour]");
  if (!source) return;
  let tour;
  try { tour = JSON.parse(source.dataset.tour); } catch (error) { return; }
  const path = location.pathname.replace(/\/+$/, "") || "/";
  const wanted = tour.path.replace(/\/+$/, "");
  if (tour.path.endsWith("/") ? !path.startsWith(tour.path) : path !== wanted) return;
  const SEEN = "tour-seen:" + tour.page;
  const keep = (value) => { try {
    if (value === undefined) return localStorage.getItem(SEEN); localStorage.setItem(SEEN, value);
  } catch (error) { return null; } };
  const make = (tag, cls, text) => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text !== undefined) el.textContent = text;
    return el;
  };
  // A heading lights the section it heads.
  const find = (step) => {
    if (!step.at) return null;
    const el = document.querySelector(step.at);
    if (!el) return null;
    return /^H[1-6]$/.test(el.tagName) ? el.closest("section, aside, .card") || el : el;
  };
  const shown = (el) => el && el.getClientRects().length > 0;

  // The button sits beside the page's title.
  const open = make("button", "tour-open", "Take the tour");
  open.type = "button";
  const title = document.querySelector("main h1");
  if (title) title.after(open); else (document.querySelector("main") || document.body).prepend(open);

  const root = make("div", "tour"); root.hidden = true;
  const block = make("div", "tour-block"), hole = make("div", "tour-hole");
  const card = make("div", "tour-card");
  card.setAttribute("role", "dialog"); card.setAttribute("aria-modal", "true");
  card.tabIndex = -1;
  const count = make("p", "tour-count"), heading = make("h2", "tour-title");
  const text = make("p", "tour-text"), dots = make("div", "tour-dots");
  heading.id = "tour-title"; text.id = "tour-text";
  card.setAttribute("aria-labelledby", "tour-title");
  card.setAttribute("aria-describedby", "tour-text");
  const row = make("div", "tour-row");
  const skip = make("button", "skip", "Skip tour"), back = make("button", "", "Back");
  const next = make("button", "primary", "Next");
  for (const b of [skip, back, next]) b.type = "button";
  row.append(skip, make("span", "gap"), back, next);
  card.append(count, heading, text, dots, row);
  root.append(block, hole, card);
  document.body.append(root);

  let at = -1, steps = [], before = null;
  function place() {
    if (at < 0) return;
    const target = find(steps[at]), pad = 8;
    if (!shown(target)) {
      hole.classList.add("none");
      Object.assign(hole.style, {top: innerHeight / 2 + "px", left: innerWidth / 2 + "px",
        width: "0px", height: "0px"});
      Object.assign(card.style, {top: Math.max(12, (innerHeight - card.offsetHeight) / 2) + "px",
        left: Math.max(12, (innerWidth - card.offsetWidth) / 2) + "px"});
      return;
    }
    hole.classList.remove("none");
    const r = target.getBoundingClientRect();
    const h = card.offsetHeight, w = card.offsetWidth, gap = 14;
    const top = Math.max(r.top - pad, 4);
    let bottom = Math.min(r.bottom + pad, innerHeight - 4), y = bottom + gap;
    if (y + h > innerHeight - 12) y = top - gap - h;
    // No room below or above (a phone, or a part taller than the screen): the card sits at the
    // bottom and the light stops above it.
    if (innerWidth <= 700 || y < 12) { y = innerHeight - h - 12; bottom = Math.min(bottom, y - 10); }
    Object.assign(hole.style, {top: top + "px", left: r.left - pad + "px",
      width: r.width + pad * 2 + "px", height: Math.max(bottom - top, 0) + "px"});
    const x = Math.min(Math.max(12, r.left), innerWidth - w - 12);
    Object.assign(card.style, {top: y + "px", left: x + "px"});
  }
  // Bring a part into view with room for the card: an instant jump, as on the Playground.
  function reveal(target) {
    const r = target.getBoundingClientRect(), phone = innerWidth <= 700;
    if (r.top >= (phone ? 12 : 70) && r.bottom <= innerHeight - (phone ? 300 : 240)) return;
    const room = innerHeight - 300;
    scrollTo(0, Math.max(0, scrollY + r.top - (phone ? 16 : r.height < room ? 110 : 20)));
  }
  function show(i) {
    at = i;
    const step = steps[i];
    count.textContent = (i + 1) + " of " + steps.length;
    heading.textContent = step.title;
    text.textContent = step.text;
    dots.textContent = "";
    steps.forEach((_, n) => dots.append(make("i", n === i ? "on" : "")));
    back.hidden = i === 0;
    const last = i === steps.length - 1;
    next.textContent = i === 0 ? "Show me" : last ? "Done" : "Next";
    skip.textContent = last ? "Close" : "Skip tour";
    const target = find(step);
    if (shown(target)) reveal(target);
    card.classList.remove("in"); void card.offsetWidth; card.classList.add("in");
    place();
    card.focus({preventScroll: true});
  }
  function start() {
    steps = tour.steps.filter(s => !s.at || shown(find(s)));
    if (steps.length < 2) return;  // a welcome alone says nothing about the page
    before = document.activeElement;
    root.hidden = false;
    show(0);
  }
  function end() {
    if (at < 0) return;
    at = -1; keep("1"); root.hidden = true;
    if (before && before.focus) before.focus({preventScroll: true});
  }
  open.onclick = start;
  skip.onclick = end;
  back.onclick = () => { if (at > 0) show(at - 1); };
  next.onclick = () => { if (at < steps.length - 1) show(at + 1); else end(); };
  document.addEventListener("keydown", (e) => {
    if (at < 0) return;
    if (e.key === "Escape") { e.preventDefault(); e.stopImmediatePropagation(); end(); }
    else if (e.key === "ArrowRight") next.click();
    else if (e.key === "ArrowLeft" && at > 0) show(at - 1);
    else if (e.key === "Tab") {
      const parts = [...card.querySelectorAll("button:not([hidden])")];
      const first = parts[0], last = parts[parts.length - 1], now = document.activeElement;
      if (e.shiftKey && (now === first || now === card)) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && now === last) { e.preventDefault(); first.focus(); }
    }
  }, true);
  addEventListener("resize", place);
  addEventListener("scroll", place, {passive: true});
  if (!keep()) setTimeout(start, 600);
})();
