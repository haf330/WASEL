"""The playground page (owner, 2026-11-25, GA1-GA3): try the coordination agent in one invented
shop, playing every person in it, inside the operations pages.

It drives the running service through the test chat's own endpoints (`/test-chat/state`,
`/event`, `/control`), limited to the shop, so nothing here is a second system. All data from
those endpoints is inserted as text, never as HTML; the shop's names and the page token are the
only values filled in by the server.
"""

import json
from html import escape

from wasel_runtime import case_pages
from wasel_runtime.icons import icon

STYLE = """
.pg-page{max-width:1180px}
.pg-head{display:flex;flex-wrap:wrap;gap:12px 24px;align-items:flex-end;margin-bottom:6px}
.pg-head>div{flex:1 1 420px}
.pg-head p{color:var(--muted);margin:6px 0 0;max-width:70ch}
.pg-shop{display:inline-flex;gap:.35rem;align-items:center;padding:0 .6rem;
border-radius:999px;box-shadow:var(--raised-sm);font-weight:700;line-height:1.6;
vertical-align:baseline;margin:0 .1rem}
.pg-shop .icon{color:var(--accent)}
.pg-pick{display:flex;gap:8px;align-items:center}
.pg-stories{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px;margin:18px 0 22px}
.pg-story{background:var(--paper);border-radius:var(--radius);box-shadow:var(--raised);
padding:16px 18px;display:flex;flex-direction:column;gap:8px}
.pg-story h3{margin:0;font-size:16px;display:flex;gap:.55rem;align-items:center}
.pg-story .n{display:inline-grid;place-items:center;width:28px;height:28px;border-radius:999px;
box-shadow:var(--inset);font-size:13px;color:var(--accent-ink);font-weight:800}
.pg-story ol{margin:0;padding-left:1.15rem;color:var(--muted);font-size:13.5px}
.pg-story li{margin:2px 0}
.pg-story button{margin-top:auto;align-self:flex-start}
.pg-story.done{box-shadow:var(--inset)}
.pg-grid{display:grid;grid-template-columns:minmax(0,1fr) 300px;gap:20px;align-items:start}
.pg-chat{background:var(--paper);border-radius:var(--radius);box-shadow:var(--raised);
display:flex;flex-direction:column;min-height:560px;overflow:hidden}
.pg-people{display:flex;gap:6px;flex-wrap:wrap;padding:10px;margin:12px 12px 0;
border-radius:14px;box-shadow:var(--inset)}
.pg-people button{border-radius:999px;display:inline-flex;gap:.4rem;align-items:center}
.pg-people button[aria-pressed=true]{box-shadow:var(--inset);color:var(--accent-ink)}
.pg-people .new{min-width:1.3rem;padding:0 .35rem;border-radius:999px;background:var(--accent);
color:var(--ink);font-size:12px;font-weight:800;line-height:1.3rem;text-align:center}
.pg-people .new:empty{display:none}
.pg-who{padding:8px 18px 0;color:var(--muted);font-size:13px}
.pg-log{flex:1;overflow-y:auto;padding:14px 18px;display:flex;flex-direction:column;gap:10px;
max-height:520px;min-height:300px}
.pg-msg{max-width:78%;padding:9px 13px;border-radius:16px;white-space:pre-wrap;
overflow-wrap:anywhere}
.pg-msg.wasel{align-self:flex-start;box-shadow:var(--raised-sm);border-bottom-left-radius:5px}
.pg-msg.person{align-self:flex-end;box-shadow:var(--inset);border-bottom-right-radius:5px}
.pg-msg .label{font-weight:750;display:block}
.pg-msg time{display:block;font-size:11.5px;color:var(--muted);margin-top:3px}
.pg-msg .choices{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
.pg-empty{margin:auto;text-align:center;color:var(--muted);max-width:40ch}
.pg-menu{display:flex;gap:6px;flex-wrap:wrap;align-items:center;padding:8px 18px 0;
font-size:13px;color:var(--muted)}
.pg-menu[hidden]{display:none}
.pg-compose{display:flex;gap:8px;padding:12px 14px 14px}
.pg-compose textarea{flex:1;resize:none;height:48px;font:inherit;border-radius:12px}
.pg-side{display:flex;flex-direction:column;gap:16px}
.pg-card{background:var(--paper);border-radius:var(--radius);box-shadow:var(--raised);
padding:14px 16px}
.pg-card h2{margin:0 0 8px}
.pg-clock{font-size:26px;font-weight:800;font-variant-numeric:tabular-nums}
.pg-row{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
.pg-orders{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:6px}
.pg-orders li{display:flex;justify-content:space-between;gap:8px;align-items:center;
padding:6px 10px;border-radius:12px;box-shadow:var(--inset);font-variant-numeric:tabular-nums}
.pg-facts{display:grid;grid-template-columns:auto 1fr;gap:3px 10px;margin:0;font-size:13.5px}
.pg-facts dt{color:var(--muted)}.pg-facts dd{margin:0;font-weight:650}
.pg-status{min-height:1.4em;font-size:13.5px;margin:0}
.pg-status.wrong{color:var(--red);font-weight:650}
.pg-off{background:var(--paper);border-radius:var(--radius);box-shadow:var(--raised);
padding:22px;max-width:60ch}
@media(max-width:980px){.pg-stories{grid-template-columns:1fr}.pg-grid{grid-template-columns:1fr}}
@media(max-width:700px){.pg-msg{max-width:92%}.pg-chat{min-height:0}}
"""

