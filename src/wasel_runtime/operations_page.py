"""Server-rendered operations home and System page.

Each form carries an action ID so submitting it twice records one action.
"""

from datetime import date
from html import escape
from uuid import uuid4

from wasel_runtime import case_actions, case_pages, test_results_page
from wasel_runtime.icons import icon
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
.operations-home h1,.operations-system h1 {
  font-size:clamp(2rem,4vw,2.85rem);
  font-weight:850;
  letter-spacing:-.035em;
  line-height:1.1;
}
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
.system-status {
  display:inline-flex;align-items:center;gap:8px;min-height:44px;padding:0 .85rem;
  border-radius:999px;box-shadow:var(--inset);text-decoration:none;
  color:var(--green);font-weight:750;
}
.system-status:hover{text-decoration:underline}
.system-status.warning{color:var(--red);background:var(--red-soft);box-shadow:none}

.overview-metrics {
  display:grid;
  grid-template-columns:minmax(0,1fr) minmax(0,1.65fr);
  gap:clamp(1rem,2.5vw,1.75rem);
}
.metric {
  min-width:0;
  padding:clamp(1rem,2.4vw,1.65rem);
  border-radius:var(--radius);
  box-shadow:var(--raised);
  background:var(--paper);
}
.metric h2{margin:0;font-size:1.15rem}
.metric p{margin:.15rem 0 0;color:var(--muted);font-size:.9rem}
.metric-gauge{background:var(--primary);color:var(--paper)}
.metric-gauge h2,.metric-gauge p{color:var(--paper)}
.metric-gauge .metric-foot{text-align:center;margin-top:.75rem}
.gauge {
  display:grid;
  place-items:center;
  width:10.5rem;
  aspect-ratio:1;
  margin:1rem auto 0;
  border-radius:50%;
  box-shadow:inset 1px 2px 4px #14291f;
  background:conic-gradient(from 180deg,var(--accent) var(--value,0%),#466859 0);
}
.gauge-value {
  display:grid;place-items:center;
  width:calc(100% - 1.45rem);aspect-ratio:1;border-radius:50%;
  background:var(--primary);box-shadow:3px 4px 9px #14291f,-2px -2px 6px rgb(255 255 255 / .12);
  color:var(--paper);font-size:2.55rem;font-weight:850;letter-spacing:-.045em;
  font-variant-numeric:tabular-nums;
}
.gauge-empty .gauge-value{font-size:1.05rem;letter-spacing:0}
.closure-bars {
  display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:clamp(4px,1vw,12px);
  margin:1.25rem 0 0;padding:0;list-style:none;
}
.closure-bar {
  display:grid;grid-template-rows:auto 7.5rem auto;gap:6px;min-width:0;
  text-align:center;font-size:.82rem;color:var(--muted);
}
.closure-bar strong{color:var(--ink);font-size:1rem;font-variant-numeric:tabular-nums}
.bar-track {
  display:flex;align-items:flex-end;justify-content:center;
  padding:4px;
  border-radius:9px;box-shadow:var(--inset);
}
.bar-fill {
  width:100%;height:var(--bar);border-radius:6px;background:var(--primary);
}
.closure-bar:last-child .bar-fill{background:var(--accent)}
.closure-bar:last-child time{font-weight:850;color:var(--ink)}

.operations-home .counts {
  display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:0;
  margin:1.4rem 0;border-radius:var(--radius);box-shadow:var(--inset);padding:.25rem;
}
.operations-home .count {
  min-width:0;box-shadow:none;background:transparent;border-radius:0;padding:12px 14px;
  border:0;border-inline-start:1px solid var(--line);
}
.operations-home .count:first-child{border-inline-start:0}
.operations-home .count.alert{box-shadow:none;color:var(--red)}
.operations-home .count .what {
  display:block;color:var(--muted);text-transform:none;letter-spacing:0;font-size:.84rem;
}
.operations-home .count.alert .what{color:var(--red)}
.operations-home .count .n{font-size:1.5rem;margin-bottom:3px}
.operations-home .attention {
  margin:1rem 0;padding:.6rem 1rem .8rem;background:var(--red-soft);border-radius:12px;
}
.attention h2{margin:4px 0;color:var(--red)}
.attention ul{display:flex;flex-wrap:wrap;gap:0 24px;list-style:none;margin:0;padding:0}
.attention a{display:inline-block;padding:9px 0;color:var(--red);font-weight:800}

.operations-home .board,.operations-home .board:not(:has(.view-cards)) {
  grid-template-columns:minmax(0,1fr) minmax(12rem,25%);
  grid-template-areas:"cases activity" "route activity";
  gap:1.5rem;
  margin-top:1.5rem;
}
.operations-home #cases{grid-area:cases;min-width:0}
.operations-home #case-route{grid-area:route;min-width:0}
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
.operations-home .pipeline .lane{text-transform:none;letter-spacing:0;font-size:.8rem}
.operations-home .pipeline .dot{margin:4px;position:relative;box-shadow:none}
.operations-home .pipeline .dot::after{content:"";position:absolute;inset:-5px}
.operations-home .pipeline .dot.needs-you{box-shadow:0 0 0 2px var(--paper),0 0 0 3px var(--red)}
.operations-home .pipeline a[data-waiting]{background:var(--accent)}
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
html:not(.calm) .operations-home .pipeline a[data-waiting] {
  animation:reply-pending 3s var(--ease) infinite alternate;
}
html:not(.calm) .operations-home .pipeline [data-due] {
  translate:var(--due-offset,0px) 0;transition:translate 1s var(--ease);
}
@keyframes route-in-use{to{transform:translateX(16px)}}
@keyframes reply-pending{from{opacity:.75}to{opacity:1}}
}

