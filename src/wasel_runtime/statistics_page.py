"""The Statistics page (owner, 2026-11-25, ST1–ST4): the numbers as charts for the last day,
7 days or 30 days, in three groups; the tables on Insights and Test results stay the detail.
Server-rendered, local-only, all text escaped, no scripts."""

from html import escape

from wasel_runtime import case_pages, charts
from wasel_runtime.statistics import RANGES

STYLE = """
.st-page{max-width:1180px}
.st-page h1{font-size:1.3rem;margin-bottom:.2rem}
.st-page .detail{font-size:14px}
.st-page .detail a{color:var(--primary);font-weight:700}
"""


def _t(value) -> str:
    return "" if value is None else escape(str(value), quote=True)


def _pct(part, whole) -> str:
    return f"{round(100 * part / whole)}%" if whole else ""


def _usd(value) -> str:
    if value is None:
        return ""
    if value >= 0.1:
        return f"${value:.2f}"
    return f"${value:.3f}" if value >= 0.01 else f"${value:.4f}"


def _kpis(items: list[tuple[str, str]]) -> str:
    cells = "".join(
        f"<div class='kpi'><strong>{_t(value)}</strong><span>{_t(name)}</span></div>"
        for name, value in items
    )
    return f"<div class='kpis'>{cells}</div>"


def _group(ident: str, title: str, source: str, kpis: str, figures: list[str], detail: str) -> str:
    return (
        f"<section class='stat-group' aria-labelledby='{ident}'>"
        f"<h2 id='{ident}'>{_t(title)}</h2><p>{_t(source)}</p>{kpis}"
        f"<div class='charts'>{''.join(figures)}</div>"
        f"<p class='detail'>{detail}</p></section>"
    )


def quality(q: dict) -> str:
    rates = q["pass_rate"]
    latest = rates[-1] if rates else None
    kpis = _kpis(
        [
            (
                f"Stories passing, agent {latest['version']}" if latest else "Stories passing",
                f"{latest['passed']} of {latest['stories']}" if latest else "",
            ),
            ("Pass rate", _pct(latest["passed"], latest["stories"]) if latest else ""),
            ("Test runs", str(q["runs"])),
            ("Cost per story", _usd(latest["usd_per_story"]) if latest else ""),
        ]
    )
    figures = [
        charts.bars(
            "Stories passing, by agent version",
            [
                (
                    r["version"],
                    100 * r["passed"] / max(r["stories"], 1),
                    f"{r['passed']}/{r['stories']}",
                )
                for r in rates
            ],
            tone="green",
        ),
        charts.line(
            "Pass rate of each test run",
            [
                (
                    f"{t['when'].strftime('%d %b %H:%M')} · {t['version']}",
                    100 * t["passed"] / max(t["stories"], 1),
                    _pct(t["passed"], t["stories"]),
                )
                for t in q["trend"]
            ],
            top=100,
        ),
        charts.stacked(
            "Why stories failed, by version",
            [(version, dict(q["reasons"][version])) for version in q["versions"]],
            [
                (name, tone)
                for name, tone in zip(
                    sorted({r for c in q["reasons"].values() for r in c}),
                    ("amber", "primary", "green", "muted", "amber", "primary", "green", "muted"),
                    strict=False,
                )
            ],
        ),
        charts.hbars(
            f"Questions per person in a story, agent {q['latest_version']}"
            if q["latest_version"]
            else "Questions per person in a story",
            [
                (person.replace("_", " ").capitalize(), n, f"{n:g}")
                for person, n in sorted(q["questions"].items(), key=lambda x: -x[1])
            ],
        ),
        charts.grid(
            "Each story in each version",
            q["stories"],
            q["versions"],
            q["cells"],
            note="✓ passes, ✗ fails, blank: not played in that version.",
        ),
    ]
    return _group(
        "quality",
        "Agent quality",
        "From test runs: each run plays the approved test stories against the coordination agent "
        "and checks how each case ended and how it got there.",
        kpis,
        figures,
        "Details: <a href='/operations/system#test-results'>Test results</a>, story by story "
        "with every message.",
    )


