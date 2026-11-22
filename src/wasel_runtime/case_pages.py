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
@media(max-width:700px){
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


def case_list(rows, needs_you):
    parts = [
        "<section class='case-section' id='cases'><h2>Open coordination cases</h2>",
        "<nav class='case-filters' aria-label='Case filters'>",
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
    parts.append("</nav>")
    visible = [r for r in rows if r["needs_you"] or not needs_you]
    if not visible:
        message = "No open cases need you." if needs_you else "No open coordination cases."
        return "".join(parts) + f"<p>{message}</p></section>"
    headers = ("Order", "Kind", "Stage", "Waiting on · since", "Next check", "Flags", "Model cost")
    parts.extend(
        [
            "<table class='case-list'><caption>Times in Beirut</caption><thead><tr>",
            "".join(f"<th scope='col'>{h}</th>" for h in headers),
            "</tr></thead><tbody>",
        ]
    )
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
        wait = (
            "<br>".join(
                f"{escape(who)} <small>· {_time(at)}</small>"
                for who, at in row["waiting_since"].items()
            )
            or "—"
        )
        values = (
            link,
            escape(row["kind"]),
            escape(row["stage"]),
            wait,
            _time(row["next_check"]) if row["next_check"] else "None scheduled",
            escape(" · ".join(row["flags"]) or "—"),
            escape(_cost(row)),
        )
        parts.append(
            "<tr>"
            + "".join(
                f"<td data-label='{h}'>{v}</td>" for h, v in zip(headers, values, strict=True)
            )
            + "</tr>"
        )
    return "".join(parts) + "</tbody></table></section>"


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
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        f"<title>{order} · WASEL</title><style>{base_style}{STYLE}</style></head>",
        "<body class='case-detail'><a href='/operations#cases'>← Open cases</a>",
        f"<h1>{order}</h1><p>{escape(row['kind'])} · {escape(row['stage'])}</p>",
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
    parts.append("<h2>Timeline</h2><p>Times in Beirut</p><ol>")
    for at, kind, text in row["events"]:
        parts.append(
            f"<li><time datetime='{at.isoformat()}'>{_time(at)}</time>"
            f"<strong>{escape(kind)}</strong><p dir='auto'>{escape(text)}</p></li>"
        )
    parts.append("</ol>")
    parts.append(rating_section(row.get("rating"), row["id"], token))
    return "".join(parts) + "</body></html>"
