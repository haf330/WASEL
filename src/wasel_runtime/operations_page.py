"""Server-rendered operations home and System page.

Each form carries an action ID so submitting it twice records one action.
"""

from datetime import UTC, datetime
from html import escape
from uuid import uuid4

from wasel_runtime import case_actions, case_pages, charts, metrics, test_results_page, tiles
from wasel_runtime.page_style import STYLE

LABELS = {
    "resend": "Resend once",
    "mark_told": "Mark as told",
    "resend_message": "Resend once",
    "mark_sent": "Mark as sent",
    "record_created": "Checked: created",
    "record_not_created": "Checked: not created",
    "pause": "Pause the agent",
    "hand_back": "Hand back",
    "retry_now": "Retry now",
    "close_change_request": "Done",
    "change_applied": "Checked: change applied",
    "change_not_applied": "Checked: not applied",
    "resend_change": "Resend once",
    "mark_change_told": "Mark as told",
    "close_change": "Close",
    "geography_on": "Turn geography on",
    "geography_off": "Turn geography off",
    "mark_reviewed": "Mark as reviewed",
    "agent_on": "Switch on",
    "agent_off": "Switch off",
    "alerts_on": "Turn alerts on",
    "alerts_off": "Turn alerts off",
    "release": "Release this version",
    "release_anyway": "Release anyway",
    **case_actions.LABELS,  # staff actions on one case (case page)
}

