"""Server-rendered coordination views. The case list and timeline are read-only; the case page
has the staff actions (staff actions plan step 1, owner, 2026-11-22) and ends with the rating
forms (rating plan T1–T2, owner, 2026-11-22)."""

import re
from html import escape
from uuid import uuid4
from zoneinfo import ZoneInfo

from wasel_runtime.icons import icon
from wasel_runtime.ratings import MARK_READS, MARKS, PROBLEMS

BEIRUT = ZoneInfo("Asia/Beirut")
STYLE = """
.case-section,.case-detail{overflow-wrap:anywhere}
.case-filters{display:flex;gap:.5rem;margin:.8rem 0}
.case-filters a{padding:.35rem .75rem;border:1px solid var(--line);border-radius:4px;
color:var(--primary);text-decoration:none}
.case-filters a[aria-current]{background:var(--primary);color:white}
.case-list{table-layout:fixed}.case-list th:first-child{width:18%}
.case-list th:nth-child(2){width:5.5rem}
.case-detail{max-width:850px}.case-detail h1{font-size:1.3rem}
.case-detail ol{list-style:none;padding:0;border-top:1px solid var(--line)}
.case-detail li{display:grid;grid-template-columns:10rem 1fr;gap:.3rem 1rem;
padding:.7rem 0;border-bottom:1px solid var(--line)}
.case-detail li p{grid-column:2;margin:0;white-space:pre-wrap}
.case-section small,.case-detail time{color:var(--muted)}
.case-list a,.case-detail a{color:var(--link)}
.rate{border-top:1px solid var(--line);padding:.6rem 0}.rate p{white-space:pre-wrap;margin:.3rem 0}
.rate details{margin:.3rem 0}
.rate fieldset{border:1px solid var(--line);margin:.3rem 0;padding:.3rem .6rem;min-width:0}
.rate legend{font-weight:600;font-size:.9rem}.rate select{max-width:100%}
.rate label{margin-right:.8rem}
.rate .given{font-size:.88rem;color:var(--muted)}.rate .fail{color:var(--red);font-weight:600}
.problems label{display:block;margin:.15rem 0}
.phone-only{display:none}
.handover{background:var(--primary-soft);border:0;border-radius:14px;box-shadow:var(--raised-sm);
padding:.5rem .9rem;margin:.6rem 0}.handover h2{font-size:1.05rem;margin:.3rem 0}
.handover p,.handover li{margin:.2rem 0;white-space:pre-wrap}
.staff-actions form{border-top:1px solid var(--line);padding:.5rem 0;margin:0}
.staff-actions label{display:inline-block;margin:.15rem .8rem .15rem 0}
.staff-actions input[type=text],.staff-actions textarea,.staff-actions select{max-width:100%}
.staff-actions textarea{width:100%;box-sizing:border-box}
.staff-actions .why{color:var(--muted);font-size:.88rem;margin:.1rem 0}
.count .icon{float:right;color:var(--label);opacity:.8}
.count.alert .icon{color:var(--red)}
.case-card dt .icon{margin-right:.3rem}
.topbar .brand{display:inline-flex;align-items:center;gap:.4rem}
.topbar .brand .icon{color:var(--accent)}
.case-tools{display:flex;flex-wrap:wrap;justify-content:space-between;gap:0 1rem}
.track{display:inline-flex;gap:3px;vertical-align:middle;margin-right:.3rem}
.track i{width:9px;height:9px;border-radius:50%;border:1.5px solid #92a590;background:var(--card)}
.track i.done{background:#92a590}
.track i.now{background:var(--accent);border-color:var(--accent);
box-shadow:0 0 0 2px var(--accent-soft)}
.needs-you .track i.now{background:var(--red);border-color:var(--red);
box-shadow:0 0 0 2px var(--red-soft)}
tr.needs-you td:first-child{box-shadow:inset 4px 0 0 var(--red)}
.case-cards{list-style:none;padding:0;margin:.6rem 0;display:grid;
grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px}
.case-card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);
padding:.7rem .9rem;box-shadow:0 1px 2px rgba(20,40,50,.06)}
.case-card.needs-you{border-color:var(--red-soft);box-shadow:inset 5px 0 0 var(--red)}
.case-card h3{font-size:1rem;margin:0;overflow-wrap:anywhere}
.case-card p{margin:.2rem 0}.case-card .kind{color:var(--muted);font-size:.9rem}
.case-card .needs-label{display:inline-block;color:#fff;background:var(--red);border-radius:4px;
padding:0 .45rem;font-size:.8rem;font-weight:700}
.case-card dl{display:grid;grid-template-columns:auto 1fr;gap:.1rem .7rem;margin:.4rem 0;
font-size:.88rem}
.case-card dt{color:var(--muted)}.case-card dd{margin:0}
.view-auto .case-cards{display:none}
.case-card .latest{font-size:.82rem;color:var(--muted);border-top:1px dashed var(--line);
padding-top:.3rem;margin-top:.4rem}
.board{display:grid;grid-template-columns:minmax(0,1fr) 270px;gap:16px;align-items:start}
.feed{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);
padding:.1rem .8rem .5rem;margin-top:28px;position:sticky;top:12px}
.feed h2{margin:.6rem 0 .4rem;font-size:15px}
.feed ol{list-style:none;padding:0;margin:0}
.feed li{padding:.35rem 0 .35rem .55rem;border-top:1px solid var(--line);font-size:.86rem;
overflow-wrap:anywhere;box-shadow:inset 3px 0 0 #92a590}
.feed li:first-child{border-top:0}.feed li a{font-weight:600}
.feed .kind-closed{box-shadow:inset 3px 0 0 var(--green)}
.feed .kind-stage,.feed .kind-report,.feed .kind-decision{box-shadow:inset 3px 0 0 var(--accent)}
.feed .kind-release,.feed .kind-run{box-shadow:inset 3px 0 0 var(--accent)}
.feed small{color:var(--muted)}
.counts{list-style:none;padding:0;margin:.4rem 0 .8rem;display:flex;flex-wrap:wrap;gap:8px}
.count{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);
padding:.35rem .8rem;min-width:7rem}
.count .n{display:block;font-size:1.35rem;font-weight:700;font-variant-numeric:tabular-nums}
.count .what{font-size:.8rem;color:var(--muted)}
.count.alert{border-color:var(--red-soft);background:var(--red-soft)}
.count.alert .n{color:var(--red)}
.count.good .n{color:var(--green)}
.pipeline{list-style:none;padding:0;margin:0 0 .6rem;display:grid;
grid-template-columns:repeat(5,minmax(0,1fr));gap:6px}
.pipeline li{background:var(--accent-soft);border-radius:var(--radius);padding:.35rem .5rem;
min-height:3.2rem}
.pipeline li:last-child{background:var(--green-soft)}
.pipeline .lane{display:block;font-size:.78rem;color:var(--muted);font-weight:600}
.pipeline .dots{display:flex;flex-wrap:wrap;gap:4px;margin-top:.3rem}
.pipeline .dot{width:12px;height:12px;border-radius:50%;background:var(--accent)}
.pipeline .dot.needs-you{background:var(--red)}
.pipeline .closed-count{font-weight:700;color:var(--green)}
.pipeline .more{font-size:.78rem;color:var(--muted)}
@media(max-width:700px){
.view-auto .case-list{display:none}.view-auto .case-cards{display:grid}
.case-cards{grid-template-columns:1fr}
.board{grid-template-columns:1fr}.feed{position:static;margin-top:8px}
.pipeline{grid-template-columns:repeat(3,minmax(0,1fr))}
.count{min-width:0;flex:1 1 28%;padding:.3rem .6rem}.count .n{font-size:1.15rem}
.case-list tr.needs-you{box-shadow:inset 4px 0 0 var(--red);padding-left:.8rem}
.case-list tr.needs-you td:first-child{box-shadow:none}
.case-list,.case-list tbody,.case-list tr,.case-list td{display:block}
.case-list caption{display:block;text-align:left;width:auto}
.case-list thead{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
.case-list tr{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:.25rem .8rem;
padding:.65rem .3rem;border-bottom:1px solid var(--line)}
.case-list td{border:0;padding:0;font-size:.88rem}
.case-list td::before{content:attr(data-label) ' ';color:var(--muted)}
.case-list td{display:none}
.case-list td:first-child,.case-list td:nth-child(4),.case-list td:nth-child(6){display:block}
.case-list td:first-child{grid-row:1;grid-column:1;font-weight:600}
.case-list td:nth-child(4){grid-column:1/-1;grid-row:2}
.case-list td:nth-child(4)::before{content:'Waiting on '}
.case-list td:nth-child(6){grid-column:2;grid-row:1;max-width:10rem}
.case-list td:first-child::before,.case-list td:nth-child(6)::before{content:''}
.case-list .desktop-only{display:none}.case-list .phone-only{display:inline}
.case-detail li{display:block}.case-detail li time{display:block}.case-detail li p{margin-top:.2rem}
}
"""


