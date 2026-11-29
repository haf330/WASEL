"""The playground page (owner, 2026-11-25/26, GA1-GA3): try the coordination agent in one
invented shop, playing every person in it, inside the operations pages.

One thread per person side by side, each with its own message box; a thread lights up when the
agent writes to that person; a "what to try next" line read from the threads; a line of what
happened in the shop (company steps, the agent's cases with a link to each); Start fresh.

It drives the running service through the test chat's own endpoints (`/test-chat/state`,
`/event`, `/control`, `/operations/playground/fresh`), limited to the shop, so nothing here is a
second system. All data from those endpoints is inserted as text, never as HTML; the shop's
names and the page token are the only values filled in by the server.
"""

import json
from html import escape

from wasel_runtime import case_pages
from wasel_runtime.icons import icon

STYLE = """
.pg-page{max-width:1240px}
.pg-head{display:flex;flex-wrap:wrap;gap:12px 24px;align-items:flex-end;margin-bottom:4px}
.pg-head>div{flex:1 1 420px}
.pg-head p{color:var(--muted);margin:6px 0 0;max-width:72ch}
.pg-shop{display:inline-flex;gap:.35rem;align-items:center;padding:0 .6rem;
border-radius:999px;box-shadow:var(--raised-sm);font-weight:700;line-height:1.6;
vertical-align:baseline;margin:0 .1rem}
.pg-shop .icon{color:var(--accent)}
.pg-pick{display:flex;gap:8px;align-items:center}
.pg-stories{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;margin:16px 0}
.pg-story{background:var(--paper);border-radius:var(--radius);box-shadow:var(--raised);
padding:14px 16px;display:flex;flex-direction:column;gap:6px;outline:2px solid transparent;
outline-offset:-2px}
.pg-story[aria-current]{outline-color:var(--accent)}
.pg-story h3{margin:0;font-size:15.5px;display:flex;gap:.55rem;align-items:center}
.pg-story .on{display:none;margin-left:auto;padding:0 .55rem;border-radius:999px;
background:var(--accent-soft);color:var(--accent-ink);font-size:12px;font-weight:800;
line-height:1.4rem}
.pg-story[aria-current] .on{display:inline-block}
.pg-story .n{display:inline-grid;place-items:center;width:26px;height:26px;border-radius:999px;
box-shadow:var(--inset);font-size:13px;color:var(--accent-ink);font-weight:800;flex:none}
.pg-story p{margin:0;color:var(--muted);font-size:13.5px}
.pg-story button{margin-top:auto;align-self:flex-start}
.pg-bar{display:flex;flex-wrap:wrap;gap:10px 16px;align-items:center;padding:10px 14px;
border-radius:var(--radius);box-shadow:var(--inset);margin-bottom:14px}
.pg-guide{flex:1 1 380px;display:flex;gap:.6rem;align-items:center;font-weight:650;margin:0;
font-size:15.5px;text-wrap:pretty}
.pg-guide .icon{color:var(--accent);flex:none}
.pg-time{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.pg-time .lbl{font-size:12px;font-weight:800;letter-spacing:.08em;text-transform:uppercase;
color:var(--label)}
.pg-clock{font-variant-numeric:tabular-nums;font-weight:750;white-space:nowrap;margin-right:4px}
.pg-controls{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
#pg-fresh{color:var(--muted);border-style:dashed;margin-left:6px}
#pg-fresh.armed{color:var(--accent-ink);border-style:solid;border-color:var(--accent-ink)}
.pg-status{flex-basis:100%;min-height:1.2em;font-size:13px;margin:0;color:var(--muted)}
.pg-status:empty{display:none}
.pg-status.wrong{color:var(--red);font-weight:650}
.pg-note{display:flex;gap:.5rem;align-items:center;margin:8px 0 0;font-size:13.5px;
color:var(--amber);font-weight:650}
.pg-threads{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}
.pg-thread{background:var(--paper);border-radius:var(--radius);box-shadow:var(--raised);
display:flex;flex-direction:column;min-width:0;outline:2px solid transparent;
transition:outline-color .3s}
.pg-thread.lit{outline-color:var(--accent)}
html:not(.calm) .pg-thread.lit{animation:pg-glow 1.6s ease-in-out 2}
@keyframes pg-glow{50%{box-shadow:var(--raised),0 0 0 6px #e8742f33}}
@media (prefers-reduced-motion:reduce){.pg-thread.lit{animation:none!important}}
.pg-thread header{display:flex;gap:.5rem;align-items:center;padding:12px 16px 8px}
.pg-thread header h2{margin:0;font-size:13px}
.pg-thread header .who{color:var(--muted);font-size:13px;overflow:hidden;text-overflow:ellipsis;
white-space:nowrap;min-width:0}
.pg-company{margin:14px 0 0;color:var(--muted);font-size:13.5px}
.pg-company strong{color:var(--ink);font-variant-numeric:tabular-nums}
.pg-thread header .icon{color:var(--label)}
.pg-thread .new{margin-left:auto;padding:0 .55rem;border-radius:999px;background:var(--accent);
color:var(--ink);font-size:12px;font-weight:800;line-height:1.4rem}
.pg-thread .new:empty{display:none}
.pg-log{height:300px;overflow-y:auto;padding:6px 14px 10px;display:flex;flex-direction:column;
gap:8px;box-shadow:var(--inset);margin:0 10px;border-radius:14px}
.pg-log:has(>.pg-empty:only-child){height:150px}
html:not(.calm) .pg-log{transition:height .25s var(--ease)}
html:not(.calm) .pg-msg.in{animation:pg-in .22s var(--ease) both}
@keyframes pg-in{from{opacity:0;transform:translateY(6px)}}
html:not(.calm) .pg-events li.in{animation:pg-in .22s var(--ease) both}
html:not(.calm) .pg-typing{animation:pg-in .22s var(--ease) both,
pg-wait 1.6s ease-in-out .22s infinite alternate}
@keyframes pg-wait{to{opacity:.55}}
.pg-msg{max-width:88%;padding:8px 12px;border-radius:14px;white-space:pre-wrap;
overflow-wrap:anywhere;font-size:14px}
.pg-msg.wasel{align-self:flex-start;background:var(--paper);box-shadow:var(--raised-sm);
border-bottom-left-radius:4px}
.pg-msg.person{align-self:flex-end;background:#e3ebe3;border-bottom-right-radius:4px}
.pg-msg .label{font-weight:750;display:block}
.pg-msg time{display:block;font-size:11px;color:var(--muted);margin-top:3px}
.pg-msg .choices{display:flex;gap:6px;flex-wrap:wrap;margin-top:7px}
.pg-msg .choices button{font-size:13px;min-height:32px}
.pg-typing{align-self:flex-start;padding:8px 12px;border-radius:14px;box-shadow:var(--raised-sm);
color:var(--muted);font-size:13px}
.pg-empty{margin:auto;text-align:center;color:var(--muted);max-width:34ch;font-size:13.5px}
.pg-menu{display:flex;gap:6px;flex-wrap:wrap;align-items:center;padding:8px 14px 0;
font-size:13px;color:var(--muted)}
.pg-menu button{font-size:13px;min-height:32px}
.pg-compose{display:flex;gap:8px;padding:10px 12px 12px}
.pg-compose textarea{flex:1;resize:none;height:42px;font:inherit;font-size:14px;
border-radius:12px;min-width:0}
.pg-lower{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,1fr);gap:16px;margin-top:16px}
.pg-card{background:var(--paper);border-radius:var(--radius);box-shadow:var(--raised);
padding:14px 16px}
.pg-card h2{margin:0 0 8px}
.pg-events{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:5px;
font-size:13.5px}
.pg-events li{display:grid;grid-template-columns:auto 1fr;gap:10px}
.pg-events time{color:var(--muted);font-variant-numeric:tabular-nums;white-space:nowrap}
.pg-orders{list-style:none;margin:0;padding:0;display:flex;flex-wrap:wrap;gap:6px}
.pg-orders li{padding:3px 10px;border-radius:999px;box-shadow:var(--inset);
font-variant-numeric:tabular-nums;font-size:13.5px}
.pg-facts{display:grid;grid-template-columns:auto 1fr;gap:3px 10px;margin:10px 0 0;
font-size:13px}
.pg-facts dt{color:var(--muted)}.pg-facts dd{margin:0;font-weight:650}
.pg-off{background:var(--paper);border-radius:var(--radius);box-shadow:var(--raised);
padding:22px;max-width:60ch}
@media(max-width:1100px){.pg-stories{grid-template-columns:1fr}}
@media(max-width:900px){.pg-threads,.pg-lower{grid-template-columns:1fr}.pg-log{height:260px}}
"""

