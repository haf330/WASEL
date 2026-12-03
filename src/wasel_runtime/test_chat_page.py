"""The test chat page (SV6). One static page; all data comes from `/test-chat/state` and is
inserted as text, never as HTML. The per-process token is the only value filled in here."""

import json

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>WASEL test chat (simulator)</title>
<style>
:root{color-scheme:light dark;--line:#8884;--muted:#777;--wasel:#2563eb1f;--me:#16a34a22}
*{box-sizing:border-box}
body{font:15px/1.45 system-ui,sans-serif;margin:0;display:grid;grid-template-columns:1fr 340px;
height:100vh}
main{display:flex;flex-direction:column;min-height:0;border-right:1px solid var(--line)}
header{padding:10px 14px;border-bottom:1px solid var(--line);display:flex;gap:8px;
align-items:center;flex-wrap:wrap}
header strong{margin-right:auto}
#chat{flex:1;overflow-y:auto;padding:14px;display:flex;flex-direction:column;gap:10px}
.msg{max-width:75%;padding:8px 11px;border-radius:10px;white-space:pre-wrap}
.wasel{background:var(--wasel);align-self:flex-start}
.person{background:var(--me);align-self:flex-end}
.msg .label{font-weight:600;display:block}
.msg .actions{margin-top:6px;display:flex;gap:6px;flex-wrap:wrap}
.msg .reply{font-size:12px;color:var(--muted);background:none;border:none;cursor:pointer;
padding:0;margin-top:4px}
footer{border-top:1px solid var(--line);padding:10px;display:flex;gap:8px}
footer textarea{flex:1;resize:none;height:46px;font:inherit}
aside{padding:12px 14px;overflow-y:auto;font-size:13px}
aside h2{font-size:12px;margin:16px 0 6px;text-transform:uppercase;letter-spacing:.04em;
color:var(--muted)}
button,select,input{font:inherit}
button{padding:4px 10px;cursor:pointer}
.note{color:var(--muted);font-size:12px}
.row{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin:4px 0}
#error{color:#dc2626}
#done{color:var(--muted)}
dl{display:grid;grid-template-columns:auto 1fr;gap:2px 10px;margin:0}
dt{color:var(--muted)}dd{margin:0}
</style>
</head>
<body>
<main>
  <header>
    <strong>WASEL test chat (simulator)</strong>
    <label class="note">Writing as
      <input id="sender" list="senders" size="24" aria-label="Sender"></label>
    <datalist id="senders"></datalist>
    <span class="note">Company menu:</span>
    <button id="menu-order">New order</button>
    <button id="menu-pickup">Request pickup</button>
    <button id="menu-change">Change an order</button>
  </header>
  <div id="chat" aria-live="polite"></div>
  <footer>
    <div style="flex:1;display:flex;flex-direction:column;gap:4px">
      <span id="replying" class="note"></span>
      <textarea id="text" placeholder="Type as this person (invented data only). Enter sends."
        aria-label="Message"></textarea>
    </div>
    <button id="send">Send</button>
  </footer>
</main>
<aside>
  <p class="note">Invented data only. This page drives the running service through the same
  path as channel messages. Model calls are real and paid when the service has a model.
  <a href="/operations" target="_blank">Operations page</a></p>
  <p id="error" role="alert"></p><p id="done" role="status"></p>
  <h2>State</h2><dl id="state"></dl>
  <h2>Test controls</h2>
  <div class="row"><button id="run-now">Handle waiting now</button></div>
  <div class="row"><button data-hours="1">+1 hour</button><button data-hours="25">+25 hours
    </button><button data-hours="120">+5 days</button></div>
  <h2>Company events (simulator)</h2>
  <div class="row"><select id="merchant" aria-label="Merchant"></select>
    <button id="website-order">Add website order</button></div>
  <div class="row"><select id="order" aria-label="Company order"></select></div>
  <div class="row"><input id="event-text" placeholder="Reason or merchant reply" size="26"
    aria-label="Event text"></div>
  <div class="row"><button id="delay">Mark delayed</button>
    <button id="reject">Reject a cancel request</button></div>
  <p class="note" id="coordination-note"></p>
  <h2>Model spending</h2><div id="spending" class="note"></div>
</aside>
<script>
const TOKEN = __TOKEN__;
const $ = (id) => document.getElementById(id);
let replyTo = null, busy = false, last = "", postToken = TOKEN;
const sender = () => $("sender").value.trim();
async function post(path, body, retry = true) {
  const response = await fetch(path, {method: "POST",
    headers: {"Content-Type": "application/json", "X-Wasel-Token": postToken},
    body: JSON.stringify(body)});
  if (retry && response.status === 403 && response.headers.has("X-Wasel-Token")) {
    postToken = response.headers.get("X-Wasel-Token");
    return post(path, body, false);
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail
    : JSON.stringify(data.detail || response.statusText));
  return data;
}
async function act(path, body, done) {
  $("error").textContent = "";
  try { const data = await post(path, body); if (done) $("done").textContent = data.result || ""; }
  catch (error) { $("error").textContent = error.message; }
  await refresh();
}
let n = 0;
const id = () => "page-" + Date.now() + "-" + (n++);
function event(kind, fields) {
  if (!sender()) { $("error").textContent = "Choose who is writing."; return; }
  return act("/test-chat/event", Object.assign({sender: sender(), message_id: id(), kind}, fields));
}
async function refresh() {
  if (busy || !sender()) return;
  busy = true;
  try {
    const response = await fetch("/test-chat/state?sender=" + encodeURIComponent(sender()));
    if (response.ok) render(await response.json());
  } finally { busy = false; }
}
function text(tag, value, cls) {
  const node = document.createElement(tag); node.textContent = value;
  if (cls) node.className = cls; return node;
}
function render(view) {
  const key = JSON.stringify(view.messages);
  if (key !== last) {
    last = key;
    const chat = $("chat"); chat.textContent = "";
    for (const entry of view.messages) {
      const box = document.createElement("div"); box.className = "msg " + entry.who;
      const lines = entry.text.split("\\n");
      if (entry.who === "wasel" && lines.length > 1) {
        const rest = document.createTextNode(lines.slice(1).join("\\n"));
        box.append(text("span", lines[0], "label"), rest);
      } else box.textContent = entry.text;
      if (entry.choices && entry.choices.length) {
        const actions = document.createElement("div"); actions.className = "actions";
        for (const choice of entry.choices) {
          const button = text("button", choice.title);
          button.onclick = () => event("tap", {choice: choice.id, text: choice.title});
          actions.append(button);
        }
        box.append(actions);
      }
      if (entry.who === "wasel") {
        const reply = text("button", "\\u21a9 reply to this", "reply");
        reply.onclick = () => { replyTo = entry.reference;
          $("replying").textContent =
            "Replying to: " + entry.text.slice(0, 60) + " (Esc cancels)";
          $("text").focus(); };
        box.append(document.createElement("br"), reply);
      }
      chat.append(box);
    }
    chat.scrollTop = chat.scrollHeight;
  }
  const p = view.panel, rows = [
    ["Current topic", p.current_topic || "none"], ["Saved drafts", p.saved_drafts],
    ["Messages waiting", p.waiting_messages], ["Held coordination", p.held_coordination],
    ["Held by staff until", p.held_by_staff_until || "not held"],
    ["Open coordination cases", p.open_coordination_cases ?? "coordination off"],
    ["Order jobs", Object.entries(p.jobs).map(([k, v]) => k + " " + v).join(", ") || "none"],
    ["Errors", Object.entries(p.errors).map(([k, v]) => k + ": " + v).join(", ")
      + (p.burst_errors ? " burst errors: " + p.burst_errors : "") || "none"],
    ["Simulator time", p.simulator_time.slice(0, 19).replace("T", " ") + " UTC"]];
  const dl = $("state"); dl.textContent = "";
  for (const [name, value] of rows) dl.append(text("dt", name), text("dd", String(value)));
  const list = $("senders");
  if (!list.childElementCount) for (const s of view.senders) {
    const option = document.createElement("option"); option.value = s.sender;
    option.label = s.role; list.append(option);
  }
  fill($("order"), view.company_orders.map(o => [o.number, o.number + " (" + o.merchant + ")"]));
  const contact = "coordination contact of ";
  const merchants = [...new Set(view.senders.filter(s => s.role.startsWith(contact))
    .map(s => s.role.replace(contact, "")))];
  fill($("merchant"), merchants.map(m => [m, m]));
  $("coordination-note").textContent = view.coordination_running
    ? "Coordination is running: events are picked up on the next pass (the buttons run one now)."
    : "Coordination is off in this service: events are recorded in the simulator only.";
  $("spending").textContent = view.spending.map(s => s.model + ": " + (s.calls ?? "?")
    + " calls, reported $" + (s.reported_usd ?? "?") + ", reserved $" + (s.reserved_usd ?? "none"))
    .join(" \\u00b7 ");
}
function fill(select, options) {
  const keep = select.value, key = JSON.stringify(options);
  if (select.dataset.key === key) return;
  select.dataset.key = key; select.textContent = "";
  for (const [value, label] of options) {
    const option = document.createElement("option"); option.value = value;
    option.textContent = label; select.append(option);
  }
  if (keep) select.value = keep;
}
function send() {
  const value = $("text").value.trim(); if (!value) return;
  $("text").value = ""; const fields = {text: value};
  if (replyTo) fields.reply_to = replyTo;
  replyTo = null; $("replying").textContent = "";
  event("text", fields);
}
$("send").onclick = send;
$("text").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
  if (e.key === "Escape") { replyTo = null; $("replying").textContent = ""; }
});
$("menu-order").onclick = () => event("menu", {menu: "order"});
$("menu-pickup").onclick = () => event("menu", {menu: "pickup"});
$("menu-change").onclick = () => event("menu", {menu: "change"});
$("run-now").onclick = () => act("/test-chat/control", {action: "run_now"}, true);
for (const b of document.querySelectorAll("[data-hours]"))
  b.onclick = () => act("/test-chat/control",
    {action: "advance", hours: Number(b.dataset.hours)}, true);
$("website-order").onclick = () => act("/test-chat/control",
  {action: "website_order", merchant: $("merchant").value}, true);
$("delay").onclick = () => act("/test-chat/control",
  {action: "delay", number: $("order").value, reason: $("event-text").value}, true);
$("reject").onclick = () => act("/test-chat/control",
  {action: "cancel_rejected", number: $("order").value, reply: $("event-text").value,
   sender: sender()}, true);
$("sender").addEventListener("change", () => { last = ""; refresh(); });
$("sender").value = __SENDER__;
setInterval(refresh, 1500);
refresh();
</script>
</body>
</html>
"""


def _js(value: str) -> str:
    """A JavaScript string literal that cannot close the script element."""
    return json.dumps(value).replace("<", "\\u003c").replace(">", "\\u003e")


def render(*, token: str, sender: str) -> str:
    return PAGE.replace("__TOKEN__", _js(token)).replace("__SENDER__", _js(sender))