# Design refresh D3 (owner, 2026-11-22): short times, the full time on hover; empty values
# stay blank instead of "—".
def _time(value):
    return value.astimezone(BEIRUT).strftime("%d %b %H:%M") if value else ""


def _full(value):
    return value.astimezone(BEIRUT).strftime("%A %d %B %Y, %H:%M:%S Beirut")


def _cost(row):
    if row["cost_usd"] is None:
        return ""
    return "USD " + row["cost_usd"] + (" (partial)" if row["partial_cost"] else "")


# Lively plan step A (owner, 2026-11-22): the stage track. Each saved stage label sits on one
# of five steps; an unknown label stays on the first step and is still shown in words.
TRACK = ("Investigating", "Report", "Agreed step", "Following up", "Closed")
_ON_TRACK = {
    "Investigating": 0,
    "Report prepared": 1,
    "Report with manager": 1,
    "Decided": 2,
    "Watching agreed step": 2,
    "Following up": 3,
    "Closed": 4,
}
VIEWS = ("rows", "cards")


def stage_step(stage: str) -> int:
    return _ON_TRACK.get(stage, 0)


def stage_track(stage: str) -> str:
    at = stage_step(stage)
    dots = "".join(
        f"<i class='{'done' if n < at else 'now' if n == at else ''}'></i>"
        for n in range(len(TRACK))
    )
    return (
        f"<span class='track' role='img' aria-label='Step {at + 1} of {len(TRACK)}: "
        f"{escape(TRACK[at])}'>{dots}</span>"
    )