def outcomes(o: dict) -> str:
    kpis = _kpis(
        [
            ("Cases", str(o["cases"])),
            ("Closed", str(o["closed"])),
            ("Closed by the agent alone", _pct(o["alone"], o["closed"])),
            ("Open now or in the period", str(o["cases"] - o["closed"])),
        ]
    )
    figures = [
        charts.donut(
            "How cases stand",
            [(name, n, tone) for name, n, tone in o["endings"]],
            center=str(o["cases"]),
        ),
        charts.bars(
            "Cases opened",
            [(label, n, str(n)) for label, n, _ in o["opened_closed"]],
        ),
        charts.bars(
            "Cases closed",
            [(label, n, str(n)) for label, _, n in o["opened_closed"]],
            tone="green",
        ),
        charts.bars("Time to close", [(label, n, str(n)) for label, n in o["close_hours"]]),
        charts.bars(
            "Messages the agent sent per case",
            [(label, n, str(n)) for label, n in o["messages"]],
            tone="primary",
        ),
    ]
    return _group(
        "outcomes",
        "Case outcomes",
        "From coordination cases: late, stuck or refused deliveries the agent investigated.",
        kpis,
        figures,
        "Details: <a href='/operations/insights'>Insights</a> (where cases get stuck, why people "
        "stepped in) and <a href='/operations#cases'>open cases</a>.",
    )


def reliability(r: dict) -> str:
    failed = _pct(r["failed_calls"], r["calls"]) if r["calls"] else ""
    kpis = _kpis(
        [
            ("Model cost", _usd(r["total_usd"])),
            ("Cost per merchant message", _usd(r["per_order_message"])),
            ("Model requests", str(r["calls"])),
            ("Failed after every route", failed or ("0%" if r["calls"] else "")),
            ("Fallbacks to another provider", str(r["fallbacks"])),
        ]
    )
    figures = [
        charts.bars(
            "Model cost",
            [(label, usd, _usd(usd) if usd else "") for label, usd in r["cost_by_slot"]],
            tone="primary",
        ),
        charts.donut(
            "Which provider answered",
            [
                (name, n, tone)
                for (name, n), tone in zip(
                    r["answered"], ("primary", "amber", "green", "muted", "primary"), strict=False
                )
            ],
        ),
        charts.hbars(
            "Response time, slowest 5%",
            [(t["step"], t["p95_s"], f"{t['p95_s']:.1f} s") for t in r["times"]],
            note="; ".join(
                f"{t['step']}: typical {t['typical_s']:.1f} s ({t['count']})" for t in r["times"]
            ),
        ),
        charts.hbars(
            "Model cost per case, by kind",
            [
                (
                    k["kind"],
                    float(k["per_case_usd"]),
                    _usd(float(k["per_case_usd"])),
                )
                for k in r["per_case_kind"]
            ],
            tone="primary",
            note="; ".join(f"{k['kind']}: {k['cases']} cases" for k in r["per_case_kind"]),
        ),
    ]
    return _group(
        "reliability",
        "Cost and reliability",
        "From recorded steps: every model call, its time, cost and the provider that answered.",
        kpis,
        figures,
        "Details: <a href='/operations/insights'>Insights</a> (where time and money go) and "
        "<a href='/operations/system#spending-and-audit'>Spending and audit</a>.",
    )


def page(view: dict, base_style: str) -> str:
    choices = "".join(
        f"<a href='/operations/statistics?range={key}'"
        + (" aria-current='page'" if key == view["range"] else "")
        + f">{_t(label)}</a>"
        for key, (label, _) in RANGES.items()
    )
    start = view["start"].strftime("%d %b %H:%M")
    end = view["end"].strftime("%d %b %H:%M")
    return "".join(
        [
            "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
            "<meta name='viewport' content='width=device-width, initial-scale=1'>",
            "<title>Statistics · WASEL</title><style>",
            base_style,
            charts.STYLE,
            STYLE,
            "</style></head><body>",
            case_pages.nav("statistics"),
            "<main class='st-page'><h1>Statistics</h1>",
            f"<nav class='range' aria-label='Period'>{choices}</nav>",
            f"<p class='note'>{_t(start)} to {_t(end)} UTC.</p>",
            quality(view["quality"]),
            outcomes(view["outcomes"]),
            reliability(view["reliability"]),
            "</main></body></html>",
        ]
    )