STORIES = (
    (
        "order",
        "Place an order",
        "Write as the shop owner: the agent collects the order and sends it to the company.",
        "Start as the shop owner",
    ),
    (
        "late",
        "A late parcel",
        "The company marks a new order Delayed. The agent asks the driver what happened.",
        "Make a late order",
    ),
    (
        "cancel",
        "A cancel the company refused",
        "The shop asked to cancel and the company said no. The agent takes it from there.",
        "Make a refused cancel",
    ),
)

ICONS = {
    "Shop owner": "package",
    "Driver": "truck",
    "Branch manager": "flag",
    "Branch staff": "user-round",
}


def _js(value) -> str:
    """A JavaScript literal that cannot close the script element."""
    return json.dumps(value).replace("<", "\\u003c").replace(">", "\\u003e")


def _head(title: str, base_style: str) -> str:
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{escape(title)} · WASEL</title><style>{base_style}{STYLE}</style></head>"
        "<body>" + case_pages.nav("playground") + "<main class='pg-page'>"
    )


def off(base_style: str) -> str:
    return (
        _head("Playground", base_style)
        + "<h1>Playground</h1><div class='pg-off'><p>The playground needs the simulator's "
        "test chat, which this service was started without. Start it in simulator mode with "
        "<code>serve --test-chat</code> (the hosted playground settings turn it on).</p></div>"
        "</main></body></html>"
    )