def order_label(number) -> str:
    """An order number as people say it. The simulator's "SIM-<run>-000001" is "#000001", as in
    the playground (Moustafa, 2026-12-01: it filled four lines of the case list); every other
    number, such as the company's own, is shown as it is."""
    found = re.fullmatch(r"SIM-[0-9a-f]+-(\d+)", str(number or ""))
    return f"#{found.group(1)}" if found else str(number or "")


def _order_title(number) -> str:
    """The full number on hover, only when the label shortens it."""
    return f" title='{escape(number)}'" if number and order_label(number) != number else ""


def _chips(flags, reason=None):
    """Flag chips; a handoff in the agent's words is the first chip, with its reason on hover
    (the case page shows it in full)."""
    if not flags:
        return ""
    hover = f" title='{escape(reason)}'" if reason else ""
    return "".join(
        f"<span class='chip'{hover if n == 0 else ''}>{escape(flag)}</span>"
        for n, flag in enumerate(flags)
    )


def _stamp(at, rel, *, waiting=False):
    """A time the script can keep live ("5 min ago", "in 12 min"); plain text without it."""
    marker = " data-wait" if waiting else ""
    return (
        f"<time datetime='{at.isoformat()}' data-rel='{rel}'{marker} "
        f"title='{_full(at)}'>{_time(at)}</time>"
    )


def _wait(row):
    return (
        "<br>".join(
            f"{escape(who)} <small>· {_stamp(at, 'since', waiting=True)}</small>"
            for who, at in row["waiting_since"].items()
        )
        or ""
    )


def _next(row):
    return _stamp(row["next_check"], "until") if row["next_check"] else ""


def _ids(row):
    return f" data-case='{escape(row['id'])}' data-step='{stage_step(row['stage'])}'"


def _table(visible):
    headers = ("Order", "Kind", "Stage", "Waiting on · since", "Next check", "Flags", "Model cost")
    parts = [
        "<table class='case-list'><caption>Times in Beirut</caption><thead><tr>",
        "".join(f"<th scope='col'>{h}</th>" for h in headers),
        "</tr></thead><tbody>",
    ]
    for row in visible:
        order, shown = escape(row["order"]), order_label(row["order"])
        short = shown if len(shown) < 23 else shown[:6] + "…" + shown[-8:]
        link = (
            f"<a href='/operations/cases/{escape(row['id'])}' aria-label='{order}'"
            f"{_order_title(row['order'])}>"
            f"<span class='desktop-only'>{escape(shown)}</span><span class='phone-only'>"
            f"{escape(short)}</span></a>"
        )
        if row["needs_you"]:
            link += "<span class='needs-label'>Needs you</span>"
        values = (
            link,
            escape(row["kind"]),
            stage_track(row["stage"]) + " " + escape(row["stage"]),
            _wait(row),
            _next(row),
            _chips(row["flags"], row.get("flag_reason")),
            escape(_cost(row)),
        )
        marked = " class='needs-you'" if row["needs_you"] else ""
        parts.append(
            f"<tr{marked}{_ids(row)}>"
            + "".join(
                f"<td data-label='{h}'>{v}</td>" for h, v in zip(headers, values, strict=True)
            )
            + "</tr>"
        )
    return "".join(parts) + "</tbody></table>"


def _cards(visible, latest):
    parts = ["<ul class='case-cards' aria-label='Open cases'>"]
    for row in visible:
        needs = "<p class='needs-label'>Needs you</p>" if row["needs_you"] else ""
        details = (
            (f"{icon('user-round')}Waiting on", _wait(row)),
            (f"{icon('clock')}Next check", _next(row)),
            ("Model cost", escape(_cost(row))),
        )
        facts = "".join(f"<dt>{name}</dt><dd>{value}</dd>" for name, value in details if value)
        flags = _chips(row["flags"], row.get("flag_reason"))
        parts.append(
            f"<li class='case-card{' needs-you' if row['needs_you'] else ''}'{_ids(row)}>"
            f"<h3><a href='/operations/cases/{escape(row['id'])}'{_order_title(row['order'])}>"
            f"{escape(order_label(row['order']))}</a></h3>"
            f"{needs}<p class='kind'>{escape(row['kind'])}</p>"
            f"<p class='stage'>{stage_track(row['stage'])} {escape(row['stage'])}</p>"
            + (f"<dl>{facts}</dl>" if facts else "")
            + (f"<p class='chips'>{flags}</p>" if flags else "")
            + (
                f"<p class='latest'>Latest: {escape(latest[row['id']]['text'])} · "
                f"{_stamp(latest[row['id']]['at'], 'since')}</p>"
                if row["id"] in latest
                else ""
            )
            + "</li>"
        )
    return "".join(parts) + "</ul>"