.operations-system [id]{scroll-margin-block:12px}
.operations-system .system-index{display:flex;flex-wrap:wrap;gap:0 20px;margin:12px 0 20px}
.operations-system .system-index a {
  display:inline-flex;align-items:center;min-height:44px;font-weight:750;
}
.system-group{margin:1.5rem 0 2rem;border-top:1px solid var(--line);padding-top:1rem}
.operations-system .system-group-title{font-size:1.5rem;margin:0 0 .8rem}
.operations-system .system-group h2:not(.system-group-title){font-size:1rem}
.operations-system .system-group .act input[type="text"]{max-width:100%;box-sizing:border-box}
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
  grid-template-columns:minmax(0,1fr);grid-template-areas:"cases" "route" "activity";
}
}
@media(max-width:680px){
.overview-metrics{grid-template-columns:minmax(0,1fr)}
.gauge{width:8.5rem;margin-top:.7rem}
.gauge-value{font-size:2rem}
.closure-bars{margin-top:.85rem}
.closure-bar{grid-template-rows:auto 5.5rem auto}
.operations-home .counts{grid-template-columns:repeat(6,minmax(0,1fr));margin-top:1rem}
.operations-home .count{grid-column:span 2;padding:8px}
.operations-home .count:nth-child(n+4){grid-column:span 3;border-top:1px solid var(--line)}
.operations-home .count:nth-child(4){border-inline-start:0}
.operations-home .case-filters a{min-height:44px;padding-block:0}
.operations-home .feed ol{max-height:none}
}
"""


def _t(value) -> str:
    return "" if value is None else escape(str(value), quote=True)


def _when(value) -> str:
    """ISO time as "2026-11-17 09:00 UTC"; the exact value stays in the JSON view."""
    if not value:
        return ""
    from datetime import datetime

    try:
        return _t(datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M UTC"))
    except ValueError:
        return _t(value)


def _table(headers, rows) -> str:
    if not rows:
        return '<p class="empty">Nothing here.</p>'
    head = "".join(f"<th>{_t(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _forms(token, target, actions) -> str:
    if not actions:
        return '<span class="empty">No action in this view</span>'
    return "".join(
        '<form class="act" method="post" action="/operations/actions">'
        f'<input type="hidden" name="token" value="{_t(token)}">'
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


def _to_rate(items) -> str:
    """Rating plan T3: today's few agent messages to rate, from cases closed in the last day."""
    if items is None:
        return ""
    parts = ["<h2 id='to-rate'>To rate</h2>"]
    if not items:
        parts.append("<p class='empty'>Nothing to rate: no unrated message from a case closed "
                     "in the last day.</p>")  # fmt: skip
        return "".join(parts)
    parts.append(
        "<p class='note'>Up to 5 a day, reports first. Rate each on the case page; "
        "<a href='/operations/ratings'>Ratings</a> shows how people and the grader agree.</p>"
    )
    parts.append(
        _table(
            ("Order", "To", "Message"),
            [
                (
                    f"<a href='/operations/cases/{_t(i['case_id'])}#rating'>{_t(i['order'])}</a>",
                    _t(i["role"].replace("_", " ")),
                    f"<span dir='auto'>{_t(i['text'][:160])}</span>",
                )
                for i in items
            ],
        )
    )
    return "".join(parts)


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