HOME_STYLE = """
.operations-home h1,.operations-system h1{font-size:1.5rem;margin:0}
.operations-home h2,.operations-system h2 {
  font-size:1.15rem;
  text-transform:none;
  letter-spacing:-.01em;
  color:var(--ink);
  font-weight:800;
}
.operations-home .heading {
  display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;
  margin-bottom:1.3rem;
}
.system-status{min-height:44px;box-sizing:border-box;text-decoration:none;color:var(--ink)}
.system-status:hover{text-decoration:underline}
.system-status.missed{color:var(--amber)}

.operations-home .counts {
  display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:clamp(.75rem,2vw,1.25rem);
  margin:1.2rem 0;padding:0;list-style:none;
}
.operations-home .count {
  position:relative;min-width:0;padding:1rem 1.1rem;border:0;border-radius:var(--radius);
  background:var(--paper);box-shadow:var(--raised);display:flex;flex-direction:column;gap:2px;
}
.operations-home .count svg{position:absolute;top:1rem;right:1rem;color:var(--muted)}
.operations-home .count .n{font-size:2.1rem;line-height:1.1;font-variant-numeric:tabular-nums}
.operations-home .count .what{color:var(--muted);font-size:.86rem;font-weight:700;
  text-transform:none;letter-spacing:0}
.operations-home .count .sub{color:var(--muted);font-size:.8rem}
.operations-home .count.alert{background:var(--red-soft);box-shadow:var(--raised),
  inset 0 0 0 2px var(--red-fill)}
.operations-home .count.alert :is(.n,.what,svg){color:var(--red)}
.operations-home .count.late :is(.n,.what,svg){color:var(--amber)}
.operations-home .count.share .n{font-size:1.7rem}
.spark{display:flex;align-items:flex-end;gap:3px;height:22px;margin-top:6px}
.spark i{flex:1;height:max(2px,var(--all));border-radius:3px;background:var(--line);
  display:flex;align-items:flex-end;overflow:hidden}
.spark i::after{content:"";width:100%;height:var(--alone);background:var(--green)}
.needs-panel{margin:0 0 1.2rem;padding:.8rem 1.1rem;border-radius:var(--radius);
  background:var(--red-soft);box-shadow:inset 4px 0 0 var(--red-fill)}
.needs-panel h2{margin:0 0 .3rem;color:var(--red)}
.needs-panel ul{list-style:none;margin:0;padding:0}
.needs-panel li{display:grid;grid-template-columns:7rem 9rem minmax(0,1fr) auto;gap:.3rem 1rem;
  align-items:baseline;padding:.45rem 0;border-top:1px solid #e9c3b5}
.needs-panel li:first-child{border-top:0}
.needs-panel a{color:var(--red);font-weight:800}
.needs-panel .kind,.needs-panel .waited{color:var(--muted);font-size:.88rem}
.needs-panel .why{color:var(--ink)}
.overdue{color:var(--amber);font-weight:800}

.operations-home .board,.operations-home .board:not(:has(.view-cards)) {
  grid-template-columns:minmax(0,1fr) minmax(12rem,25%);
  grid-template-areas:"cases activity";
  gap:1.5rem;
  margin-top:1.5rem;
}
.operations-home #cases{grid-area:cases;min-width:0}
.operations-home #activity{grid-area:activity;min-width:0}
.operations-home .case-section h2,.operations-home .feed h2{margin:0 0 8px}
.operations-home .case-filters a[aria-current]{background:var(--primary-soft)}
.operations-home .case-list th:first-child{width:14%}
.operations-home .case-list th:nth-child(3){width:20%}
.operations-home .case-list th:nth-child(4){width:18%}
.operations-home .case-list a,.operations-home .case-card a{text-underline-offset:3px}
.operations-home .case-list tr.needs-you{background:var(--red-soft)}
.operations-home .case-list .needs-label {
  display:block;margin-top:4px;color:var(--red);font-size:.78rem;font-weight:800;
}
.operations-home .feed,.operations-home .board:not(:has(.view-cards)) .feed {
  position:static;margin-top:0;padding:1rem;
}
.operations-home .feed li{padding:.55rem 0;box-shadow:none}
.operations-home .feed li small{display:block}
.operations-home .feed ol{max-height:24rem;overflow:auto;scrollbar-gutter:stable}
.operations-home .agent .beat {
  width:26px;height:2px;border-radius:2px;position:relative;box-shadow:none;background:var(--line);
}
.operations-home .agent:is([data-working='true'],[data-watching='true']) .beat::after {
  content:"";position:absolute;left:0;width:10px;height:100%;
  border-radius:inherit;background:var(--accent);
}
@media(prefers-reduced-motion:no-preference){
html:not(.calm) .operations-home .agent[data-working='true'] .beat{animation:none}
html:not(.calm) .operations-home .agent:is([data-working='true'],[data-watching='true'])
  .beat::after{animation:route-in-use 2.4s var(--ease) infinite alternate}
@keyframes route-in-use{to{transform:translateX(16px)}}
@keyframes reply-pending{from{opacity:.75}to{opacity:1}}
}

.operations-home #cases,.operations-system [id]{scroll-margin-block-start:12px}
.operations-home #cases:target,.operations-system .system-group:target {
  outline:2px solid var(--edge);outline-offset:4px;
}
.operations-system .system-index{display:flex;flex-wrap:wrap;gap:0 20px;margin:0 0 14px}
.operations-system .system-index a {
  display:inline-flex;align-items:center;min-height:44px;font-weight:750;
}
.system-group{margin:0 0 22px;padding:18px 20px;background:var(--paper);
 border-radius:var(--radius);box-shadow:var(--raised);min-width:0}
.operations-system .system-group-title{font-size:12px;letter-spacing:.08em;
 text-transform:uppercase;color:var(--label);font-weight:700;margin:0 0 .6rem}
.operations-system .system-group h2:not(.system-group-title){font-size:1rem;margin:1.1rem 0 .4rem}
.operations-system .system-group h2:not(.system-group-title):first-of-type{margin-top:0}
.operations-system .system-group .act input[type="text"]{max-width:100%;box-sizing:border-box}
.operations-system .failed-turns td:first-child{white-space:nowrap}
.change-requests{list-style:none;margin:0 0 1.25rem;padding:0;display:grid;gap:.75rem}
.change-requests li {
  padding:.9rem 1rem;border:1px solid var(--line);border-radius:12px;overflow-wrap:anywhere;
}
.change-requests dl{display:flex;flex-wrap:wrap;gap:.45rem 1.25rem;margin:0}
.change-requests dt{font-size:.8rem;color:var(--muted)}
.change-requests dd{margin:0}
.change-requests .merchant-words{white-space:pre-wrap;margin:.7rem 0;text-align:start}
.change-requests form.act{display:flex;align-items:center;gap:.5rem;flex-wrap:wrap;margin:0}
.change-requests .act :is(input,button){min-height:44px}

@media(max-width:1170px){
.operations-home .board,.operations-home .board:not(:has(.view-cards)) {
  grid-template-columns:minmax(0,1fr);grid-template-areas:"cases" "activity";
}
}
@media(max-width:680px){
.operations-home .counts{grid-template-columns:repeat(2,minmax(0,1fr));margin-top:1rem}
.operations-home .count{padding:.75rem .85rem}
.operations-home .count .n{font-size:1.6rem}
.operations-home .count.share .n{font-size:1.25rem}
.needs-panel li{grid-template-columns:minmax(0,1fr) auto}
.needs-panel .why{grid-column:1/-1}
.operations-home .case-filters a{min-height:44px;padding-block:0}
.operations-home .feed ol{max-height:none}
}
"""


def _t(value) -> str:
    return "" if value is None else escape(str(value), quote=True)


def _when(value) -> str:
    """ISO time in Beirut time ("02 Dec 12:04"), full Beirut time on hover; JSON keeps ISO."""
    if not value:
        return ""
    try:
        at = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return _t(value)
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return (
        f"<time datetime='{_t(at.isoformat())}' title='{_t(case_pages._full(at))}'>"
        f"{_t(case_pages._time(at))}</time>"
    )