def case_list(rows, needs_you, view: str | None = None, events=()):
    """The open cases as rows, cards, or (no choice made) rows on a wide screen and cards on a
    phone. "Needs you" cases come first in every view and never move by themselves."""
    mode = view if view in VIEWS else "auto"
    query = "needs_you=1&" if needs_you else ""
    parts = [
        f"<section class='case-section view-{mode}' id='cases'><h2>Open cases</h2>",
        "<div class='case-tools'><nav class='case-filters' aria-label='Case filters'>",
    ]
    for active, title, count, href in (
        (not needs_you, "All open", len(rows), "/operations#cases"),
        (
            needs_you,
            "Needs you",
            sum(r["needs_you"] for r in rows),
            "/operations?needs_you=1#cases",
        ),
    ):
        selected = " aria-current='page'" if active else ""
        parts.append(f"<a href='{href}'{selected}>{title} ({count})</a>")
    parts.append("</nav><nav class='case-filters view-switch' aria-label='Show cases as'>")
    for name, title in (("rows", "Rows"), ("cards", "Cards")):
        selected = " aria-current='true'" if mode == name else ""
        parts.append(f"<a href='/operations?{query}view={name}#cases'{selected}>{title}</a>")
    parts.append("</nav></div>")
    visible = [r for r in rows if r["needs_you"] or not needs_you]
    if not visible:
        message = "No open cases need you." if needs_you else "No open coordination cases."
        return "".join(parts) + f"<p>{message}</p></section>"
    if mode != "cards":
        parts.append(_table(visible))
    if mode != "rows":
        latest = {}
        for event in events:  # newest first
            latest.setdefault(event.get("case_id"), event)
        parts.append(_cards(visible, latest))
    return "".join(parts) + "</section>"


def counts(pulse) -> str:
    """Today's counts for the header strip (plain numbers; step B makes them tick)."""
    if pulse is None:
        return ""
    streak = pulse["streak_days"]
    items = (
        ("Open", pulse["open"], "", "package"),
        ("Needs you", pulse["needs_you"], " alert" if pulse["needs_you"] else "", "hand"),
        ("Closed today", pulse["closed_today"], "", "circle-check"),
        ("Handled without a person today", pulse["handled_alone_today"], " good", "route"),
        ("Day streak", streak, " good" if streak else "", "activity"),
    )
    return (
        "<ul class='counts' aria-label='Today'>"
        + "".join(
            f"<li class='count{extra}' data-count='{name}'>{icon(glyph)}"
            f"<span class='n' data-value='{value}'>"
            f"{value}</span><span class='what'>{name}</span></li>"
            for name, value, extra, glyph in items
        )
        + "</ul>"
    )


PIPELINE_DOTS = 24


def _route_dot(row):
    order = escape(order_label(row["order"]))
    case_id = escape(row["id"])
    flagged = row["needs_you"]
    classes = "dot needs-you" if flagged else "dot"
    waiting = " data-waiting" if row.get("waiting_since") and not flagged else ""
    now_to_check = ""
    if not flagged and row.get("next_check"):
        start = row.get("since") or row["opened_at"]
        now_to_check = (
            f" data-start='{start.isoformat()}' data-due='{row['next_check'].isoformat()}'"
        )
    return (
        f"<a class='{classes}' data-case='{case_id}' href='/operations/cases/{case_id}' "
        f"title='{order}'{waiting}{now_to_check}><span class='visually-hidden'>{order}</span></a>"
    )


def pipeline(rows, pulse) -> str:
    """One dot per open case on its step, and today's closed count on the last step. Mirrors
    saved cases only; a dot for a case that needs a person is red and still."""
    lanes = [[] for _ in TRACK]
    for row in rows:
        lanes[min(stage_step(row["stage"]), len(TRACK) - 2)].append(row)
    parts = ["<ol class='pipeline' aria-label='Open cases by step'>"]
    for n, name in enumerate(TRACK):
        if n == len(TRACK) - 1:
            closed = pulse["closed_today"] if pulse else 0
            parts.append(
                f"<li><span class='lane'>{name} today</span>"
                f"<span class='dots'><span class='closed-count'>{closed}</span></span></li>"
            )
            continue
        cases = lanes[n]
        dots = "".join(_route_dot(row) for row in cases[:PIPELINE_DOTS])
        more = (
            f"<span class='more'>+{len(cases) - PIPELINE_DOTS}</span>"
            if len(cases) > PIPELINE_DOTS
            else ""
        )
        parts.append(
            f"<li><span class='lane'>{name} <small>({len(cases)})</small></span>"
            f"<span class='dots'>{dots}{more}</span></li>"
        )
    return "".join(parts) + "</ol>"