STORIES = (
    (
        "order",
        "Place an order",
        (
            "As the shop owner, press New order.",
            "Answer the agent's questions with invented details.",
            "Confirm, then see the order appear in your shop's list.",
        ),
        "Start as the shop owner",
    ),
    (
        "late",
        "A late parcel",
        (
            "The company marks a new order Delayed; the driver holds it.",
            "Open Driver and answer the agent.",
            "Use +1 hour or +1 day to see what it does when nobody replies.",
        ),
        "Make a late order",
    ),
    (
        "cancel",
        "A cancel the company refused",
        (
            "The shop asked to cancel and the company said no.",
            "See what the agent tells the shop owner.",
            "Reply as the owner, or decide as the branch manager when asked.",
        ),
        "Make a refused cancel",
    ),
)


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
        f"{escape(title)}</h3><ol>"
        + "".join(f"<li>{escape(step)}</li>" for step in steps)
        + f"</ol><button type='button' class='{'primary' if n == 1 else ''}' "
        f"data-start='{key}'>{escape(label)}</button></article>"
        for n, (key, title, steps, label) in enumerate(STORIES, start=1)
    )
    note = (
        ""
        if coordination
        else "<p class='pg-status wrong'>The coordination agent is off in this service, so "
        "stories 2 and 3 are recorded in the simulator only.</p>"
    )
    people = {"shop": shop.merchant_id, "people": shop.people()}
    return (
        _head("Playground", base_style) + "<div class='pg-head'><div><h1>Playground</h1>"
        f"<p>You run <span class='pg-shop'>{icon('package')}{escape(shop.name)}</span>, an "
        "invented shop. Play every person in it and watch the agent coordinate. Its replies "
        "are real language model calls, so they take a few seconds.</p></div>"
        f"{picker}</div>{note}"
        f"<section class='pg-stories' aria-label='Stories to try'>{stories}</section>"
        "<div class='pg-grid'><section class='pg-chat' aria-label='Chat'>"
        "<div class='pg-people' role='group' aria-label='Write as' id='pg-people'></div>"
        "<p class='pg-who' id='pg-who'></p>"
        "<div class='pg-log' id='pg-log' aria-live='polite'></div>"
        "<div class='pg-menu' id='pg-menu'><span>Company menu:</span>"
        "<button type='button' data-menu='order'>New order</button>"
        "<button type='button' data-menu='pickup'>Request pickup</button>"
        "<button type='button' data-menu='change'>Change an order</button></div>"
        "<div class='pg-compose'><textarea id='pg-text' aria-label='Message' "
        "placeholder='Write as this person. Enter sends.'></textarea>"
        "<button type='button' class='primary' id='pg-send'>Send</button></div></section>"
        "<aside class='pg-side'>"
        "<div class='pg-card'><h2>Simulator time</h2><div class='pg-clock' id='pg-clock'></div>"
        "<div class='pg-row'><button type='button' id='pg-run'>Handle now</button>"
        "<button type='button' data-hours='1'>+1 hour</button>"
        "<button type='button' data-hours='24'>+1 day</button></div>"
        "<p class='pg-status' id='pg-status' role='status'></p></div>"
        "<div class='pg-card'><h2>Your shop's orders</h2><ul class='pg-orders' id='pg-orders'>"
        "</ul></div>"
        "<div class='pg-card'><h2>What the agent holds</h2><dl class='pg-facts' id='pg-facts'>"
        "</dl></div></aside></div></main>"
        + SCRIPT.replace("__TOKEN__", _js(token)).replace("__SHOP__", _js(people))
        + "</body></html>"
    )


