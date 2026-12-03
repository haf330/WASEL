"""The weekly weakness report page (owner, 2026-11-22) and the table helpers the space pages
reuse (EV19, 2026-11-25: the six Insights views moved to Production agent and Service health;
Production agent is Outcomes since 2026-12-03).
Read-only and local-only like the operations page; all text escaped; no scripts."""

from datetime import UTC, date, datetime
from html import escape

from wasel_runtime import case_pages

STYLE = """
.in-page{max-width:1100px;overflow-wrap:break-word}.in-page th{overflow-wrap:normal}
.in-page h1{font-size:1.3rem}.in-page h2{margin-top:1.8rem}
.in-few{color:var(--muted);font-style:italic}
.in-worse{color:var(--red);font-weight:600}.in-better{color:var(--green);font-weight:600}
.in-periods{display:flex;gap:.3rem;margin:.6rem 0;padding:4px;border-radius:999px;
box-shadow:var(--inset);width:max-content;max-width:100%}
.in-periods a{padding:.35rem .9rem;border-radius:999px;color:var(--ink);text-decoration:none}
.in-periods a[aria-current]{color:var(--accent-ink);font-weight:600;box-shadow:var(--raised-sm)}
.in-spot{border-top:1px solid var(--line);padding:.6rem 0}.in-spot h3{margin:.2rem 0;font-size:1rem}
.in-spot p{margin:.2rem 0}.in-page code{font-size:.85rem}
.in-page a{color:var(--link)}
@media(max-width:700px){.in-page table{display:block;overflow-x:auto}}
"""
FEW = "<span class='in-few'>too few to judge</span>"


def _t(value) -> str:
    return "" if value is None else escape(str(value), quote=True)


def _when(value) -> str:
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


def _day(value) -> str:
    """ISO date as "16 Nov 2026" for headings and links; the raw ISO stays in query strings."""
    try:
        return _t(date.fromisoformat(str(value)).strftime("%d %b %Y"))
    except (TypeError, ValueError):
        return _t(value)


def _table(headers, rows, empty="Nothing in this period.") -> str:
    if not rows:
        return f"<p class='empty'>{_t(empty)}</p>"
    head = "".join(f"<th scope='col'>{_t(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _seconds(ms) -> str:
    return "" if ms is None else _t(f"{ms / 1000:.1f} s")


def _trace_link(trace_id: str) -> str:
    return f"<code>{_t(trace_id[:12])}</code>"


def _head(title: str, base_style: str, current: str = "weekly") -> list[str]:
    return [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        f"<title>{_t(title)} · WASEL</title><style>",
        base_style,
        STYLE,
        "</style></head><body>",
        case_pages.nav(current),
        "<main class='in-page'>",
    ]


def weekly(
    report: dict | None,
    weeks: list[dict],
    base_style: str,
    live: dict | None = None,
    alerts: list[dict] | None = None,
) -> str:
    """One kept weekly report, with the earlier weeks listed. `live` adds the review worked out
    now for the same week (`weekly_review.review`): headline, failure reasons, hand-offs, new
    kinds, cost, alert rules and proposed tuning stories."""
    if live is None:
        parts = _head("Weekly review", base_style, "weekly")
    else:
        from wasel_runtime import space_pages

        parts = space_pages._head("Weekly review", "weekly", base_style)
        parts.append(
            f"<h1>Weekly review: week of {_day(live['monday'].isoformat())}</h1>"
            "<p>What went wrong this week, and what do we change or add to the tests?</p>"
        )
        parts.extend(space_pages.weekly_live(live, alerts))
        parts.append("<h2>Service weak spots</h2>")
    if report is None:
        parts.append(
            ("" if live is not None else "<h1>Weekly review</h1>")
            + "<p class='empty'>No report yet. The service writes "
            "one every Monday at 08:00 Beirut time, covering the week before.</p>"
            # GA1: the command is for staff; the grader's copy drops it (`access.for_viewer`).
            "<!--staff--><p class='note'>To make one now: <code>python -m wasel_runtime "
            "--settings … insights-weekly</code></p><!--/staff-->"
        )
    else:
        if live is None:
            parts.append(f"<h1>Weekly review: week of {_day(report['week'])}</h1>")
        parts.append(
            f"<p class='note'>Made {_when(report['made_at'])} from {_t(report['steps'])} recorded "
            f"steps and {_t(report['cases'])} coordination cases. Next steps are fixed rules, "
            "not a model's judgment. Test runs are never counted.</p>"
        )
        if not report["weak_spots"]:
            parts.append("<p class='empty'>No weak spot with enough data this week.</p>")
        for number, spot in enumerate(report["weak_spots"], start=1):
            examples = " ".join(_trace_link(t) for t in spot["examples"])
            parts.append(
                "<section class='in-spot'>"
                f"<h3>{number}. {_t(spot['title'])}</h3>"
                f"<p>{_t(spot['numbers'])} · {_t(spot['change'])}</p>"
                f"<p><strong>Next step:</strong> {_t(spot['next_step'])}</p>"
                + (f"<p>Example traces: {examples}</p>" if examples else "")
                + "</section>"
            )
    if report is not None and report.get("marked"):
        marked = ", ".join(f"{_t(m['reads'])} ({_t(m['cases'])})" for m in report["marked"])
        parts.append(f"<p><strong>Marked by staff on cases:</strong> {marked}.</p>")
    if weeks:
        parts.append("<h2>Earlier weeks</h2><ul>")
        for week in weeks:
            parts.append(
                f"<li><a href='/operations/insights/weekly?week={_t(week['week'])}'>Week of "
                f"{_day(week['week'])}</a>: {_t(len(week['weak_spots']))} weak "
                f"{'spot' if len(week['weak_spots']) == 1 else 'spots'}</li>"
            )
        parts.append("</ul>")
    parts.append("</main></body></html>")
    return "".join(parts)