def _thread(role: str, sender: str | None, n: int, name: str | None) -> str:
    menu = (
        "<div class='pg-menu'><span>Company menu:</span>"
        "<button type='button' data-menu='order'>New order</button>"
        "<button type='button' data-menu='pickup'>Request pickup</button>"
        "<button type='button' data-menu='change'>Change an order</button></div>"
        if role == "Shop owner"
        else ""
    )
    who = escape(role.lower())
    return (
        f"<section class='pg-thread' id='pg-thread-{n}' data-role='{escape(role)}' "
        f"data-sender='{escape(sender or '')}' aria-labelledby='pg-role-{n}'><header>"
        f"{icon(ICONS.get(role, 'user-round'))}<h2 id='pg-role-{n}'>{escape(role)}</h2>"
        f"<span class='who'>{escape(name or '')}</span><span class='new'></span></header>"
        "<div class='pg-log'></div>"
        f"{menu}<div class='pg-compose'><textarea aria-label='Message as the {who}' "
        f"placeholder='Write as the {who}…'></textarea>"
        "<button type='button' class='primary'>Send</button></div></section>"
    )


def render(shop, shops, *, token: str, base_style: str, coordination: bool) -> str:
    if shop is None:
        return (
            _head("Playground", base_style)
            + "<h1>Playground</h1><div class='pg-off'><p>No playground shop is set up: the "
            "coordination agent watches no shop with a contact and a pickup branch.</p></div>"
            "</main></body></html>"
        )
    picker = ""
    if shops:
        options = "".join(
            f"<option value='{escape(s.merchant_id)}'"
            + (" selected" if s.merchant_id == shop.merchant_id else "")
            + f">{escape(s.name)}</option>"
            for s in shops
        )
        picker = (
            "<form class='pg-pick' method='get' action='/operations/playground'>"
            "<label for='pg-shop'>Shop</label>"
            f"<select id='pg-shop' name='shop'>{options}</select>"
            "<button type='submit'>Open</button></form>"
        )
    stories = "".join(
        f"<article class='pg-story' data-story='{key}'><h3><span class='n'>{n}</span>"
        f"{escape(title)}<span class='on'>Playing</span></h3>"
        f"<p>{escape(text)}</p><button type='button' class='{'primary' if n == 1 else ''}' "
        f"data-start='{key}'>{escape(label)}</button></article>"
        for n, (key, title, text, label) in enumerate(STORIES, start=1)
    )
    note = (
        ""
        if coordination
        else f"<p class='pg-note'>{icon('triangle-alert')}The coordination agent is off in this "
        "service, so stories 2 and 3 are recorded in the simulator only.</p>"
    )
    cast = shop.people()
    threads = "".join(
        _thread(role, sender, n, shop.names.get(sender)) for n, (role, sender) in enumerate(cast)
    )
    data = {"shop": shop.merchant_id, "owner": shop.owner}
    branch = (
        f" It sends its parcels from the <strong>{escape(shop.branch_name)}</strong> branch."
        if shop.branch_name
        else ""
    )
    return (
        _head("Playground", base_style) + "<div class='pg-head'><div><h1>Playground</h1>"
        f"<p>You run <span class='pg-shop'>{icon('package')}{escape(shop.name)}</span>, an "
        f"invented shop.{branch} Each box below is one person's WhatsApp chat: write as anyone "
        "and watch the agent coordinate. Its replies are real language model calls, so they "
        "take a few seconds.</p></div>"
        f"{picker}</div>{note}"
        f"<section class='pg-stories' aria-label='Stories to try'>{stories}</section>"
        "<div class='pg-bar'><p class='pg-guide' id='pg-guide' aria-live='polite'>"
        f"{icon('circle-help')}<span id='pg-guide-text'></span></p>"
        "<div class='pg-time' role='group' aria-label='Shop time'>"
        "<span class='lbl'>Shop time</span>"
        "<span class='pg-clock' id='pg-clock' title='Simulator time'></span>"
        "<div class='pg-controls'><button type='button' id='pg-run'>Handle now</button>"
        "<button type='button' data-hours='1'>+1 hour</button>"
        "<button type='button' data-hours='24'>+1 day</button>"
        f"<button type='button' id='pg-fresh'>{icon('rotate-ccw')}Start fresh</button>"
        "</div></div>"
        "<p class='pg-status' id='pg-status' role='status'></p></div>"
        f"<div class='pg-threads'>{threads}</div>"
        "<div class='pg-lower'><section class='pg-card' aria-labelledby='pg-events-title'>"
        "<h2 id='pg-events-title'>What happened in your shop</h2>"
        "<ul class='pg-events' id='pg-events'></ul></section>"
        "<section class='pg-card' aria-labelledby='pg-orders-title'>"
        "<h2 id='pg-orders-title'>Your shop's orders</h2><ul class='pg-orders' id='pg-orders'>"
        "</ul><dl class='pg-facts' id='pg-facts'></dl></section></div>"
        "<p class='pg-company' id='pg-company'></p></main>"
        + SCRIPT.replace("__TOKEN__", _js(token)).replace("__SHOP__", _js(data))
        + "</body></html>"
    )