def nav(current: str) -> str:
    """The shared admin navigation and status bar."""
    # EV19 (owner, 2026-11-25): daily operations, the three evaluation spaces, administration.
    groups = (
        (
            "Operations",
            (
                ("operations", "/operations", "Overview", "layout-dashboard"),
                ("playground", "/operations/playground", "Playground", "message-square"),
                ("queue", "/operations#cases", "Open cases", "package"),
                ("queues", "/operations/system#staff-queues", "Staff queues", "flag"),
            ),
        ),
        (
            "Evaluation",
            (
                ("testing", "/operations/testing", "1 Testing", "activity"),
                ("production", "/operations/production", "2 Production agent", "chart-column"),
                ("health", "/operations/health", "3 Service health", "server"),
                ("weekly", "/operations/insights/weekly", "Weekly report", "calendar-range"),
                ("ratings", "/operations/ratings", "Ratings", "star"),
            ),
        ),
        (
            "Administration",
            (
                ("system", "/operations/system", "Switches and system", "pause"),
                ("release", "/operations/system#release-controls", "Release controls", "route"),
                (
                    "connection",
                    "/operations/system#company-connection",
                    "Company connection",
                    "truck",
                ),  # fmt: skip
                ("audit", "/operations/system#spending-and-audit", "Spending and audit", "clock"),
            ),
        ),
    )
    current = "operations" if current == "home" else current
    group_html = []
    for label, links in groups:
        items = []
        for key, href, title, glyph in links:
            selected = " aria-current='page'" if key == current else ""
            items.append(f"<a href='{href}'{selected}>{icon(glyph)}{title}</a>")
        group_html.append(
            f"<div class='admin-group' role='group' aria-label='{label}'>"
            f"<p aria-hidden='true'>{label}</p>{''.join(items)}</div>"
        )
    return (
        "<aside class='admin-sidebar'><div class='admin-sidebar-head'>"
        f"<a class='admin-brand' href='/operations'>{icon('route')}WASEL</a>"
        "<button class='admin-menu' type='button' aria-expanded='false' "
        "aria-controls='admin-links' hidden>Menu</button></div>"
        "<nav class='admin-links' id='admin-links' aria-label='Operations pages'>"
        f"{''.join(group_html)}</nav></aside><header class='topbar'></header>"
        "<script src='/operations/lively.js' defer></script>"
        "<script src='/operations/assets/buttons.js' defer></script>"
    )


def feed(events) -> str:
    """What is happening: the latest real events, newest first, apart from "needs you"."""
    parts = [
        "<aside class='feed' id='activity' aria-labelledby='activity-title'>",
        "<h2 id='activity-title'>Activity</h2>",
    ]
    if not events:
        return "".join(parts) + "<p class='empty'>No recent activity.</p></aside>"
    parts.append("<ol aria-live='polite'>")
    for event in events:
        order = event.get("order")
        subject = (
            f"<a href='/operations/cases/{escape(event['case_id'])}'{_order_title(order)}>"
            f"{escape(order_label(order))}</a> · "
            if order
            else ""
        )
        parts.append(
            f"<li data-event='{escape(event['id'])}' class='kind-{escape(event['kind'])}'>"
            f"{subject}{escape(event['text'])} "
            f"<small>{_stamp(event['at'], 'since')}</small></li>"
        )
    return "".join(parts) + "</ol></aside>"


def _checks(checked):
    """Step 5 (owner, 2026-11-22): the scorecard's message rules and question limits on this
    case, with each message that broke a rule."""
    if checked is None:
        return ""
    parts = ["<h2>Checks</h2>"]
    if not checked["broken"]:
        parts.append("<p>No message rule broken; questions within their limits.</p>")
    for broken in checked["broken"]:
        state = "needs you" if broken["needs_you"] else "shown and counted"
        if (
            broken["needs_you"]
            and checked["reviewed_at"]
            and broken["last_at"] <= checked["reviewed_at"]
        ):
            state = f"reviewed {_time(checked['reviewed_at'])}"
        parts.append(f"<p><strong>{escape(broken['reads'].capitalize())}</strong> · {state}</p>")
        if broken.get("detail"):
            parts.append(f"<p>{escape(broken['detail'])}</p>")
        if broken["messages"]:
            parts.append("<ol>")
            for message in broken["messages"]:
                parts.append(
                    f"<li><time>{_time(message['at'])}</time>"
                    f"<strong>To {escape(str(message['to']).replace('_', ' '))}</strong>"
                    f"<p dir='auto'>{escape(message['text'])}</p></li>"
                )
            parts.append("</ol>")
    if checked["questions"]:
        counts = ", ".join(
            f"{escape(role.replace('_', ' '))} {q['asked']} of {q['limit']}"
            for role, q in checked["questions"].items()
        )
        parts.append(f"<p>Questions before the first report: {counts}.</p>")
    return "".join(parts)