TARGET_STATES = {
    "met": "Met",
    "at risk": "At risk: the last hour is using the allowance fast",
    "missed": "Missed",
    "too few": "Too few to judge",
}


def _targets(lines) -> str:
    """Monitoring plan M3: the service targets over the last 24 hours, worked out from the same
    records Grafana's alerts read. Starting guesses, reviewed after the first real week."""
    if lines is None:
        return ""
    return (
        "<h2 id='targets'>Service targets</h2>"
        "<p class='note'>The last 24 hours. Starting guesses until there is real traffic; "
        "fewer than 5 events is too few to judge. Graphs and alerts are in Grafana when its "
        "keys are set.</p>"
        + _table(
            ("Target", "Allowed", "Events", "Missed", "State"),
            [
                (
                    _t(line["reads"]),
                    _t(line["allowed"]),
                    _t(line["events"]),
                    _t(line["bad"]),
                    f"<span class='target-{_t(line['state']).replace(' ', '-')}'>"
                    f"{_t(TARGET_STATES[line['state']])}</span>",
                )
                for line in lines
            ],
        )
    )


def _monitoring_row(found) -> tuple:
    if not found:
        return ("Monitoring (Grafana)", "off", "")
    if not found["grafana"]:
        state = "off (no keys)"
    else:
        state = f"sending every minute (sends not accepted: {_t(found['send_failures'])})"
    alerts = "alerts on" if found["alerts_on"] else "alerts off until the service is hosted"
    return ("Monitoring (Grafana)", f"{state}; {alerts}", "")


def _live_quality(quality, token) -> str:
    """Step 5 (owner, 2026-11-22): the scorecard's message rules and question limits on real
    cases, with the same definitions as the test results below. Test runs are never counted."""
    if quality is None:
        return ""
    parts = [
        "<h2 id='live-quality'>Quality on real cases</h2>",
        f"<p class='note'>Open cases and cases closed in the last {_t(quality['days'])} days, "
        "checked with the scorecard's rules. A broken message rule means a real person saw the "
        "message.</p>",
        _table(
            ("Cases", "A message broke a rule", "Over a question limit", "Stuck"),
            [
                (
                    _t(quality["cases"]),
                    _t(quality["rule_broken"]),
                    _t(quality["over_limit"]),
                    _t(quality["stuck"]),
                )
            ],
        ),
    ]
    if quality["waiting"]:
        parts.append("<h3>Broken rules waiting for review</h3>")
        parts.append(
            _table(
                ("Order", "Rule", "Latest message", "Action"),
                [
                    (
                        f"<a href='/operations/cases/{_t(c['id'])}'>{_t(c['order'])}</a>",
                        _t(", ".join(c["reasons"])),
                        f"<p dir='auto'>{_t(c['message'][:300])}</p>",
                        _forms(token, c["id"], ["mark_reviewed"]),
                    )
                    for c in quality["waiting"]
                ],
            )
        )
    return "".join(parts)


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
        HOME_STYLE,
        "@media(max-width:700px){.operations-system table{display:block;overflow-x:auto}}",
        f"</style></head><body class='operations-{page}'>{case_pages.nav(page)}<main>",
    ]


def _overview_metrics(pulse):
    trend = pulse.get("closure_trend", [])
    if not trend:
        return ""
    closed = pulse["closed_today"]
    handled = pulse["handled_alone_today"]
    percentage = round(100 * handled / closed) if closed else 0
    reading = f"{percentage}%" if closed else "No closures"
    footer = f"{handled} of {closed} cases closed today" if closed else "Today in Beirut"
    peak = max(1, *(entry["closed"] for entry in trend))
    bars = []
    for entry in trend:
        day = date.fromisoformat(entry["day"])
        count = entry["closed"]
        height = 100 * count / peak
        bars.append(
            f"<li class='closure-bar' aria-label='{day:%A %d %B}, {count} closed'>"
            f"<strong>{count}</strong><span class='bar-track' aria-hidden='true'>"
            f"<span class='bar-fill' style='--bar:{height:.2f}%'></span></span>"
            f"<time datetime='{day}' title='{day:%d %B}'>"
            f"{day:%a}</time></li>"
        )
    return (
        "<div class='overview-metrics' id='overview-metrics'>"
        "<section class='metric metric-gauge' aria-labelledby='handling-title'>"
        "<h2 id='handling-title'>Handled without staff</h2>"
        f"<div class='gauge{'' if closed else ' gauge-empty'}' style='--value:{percentage}%'>"
        f"<span class='gauge-value'>{reading}</span></div><p class='metric-foot'>{footer}</p>"
        "</section><section class='metric' aria-labelledby='closures-title'>"
        "<h2 id='closures-title'>Case closures</h2><p>Last 7 days · Beirut time</p>"
        f"<ol class='closure-bars'>{''.join(bars)}</ol></section></div>"
    )