SCRIPT = """<script>
const TOKEN = __TOKEN__, SHOP = __SHOP__;
const $ = (id) => document.getElementById(id);
const q = "shop=" + encodeURIComponent(SHOP.shop);
const MENUS = {"[menu: order]": "Company menu: New order",
  "[menu: pickup]": "Company menu: Request pickup",
  "[menu: change]": "Company menu: Change an order"};
const threads = {};  // by role; a role's person (the driver) may change between stories
for (const box of document.querySelectorAll(".pg-thread"))
  threads[box.dataset.role] = {box, log: box.querySelector(".pg-log"),
    badge: box.querySelector(".new"), who: box.querySelector(".who"),
    text: box.querySelector("textarea"), sender: box.dataset.sender || null, key: "", seen: null,
    drawn: null};
let busy = false, view = null, working = null, wasel = 0, eventsDrawn = null;
// The story being played, kept for this tab only; the page works the same without it.
const remember = (key, value) => { try {
  if (value === undefined) return sessionStorage.getItem(key);
  if (value === null) sessionStorage.removeItem(key); else sessionStorage.setItem(key, value);
} catch (error) { return null; } };
function playing(story) {
  if (story !== undefined) remember("pg-story:" + SHOP.shop, story);
  const now = remember("pg-story:" + SHOP.shop);
  for (const card of document.querySelectorAll(".pg-story"))
    card.toggleAttribute("aria-current", card.dataset.story === now);
}
playing();
function status(message, wrong) {
  // Order numbers as people say them (the simulator's "SIM-…-000001" is "#000001").
  $("pg-status").textContent = (message || "").replace(/SIM-[0-9a-f]+-(\\d+)/g, "#$1");
  $("pg-status").className = "pg-status" + (wrong ? " wrong" : "");
}
async function post(path, body) {
  const response = await fetch(path + "?" + q, {method: "POST",
    headers: {"Content-Type": "application/json", "X-Wasel-Token": TOKEN},
    body: JSON.stringify(body)});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail
    : "Something went wrong (" + response.status + ").");
  return data;
}
function work(role) { working = {role, at: Date.now(), count: wasel}; paint(); }
async function act(path, body, message, role) {
  status(message || "Working…"); work(role || null);
  try { const data = await post(path, body); status(data.result || ""); return data; }
  catch (error) { status(error.message, true); working = null; }
  finally { refresh(); }
}
let n = 0;
const id = () => "pg-" + Date.now() + "-" + (n++);
const say = (role, kind, fields) => act("/test-chat/event",
  Object.assign({sender: threads[role].sender, message_id: id(), kind}, fields),
  "Sent. The agent is reading…", role);
function node(tag, value, cls) {
  const el = document.createElement(tag); el.textContent = value;
  if (cls) el.className = cls; return el;
}
const short = (iso) => new Date(iso).toLocaleString([], {day: "numeric", month: "short",
  hour: "2-digit", minute: "2-digit"});
const fromAgent = (thread) => thread.messages.filter(m => m.who === "wasel").length;
function drawThread(t, thread) {
  if (thread.sender !== t.sender) { t.sender = thread.sender; t.seen = null; t.key = ""; }
  t.who.textContent = thread.name ? "· " + thread.name : "";
  t.text.disabled = !thread.sender;
  t.text.placeholder = thread.sender ? "Write as the " + thread.role.toLowerCase() + "…"
    : "No driver yet: start story 2 or 3.";
  const typing = Boolean(working && working.role === thread.role);
  const count = fromAgent(thread);
  if (t.seen === null) t.seen = count;
  const fresh = count - t.seen;
  t.badge.textContent = fresh > 0 ? fresh + " new" : "";
  t.box.classList.toggle("lit", fresh > 0);
  const key = JSON.stringify(thread.messages) + typing;
  if (key === t.key) return;
  t.key = key; t.log.textContent = "";
  // Only messages that arrived since the last drawing fade in; the first drawing is still.
  const before = t.drawn === null ? thread.messages.length : t.drawn;
  t.drawn = thread.messages.length;
  if (!thread.messages.length && !typing) t.log.append(node("p", thread.role === "Shop owner"
    ? "Nothing yet. Pick a story above, or press New order below."
    : !thread.sender ? "A story's order goes to the driver of the route covering the "
      + "customer's area. That driver's chat appears here."
    : "Nothing yet. The agent writes here when it needs this person.", "pg-empty"));
  for (const [index, entry] of thread.messages.entries()) {
    const box = document.createElement("div");
    box.className = "pg-msg " + entry.who + (index >= before ? " in" : "");
    const lines = entry.text.split("\\n");
    if (entry.who === "wasel" && lines.length > 1)
      box.append(node("span", lines[0], "label"),
        document.createTextNode(lines.slice(1).join("\\n")));
    else box.textContent = MENUS[entry.text] || entry.text;
    if (entry.choices && entry.choices.length) {
      const row = document.createElement("div"); row.className = "choices";
      for (const choice of entry.choices) {
        const button = node("button", choice.title); button.type = "button";
        button.onclick = () => say(thread.role, "tap", {choice: choice.id, text: choice.title});
        row.append(button);
      }
      box.append(row);
    }
    const at = node("time", short(entry.at)); at.dateTime = entry.at; box.append(at);
    t.log.append(box);
  }
  if (typing) t.log.append(node("div", "The agent is writing…", "pg-typing"));
  t.log.scrollTop = t.log.scrollHeight;
}
function guide() {
  if (working) return "The agent is reading and deciding. Replies take a few seconds.";
  const all = view.threads.flatMap(t => t.messages.map(m => ({...m, role: t.role})))
    .sort((a, b) => a.at.localeCompare(b.at));
  const flagged = [...view.events].reverse().find(e => e.text.includes("needs a person"));
  const last = all[all.length - 1];
  if (!last) return "Pick a story above, or press New order in the shop owner's chat.";
  if (last.who === "wasel") {
    const role = last.role.toLowerCase();
    return "The agent wrote to the " + role + ". Reply as the " + role
      + ", or press +1 hour to see what it does when nobody answers.";
  }
  if (flagged) return "The case needs a person. Open it from the list below.";
  return "Waiting for the agent. Press Handle now if nothing comes.";
}
function paint() {
  if (!view) return;
  if (working && (wasel > working.count || Date.now() - working.at > 90000)) working = null;
  for (const thread of view.threads)
    if (threads[thread.role]) drawThread(threads[thread.role], thread);
  $("pg-guide-text").textContent = guide();
}
function side() {
  const p = view.panel;
  $("pg-clock").textContent = short(p.simulator_time);
  const events = $("pg-events"); events.textContent = "";
  if (!view.events.length) events.append(node("li", "Nothing yet."));
  const shown = eventsDrawn === null ? view.events.length : eventsDrawn;
  eventsDrawn = view.events.length;
  for (const [index, e] of view.events.map((e, i) => [i, e]).reverse()) {
    const li = document.createElement("li"); const at = node("time", short(e.at));
    if (index >= shown) li.className = "in";
    at.dateTime = e.at; const text = node("span", e.text + " ");
    if (e.case) {
      const a = node("a", "Open the case"); a.href = "/operations/cases/" + e.case;
      a.target = "_blank"; text.append(a);
    }
    li.append(at, text); events.append(li);
  }
  const list = $("pg-orders"); list.textContent = "";
  if (!view.company_orders.length) list.append(node("li", "No orders yet"));
  for (const o of view.company_orders.slice(-10).reverse()) {
    const li = node("li", o.short); li.title = o.number; list.append(li);
  }
  const facts = [["Open cases", p.open_coordination_cases ?? "coordination off"],
    ["Messages waiting", p.waiting_messages]];
  const dl = $("pg-facts"); dl.textContent = "";
  for (const [name, value] of facts) dl.append(node("dt", name), node("dd", String(value)));
  const c = view.company, line = $("pg-company"); line.textContent = "";
  if (c) {
    line.append("The whole pretend company today: ");
    for (const [value, label] of [[c.branches, "branches"], [c.routes, "routes"],
        [c.drivers, "drivers"], [c.shops, "shops"], [c.orders_today, "orders"],
        [c.delivered_today, "delivered"], [c.delayed_today, "delayed"]])
      line.append(node("strong", String(value)), " " + label + " · ");
    line.lastChild.textContent = line.lastChild.textContent.replace(/ · $/, ".");
  }
}
async function refresh() {
  if (busy) return; busy = true;
  try {
    const response = await fetch("/test-chat/state?" + q + "&sender="
      + encodeURIComponent(SHOP.owner));
    if (response.status === 401) {
      location.href = "/sign-in?next=/operations/playground"; return;
    }
    if (response.ok) {
      view = await response.json();
      wasel = view.threads.reduce((sum, t) => sum + fromAgent(t), 0);
      paint(); side();
    }
  } finally { busy = false; }
}
for (const t of Object.values(threads)) {
  const text = t.text;
  const send = () => {
    const value = text.value.trim(); if (!value || !t.sender) return;
    text.value = ""; say(t.box.dataset.role, "text", {text: value});
  };
  const read = () => {
    const thread = view && view.threads.find(x => x.role === t.box.dataset.role);
    if (thread) { t.seen = fromAgent(thread); paint(); }
  };
  t.box.querySelector(".pg-compose button").onclick = send;
  text.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
  });
  t.box.addEventListener("focusin", read); t.box.addEventListener("click", read);
  for (const b of t.box.querySelectorAll("[data-menu]"))
    b.onclick = () => say(t.box.dataset.role, "menu", {menu: b.dataset.menu});
}
$("pg-run").onclick = () => act("/test-chat/control", {action: "run_now"}, "Handling…");
for (const b of document.querySelectorAll("[data-hours]"))
  b.onclick = () => act("/test-chat/control", {action: "advance", hours: Number(b.dataset.hours)},
    "Moving the clock…");
// Asked on the page itself: some browsers and embedded panes block confirm() pop-ups.
let freshArmed = null;
$("pg-fresh").onclick = async () => {
  const button = $("pg-fresh"), label = button.lastChild;
  if (!freshArmed) {
    const before = label.textContent;
    label.textContent = "Click again to clear the shop";
    button.classList.add("armed");
    freshArmed = setTimeout(() => {
      label.textContent = before; button.classList.remove("armed"); freshArmed = null;
    }, 4000);
    return;
  }
  clearTimeout(freshArmed); button.setAttribute("aria-busy", "true");
  status("Starting fresh…");
  try {
    await post("/operations/playground/fresh", {}); remember("pg-story:" + SHOP.shop, null);
    location.reload();
  }
  catch (error) {
    status(error.message, true); button.removeAttribute("aria-busy");
    button.classList.remove("armed"); freshArmed = null;
  }
};
for (const b of document.querySelectorAll("[data-start]")) b.onclick = () => {
  const story = b.dataset.start;
  playing(story);
  if (story === "order") return say("Shop owner", "menu", {menu: "order"});
  return act("/test-chat/control", {action: "scenario", name: story}, "Setting up the story…",
    story === "late" ? "Driver" : "Shop owner");
};
setInterval(() => { if (!document.hidden) refresh(); }, 2000);
refresh();
</script>"""