def _given(rating) -> str:
    marks = " · ".join(
        f"{escape(MARK_READS[m])}: "
        + ("pass" if rating["marks"][m] else "<span class='fail'>fail</span>")
        + (f" ({escape(rating['faults'][m])})" if m in rating.get("faults", {}) else "")
        for m in MARKS
    )
    note = f" — {escape(rating['note'])}" if rating.get("note") else ""
    return (
        f"<div class='given'><strong>{escape(rating['rater'])}</strong>, "
        f"{_time(_parse(rating['at']))}: {marks}{note}</div>"
    )


def _parse(value):
    from datetime import datetime

    return datetime.fromisoformat(value)


def _hidden(token, kind, subject, case_id) -> str:
    return (
        f"<input type='hidden' name='token' value='{escape(token)}'>"
        f"<input type='hidden' name='kind' value='{escape(kind)}'>"
        f"<input type='hidden' name='subject' value='{escape(subject)}'>"
        f"<input type='hidden' name='case' value='{escape(case_id)}'>"
    )


def rating_section(rating, case_id: str, token: str | None) -> str:
    """Rating plan T1–T2 (owner, 2026-11-22): each agent message's marks and the case's ticks."""
    from wasel_runtime.ratings import fault_codes, fault_labels

    if rating is None:
        return ""
    codes, meanings = fault_codes(), fault_labels()
    parts = ["<h2 id='rating'>Rate the agent</h2>",
             "<p>Pass or fail on the grader's four marks; a fault code and a note are optional. "
             "Rating again replaces your earlier rating in the counts.</p>"]  # fmt: skip
    if not rating["messages"]:
        parts.append("<p>No agent message on this case yet.</p>")
    for message in rating["messages"]:
        to = escape(message["role"].replace("_", " "))
        parts.append(
            f"<div class='rate'><strong>To {to}</strong> · <time>{_time(message['at'])}</time>"
            f"<p dir='auto'>{escape(message['text'])}</p>"
            + "".join(_given(r) for r in message["ratings"])
        )
        if token:
            fields = []
            for mark in MARKS:
                options = "".join(
                    f"<option value='{escape(c)}'>{escape(c)}: {escape(meanings.get(c, ''))}"
                    "</option>"
                    for c in codes[mark]
                )
                fields.append(
                    f"<fieldset><legend>{escape(MARK_READS[mark])}</legend>"
                    f"<label><input type='radio' name='mark_{mark}' value='pass' required> pass"
                    f"</label><label><input type='radio' name='mark_{mark}' value='fail'> fail"
                    f"</label><label>fault <select name='fault_{mark}'><option value=''>none"
                    f"</option>{options}</select></label></fieldset>"
                )
            parts.append(
                "<details><summary>Rate this message</summary>"
                "<form method='post' action='/operations/rate'>"
                + _hidden(token, "message", message["id"], case_id)
                + "".join(fields)
                + "<input type='text' name='note' placeholder='Note (optional)' maxlength='500'>"
                " <input type='text' name='actor' placeholder='Your name' required maxlength='80'"
                " aria-label='Your name'> <button>Save rating</button></form></details>"
            )
        parts.append("</div>")
    parts.append("<h3>What went wrong on this case</h3>")
    for given in rating["problems"]:
        ticks = ", ".join(escape(PROBLEMS[p]) for p in given["problems"]) or "nothing"
        note = f" — {escape(given['note'])}" if given.get("note") else ""
        parts.append(
            f"<div class='given'><strong>{escape(given['rater'])}</strong>, "
            f"{_time(_parse(given['at']))}: {ticks}{note}</div>"
        )
    if token:
        boxes = "".join(
            f"<label><input type='checkbox' name='problem' value='{escape(key)}'> "
            f"{escape(reads)}</label>"
            for key, reads in PROBLEMS.items()
        )
        parts.append(
            "<form class='problems' method='post' action='/operations/rate'>"
            + _hidden(token, "case", case_id, case_id)
            + boxes
            + "<input type='text' name='note' placeholder='Note (needed for something else)'"
            " maxlength='500'> <input type='text' name='actor' placeholder='Your name' required"
            " maxlength='80' aria-label='Your name'> <button>Save</button></form>"
        )
    return "".join(parts)


def _quote(event) -> str:
    if event is None:
        return "none yet"
    at, who, text = event
    text = text if len(text) <= 280 else text[:279].rstrip() + "…"
    return f"{escape(who)}, {_time(at)}: “{escape(text)}”"


