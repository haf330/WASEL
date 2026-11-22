"""Server-rendered operations page (SV5). Plain HTML forms, no scripts; all text escaped.
Lively plan step A (owner, 2026-11-22): a shared top bar, today's counts, the pipeline strip
and the rows/cards switch; still no scripts and no motion.

Each form carries a fresh action id, so submitting the same form twice records one action.
"""

from html import escape
from uuid import uuid4

from wasel_runtime import case_actions, case_pages, test_results_page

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

STYLE = """
:root{--ink:#232a3b;--muted:#555d70;--label:#5f6779;--paper:#e8ecf2;--card:#e8ecf2;
--line:#d3d9e3;--hi:#ffffff;--lo:#c5ccd8;--edge:#7d8699;--link:#1f5f78;
--accent:#f26a2e;--accent-ink:#b04716;--accent-soft:#fbe3d6;--red:#ac2a1f;--red-fill:#c0321f;
--red-soft:#f7dcd8;--amber:#8a5a00;--green:#1d6a3c;--green-soft:#d9ecdf;--radius:18px;
--raised:6px 6px 14px var(--lo),-6px -6px 14px var(--hi);
--raised-sm:3px 3px 7px var(--lo),-3px -3px 7px var(--hi);
--inset:inset 3px 3px 7px var(--lo),inset -3px -3px 7px var(--hi)}
body{font:15px/1.45 system-ui,sans-serif;margin:0 auto 32px;max-width:1120px;padding:0 20px;
color:var(--ink);background:var(--paper)}
a{color:var(--link)}
:focus-visible{outline:2px solid var(--accent-ink);outline-offset:2px}
.topbar{display:flex;flex-wrap:wrap;align-items:center;gap:.5rem 1.2rem;margin:16px 0 22px;
padding:10px 18px;background:var(--paper);border-radius:var(--radius);box-shadow:var(--raised)}
.topbar .brand{font-weight:800;letter-spacing:.14em;font-size:13px;color:var(--ink)}
.topbar nav{display:flex;flex-wrap:wrap;gap:.3rem}
.topbar nav a{color:var(--ink);text-decoration:none;padding:4px 12px;border-radius:999px;
font-size:.92rem}
.topbar nav a:hover{box-shadow:var(--raised-sm)}
.topbar nav a[aria-current]{box-shadow:var(--inset);color:var(--accent-ink);font-weight:600}
h1{font-size:24px;margin:0 0 4px;font-weight:700}
h2{font-size:12.5px;margin:30px 0 10px;text-transform:uppercase;letter-spacing:.09em;
color:var(--label);font-weight:700}
.target-missed{color:var(--red);font-weight:600}.target-at-risk{color:var(--amber);font-weight:600}
.target-met{color:var(--green)}.target-too-few{color:var(--muted);font-style:italic}
.banner{border:2px solid var(--red);background:var(--red-soft);color:#6d1d13;padding:10px 14px;
margin:14px 0;border-radius:14px;font-weight:600}
.banner.calm{border-color:#c9a227;background:#f6ecc9;color:#5c4705}
form.why input[name=detail]{min-width:16em}.release-actions{margin:10px 0}
p.note{color:var(--muted);margin:0 0 16px}
table{border-collapse:separate;border-spacing:0;width:100%;background:var(--paper);
border-radius:14px;box-shadow:var(--raised);overflow:hidden}
th,td{border:0;border-bottom:1px solid var(--line);padding:8px 10px;text-align:left;
vertical-align:top}
tr:last-child td{border-bottom:0}
th{font-size:11.5px;text-transform:uppercase;letter-spacing:.07em;color:var(--label);
font-weight:700}
caption{font-size:.82rem;color:var(--muted);padding:0 0 6px;text-align:left}
.empty{color:var(--muted);font-style:italic}
.flash{padding:10px 14px;background:var(--paper);box-shadow:var(--inset);margin:12px 0;
border-radius:14px}
form.act{display:inline-block;margin:3px 6px 3px 0}
button{font:inherit;padding:5px 14px;cursor:pointer;border:1px solid var(--edge);
border-radius:999px;background:var(--paper);color:var(--ink);box-shadow:var(--raised-sm)}
button:hover{color:var(--accent-ink)}
button:active,button[aria-pressed='true']{box-shadow:var(--inset);color:var(--accent-ink)}
label.who{display:block;margin:8px 0 0}
input[type=text],input:not([type]),textarea,select{font:inherit;padding:5px 10px;
border:1px solid var(--edge);border-radius:10px;background:var(--paper);box-shadow:var(--inset);
color:var(--ink)}
pre,code{font:13px/1.4 ui-monospace,monospace}pre{white-space:pre-wrap;margin:0}
.chip{display:inline-block;margin:2px 5px 2px 0;padding:0 .6rem;border-radius:999px;
background:var(--paper);box-shadow:var(--raised-sm);font-size:.83rem;line-height:1.7}
.needs-you .chip{background:var(--red-soft);box-shadow:none;color:#6d1d13}
.visually-hidden{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
.agent{display:inline-flex;align-items:center;gap:.4rem;font-size:.85rem;margin-left:auto}
.agent .beat{width:10px;height:10px;border-radius:50%;background:#aab3c2;box-shadow:var(--inset)}
.agent[data-working='true'] .beat{background:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
.agent .words{color:var(--muted)}
.calm-switch{font-size:.8rem;padding:2px 12px}
.rel{color:var(--muted);font-size:.85em}
.changed{background-color:var(--accent-soft)!important}
.updated-note{margin:.4rem 0;font-size:.9rem}
.closing{background-color:var(--green-soft)!important}
.case-card.closing{position:relative}
.case-card.closing::after{content:"✓ Closed";position:absolute;top:.5rem;right:.6rem;
background:var(--green);color:#fff;border-radius:10px;padding:0 .5rem;font-size:.8rem;
font-weight:700}
tr.closing td:first-child::after{content:" ✓ Closed";color:var(--green);font-weight:700}
.moment{box-shadow:0 0 0 3px var(--green-soft);border-radius:var(--radius)}
.count .reset{display:block;font-size:.75rem;color:var(--muted)}
/* Soft UI (owner, 2026-11-22; experiments/design/wasel-soft-ui). The case-list parts are drawn
   in case_pages.STYLE; "body" lifts these rules over it so every page shares one look. */
body .case-filters{gap:.3rem;padding:4px;border-radius:999px;box-shadow:var(--inset);
width:max-content;max-width:100%;flex-wrap:wrap}
body .case-filters a{border:0;border-radius:999px;color:var(--ink);padding:.35rem .9rem}
body .case-filters a[aria-current]{background:var(--paper);color:var(--accent-ink);
font-weight:600;box-shadow:var(--raised-sm)}
body .case-tools{align-items:center;gap:.6rem 1rem}
body .count{background:var(--paper);border:0;border-radius:var(--radius);box-shadow:var(--raised);
padding:.7rem 1rem;min-width:8rem}
body .count .n{font-size:1.9rem;line-height:1.15;letter-spacing:-.01em}
body .count .what{font-size:11px;text-transform:uppercase;letter-spacing:.08em;
color:var(--label);font-weight:700}
body .count.alert{background:var(--red-soft);box-shadow:var(--raised),inset 0 0 0 2px var(--red)}
body .count.good .n{color:var(--green)}
body .counts{gap:14px;margin:.6rem 0 1rem}
body .pipeline{gap:12px}
body .pipeline li{background:var(--paper);border-radius:14px;box-shadow:var(--inset);
padding:.55rem .7rem;min-height:3.6rem}
body .pipeline li:last-child{background:var(--paper)}
body .pipeline .lane{font-size:11px;text-transform:uppercase;letter-spacing:.07em;
color:var(--label)}
body .pipeline .dot{width:13px;height:13px;background:#56657f;box-shadow:var(--raised-sm)}
body .pipeline .dot.needs-you{background:var(--red-fill);
box-shadow:0 0 0 2px var(--paper),0 0 0 4px var(--red-fill)}
body .pipeline .closed-count{font-size:1.4rem;color:var(--green)}
body .track{gap:4px;padding:3px 5px;border-radius:999px;box-shadow:var(--inset)}
body .track i{border:0;background:#cfd6e1;width:8px;height:8px}
body .track i.done{background:#9aa4b5}
body .track i.now{background:var(--accent);box-shadow:0 0 0 2px var(--accent-soft)}
body .needs-you .track i.now{background:var(--red-fill);box-shadow:0 0 0 2px var(--red-soft)}
body .case-list{box-shadow:var(--raised)}
body tr.needs-you td:first-child{box-shadow:inset 4px 0 0 var(--red-fill)}
body .case-cards{gap:18px}
body .case-card{background:var(--paper);border:0;border-radius:var(--radius);
box-shadow:var(--raised);padding:.9rem 1.1rem}
body .case-card.needs-you{box-shadow:var(--raised),inset 5px 0 0 var(--red-fill)}
body .case-card .needs-label{background:var(--red-fill);border-radius:999px;padding:0 .6rem}
body .case-card .latest{border-top:1px solid var(--line)}
body .case-card dt{font-size:11px;text-transform:uppercase;letter-spacing:.06em;
color:var(--label);font-weight:700;padding-top:.1rem}
body .feed{background:var(--paper);border:0;border-radius:var(--radius);box-shadow:var(--raised);
padding:.3rem 1rem .7rem}
body .feed h2{margin:.7rem 0 .5rem}
body .feed li{border-top:1px solid var(--line);box-shadow:inset 3px 0 0 #b9c1ce}
body .feed li:first-child{border-top:0}
body .feed .kind-closed{box-shadow:inset 3px 0 0 var(--green)}
body .feed .kind-stage,body .feed .kind-report,body .feed .kind-decision{
box-shadow:inset 3px 0 0 var(--accent)}
body .case-detail ol,body .case-detail li{border-color:var(--line)}
body .board:not(:has(.view-cards)){grid-template-columns:minmax(0,1fr)}
body .board:not(:has(.view-cards)) .feed{position:static;margin-top:18px}
body .case-list .chip{overflow-wrap:normal;word-break:normal}
body .closing{background-color:var(--green-soft)!important}
body .changed{background-color:var(--accent-soft)!important}
/* Lively plan L7: motion only when the computer allows it and Calm is off. Nothing that needs
   a person is ever given a motion class. */
@media(prefers-reduced-motion:no-preference){
html:not(.calm) .agent[data-working='true'] .beat{animation:beat 2.4s ease-in-out infinite}
html:not(.calm) .arrived{animation:arrive .6s ease-out both}
html:not(.calm) .advanced .track i.now{animation:pop .7s ease-out}
html:not(.calm) .changed{transition:background-color 1.6s ease}
html:not(.calm) .closing{animation:closing .9s ease-in forwards}
html:not(.calm) .bump{animation:pop .7s ease-out}
html:not(.calm) .moment{animation:moment 2.4s ease-out}
@keyframes closing{0%{box-shadow:0 0 0 0 #1b6b3a80}40%{box-shadow:0 0 0 6px #1b6b3a40}
100%{box-shadow:0 0 0 0 #1b6b3a00;opacity:.35;transform:scale(.97)}}
@keyframes moment{0%{box-shadow:0 0 0 0 #1b6b3a73}30%{box-shadow:0 0 0 8px #1b6b3a2e}
100%{box-shadow:0 0 0 3px #e6f2ea}}
@keyframes beat{0%,100%{transform:scale(1);opacity:.7}50%{transform:scale(1.35);opacity:1}}
@keyframes arrive{from{opacity:0;transform:translateY(-8px)}to{opacity:1;transform:none}}
@keyframes pop{0%{transform:scale(1)}40%{transform:scale(1.6)}100%{transform:scale(1)}}
}
.calm *,.calm *::before,.calm *::after{animation:none!important;transition:none!important}
@media(max-width:700px){body{padding:0 14px}
body .count,body .case-card,body .feed,.topbar,table{box-shadow:var(--raised-sm)}
body .count{min-width:0;padding:.5rem .7rem}body .count .n{font-size:1.4rem}
body .pipeline{gap:8px}}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;
transition:none!important;scroll-behavior:auto!important}}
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


def _release_banner(release) -> str:
    """The release warnings, always in one wrapper (empty when there is none), so the live
    script replaces them with the release section (review 2026-11-22, finding 9)."""
    return f"<div id='release-banner'>{_release_warnings(release)}</div>"


def _release_warnings(release) -> str:
    if not release:
        return ""
    parts = []
    if release["released"] is None:
        if release["gate_on"]:
            parts.append(
                "<div class='banner' role='alert'>This version is not released: the coordination "
                "agent is off until it is. See <a href='#release'>Version and release</a>.</div>"
            )
        else:
            parts.append(
                "<div class='banner calm'>This version is not released (the release gate is off "
                "on this service). See <a href='#release'>Version and release</a>.</div>"
            )
    watch = release.get("watch")
    if watch and watch["reasons"]:
        parts.append(
            "<div class='banner' role='alert'>Consider going back to the previous version: "
            + _t("; ".join(watch["reasons"]))
            + ". See <a href='#release'>Version and release</a>.</div>"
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
    parts.append(
        f"<p>Running version <code>{_t(version['fingerprint'])}</code> (code {code}). "
        "A version is the code, the prompts, the model files and the behaviour settings; a "
        "change to any of them is a new version. Release gate on this service: "
        + ("<strong>on</strong>." if release["gate_on"] else "off (the agent runs unreleased).")
        + "</p>"
    )
    record = release["released"]
    if record is not None:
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
                f" (compared with live version <code>{_t(verdict['live'])}</code>)"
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
                "<p class='note'>Run the quick set on this version (paid, about USD 0.07): "
                "<code>uv run python -m wasel_runtime.evaluation run --live --tries 1 "
                "--settings &lt;this service's settings&gt;</code></p>"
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
                ("When (UTC)", "Version", "Code", "Who", "How"),
                [
                    (
                        _t(r["released_at"][:16].replace("T", " ")),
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


def render(
    view: dict,
    *,
    token: str,
    flash: str | None = None,
    needs_you=False,
    cases_as: str | None = None,
    pulse: dict | None = None,
) -> str:
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        "<title>WASEL operations</title><style>",
        STYLE,
        case_pages.STYLE,
        test_results_page.STYLE,
        "@media(max-width:700px){table:not(.case-list){display:block;overflow-x:auto}"
        "body{margin:12px auto;padding:0 12px}}",
        "</style></head><body>",
        case_pages.nav("operations"),
        "<h1>WASEL operations</h1>",
        "<p class='note'>This machine only. Every action is recorded with the name you type "
        "and the time; the name is a record, not a sign-in.</p>",
        case_pages.counts(pulse),
    ]
    if pulse is not None:
        parts.append(case_pages.pipeline(view.get("open_cases", []), pulse))
    if flash:
        parts.append(f"<div class='flash' role='status'>{_t(flash)}</div>")
    parts.append(_release_banner(view.get("release")))

    events = (pulse or {}).get("events", [])
    parts.append("<div class='board'>")
    parts.append(case_pages.case_list(view.get("open_cases", []), needs_you, cases_as, events))
    if pulse is not None:
        parts.append(case_pages.feed(events))
    parts.append("</div>")
    frinzo = view.get("frinzo")
    if frinzo is not None:
        parts.append("<h2>Frinzo messages</h2>")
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

    parts.append("<h2>Stopped jobs</h2>")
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

    parts.append("<h2>Waiting for the team (automatic retries used up)</h2>")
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
    parts.append("<h2>Recent failed turns (kept for accountability)</h2>")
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

    timers = view["timers"]
    parts.append("<h2>Workers and timers</h2>")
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

    parts.append("<h2>Coordination messages that may not have arrived</h2>")
    parts.append(
        "<p class='note'>Messages to drivers, branches and managers whose delivery is not "
        "confirmed. They are never resent automatically. Check with the person if you can, "
        "then resend once or mark as sent. Marking sends nothing.</p>"
    )
    parts.append(
        _table(
            ("To", "Order", "Why it is here", "Message", "Since", "Actions"),
            [
                (
                    _t(u["person"]) + (f"<br><small>{_t(u['role'])}</small>" if u["role"] else ""),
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

    parts.append("<h2>Coordination messages waiting</h2>")
    parts.append(
        _table(
            ("Person", "Waiting since", "Message"),
            [
                (_t(h["person"]), _when(h["since"]), f"<pre dir='auto'>{_t(h['text'])}</pre>")
                for h in view["held_coordination"]
            ],
        )
    )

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

    parts.append(_to_rate(view.get("to_rate")))
    # Lively plan step C: these parts refresh live (a part holding typed text waits).
    parts.append(_part("release", _release(view.get("release"), token)))
    parts.append(_part("targets", _targets(view.get("targets"))))
    parts.append(_live_quality(view.get("live_quality"), token))
    parts.append(_part("test-results", test_results_page.section(view.get("test_results"))))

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
                    _t(s["reported_usd"] if s["reported_usd"] is not None else "—"),
                    _t(s["unknown_cost_calls"] if s["unknown_cost_calls"] is not None else "—"),
                    _t(s["reserved_usd"] if s["reserved_usd"] is not None else "no records"),
                )
                for s in view["spending"]
            ],
        )
    )

    parts.append("<h2>Recent actions</h2>")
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
    parts.append("</body></html>")
    return "".join(parts)