SCRIPT = """<script>
const TOKEN = __TOKEN__, SHOP = __SHOP__;
const $ = (id) => document.getElementById(id);
const q = "shop=" + encodeURIComponent(SHOP.shop);
const MENUS = {"[menu: order]": "Company menu: New order",
  "[menu: pickup]": "Company menu: Request pickup",
  "[menu: change]": "Company menu: Change an order"};
let who = SHOP.people[0][1], last = "", busy = false, seen = {};
const roleOf = (sender) => (SHOP.people.find(p => p[1] === sender) || ["?"])[0];
function status(message, wrong) {
  $("pg-status").textContent = message || "";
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
async function act(path, body, working) {
  status(working || "Working…");
  try { const data = await post(path, body); status(data.result || ""); return data; }
  catch (error) { status(error.message, true); }
  finally { refresh(); }
}
let n = 0;
const id = () => "pg-" + Date.now() + "-" + (n++);
const say = (kind, fields) => act("/test-chat/event",
  Object.assign({sender: who, message_id: id(), kind}, fields), "The agent is thinking…");
function node(tag, value, cls) {
  const el = document.createElement(tag); el.textContent = value;
  if (cls) el.className = cls; return el;
}
const short = (iso) => new Date(iso).toLocaleString([], {day: "numeric", month: "short",
  hour: "2-digit", minute: "2-digit"});
function people(view) {
  const box = $("pg-people"); box.textContent = "";
  for (const p of view.people) {
    const button = node("button", p.role); button.type = "button";
    button.setAttribute("aria-pressed", String(p.sender === who));
    if (p.sender === who) seen[p.sender] = p.from_wasel;
    const fresh = p.from_wasel - (seen[p.sender] || 0);
    const badge = node("span", fresh > 0 ? String(fresh) : "", "new");
    if (fresh > 0) badge.setAttribute("aria-label", fresh + " new");
    button.append(badge);
    button.onclick = () => { who = p.sender; last = ""; refresh(); };
    box.append(button);
  }
  $("pg-who").textContent = "Writing as the " + roleOf(who).toLowerCase() + " of the shop.";
  $("pg-menu").hidden = roleOf(who) !== "Shop owner";
}
function messages(view) {
  const key = who + JSON.stringify(view.messages);
  if (key === last) return;
  last = key;
  const log = $("pg-log"); log.textContent = "";
  if (!view.messages.length) log.append(node("p", roleOf(who) === "Shop owner"
    ? "Nothing yet. Pick a story above, or press New order."
    : "Nothing yet. The agent writes here when it needs this person.", "pg-empty"));
  for (const entry of view.messages) {
    const box = document.createElement("div"); box.className = "pg-msg " + entry.who;
    const lines = entry.text.split("\\n");
    if (entry.who === "wasel" && lines.length > 1)
      box.append(node("span", lines[0], "label"),
        document.createTextNode(lines.slice(1).join("\\n")));
    else box.textContent = MENUS[entry.text] || entry.text;
    if (entry.choices && entry.choices.length) {
      const row = document.createElement("div"); row.className = "choices";
      for (const choice of entry.choices) {
        const button = node("button", choice.title); button.type = "button";
        button.onclick = () => say("tap", {choice: choice.id, text: choice.title});
        row.append(button);
      }
      box.append(row);
    }
    const at = node("time", short(entry.at)); at.dateTime = entry.at; box.append(at);
    log.append(box);
  }
  log.scrollTop = log.scrollHeight;
}
function side(view) {
  const p = view.panel;
  $("pg-clock").textContent = short(p.simulator_time);
  const list = $("pg-orders"); list.textContent = "";
  if (!view.company_orders.length) list.append(node("li", "No orders yet"));
  for (const o of view.company_orders.slice(-8).reverse()) list.append(node("li", o.number));
  const facts = [["Topic now", p.current_topic || "none"], ["Messages waiting", p.waiting_messages],
    ["Open cases", p.open_coordination_cases ?? "coordination off"],
    ["Saved drafts", p.saved_drafts]];
  const dl = $("pg-facts"); dl.textContent = "";
  for (const [name, value] of facts) dl.append(node("dt", name), node("dd", String(value)));
}
async function refresh() {
  if (busy) return; busy = true;
  try {
    const response = await fetch("/test-chat/state?" + q + "&sender=" + encodeURIComponent(who));
    if (response.status === 401) {
      location.href = "/sign-in?next=/operations/playground"; return;
    }
    if (response.ok) {
      const view = await response.json(); people(view); messages(view); side(view);
    }
  } finally { busy = false; }
}
function send() {
  const value = $("pg-text").value.trim(); if (!value) return;
  $("pg-text").value = ""; say("text", {text: value});
}
$("pg-send").onclick = send;
$("pg-text").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
});
for (const b of document.querySelectorAll("[data-menu]"))
  b.onclick = () => say("menu", {menu: b.dataset.menu});
$("pg-run").onclick = () => act("/test-chat/control", {action: "run_now"});
for (const b of document.querySelectorAll("[data-hours]"))
  b.onclick = () => act("/test-chat/control", {action: "advance", hours: Number(b.dataset.hours)},
    "Moving the clock…");
for (const b of document.querySelectorAll("[data-start]")) b.onclick = async () => {
  const story = b.dataset.start;
  b.closest(".pg-story").classList.add("done");
  if (story === "order") {
    who = SHOP.people[0][1]; last = ""; return say("menu", {menu: "order"});
  }
  const data = await act("/test-chat/control", {action: "scenario", name: story},
    "Setting up the story…");
  const next = data && SHOP.people.find(p => p[0] === data.next);
  if (next) { who = next[1]; last = ""; refresh(); }
};
setInterval(() => { if (!document.hidden) refresh(); }, 2000);
refresh();
</script>"""