def handover_summary(handover) -> str:
    """Staff actions plan S9: shown at the top while staff hold the case. Saved records only."""
    if not handover:
        return ""
    waits = ", ".join(
        f"{escape(who)} since {_time(at)}" for who, at in handover["waiting_since"].items()
    )
    questions = "".join(f"<li>{escape(q)}</li>" for q in handover["open_questions"])
    report = "none"
    if handover["report"]:
        report = f"{escape(handover['report_state'])}"
        if handover["decision"]:
            report += f" — “{escape(handover['decision'])}”"
    next_check = _time(handover["next_check"]) + " Beirut" if handover["next_check"] else "none"
    return (
        "<section class='handover' aria-label='Handover summary'>"
        f"<h2>Held by {escape(handover['by'])} since {_time(handover['since'])} Beirut</h2>"
        "<p>The agent takes no step on this case until it is handed back.</p>"
        f"<p><strong>Stage:</strong> {escape(handover['stage'])}</p>"
        f"<p><strong>Waiting on:</strong> {waits or 'nobody'}</p>"
        f"<p><strong>Last message in:</strong> {_quote(handover['last_in'])}</p>"
        f"<p><strong>Last message out:</strong> {_quote(handover['last_out'])}</p>"
        "<p><strong>Open questions:</strong></p>"
        + (f"<ul>{questions}</ul>" if questions else "<p>none</p>")
        + f"<p><strong>Report:</strong> {report}</p>"
        f"<p><strong>Next check:</strong> {next_check} (it does nothing while held)</p>"
        "</section>"
    )


def _form(token, case_id, action, body, button, why="") -> str:
    return (
        f"<form method='post' action='/operations/cases/{escape(case_id)}/act'>"
        f"<input type='hidden' name='token' value='{escape(token)}'>"
        f"<input type='hidden' name='action_id' value='{uuid4()}'>"
        f"<input type='hidden' name='action' value='{escape(action)}'>"
        + (f"<p class='why'>{why}</p>" if why else "")
        + body
        + " <input type='text' name='actor' placeholder='Your name' required maxlength='80'"
        f" aria-label='Your name'> <button>{escape(button)}</button></form>"
    )


def _send_form(token, case_id, people) -> str:
    """Step 2 (S3, S10): staff write to one person on the case while they hold it."""
    options = "".join(
        f"<option value='{escape(p['thread'])}'>{escape(p['who'])}</option>" for p in people
    )
    return _form(
        token,
        case_id,
        "case_send",
        f"<label>To <select name='to' required>{options}</select></label><br>"
        "<label>Message <textarea name='text' maxlength='1000' rows='3' required"
        " dir='auto'></textarea></label><br>",
        "Send as staff",
        "Sent as you type it and shown on the case with your name. No reply reminder starts. "
        "A merchant placing an order gets it when they finish.",
    )


def staff_actions(row, token: str | None) -> str:
    """Staff actions plan steps 1 and 2. Only Send as staff, Re-send the report and Check now
    send anything or wake the agent themselves (hand back and a recorded decision wake it)."""
    if not token:
        return ""
    case_id = row["id"]
    parts = ["<section class='staff-actions' id='actions'><h2>Staff actions</h2>"]
    if not row.get("is_open", True):
        return "".join(parts) + "<p>The case is closed.</p></section>"
    parts.append("<p class='why'>Each action is recorded with your name and the time.</p>")
    if row.get("held") and row.get("people"):
        parts.append(_send_form(token, case_id, row["people"]))
    if not row.get("held") and not row.get("agent_off"):
        parts.append(
            _form(
                token,
                case_id,
                "case_check_now",
                "",
                "Check now",
                "The agent looks at the case once, right away (a paid model call; it may send "
                "messages). At most once every 10 minutes.",
            )
        )
    if not row.get("held") and row.get("report_sent"):
        parts.append(
            _form(
                token,
                case_id,
                "case_resend_report",
                "",
                "Re-send the report",
                "Sends the waiting report to the manager again, at most once an hour. Refused "
                "if a reply or company step came after it; use Check now then. The manager's "
                "reminder starts again.",
            )
        )
    if row.get("held"):
        parts.append(
            _form(
                token,
                case_id,
                "case_hand_back",
                "<label>Note for the agent (optional) <input type='text' name='detail'"
                " maxlength='500' placeholder='What you learned or did'></label>",
                "Hand back",
                "Missed reminders are dropped; other missed checks run as usual. Then the agent "
                "looks at the case once, right away (a paid model call; it may send messages).",
            )
        )
    else:
        parts.append(
            _form(
                token,
                case_id,
                "case_take_over",
                "",
                "Take over",
                "The agent takes no step on this case until you hand it back. Replies are "
                "still saved here.",
            )
        )
    if row.get("flagged"):
        parts.append(_form(token, case_id, "case_clear_flag", "", "Clear the flag"))
    if row.get("next_check"):
        current = row["next_check"].astimezone(BEIRUT).strftime("%Y-%m-%dT%H:%M")
        parts.append(
            _form(
                token,
                case_id,
                "case_next_check",
                "<label>New time, Beirut <input type='datetime-local' name='detail'"
                f" value='{current}' required></label>",
                "Move the next check",
                "Any future time within 7 days.",
            )
        )
    choices = row.get("decision_choices")
    if choices is not None:
        if not choices["sent"]:
            parts.append("<p class='why'>A report is prepared but has not reached the manager "
                         "yet, so no decision can be recorded.</p>")  # fmt: skip
        else:
            options = "".join(
                f"<option value='{escape(m['id'])}'>{_time(m['at'])}: {escape(m['text'][:90])}"
                "</option>"
                for m in choices["messages"]
            )
            pick = (
                "<label><input type='radio' name='how' value='message' required> The manager's "
                f"message <select name='message'>{options}</select></label>"
                if options
                else ""
            )
            parts.append(
                _form(
                    token,
                    case_id,
                    "case_decide",
                    "<label>Decision <select name='decision' required>"
                    "<option value='approve'>Approve</option>"
                    "<option value='change'>Approve with a change</option>"
                    "<option value='decline'>Decline</option></select></label><br>"
                    + pick
                    + "<label><input type='radio' name='how' value='phone'"
                    + ("" if options else " required checked")
                    + "> Said by phone: <input type='text' name='words' maxlength='500'"
                    ' placeholder="The manager\'s words"></label>',
                    "Record the decision",
                    "Shown as “said by phone, recorded by (your name)” when typed. The agent then "
                    "tells people (a paid model call), or at hand back if the case is held.",
                )
            )
    parts.append(
        _form(
            token,
            case_id,
            "case_close",
            "<label>Reason <textarea name='detail' minlength='10' maxlength='500' rows='2'"
            " required></textarea></label>",
            "Close the case",
            "Nothing is sent to anyone; tell people yourself. Pending checks are cancelled.",
        )
    )
    return "".join(parts) + "</section>"