def render_home(view, *, flash=None, needs_you=False, cases_as=None, pulse=None):
    rows = view.get("open_cases", [])
    events = (pulse or {}).get("events", [])
    attention = _attention(view)
    problem = _system_problem(view, attention)
    status = (
        f"<a class='system-status warning' href='/operations/system'>"
        f"{icon('triangle-alert')} System needs attention</a>"
        if problem
        else f"<a class='system-status' href='/operations/system'>"
        f"{icon('circle-check')} No system issues reported</a>"
    )
    parts = _start("Operations", "home")
    parts.extend(
        (
            "<div class='heading'><h1>Operations overview</h1>"
            f"<div id='system-status'>{status}</div></div>",
        )
    )
    if flash:
        parts.append(f"<div class='flash' role='status'>{_t(flash)}</div>")
    parts.append(
        _release_banner(view.get("release"), href="/operations/system#release", show_inactive=False)
    )
    parts.append("<div id='system-queues'>")
    if attention:
        links = "".join(
            f"<li><a href='/operations/system#{anchor}'>{label} ({count})</a></li>"
            for count, anchor, label in attention
        )
        parts.append(
            "<section class='attention' aria-labelledby='attention-title'>"
            f"<h2 id='attention-title'>Needs you · System queues</h2><ul>{links}</ul></section>"
        )
    parts.extend(("</div>", _overview_metrics(pulse or {}), case_pages.counts(pulse)))
    parts.append("<div class='board'>")
    parts.append(case_pages.case_list(rows, needs_you, cases_as, events))
    parts.append("<section id='case-route' aria-label='Case route'>")
    if rows and pulse is not None:
        parts.append("<h2>Case route</h2>" + case_pages.pipeline(rows, pulse))
    parts.append("</section>")
    parts.extend(
        (
            case_pages.feed(events) if pulse is not None else "",
            "</div></main></body></html>",
        )
    )
    return "".join(parts)


_SYSTEM_GROUPS = (
    ("service-health", "Service health"),
    ("staff-queues", "Staff queues"),
    ("release-controls", "Release controls"),
    ("service-quality", "Quality and tests"),
    ("spending-and-audit", "Spending and audit"),
)


def render(view, *, token, flash=None):
    page = _start("System", "system")
    links = "".join(f"<a href='#{anchor}'>{title}</a>" for anchor, title in _SYSTEM_GROUPS)
    page.extend(
        (
            "<div class='system-masthead'><h1>System</h1>"
            "<p class='note'>Actions are recorded with your name and the time.</p></div>",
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

    parts = groups["service-health"]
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

    parts = groups["service-health"]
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
    parts = groups["service-quality"]
    parts.append(_to_rate(view.get("to_rate")))
    parts.append(_part("targets", _targets(view.get("targets"))))
    parts.append(_live_quality(view.get("live_quality"), token))
    parts.append(_part("test-results", test_results_page.section(view.get("test_results"))))

    parts = groups["spending-and-audit"]
    if view.get("spending"):
        parts.append("<h2>Model spending</h2>")
        parts.append(
            "<p class='note'>Reported cost comes from the provider. Reserved is the upper bound "
            "set aside before each call, not the cost.</p>"
        )
        parts.append(
            _table(
                ("Model", "Calls", "Reported USD", "Calls without a cost", "Reserved USD"),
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
            f"<section class='system-group' id='{anchor}' aria-labelledby='{anchor}-title'>"
            f"<h2 class='system-group-title' id='{anchor}-title'>{title}</h2>{content}</section>"
        )
    page.append("</main></body></html>")
    return "".join(page)
