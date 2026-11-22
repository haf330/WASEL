"""Server-rendered Insights pages (owner, 2026-11-22): the six views and the weekly weakness
report. Read-only and local-only like the operations page; all text escaped; no scripts."""

from datetime import datetime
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
        return _t(datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M UTC"))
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


def _head(title: str, base_style: str, current: str = "insights") -> list[str]:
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


def page(view: dict, base_style: str) -> str:
    """The six views for the chosen period."""
    days = view["days"]
    parts = _head("Insights", base_style)
    parts.append("<h1>Insights</h1>")
    parts.append("<nav class='in-periods' aria-label='Period'>")
    for choice in (7, 30):
        current = " aria-current='page'" if choice == days else ""
        parts.append(
            f"<a href='/operations/insights?days={choice}'{current}>Last {choice} days</a>"
        )
    parts.append("</nav>")
    parts.append(
        f"<p class='note'>From {_when(view['start'])} to {_when(view['end'])}: "
        f"{_t(view['steps'])} recorded steps. Each figure shows what it rests on; fewer than 5 is "
        "too few to judge. Test runs are never counted here."
        + ("" if view["traced"] else " Tracing is off, so step views are empty.")
        + "</p>"
    )

    parts.append("<h2>Top problems</h2>")
    parts.append(
        _table(
            ("Problem", "Failed steps", "Cases", "Who acts", "Examples"),
            [
                (
                    f"{_t(p['sentence'])}<br><code>{_t(p['code'])}</code>",
                    _t(p["steps"]) + ("" if p["enough"] else f" · {FEW}"),
                    _t(p["cases"]),
                    _t(p["who"]),
                    " ".join(_trace_link(t) for t in p["examples"]),
                )
                for p in view["top_problems"]
            ],
            "No failures recorded in this period.",
        )
    )

    time = view["time"]
    parts.append("<h2>Where time goes</h2>")
    parts.append(
        _table(
            ("Kind of step", "How often", "Typical", "Slowest 5%", "Slowest 1%"),
            [
                (
                    f"<code>{_t(s['step'])}</code>",
                    _t(s["count"]),
                    *(
                        (_seconds(s["typical_ms"]), _seconds(s["p95_ms"]), _seconds(s["p99_ms"]))
                        if s["enough"]
                        else (FEW, "", "")
                    ),
                )
                for s in time["steps"][:20]
            ],
        )
    )
    if time["slowest_replies"]:
        shares = ", ".join(f"{_t(s['step'])} {_t(s['share'])}%" for s in time["slowest_replies"])
        parts.append(f"<p>In the slowest 5% of {_t(time['replies'])} replies: {shares}.</p>")

    money = view["money"]
    parts.append("<h2>Where money goes</h2>")
    parts.append(f"<p>USD {_t(money['total_usd'])} over {_t(money['calls'])} model calls.</p>")
    parts.append(
        _table(
            ("Kind of case", "Cases", "Model cost per case (USD)"),
            [
                (
                    _t(k["kind"]),
                    _t(k["cases"]),
                    _t(k["per_case_usd"]) + ("" if k["enough"] else f" · {FEW}"),
                )
                for k in money["per_case_kind"]
            ],
            "No model cost linked to a case in this period.",
        )
    )
    parts.append(
        _table(
            ("Model", "USD"),
            [(_t(m["model"]), _t(m["usd"])) for m in money["by_model"]],
            "No model calls with a cost in this period.",
        )
    )

    parts.append("<h2>Where cases get stuck</h2>")
    parts.append(
        _table(
            (
                "Kind of case",
                "Cases",
                "Reported",
                "Agreed",
                "Closed",
                "Open",
                "Stuck now",
                "Hours to report",
                "Hours to close",
            ),
            [
                (
                    _t(s["kind"]) + ("" if s["enough"] else f" · {FEW}"),
                    _t(s["cases"]),
                    _t(s["reported"]),
                    _t(s["agreed"]),
                    _t(s["closed"]),
                    _t(s["open"]),
                    _t(s["stuck"]),
                    _t(s["hours_to_report"]) if s["hours_to_report"] is not None else "",
                    _t(s["hours_to_close"]) if s["hours_to_close"] is not None else "",
                )
                for s in view["stages"]
            ],
            "No coordination cases in this period.",
        )
    )

    people = view["stepped_in"]
    parts.append("<h2>Why people stepped in</h2>")
    parts.append(
        _table(
            ("What staff did", "Times"),
            [(_t(a["what"]), _t(a["count"])) for a in people["actions"]],
            "Staff did not step in during this period.",
        )
    )
    against = (
        f"{_t(people['against_share'])}% ({_t(people['against'])} of {_t(people['decisions'])})"
        if people["against_share"] is not None
        else f"{_t(people['against'])} of {_t(people['decisions'])} · {FEW}"
    )
    parts.append(f"<p>The manager decided against the suggestion: {against}.</p>")

    parts.append("<h2>What staff marked as wrong</h2>")
    parts.append(
        _table(
            ("Problem", "Cases"),
            [
                (_t(m["reads"]), _t(m["cases"]) + ("" if m["cases"] >= 5 else f" · {FEW}"))
                for m in view.get("marked", [])
            ],
            "Nothing marked on cases in this period.",
        )
    )

    found = view["versions"]
    parts.append("<h2>Version against version</h2>")
    parts.append(
        _table(
            ("Version", "Steps", "Failures per 100 steps", "Typical reply", "Model cost per trace"),
            [
                (
                    f"<code>{_t(v['version'])}</code>",
                    _t(v["steps"]) + ("" if v["enough"] else f" · {FEW}"),
                    _t(v["failures_per_100"]),
                    _seconds(v["typical_reply_ms"]),
                    _t(v["cost_per_trace_usd"]) or "",
                )
                for v in found["versions"]
            ],
            "No version recorded in this period.",
        )
    )
    for change in found["changes"]:
        tone = "in-worse" if change["worse"] else "in-better"
        parts.append(
            f"<p class='{tone}'>{_t(change['measure'])}: {_t(change['before'])} → "
            f"{_t(change['after'])}</p>"
        )
    parts.append("</main></body></html>")
    return "".join(parts)


def weekly(report: dict | None, weeks: list[dict], base_style: str) -> str:
    """One kept weekly report, with the earlier weeks listed."""
    parts = _head("Weekly report", base_style, "weekly")
    if report is None:
        parts.append(
            "<h1>Weekly weakness report</h1><p class='empty'>No report kept yet. The service "
            "makes one every Monday at 08:00 Beirut for the week before; it can also be made "
            "with <code>python -m wasel_runtime --settings … insights-weekly</code>.</p>"
        )
    else:
        parts.append(f"<h1>Weekly weakness report: week of {_t(report['week'])}</h1>")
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
                f"{_t(week['week'])}</a>: {_t(len(week['weak_spots']))} weak "
                f"{'spot' if len(week['weak_spots']) == 1 else 'spots'}</li>"
            )
        parts.append("</ul>")
    parts.append("</main></body></html>")
    return "".join(parts)
