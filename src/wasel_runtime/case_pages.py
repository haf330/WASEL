"""Server-rendered coordination views. The case list and timeline are read-only; the case page
ends with the rating forms (rating plan T1–T2, owner, 2026-11-22)."""

from html import escape
from zoneinfo import ZoneInfo

from wasel_runtime.ratings import MARK_READS, MARKS, PROBLEMS

BEIRUT = ZoneInfo("Asia/Beirut")
STYLE = """
.case-section,.case-detail{overflow-wrap:anywhere}
.case-filters{display:flex;gap:.5rem;margin:.8rem 0}
.case-filters a{padding:.35rem .75rem;border:1px solid #becbd1;border-radius:4px;
color:#24465a;text-decoration:none}
.case-filters a[aria-current]{background:#24465a;color:white}
.case-list{table-layout:fixed}.case-list th:first-child{width:18%}
.case-detail{max-width:850px}.case-detail h1{font-size:1.3rem}
.case-detail ol{list-style:none;padding:0;border-top:1px solid #ccd5d7}
.case-detail li{display:grid;grid-template-columns:10rem 1fr;gap:.3rem 1rem;
padding:.7rem 0;border-bottom:1px solid #d9dfe1}
.case-detail li p{grid-column:2;margin:0;white-space:pre-wrap}
.case-section small,.case-detail time{color:#4e6068}
.case-list a,.case-detail a{color:#18546b}
.rate{border-top:1px solid #d9dfe1;padding:.6rem 0}.rate p{white-space:pre-wrap;margin:.3rem 0}
.rate details{margin:.3rem 0}
.rate fieldset{border:1px solid #d9dfe1;margin:.3rem 0;padding:.3rem .6rem;min-width:0}
.rate legend{font-weight:600;font-size:.9rem}.rate select{max-width:100%}
.rate label{margin-right:.8rem}
.rate .given{font-size:.88rem;color:#2f3d44}.rate .fail{color:#a1301f;font-weight:600}
.problems label{display:block;margin:.15rem 0}
.phone-only{display:none}
.case-tools{display:flex;flex-wrap:wrap;justify-content:space-between;gap:0 1rem}
.track{display:inline-flex;gap:3px;vertical-align:middle;margin-right:.3rem}
.track i{width:9px;height:9px;border-radius:50%;border:1.5px solid #9fb3bc;background:var(--card)}
.track i.done{background:#9fb3bc}
.track i.now{background:var(--accent);border-color:var(--accent);
box-shadow:0 0 0 2px var(--accent-soft)}
.needs-you .track i.now{background:var(--red);border-color:var(--red);
box-shadow:0 0 0 2px var(--red-soft)}
tr.needs-you td:first-child{box-shadow:inset 4px 0 0 var(--red)}
.case-cards{list-style:none;padding:0;margin:.6rem 0;display:grid;
grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px}
.case-card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);
padding:.7rem .9rem;box-shadow:0 1px 2px rgba(20,40,50,.06)}
.case-card.needs-you{border-color:#e3b3ab;box-shadow:inset 5px 0 0 var(--red)}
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
overflow-wrap:anywhere;box-shadow:inset 3px 0 0 #9fb3bc}
.feed li:first-child{border-top:0}.feed li a{font-weight:600}
.feed .kind-closed{box-shadow:inset 3px 0 0 var(--green)}
.feed .kind-stage,.feed .kind-report,.feed .kind-decision{box-shadow:inset 3px 0 0 var(--accent)}
.feed .kind-release,.feed .kind-run{box-shadow:inset 3px 0 0 #c9a227}
.feed small{color:var(--muted)}
.counts{list-style:none;padding:0;margin:.4rem 0 .8rem;display:flex;flex-wrap:wrap;gap:8px}
.count{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);
padding:.35rem .8rem;min-width:7rem}
.count .n{display:block;font-size:1.35rem;font-weight:700;font-variant-numeric:tabular-nums}
.count .what{font-size:.8rem;color:var(--muted)}
.count.alert{border-color:#e3b3ab;background:var(--red-soft)}.count.alert .n{color:var(--red)}
.count.good .n{color:var(--green)}
.pipeline{list-style:none;padding:0;margin:0 0 .6rem;display:grid;
grid-template-columns:repeat(5,minmax(0,1fr));gap:6px}
.pipeline li{background:var(--accent-soft);border-radius:var(--radius);padding:.35rem .5rem;
min-height:3.2rem}
.pipeline li:last-child{background:var(--green-soft)}
.pipeline .lane{display:block;font-size:.78rem;color:#2f4b57;font-weight:600}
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
padding:.65rem .3rem;border-bottom:1px solid #becbd1}
.case-list td{border:0;padding:0;font-size:.88rem}
.case-list td::before{content:attr(data-label) ' ';color:#4e6068}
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


def _time(value):
    return value.astimezone(BEIRUT).strftime("%d %b %Y %H:%M:%S") if value else "—"


def _cost(row):
    if row["cost_usd"] is None:
        return "—"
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


def _chips(flags):
    if not flags:
        return "—"
    return "".join(f"<span class='chip'>{escape(flag)}</span>" for flag in flags)


def _stamp(at, rel):
    """A time the script can keep live ("5 min ago", "in 12 min"); plain text without it."""
    return f"<time datetime='{at.isoformat()}' data-rel='{rel}'>{_time(at)}</time>"


def _wait(row):
    return (
        "<br>".join(
            f"{escape(who)} <small>· {_stamp(at, 'since')}</small>"
            for who, at in row["waiting_since"].items()
        )
        or "—"
    )


def _next(row):
    return _stamp(row["next_check"], "until") if row["next_check"] else "None scheduled"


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
        order = escape(row["order"])
        short = (
            row["order"] if len(row["order"]) < 23 else row["order"][:6] + "…" + row["order"][-8:]
        )
        link = (
            f"<a href='/operations/cases/{escape(row['id'])}' aria-label='{order}'>"
            f"<span class='desktop-only'>{order}</span><span class='phone-only'>"
            f"{escape(short)}</span></a>"
        )
        values = (
            link,
            escape(row["kind"]),
            stage_track(row["stage"]) + " " + escape(row["stage"]),
            _wait(row),
            _next(row),
            _chips(row["flags"]),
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
        order = escape(row["order"])
        needs = "<p class='needs-label'>Needs you</p>" if row["needs_you"] else ""
        parts.append(
            f"<li class='case-card{' needs-you' if row['needs_you'] else ''}'{_ids(row)}>"
            f"<h3><a href='/operations/cases/{escape(row['id'])}'>{order}</a></h3>"
            f"{needs}<p class='kind'>{escape(row['kind'])}</p>"
            f"<p class='stage'>{stage_track(row['stage'])} {escape(row['stage'])}</p>"
            "<dl>"
            f"<dt>Waiting on</dt><dd>{_wait(row)}</dd>"
            f"<dt>Next check</dt><dd>{_next(row)}</dd>"
            f"<dt>Model cost</dt><dd>{escape(_cost(row))}</dd>"
            "</dl>"
            f"<p class='chips'>{_chips(row['flags']) if row['flags'] else ''}</p>"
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
        f"<section class='case-section view-{mode}' id='cases'><h2>Open coordination cases</h2>",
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
        ("Open", pulse["open"], ""),
        ("Needs you", pulse["needs_you"], " alert" if pulse["needs_you"] else ""),
        ("Closed today", pulse["closed_today"], ""),
        ("Handled without a person today", pulse["handled_alone_today"], " good"),
        ("Day streak", streak, " good" if streak else ""),
    )
    return (
        "<ul class='counts' aria-label='Today'>"
        + "".join(
            f"<li class='count{extra}' data-count='{name}'><span class='n' data-value='{value}'>"
            f"{value}</span><span class='what'>{name}</span></li>"
            for name, value, extra in items
        )
        + "</ul>"
    )


PIPELINE_DOTS = 24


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
        dots = "".join(
            f"<a class='dot{' needs-you' if r['needs_you'] else ''}' data-case='{escape(r['id'])}' "
            f"href='/operations/cases/{escape(r['id'])}' title='{escape(r['order'])}'>"
            f"<span class='visually-hidden'>{escape(r['order'])}</span></a>"
            for r in cases[:PIPELINE_DOTS]
        )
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
    """The same top bar on every operations page."""
    links = (
        ("operations", "/operations", "Operations"),
        ("insights", "/operations/insights", "Insights"),
        ("weekly", "/operations/insights/weekly", "Weekly report"),
        ("ratings", "/operations/ratings", "Ratings"),
    )
    here = " aria-current='page'"
    items = "".join(
        f"<a href='{href}'{here if key == current else ''}>{title}</a>"
        for key, href, title in links
    )
    # Lively plan L2: one small script from the app; every page works without it.
    return (
        "<header class='topbar'><span class='brand'>WASEL</span>"
        f"<nav aria-label='Operations pages'>{items}</nav></header>"
        "<script src='/operations/lively.js' defer></script>"
    )


def feed(events) -> str:
    """What is happening: the latest real events, newest first, apart from "needs you"."""
    parts = [
        "<aside class='feed' id='activity' aria-labelledby='activity-title'>",
        "<h2 id='activity-title'>What is happening</h2>",
    ]
    if not events:
        return "".join(parts) + "<p class='empty'>Nothing yet.</p></aside>"
    parts.append("<ol aria-live='polite'>")
    for event in events:
        order = event.get("order")
        subject = (
            f"<a href='/operations/cases/{escape(event['case_id'])}'>{escape(order)}</a> · "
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
                    f"<option value='{escape(c)}'>{escape(c)} — {escape(meanings.get(c, ''))}"
                    "</option>"
                    for c in codes[mark]
                )
                fields.append(
                    f"<fieldset><legend>{escape(MARK_READS[mark])}</legend>"
                    f"<label><input type='radio' name='mark_{mark}' value='pass' required> pass"
                    f"</label><label><input type='radio' name='mark_{mark}' value='fail'> fail"
                    f"</label><label>fault <select name='fault_{mark}'><option value=''>—"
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


def case_page(row, base_style, *, token: str | None = None, flash: str | None = None):
    order = escape(row["order"])
    marked = " class='needs-you'" if row["needs_you"] else ""
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        f"<title>{order} · WASEL</title><style>{base_style}{STYLE}</style></head>",
        "<body class='case-detail'>",
        nav("operations"),
        "<a href='/operations#cases'>← Open cases</a>",
        f"<h1>{order}</h1><p{marked}>"
        f"{escape(row['kind'])} · {stage_track(row['stage'])}"
        f"{escape(row['stage'])}</p>",
    ]
    if row["waiting"]:
        waits = ", ".join(
            f"{escape(who)} since {_time(at)}" for who, at in row["waiting_since"].items()
        )
        parts.append(f"<p>Waiting on {waits} Beirut.</p>")
    next_check = _time(row["next_check"]) + " Beirut" if row["next_check"] else "None scheduled"
    parts.append(
        f"<p>Next check: {next_check} · Flags: {escape(' · '.join(row['flags']) or '—')}</p>"
    )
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