def case_page(row, base_style, *, token: str | None = None, flash: str | None = None):
    order = escape(order_label(row["order"]))
    marked = " class='needs-you'" if row["needs_you"] else ""
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        f"<title>{order} · WASEL</title><style>{base_style}{STYLE}</style></head>",
        "<body class='case-detail'>",
        nav("operations"),
        "<a href='/operations#cases'>← Open cases</a>",
        f"<h1>{order}</h1>"
        + (
            f"<p class='order-number'>Company number {escape(row['order'])}</p>"
            if order_label(row["order"]) != row["order"]
            else ""
        )
        + f"<p{marked}>"
        f"{escape(row['kind'])} · {stage_track(row['stage'])}"
        f"{escape(row['stage'])}</p>",
    ]
    parts.append(handover_summary(row.get("handover")))
    flags = f"Flags: {escape(' · '.join(row['flags']) or 'none')}"
    if row.get("handover"):  # the held summary above already says who and the next check
        parts.append(f"<p>{flags}</p>")
    else:
        if row.get("step_owners"):
            owners = ", ".join(row["step_owners"])
            parts.append(f"<p>Next to act on the agreed step: {escape(owners)}.</p>")
        if row["waiting"]:
            waits = ", ".join(
                f"{escape(who)} since {_time(at)}" for who, at in row["waiting_since"].items()
            )
            parts.append(f"<p>Waiting on {waits} Beirut.</p>")
        next_check = _time(row["next_check"]) + " Beirut" if row["next_check"] else "none"
        parts.append(f"<p>Next check: {next_check} · {flags}</p>")
    if row.get("flag_reason"):
        parts.append(f"<p>Why it was handed to staff: {escape(row['flag_reason'])}</p>")
    if _cost(row):
        parts.append("<p>Model cost: " + escape(_cost(row)) + "</p>")
    if row["traces"]:
        for tid, url in row["traces"]:
            parts.append(
                f"<div><a href='{escape(url)}' rel='noreferrer'>Langfuse trace"
                f" · {tid[:8]}</a></div>"
                if url
                else f"<div>Local trace · {tid}</div>"
            )
    else:
        parts.append("<p>No trace recorded.</p>")
    if flash:
        parts.append(f"<div class='flash' role='status'>{escape(flash)}</div>")
    parts.append(staff_actions(row, token))
    parts.append(_checks(row.get("checks")))
    parts.append("<h2>Timeline</h2><p>Times in Beirut</p><ol class='timeline'>")
    for at, kind, text in row["events"]:
        parts.append(
            f"<li><time datetime='{at.isoformat()}'>{_time(at)}</time>"
            f"<strong>{escape(kind)}</strong><p dir='auto'>{escape(text)}</p></li>"
        )
    parts.append("</ol>")
    parts.append(rating_section(row.get("rating"), row["id"], token))
    return "".join(parts) + "</body></html>"