def _table(headers, rows, *, cls: str | None = None) -> str:
    if not rows:
        return '<p class="empty">Nothing here.</p>'
    head = "".join(f"<th>{_t(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    tag = f"<table class='{_t(cls)}'>" if cls else "<table>"
    return f"{tag}<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _forms(token, target, actions, *, back: str | None = None) -> str:
    """One recorded-action form per action; `back` is the page to return to (EV19), else
    the System page."""
    if not actions:
        return '<span class="empty">No action in this view</span>'
    keep = f'<input type="hidden" name="back" value="{_t(back)}">' if back else ""
    return "".join(
        '<form class="act" method="post" action="/operations/actions">'
        f'<input type="hidden" name="token" value="{_t(token)}">{keep}'
        f'<input type="hidden" name="action_id" value="{uuid4()}">'
        f'<input type="hidden" name="action" value="{_t(action)}">'
        f'<input type="hidden" name="target" value="{_t(target)}">'
        '<input type="text" name="actor" placeholder="Your name" required maxlength="80" '
        'aria-label="Your name">'
        f"<button>{_t(LABELS[action])}</button></form>"
        for action in actions
    )


def _change_forms(token, job) -> str:
    """AM14-AM16: closing an unexpected error needs a written reason."""
    if job["actions"] == ["close_change"]:
        return _why_form(
            token,
            "close_change",
            job["id"],
            reason_required=True,
            placeholder="What you checked or did",
        )
    return _forms(token, job["id"], job["actions"])


def _change_requests(requests, token) -> str:
    title = "<h2 id='change-requests'>Change requests</h2>"
    if not requests:
        return title + "<p class='empty'>No open change requests.</p>"
    items = []
    for request in requests:
        fields = (
            ("Order", _t(request["order_number"])),
            ("Status when asked", _t(request["status"] or "Unknown")),
            ("Merchant", _t(request["merchant_id"])),
            ("Requested", _when(request["requested_at"])),
        )
        details = "".join(f"<div><dt>{label}</dt><dd>{value}</dd></div>" for label, value in fields)
        items.append(
            f"<li><dl>{details}</dl>"
            f"<p class='merchant-words' dir='auto'>{_t(request['merchant_words'])}</p>"
            f"{_forms(token, request['id'], ['close_change_request'])}</li>"
        )
    return (
        title
        + f"<ul class='change-requests' aria-labelledby='change-requests'>{''.join(items)}</ul>"
    )


GAPS = {
    "cursor_expired": "The company no longer kept updates from where we stopped reading.",
    "updates_too_old": "Missed updates older than the catch-up limit opened no case.",
}


def _why_form(token, action, target, *, reason_required: bool, placeholder: str) -> str:
    """A recorded action with a written reason (switches, release anyway)."""
    required = " required minlength='10'" if reason_required else ""
    return (
        '<form class="act why" method="post" action="/operations/actions">'
        f'<input type="hidden" name="token" value="{_t(token)}">'
        f'<input type="hidden" name="action_id" value="{uuid4()}">'
        f'<input type="hidden" name="action" value="{_t(action)}">'
        f'<input type="hidden" name="target" value="{_t(target)}">'
        f'<input type="text" name="detail" placeholder="{_t(placeholder)}" maxlength="500"'
        f' aria-label="Reason"{required}>'
        '<input type="text" name="actor" placeholder="Your name" required maxlength="80" '
        'aria-label="Your name">'
        f"<button>{_t(LABELS[action])}</button></form>"
    )


GATE_STATES = {
    "passes": "Passes: no worse than live and no rule broken",
    "replay": "Needs more tries before it can be judged",
    "blocked": "Blocked",
    "not tested": "Not tested yet",
}


def _release_banner(release, *, href="#release", show_inactive=True) -> str:
    warnings = _release_warnings(release, href=href, show_inactive=show_inactive)
    return f"<div id='release-banner'>{warnings}</div>"


def _release_warnings(release, *, href, show_inactive) -> str:
    if not release:
        return ""
    parts = []
    if release["released"] is None:
        if release["gate_on"]:
            parts.append(
                "<div class='banner' role='alert'>This version is not released: the coordination "
                f"agent is off until it is. See <a href='{href}'>Version and release</a>.</div>"
            )
        elif show_inactive:
            parts.append(
                "<div class='banner calm'>This version is not released (the release gate is off "
                f"on this service). See <a href='{href}'>Version and release</a>.</div>"
            )
    watch = release.get("watch")
    if watch and watch["reasons"]:
        parts.append(
            "<div class='banner' role='alert'>Consider going back to the previous version: "
            + _t("; ".join(watch["reasons"]))
            + f". See <a href='{href}'>Version and release</a>.</div>"
        )
    return "".join(parts)


def _release(release, token) -> str:
    """Release plan R1–R6 (owner, 2026-11-22): the running version, the gate, the switches and
    the 24-hour watch."""
    if not release:
        return ""
    version = release["version"]
    parts = ["<h2 id='release'>Version and release</h2>"]
    code = _t(version["commit"] or "unknown commit") + (
        f" with uncommitted changes ({_t(version['changes'])})" if version["changes"] else ""
    )
    agent = version.get("agent") or {}
    if agent.get("text"):
        parts.append(
            f"<p class='agent-version'>Agent version <strong>{_t(agent['text'])}</strong>.</p>"
        )
    parts.append(
        f"<p>Running version <code>{_t(version['fingerprint'])}</code> (code {code}). "
        "A version is the code, the prompts, the model files and the behaviour settings; a "
        "change to any of them is a new version. Release gate on this service: "
        + ("<strong>on</strong>." if release["gate_on"] else "off (the agent runs unreleased).")
        + "</p>"
    )
    record = release["released"]
    tagged = release.get("tagged")
    if record is None and tagged is not None:
        parts.append(
            f"<p>Released as agent {_t(tagged['version'])}"
            + (f" on {_t(str(tagged['date'])[:10])}" if tagged.get("date") else "")
            + (f": “{_t(tagged['note'])}”" if tagged.get("note") else "")
            + ". This copy runs from its release tag; the release gate and the test runs are "
            "kept by the development checkout.</p>"
        )
    elif record is not None:
        parts.append(
            f"<p>Released {_t(record['released_at'][:16].replace('T', ' '))} UTC by "
            f"{_t(record['released_by'])}"
            + (f", anyway: “{_t(record['reason'])}”" if record["overridden"] else "")
            + ".</p>"
        )
    else:
        verdict = release["verdict"]
        parts.append(
            f"<p><strong>Gate: {_t(GATE_STATES[verdict['state']])}</strong>"
            + (
                (
                    f" (compared with agent {_t(verdict['live_agent'])} in production, version "
                    f"<code>{_t(verdict['live'])}</code>)"
                    if verdict.get("live_agent")
                    else f" (compared with live version <code>{_t(verdict['live'])}</code>)"
                )
                if verdict["live"]
                else " (first release: no live version to compare with)"
            )
            + ".</p>"
        )
        if verdict["reasons"]:
            parts.append(
                "<ul>" + "".join(f"<li>{_t(r)}</li>" for r in verdict["reasons"]) + "</ul>"
            )
        if verdict.get("replay_command"):
            parts.append(f"<p>Re-play (paid): <code>{_t(verdict['replay_command'])}</code></p>")
        if verdict["state"] == "not tested":
            parts.append(
                "<p class='note'>Run every approved story on this version (paid, about USD "
                "0.50): <code>uv run python -m wasel_runtime.evaluation run --live --stories all "
                "--tries 1 --settings &lt;this service's settings&gt;</code></p>"
            )
        if verdict["stories"]:
            parts.append(
                _table(
                    ("Story", "Tries", "Failed", "On live", "Judged"),
                    [
                        (
                            _t(s["story"]),
                            _t(s["tries"]),
                            _t(s["failed"]),
                            "—"
                            if s["live_passes"] is None
                            else ("passes" if s["live_passes"] else "fails"),
                            _t(s["judged"]),
                        )
                        for s in verdict["stories"]
                    ],
                )
            )
        parts.append("<div class='release-actions'>")
        if verdict["state"] == "passes":
            parts.append(_forms(token, version["fingerprint"], ["release"]))
        parts.append(
            _why_form(
                token,
                "release_anyway",
                version["fingerprint"],
                reason_required=True,
                placeholder="Why it should go live anyway",
            )
        )
        parts.append("</div>")
    watch = release.get("watch")
    if watch:
        until = _t(watch["until"][:16].replace("T", " "))
        if watch["reasons"]:
            previous = watch.get("previous")
            back = (
                f" Previous version <code>{_t(previous['fingerprint'])}</code> (code "
                f"{_t(previous.get('commit') or 'unknown')}"
                + (f", image {_t(previous['image'])}" if previous.get("image") else "")
                + "): redeploy it to go back."
                if previous
                else " There is no earlier release to go back to; switch the agent off below "
                "if it must stop."
            )
            parts.append(
                "<p class='target-missed'>Consider going back: "
                + _t("; ".join(watch["reasons"]))
                + "."
                + back
                + "</p>"
            )
        else:
            parts.append(f"<p class='target-met'>Watching this release until {until} UTC: "
                         "nothing to worry about so far.</p>")  # fmt: skip

    controls = release["controls"]
    parts.append("<h3>Switches</h3>")
    rows = []
    if controls["coordination"]:
        rows.append(
            (
                "Coordination agent (everyone)",
                "on" if controls["agent"] else "<strong>off</strong>",
                _why_form(
                    token,
                    "agent_off" if controls["agent"] else "agent_on",
                    "all",
                    reason_required=False,
                    placeholder="Reason (optional)",
                ),
            )
        )
        for merchant, on in controls["merchants"].items():
            rows.append(
                (
                    f"Agent for {_t(merchant)}",
                    "on" if on else "<strong>off</strong>",
                    _why_form(
                        token,
                        "agent_off" if on else "agent_on",
                        merchant,
                        reason_required=False,
                        placeholder="Reason (optional)",
                    ),
                )
            )
    rows.append(
        (
            "Grafana alerts",
            "on" if controls["alerts"] else "off",
            _why_form(
                token,
                "alerts_off" if controls["alerts"] else "alerts_on",
                "alerts",
                reason_required=False,
                placeholder="Reason (optional)",
            ),
        )
    )
    parts.append(_table(("Switch", "Now", "Change"), rows))
    parts.append(
        "<p class='note'>Off, the agent takes no step and sends nothing; cases still open and "
        "show in “needs you”, and their waiting work runs once it is on again. Geography has "
        "its own switch above.</p>"
    )
    if controls["history"]:
        parts.append(
            _table(
                ("When (UTC)", "Change", "For", "Who", "Reason"),
                [
                    (
                        _t(h["at"][:16].replace("T", " ")),
                        _t(h["action"].replace("_", " ")),
                        _t(h["target"]),
                        _t(h["actor"]),
                        _t(h["detail"] or ""),
                    )
                    for h in controls["history"]
                ],
            )
        )
    if release["history"]:
        parts.append("<h3>Releases</h3>")
        parts.append(
            _table(
                ("When (UTC)", "Agent", "Version", "Code", "Who", "How"),
                [
                    (
                        _t(r["released_at"][:16].replace("T", " ")),
                        _t(r.get("agent_version") or "—"),
                        f"<code>{_t(r['fingerprint'])}</code>",
                        _t(r["commit"] or ""),
                        _t(r["released_by"]),
                        _t("anyway: " + (r["reason"] or "") if r["overridden"] else "gate passed"),
                    )
                    for r in release["history"]
                ],
            )
        )
    return "".join(parts)


def _monitoring_row(found) -> tuple:
    if not found:
        return ("Monitoring (Grafana)", "off", "")
    if not found["grafana"]:
        state = "off (no keys)"
    else:
        state = f"sending every minute (sends not accepted: {_t(found['send_failures'])})"
    alerts = "alerts on" if found["alerts_on"] else "alerts off until the service is hosted"
    return ("Monitoring (Grafana)", f"{state}; {alerts}", "")


def _part(name: str, html: str) -> str:
    return f"<div class='live-part' id='part-{name}'>{html}</div>" if html else ""


_QUEUES = (
    ("change_requests", "change-requests", "Change requests"),
    ("stopped_jobs", "stopped-jobs", "Stopped jobs"),
    ("stopped_changes", "stopped-changes", "Stopped order changes"),
    ("waiting_for_team", "retries", "Turns to retry"),
    ("unsent_coordination", "unconfirmed-messages", "Unconfirmed coordination messages"),
    ("held_coordination", "waiting-messages", "Messages waiting for review"),
)


def _attention(view):
    items = [
        (len(view.get(key, [])), anchor, label) for key, anchor, label in _QUEUES if view.get(key)
    ]
    frinzo = view.get("frinzo") or {}
    frinzo_items = len(frinzo.get("sends", [])) + len(frinzo.get("left_for_staff", []))
    if frinzo_items:
        items.append((frinzo_items, "frinzo", "Frinzo messages"))
    return items


def _system_problem(view, attention):
    connection = view.get("company_connection") or {}
    timers = view.get("timers", {})
    release = view.get("release") or {}
    watch = release.get("watch") or {}
    return (
        bool(attention or view.get("failed_bursts"))
        or bool(connection.get("failing_since") or connection.get("alert_error"))
        or any(timers.get(key) for key in ("worker_error", "timer_error", "coordination_error"))
        or bool(release.get("gate_on") and release.get("released") is None)
        or bool(watch.get("reasons"))
    )


def _start(title, page):
    return [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        f"<title>{title} · WASEL</title><style>",
        STYLE,
        case_pages.STYLE,
        test_results_page.STYLE,
        tiles.STYLE,
        charts.STYLE,
        metrics.HELP_STYLE,
        ".ages{margin:0 0 18px}.ages .chart{padding:12px 18px}",
        HOME_STYLE,
        "@media(max-width:700px){.operations-system table{display:block;overflow-x:auto}"
        ".operations-system .failed-turns td:nth-child(4)"
        "{min-width:14rem;overflow-wrap:break-word}}",
        f"</style></head><body class='operations-{page}'>{case_pages.nav(page)}<main>",
    ]


def render_home(view, *, flash=None, needs_you=False, cases_as=None, pulse=None, now=None):
    rows = view.get("open_cases", [])
    events = (pulse or {}).get("events", [])
    attention = _attention(view)
    problem = _system_problem(view, attention)
    status = (
        "<a class='system-status sp-pill missed' href='/operations/system'>"
        f"{tiles.status('missed', 'System needs attention')}</a>"
        if problem
        else "<a class='system-status sp-pill met' href='/operations/system'>"
        f"{tiles.status('met', 'No system issues reported')}</a>"
    )
    parts = _start("Operations", "home")
    parts.append(
        "<div class='sp-top'><div><h1>Overview</h1>"
        "<p class='sp-ask'>What needs attention right now?</p></div>"
        f"<div id='system-status'>{status}</div></div>"
        "<details class='sp-how'><summary>How to read this</summary>"
        "<p>Everything here updates by itself. Needs you: cases and System queues waiting for "
        "a person. Overdue checks: cases past their next check time. Handled without staff: "
        "the share of cases closed in the last 7 days with no staff step; the small bars are "
        "the days. Days and times are Beirut time.</p>"
        "<p>The pill opens System, where the switches, connections and queues are.</p></details>"
    )
    if flash:
        parts.append(f"<div class='flash' role='status'>{_t(flash)}</div>")
    parts.append(
        _release_banner(view.get("release"), href="/operations/system#release", show_inactive=False)
    )
    parts.append(case_pages.counts(pulse))
    parts.append(case_pages.age_bar(rows, now or datetime.now(UTC)))
    parts.append(case_pages.needs_list(rows, attention))
    parts.append("<div class='board'>")
    parts.append(case_pages.case_list(rows, needs_you, cases_as, events, now))
    parts.extend(
        (
            case_pages.feed(events) if pulse is not None else "",
            "</div></main></body></html>",
        )
    )
    return "".join(parts)


# EV19 (owner, 2026-11-25): administration and the staff queues. Test results moved to the
# Testing page, quality on real cases and ratings to Production agent (now Agent quality), the
# targets to Service health.
_SYSTEM_GROUPS = (
    ("staff-queues", "Staff queues"),
    ("release-controls", "Switches and release controls"),
    ("company-connection", "Company connection and workers"),
    ("spending-and-audit", "Spending and audit"),
)


def render(view, *, token, flash=None):
    page = _start("System", "system")
    links = "".join(f"<a href='#{anchor}'>{title}</a>" for anchor, title in _SYSTEM_GROUPS)
    problem = _system_problem(view, _attention(view))
    page.extend(
        (
            tiles.top(
                "System",
                "Are the switches, connections and queues in order?",
                "missed" if problem else "met",
                "Needs attention" if problem else "No issues reported",
                [
                    "Four groups: staff queues, switches and release, the company connection "
                    "and workers, spending and audit. A group shows only what has records.",
                    # GA1: staff-only words leave the grader's copy (`access.for_viewer`).
                    "<!--staff-->Actions are recorded with your name and the time.<!--/staff-->",
                ],
            ),
            f"<nav class='system-index' aria-label='System sections'>{links}</nav>",
        )
    )
    if flash:
        page.append(f"<div class='flash' role='status'>{_t(flash)}</div>")
    page.append(_release_banner(view.get("release")))
    groups = {anchor: [] for anchor, _ in _SYSTEM_GROUPS}

    parts = groups["staff-queues"]
    frinzo = view.get("frinzo")
    if frinzo and (frinzo["sends"] or frinzo["left_for_staff"]):
        parts.append("<h2 id='frinzo'>Frinzo messages</h2>")
        parts.append(
            "<p class='note'>Sends whose result is unknown or failed. Unknown sends are never "
            "resent automatically: check in Frinzo whether the person got it.</p>"
        )
        parts.append(
            _table(
                ("When", "To", "Result", "Reason"),
                [
                    (_when(s["updated_at"]), _t(s["recipient"]), _t(s["status"]), _t(s["reason"]))
                    for s in frinzo["sends"]
                ],
            )
        )
        parts.append("<p class='note'>Messages left for staff (too old, or not text).</p>")
        parts.append(
            _table(
                ("Sent", "From", "Why"),
                [
                    (_when(e["occurred_at"]), _t(e["person"]), _t(e["outcome"]))
                    for e in frinzo["left_for_staff"]
                ],
            )
        )

    parts = groups["company-connection"]
    geography = view.get("geography")
    if geography is not None:
        parts.append("<h2>Geography</h2>")
        if not geography["configured"]:
            parts.append(
                "<p class='note'>Not configured: orders go to the company without area or "
                "route, and staff route them.</p>"
            )
        elif geography["on"]:
            parts.append(
                "<p class='note'><strong>On.</strong> Each confirmed order's address is routed "
                "(paid model and map calls).</p>"
            )
            parts.append(_forms(token, "geography", ["geography_off"]))
        else:
            parts.append(
                "<p class='note'><strong>Off.</strong> Orders go to the company without area "
                "or route, and staff route them. No routing cost.</p>"
            )
            parts.append(_forms(token, "geography", ["geography_on"]))

    connection = view.get("company_connection")
    if connection is not None:
        parts.append("<h2>Company connection</h2>")
        if connection["failing_since"]:
            told = (
                f" Operations contacts were told at {_when(connection['alerted_at'])}."
                if connection["alerted_at"]
                else " Operations contacts are told after a few minutes."
            )
            parts.append(
                "<p class='flash' role='status'>Company records cannot be reached since "
                f"{_when(connection['failing_since'])} ({_t(connection['last_reason'])}). "
                f"New delays and cancellations may be late.{told}</p>"
            )
        else:
            parts.append(
                f"<p class='note'>Working. Last good check: {_when(connection['last_ok_at'])}.</p>"
            )
        if connection["alert_error"]:
            parts.append(f"<p class='note'>Alert not sent: {_t(connection['alert_error'])}</p>")
        if connection["gaps"]:
            parts.append(
                "<p class='note'>Some company updates may be missing (most recent last):</p>"
            )
            parts.append(
                _table(
                    ("When", "What"),
                    [
                        (_when(g["at"]), _t(GAPS.get(g["reason"], g["reason"])))
                        for g in connection["gaps"]
                    ],
                )
            )

    parts = groups["staff-queues"]
    parts.append(_change_requests(view.get("change_requests", []), token))
    if view.get("stopped_jobs"):
        parts.append("<h2 id='stopped-jobs'>Stopped jobs</h2>")
        parts.append(
            _table(
                ("Order", "Merchant", "Why it stopped", "Message", "Since", "Actions"),
                [
                    (
                        f"<code>{_t(job['id'])}</code>",
                        _t(job["merchant"]),
                        _t(job["explanation"])
                        + (
                            f"<br><small>{_t(job['error'])}</small>"
                            if job["reason"] == "unexpected" and job.get("error")
                            else ""
                        ),
                        f"<pre dir='auto'>{_t(job['message'])}</pre>" if job["message"] else "",
                        _when(job["since"]),
                        _forms(token, job["id"], job["actions"]),
                    )
                    for job in view["stopped_jobs"]
                ],
            )
        )

    if view.get("stopped_changes"):
        parts.append("<h2 id='stopped-changes'>Stopped order changes</h2>")
        parts.append(
            "<p class='note'>Check these with the company first. A checked outcome or a "
            "resend messages the merchant once; Close sends nothing.</p>"
        )
        parts.append(
            _table(
                (
                    "Order",
                    "Merchant",
                    "Change asked",
                    "Why it stopped",
                    "Message",
                    "Since",
                    "Actions",
                ),
                [
                    (
                        _t(job["order_number"])
                        + (f"<br><small>{_t(job['customer'])}</small>" if job["customer"] else ""),
                        _t(job["merchant"]),
                        f"<pre dir='auto'>{_t(chr(10).join(job['changes']))}</pre>"
                        f"<p class='merchant-words' dir='auto'>{_t(job['words'])}</p>",
                        _t(job["explanation"])
                        + (f"<br><small>{_t(job['error'])}</small>" if job["error"] else ""),
                        f"<pre dir='auto'>{_t(job['message'])}</pre>" if job["message"] else "",
                        _when(job["since"]),
                        _change_forms(token, job),
                    )
                    for job in view["stopped_changes"]
                ],
            )
        )

    if view.get("waiting_for_team"):
        parts.append("<h2 id='retries'>Turns to retry</h2>")
        parts.append(
            _table(
                ("Person", "Since", "Messages waiting", "Last failure", "Actions"),
                [
                    (
                        _t(w["person"]),
                        _when(w["since"]),
                        _t(w["messages"]),
                        f"<small>{_t(w['last_reason'])}</small>",
                        _forms(token, w["person"], ["retry_now"]),
                    )
                    for w in view["waiting_for_team"]
                ],
            )
        )

    if view.get("turn_failures"):
        parts.append("<h2>Recent failed turns</h2>")
        parts.append(
            _table(
                ("When", "Person", "Try", "Reason"),
                [
                    (
                        _when(f["at"]),
                        _t(f["person"]),
                        _t(f["attempt"]),
                        f"<small>{_t(f['reason'])}</small>",
                    )
                    for f in view["turn_failures"]
                ],
                cls="failed-turns",
            )
        )

    if view.get("failed_bursts"):
        parts.append("<h2>Failed bursts</h2>")
        parts.append(
            _table(
                ("Person", "Error", "Messages waiting"),
                [
                    (_t(b["person"]), _t(b["error"]), _t(b["waiting_messages"]))
                    for b in view["failed_bursts"]
                ],
            )
        )

    parts = groups["company-connection"]
    timers = view["timers"]
    parts.append("<h2 id='workers'>Workers and timers</h2>")
    parts.append(
        _table(
            ("Part", "Running", "Last error"),
            [
                ("Order worker", _t(timers["worker_running"]), _t(timers["worker_error"])),
                (
                    "Draft and burst timers",
                    f"draft={_t(timers['draft_timer_running'])}, "
                    f"burst={_t(timers['burst_timer_running'])}"
                    if "draft_timer_running" in timers and "burst_timer_running" in timers
                    else "",
                    _t(timers["timer_error"]),
                ),
                (
                    "Coordination driver",
                    _t(timers["coordination_running"]),
                    _t(timers["coordination_error"]),
                ),
                (
                    "Turn worker pool",
                    f"{_t(timers['active_turn_workers'])} / {_t(timers['max_turn_workers'])} "
                    f"(pending people: {_t(timers['pending_burst_people'])})",
                    "",
                ),
                (
                    "Coordination worker pool",
                    f"{_t(timers['active_coordination_workers'])} / "
                    f"{_t(timers['max_coordination_workers'])} "
                    f"(pending wakes: {_t(timers['pending_coordination_wakes'])})",
                    "",
                ),
                ("SQLite lock-wait failures", _t(timers["lock_wait_failures"]), ""),
                (
                    "Tracing",
                    ("on" if timers["tracing"]["on"] else "off")
                    + f" (steps not recorded: {_t(timers['tracing']['recording_failures'])}); "
                    + "Langfuse: "
                    + (
                        f"sending (batches not accepted: "
                        f"{_t(timers['tracing']['langfuse_failures'])})"
                        if timers["tracing"]["langfuse"]
                        else "off (no keys)"
                    ),
                    "",
                ),
                _monitoring_row(timers.get("monitoring")),
            ],
        )
    )

    parts = groups["staff-queues"]
    if view.get("unsent_coordination"):
        parts.append("<h2 id='unconfirmed-messages'>Unconfirmed coordination messages</h2>")
        parts.append(
            "<details class='explain'><summary aria-label='About delivery confirmation'>?"
            "</summary><p>Check with the recipient, then resend once or mark as sent. "
            "Marking sends nothing.</p></details>"
        )
        parts.append(
            _table(
                ("To", "Order", "Why it is here", "Message", "Since", "Actions"),
                [
                    (
                        _t(u["person"])
                        + (f"<br><small>{_t(u['role'])}</small>" if u["role"] else ""),
                        _t(", ".join(u["orders"])),
                        _t(u["explanation"])
                        + (f"<br><small>{_t(u['detail'])}</small>" if u["detail"] else ""),
                        f"<pre dir='auto'>{_t(u['message'])}</pre>",
                        _when(u["since"]),
                        _forms(token, u["id"], u["actions"]),
                    )
                    for u in view.get("unsent_coordination", [])
                ],
            )
        )

    if view.get("held_coordination"):
        parts.append("<h2 id='waiting-messages'>Coordination messages waiting</h2>")
        parts.append(
            _table(
                ("Person", "Waiting since", "Message"),
                [
                    (_t(h["person"]), _when(h["since"]), f"<pre dir='auto'>{_t(h['text'])}</pre>")
                    for h in view["held_coordination"]
                ],
            )
        )

    if view.get("held_by_staff"):
        parts.append("<h2>Conversations held by staff</h2>")
        held = view["held_by_staff"]
        parts.append(
            _table(
                ("Person", "Agent returns at the latest", "Messages kept for staff", "Actions"),
                [
                    (
                        _t(h["person"]),
                        _when(h["until"]),
                        _t(h["kept_messages"]),
                        _forms(token, h["person"], ["hand_back"]),
                    )
                    for h in held
                ],
            )
        )
    parts.append(
        '<form class="act" method="post" action="/operations/actions">'
        f'<input type="hidden" name="token" value="{_t(token)}">'
        f'<input type="hidden" name="action_id" value="{uuid4()}">'
        '<input type="hidden" name="action" value="pause">'
        '<label class="who">Pause the agent for a sender: '
        '<input type="text" name="target" placeholder="Sender number" required maxlength="200">'
        '</label> <input type="text" name="actor" placeholder="Your name" required '
        'maxlength="80" aria-label="Your name"> <button>Pause the agent</button></form>'
    )

    # Lively plan step C: these parts refresh live (a part holding typed text waits).
    groups["release-controls"].append(_part("release", _release(view.get("release"), token)))

    parts = groups["spending-and-audit"]
    if view.get("spending"):
        parts.append("<h2>Model spending</h2>")
        parts.append(
            "<p class='note'>Reported cost comes from the provider. Budget used includes "
            "settled costs and upper bounds still held for pending, unknown or older calls.</p>"
        )
        parts.append(
            _table(
                ("Model", "Calls", "Reported USD", "Calls without a cost", "Budget used USD"),
                [
                    (
                        _t(s["model"]),
                        _t(s["calls"] if s["calls"] is not None else "not recorded here"),
                        _t(s["reported_usd"]),
                        _t(s["unknown_cost_calls"]),
                        _t(s["reserved_usd"] if s["reserved_usd"] is not None else "no records"),
                    )
                    for s in view["spending"]
                ],
            )
        )

    if view.get("actions"):
        parts.append("<h2 id='recent-actions'>Recent actions</h2>")
        parts.append(
            _table(
                ("When", "Who", "Action", "Target", "Result"),
                [
                    (
                        _when(a["at"]),
                        _t(a["actor"]),
                        _t(LABELS.get(a["action"], a["action"])),
                        _t(a["target"]),
                        _t(a["result"]),
                    )
                    for a in view["actions"]
                ],
            )
        )
    for anchor, title in _SYSTEM_GROUPS:
        content = "".join(groups[anchor]) or "<p class='empty'>No records yet.</p>"
        page.append(
            f"<section class='system-group' id='{anchor}' aria-labelledby='{anchor}-title' "
            "tabindex='-1'>"
            f"<h2 class='system-group-title' id='{anchor}-title'>{title}</h2>{content}</section>"
        )
    page.append("</main></body></html>")
    return "".join(page)
