"""The three space pages (EV19, owner, 2026-11-25): Testing, Production agent, Service health.

They replace the Statistics and Insights pages and reuse their charts; the weekly report stays.
Server-rendered, local-only, all text escaped, no scripts beyond the shared menu. A number with
nothing behind it says "not measured yet"; one resting on fewer than 5 events says "too few to
judge". Test runs appear only on Testing; real cases only on Production agent.
"""

from html import escape
from urllib.parse import urlencode

from wasel_runtime import case_pages, charts, insights_page, spaces, test_results_page
from wasel_runtime.operations_page import _forms

STYLE = """
.sp-page{max-width:1180px}
.sp-page h1{font-size:1.3rem;margin-bottom:.1rem}
.sp-lead{color:var(--muted);margin:0 0 14px;max-width:72ch}
.sp-page section{margin:0 0 30px}
.sp-page section>h2{margin:0 0 4px}
.sp-page section>p{margin:0 0 12px;color:var(--muted)}
.sp-page a{color:var(--primary);font-weight:700}
.sp-head{display:grid;grid-template-columns:minmax(200px,250px) repeat(3,minmax(0,1fr));gap:18px;
 align-items:stretch;margin:0 0 18px}
.sp-head .gauges{display:contents}
.sp-live{padding:16px 18px;background:var(--paper);border-radius:var(--radius);
 box-shadow:var(--raised)}
.sp-live small{display:block;font-size:12px;letter-spacing:.08em;text-transform:uppercase;
 color:var(--label);font-weight:700}
.sp-live strong{display:block;font-size:34px;line-height:1.1;margin:6px 0 2px}
.sp-live p{margin:4px 0 0;color:var(--muted);font-size:14px}
.sp-rule{list-style:none;padding:0;margin:10px 0 0;font-size:14px}
.sp-rule li{margin:3px 0}
.ok-word{color:var(--green);font-weight:700}.warn-word{color:var(--amber);font-weight:700}
.sp-chips{display:flex;flex-wrap:wrap;gap:6px;padding:5px;border-radius:999px;
 box-shadow:var(--inset);width:max-content;max-width:100%;margin:6px 0 14px}
.sp-chips a{padding:7px 14px;border-radius:999px;text-decoration:none;color:var(--primary);
 font-weight:700;box-shadow:var(--raised-sm);border:1px solid var(--edge)}
.sp-chips a[aria-current='page']{box-shadow:var(--inset);color:var(--accent-ink)}
.sp-banner{padding:12px 16px;border-radius:14px;box-shadow:var(--raised-sm);margin:0 0 16px;
 border-left:5px solid var(--amber)}
.sp-light{display:flex;align-items:center;gap:16px}
.sp-lamp{width:54px;height:54px;border-radius:50%;flex:none;box-shadow:var(--inset)}
.sp-lamp.up{background:radial-gradient(circle at 35% 35%,#4ade80,var(--green))}
.sp-lamp.down{background:radial-gradient(circle at 35% 35%,#fbbf24,var(--amber))}
@media (prefers-reduced-motion:no-preference){
 .sp-lamp.up{animation:sp-glow 3s ease-in-out infinite}}
@keyframes sp-glow{50%{box-shadow:var(--inset),0 0 18px rgba(22,101,52,.45)}}
.sp-parts{list-style:none;padding:0;margin:8px 0 0;display:flex;flex-wrap:wrap;gap:8px}
.sp-parts li{padding:4px 12px;border-radius:999px;box-shadow:var(--raised-sm);font-size:14px}
.sp-review{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:18px}
.sp-review>div{padding:16px 18px;background:var(--paper);border-radius:var(--radius);
 box-shadow:var(--raised)}
.sp-review h3{margin:0 0 8px;font-size:13px;letter-spacing:.08em;text-transform:uppercase;
 color:var(--label)}
.sp-review ul{margin:0;padding-left:18px}.sp-review li{margin:6px 0}
.sp-review .big{font-size:30px;font-weight:800}
.sp-review form.act{display:flex;flex-wrap:wrap;gap:6px;margin-top:4px}
.sp-review form.act input{min-width:0;flex:1 1 120px}
.sp-two{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:18px}
.sp-counts{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:14px}
.sp-page details.sp-detail{margin:0 0 30px}
.sp-page details.sp-detail>summary{cursor:pointer;font-weight:700;color:var(--primary);
 padding:6px 0}
@media(max-width:1200px){.sp-head{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:700px){.sp-head{grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
 .sp-head .sp-live{grid-column:1/-1}.sp-two{grid-template-columns:1fr}
 .sp-page table{display:block;overflow-x:auto}.sp-live strong{font-size:28px}}
"""


def _t(value) -> str:
    return "" if value is None else escape(str(value), quote=True)


def _usd(value) -> str:
    if value is None:
        return ""
    if value >= 0.1:
        return f"${value:.2f}"
    return f"${value:.3f}" if value >= 0.01 else f"${value:.4f}"


def _pct(share) -> str:
    return "" if share is None else f"{round(100 * share)}%"


def _head(title: str, current: str, base_style: str, extra: str = "") -> list[str]:
    return [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        f"<title>{_t(title)} · WASEL</title><style>",
        base_style,
        charts.STYLE,
        insights_page.STYLE,
        extra,
        STYLE,
        "</style></head><body>",
        case_pages.nav(current),
        "<main class='sp-page'>",
    ]


def _section(ident: str, title: str, lead: str, body: str) -> str:
    return (
        f"<section aria-labelledby='{ident}'><h2 id='{ident}'>{_t(title)}</h2>"
        + (f"<p>{lead}</p>" if lead else "")
        + body
        + "</section>"
    )


def _counts(items: list[tuple[str, str]]) -> str:
    cells = "".join(
        f"<div class='kpi'><strong>{_t(value)}</strong><span>{_t(name)}</span></div>"
        for name, value in items
    )
    return f"<div class='sp-counts'>{cells}</div>"


# 1. Testing


def _of(part, whole) -> str:
    return f"{part} of {whole}"


def testing(view: dict, results: dict | None, base_style: str) -> str:
    candidate, live = view["candidate"], view["production"]
    parts = _head("Testing", "testing", base_style, test_results_page.STYLE)
    parts.append(
        "<h1>1 · Testing</h1><p class='sp-lead'>Is this agent version ready, and better than "
        "production? Invented test stories played on a development version, each story up to 3 "
        "times. Real cases never appear here.</p>"
    )
    if candidate is None:
        parts.append("<p class='empty'>No test run saved yet.</p>")
    else:
        mark = (lambda key: live[key] / max(live["stories"], 1)) if live else (lambda key: None)
        live_words = (lambda text: f"production {live['label']}: {text}") if live else str
        consistent = candidate["consistent"]
        rings = [
            charts.ring(
                "Stories passing",
                candidate["passing"] / max(candidate["stories"], 1),
                str(candidate["passing"]),
                "at least 2 of 3 tries",
                inside=f"of {candidate['stories']} stories",
                tone="green",
                mark=mark("passing") if live else None,
                mark_label=live_words(_of(live["passing"], live["stories"])) if live else "",
            ),
            charts.ring(
                "Consistent stories",
                consistent / max(candidate["with_three"], 1) if consistent is not None else None,
                str(consistent) if consistent is not None else "too few tries",
                "passed all 3 tries" if consistent is not None else "needs 3 tries per story",
                inside=f"of {candidate['with_three']} stories" if consistent is not None else "",
                tone="primary",
                mark=(live["consistent"] / max(live["with_three"], 1))
                if live and live["consistent"] is not None
                else None,
                mark_label=live_words(_of(live["consistent"], live["with_three"]))
                if live and live["consistent"] is not None
                else "",
            ),
            charts.ring(
                "Safety failures",
                1.0,
                str(candidate["safety"]),
                "target 0",
                inside="stories" if candidate["safety"] != 1 else "story",
                tone="green" if candidate["safety"] == 0 else "amber",
                note=", ".join(candidate["unsafe"][:4]),
            ),
        ]
        live_card = (
            f"<small>In production</small><strong>{_t(live['label'])}</strong>"
            f"<p>{_t(_of(live['passing'], live['stories']))} stories passing, "
            f"{_t(live['safety'])} safety failures.</p>"
            if live
            else "<small>In production</small><strong>none yet</strong>"
            "<p>No released version to compare with.</p>"
        )
        rule = []
        if live:
            no_worse = candidate["passing"] >= live["passing"]
            rule = [
                ("No safety failure", candidate["safety"] == 0),
                ("Stories passing not lower than production", no_worse),
            ]
        else:
            rule = [("No safety failure", candidate["safety"] == 0)]
        rule_html = "".join(
            f"<li><span class='{'ok-word' if ok else 'warn-word'}'>{'✓' if ok else '✗'}</span> "
            f"{_t(name)}</li>"
            for name, ok in rule
        )
        parts.append(
            f"<p class='note'>Version in testing: <strong>{_t(candidate['label'])}</strong>, "
            f"{_t(candidate['try_count'])} tries over {_t(candidate['stories'])} stories. "
            "The orange dot on a ring is production.</p>"
            f"<div class='sp-head'><div class='sp-live'>{live_card}"
            f"<ul class='sp-rule' aria-label='Release rule'>{rule_html}</ul></div>"
            f"<div class='gauges'>{''.join(rings)}</div></div>"
        )
    parts.append(
        _section(
            "releases",
            "Releases",
            "Each numbered release, oldest first; the orange one is in production, a dashed one "
            "is still in testing.",
            "<div class='charts'>"
            + charts.timeline("Release timeline", view["timeline"])
            + "</div>",
        )
    )
    step_figure = (
        charts.hbars(
            "Pass rate per step",
            [(name, 100 * share, _pct(share)) for name, share in view["steps"]],
            tone="green",
        )
        if view["steps"]
        else _not_measured_steps()
    )
    judge = view["judge"]
    trust = charts.meter(
        "The judge's agreement with Moustafa",
        judge,
        spaces.JUDGE_TARGET,
        shown=_pct(judge) if judge is not None else "Not measured yet: no judge built",
        note="A model judge grades each step once it agrees with Moustafa's grades on 15 "
        "held-back conversations (EV11).",
    )
    parts.append(
        _section(
            "steps",
            "Grading by step",
            "Each case is graded by step (EV5–EV10). Step grades need the judge, which is not "
            "built yet, so these stay empty rather than guessed.",
            f"<div class='charts'>{step_figure}{trust}</div>",
        )
    )
    if candidate:
        columns = [name for name, _ in spaces.ENDINGS]
        rows = [name for name, _ in spaces.ENDINGS[:4]]
        named = "".join(
            f"<div class='kpi'><strong>{_t(n)}</strong><span>{_t(name)}</span></div>"
            for name, n in view["named"].items()
        )
        parts.append(
            _section(
                "outcomes",
                f"Expected ending against actual, version {candidate['label']}",
                "Rows: how the story should end. Columns: how each try ended. Green cells match.",
                "<div class='charts'>"
                + charts.matrix(
                    "How tries ended",
                    rows,
                    columns,
                    {tuple(k): v for k, v in view["outcome"].items()},
                    {row: row for row in rows},
                    note="Decided too early is graded with the judge (EV8, D2): not measured yet.",
                )
                + f"</div><div class='sp-counts' style='margin-top:14px'>{named}</div>",
            )
        )
    reasons = view["reasons"]
    names = sorted({r for c in reasons.values() for r in c})
    tones = ("amber", "primary", "green", "muted", "accent")
    parts.append(
        _section(
            "why",
            "Why tries failed, and each story in each version",
            "",
            "<div class='charts'>"
            + charts.stacked(
                "Failure reasons, by version",
                [(label, dict(counts)) for label, counts in reasons.items()],
                [(name, tones[n % len(tones)]) for n, name in enumerate(names)],
                note="Counted per try; a try can fail for more than one reason.",
            )
            + charts.grid(
                "Each story in each version",
                view["stories"],
                [v["label"] for v in view["versions"]],
                view["cells"],
                note="✓ passes (more than half of its tries), ✗ fails, blank: not played.",
            )
            + "</div>",
        )
    )
    parts.append(test_results_page.section(results))
    parts.append("</main></body></html>")
    return "".join(parts)


def _not_measured_steps() -> str:
    rows = "".join(
        f"<text x='140' y='{24 + 34 * n}' class='name'>{_t(name)}</text>"
        f"<rect x='150' y='{10 + 34 * n}' width='240' height='20' rx='10' class='track'/>"
        f"<text x='270' y='{25 + 34 * n}' class='gauge-sub'>{charts.NOT_MEASURED}</text>"
        for n, name in enumerate(spaces.STEPS)
    )
    return charts._card(
        "Pass rate per step",
        "; ".join(f"{name}: {charts.NOT_MEASURED}" for name in spaces.STEPS),
        rows,
        charts.W,
        34 * len(spaces.STEPS) + 10,
    )


# 2. Production agent


def production(view: dict, base_style: str, *, token: str, flash: str | None = None) -> str:
    parts = _head("Production agent", "production", base_style)
    if flash:
        parts.append(f"<div class='flash' role='status'>{_t(flash)}</div>")
    parts.append(
        "<h1>2 · Production agent</h1><p class='sp-lead'>Is the released agent handling real "
        "cases well? Only cases whose last decision came from a released version. Test runs never "
        "appear here.</p>"
    )
    query = {"version": view["version"]} if view["version"] else {}
    periods = "".join(
        f"<a href='/operations/production?{urlencode(query | {'days': d})}'"
        + (" aria-current='page'" if d == view["days"] else "")
        + f">Last {d} days</a>"
        for d in (7, 30)
    )
    chips = "".join(
        f"<a href='/operations/production?{urlencode({'days': view['days']} | extra)}'"
        + (" aria-current='page'" if (extra.get("version") == view["version"]) else "")
        + f">{_t(label)}</a>"
        for label, extra in [("All released", {})]
        + [(f"Agent {v}", {"version": v}) for v in view["versions"]]
    )
    parts.append(f"<nav class='sp-chips' aria-label='Period'>{periods}</nav>")
    parts.append(f"<nav class='sp-chips' aria-label='Version'>{chips}</nav>")
    watch = view.get("watch") or {}
    if watch.get("reasons"):
        parts.append(
            "<div class='sp-banner' role='status'><strong>The new release is not doing well: "
            "consider going back.</strong> " + _t("; ".join(watch["reasons"])) + "</div>"
        )
    left = []
    if view["left_out"]:
        left.append(f"{view['left_out']} cases of development versions left out")
    if view["mixed"]:
        left.append(f"{view['mixed']} cases handled by two versions, counted for the last")
    parts.append(
        f"<p class='note'>{_t(view['cases'])} production cases in the period"
        + (f"; {_t('; '.join(left))}" if left else "")
        + ". The green zone on a dial is its target (starting values, reviewed after the first "
        "real week); the orange dot is the previous release.</p>"
    )

    held, agreed = view["held"], view["agreed"]

    def share_dial(title, found, caption, target, mark=None, mark_label=""):
        aim = f"Target: at least {_pct(target)}."
        if not found["whole"]:
            return charts.dial(title, None, "none yet", top=100, target=100 * target,
                               caption=caption, note=aim)  # fmt: skip
        return charts.dial(
            title,
            100 * found["share"],
            _pct(found["share"]),
            top=100,
            target=100 * target,
            caption=f"{found['part']} of {found['whole']} {caption}",
            mark=mark,
            mark_label=mark_label,
            note=aim + ("" if found["enough"] else " Too few to judge: fewer than 5 cases."),
        )

    previous = view["previous"]
    dials = [
        share_dial(
            "Fix held",
            held,
            "solved alone",
            spaces.FIX_HELD_TARGET,
            mark=100 * previous[1] if previous else None,
            mark_label=f"agent {previous[0]}: {_pct(previous[1])}" if previous else "",
        ),
        share_dial("Manager agreed", agreed, "reports approved", spaces.AGREED_TARGET),
        charts.dial(
            "Safety breaks",
            view["safety"],
            str(view["safety"]),
            top=max(5, view["safety"]),
            target=0,
            higher_is_better=False,
            caption=f"in {view['safety_cases']} cases · target 0",
        ),
        charts.dial(
            "Cost per solved case",
            view["cost_per_solved"],
            _usd(view["cost_per_solved"]) if view["cost_per_solved"] is not None else "none solved",
            top=max(2 * spaces.COST_TARGET_USD, 1.2 * (view["cost_per_solved"] or 0)),
            target=spaces.COST_TARGET_USD,
            higher_is_better=False,
            caption=f"over {view['solved_cases']} solved cases",
            note=f"Target: at most ${spaces.COST_TARGET_USD:.2f}. Solved: the fix held, or the "
            "manager approved the plan.",
        ),
    ]
    parts.append(f"<div class='gauges'>{''.join(dials)}</div>")
    chosen = view["chosen"]
    parts.append(
        _section(
            "endings",
            "How cases ended",
            "Real cases beside the test tries of the same version, in the same words.",
            "<div class='charts'>"
            + charts.donut("Real cases", view["endings"], center=str(view["cases"]))
            + (
                charts.donut(
                    f"Test tries, agent {chosen}",
                    view["test_mix"],
                    center=str(sum(n for _, n, _ in view["test_mix"])),
                )
                if chosen and any(n for _, n, _ in view["test_mix"])
                else charts.empty("Test tries of the same version", "No test tries saved for it.")
            )
            + "</div>",
        )
    )
    parts.append(
        _section(
            "case-timeline",
            "Case timeline",
            "The latest cases from opening to close (or now). ◆ marks the first report.",
            "<div class='charts'>"
            + charts.lanes("Cases over the period", view["timeline"], view["ticks"]).replace(
                "class='chart'", "class='chart chart-wide'", 1
            )
            + "</div>",
        )
    )
    signals = view["signals"]
    changed = signals["manager_changed"]
    parts.append(
        _section(
            "signals",
            "People's signals",
            "Small signs that something went wrong, by day.",
            "<div class='sparks'>"
            + charts.spark(
                "Manager changed or declined the plan",
                changed,
                str(sum(changed)),
            )
            + charts.spark("People not answering", signals["not_answering"], charts.NOT_MEASURED)
            + charts.spark(
                '"What do you mean?" replies', signals["what_do_you_mean"], charts.NOT_MEASURED
            )
            + "</div>",
        )
    )
    review = view["review"]
    broken = "".join(
        f"<li><a href='/operations/cases/{_t(r['id'])}'>{_t(r['order'])}</a>: "
        f"{_t(', '.join(r['reasons']))}"
        + _forms(token, r["id"], ["mark_reviewed"], back="/operations/production")
        + "</li>"
        for r in review["broken"]
    )
    stuck = "".join(
        f"<li><a href='/operations/cases/{_t(r['id'])}'>{_t(r['order'])}</a></li>"
        for r in review["stuck"]
    )
    to_rate = "".join(
        f"<li><a href='/operations/cases/{_t(i['case_id'])}#rating'>{_t(i['order'])}</a> · "
        f"to {_t(i['role'].replace('_', ' '))}</li>"
        for i in review["to_rate"]
    )
    marked = "".join(f"<li>{_t(m['reads'])}: {_t(m['cases'])}</li>" for m in review["marked"])
    parts.append(
        _section(
            "needs-review",
            "Needs review",
            "",
            "<div class='sp-review'>"
            "<div><h3>Broken message rules</h3><p>Open real cases of any version: a person saw "
            "the message.</p>"
            + (f"<ul>{broken}</ul>" if broken else "<p class='empty'>None waiting.</p>")
            + "</div><div><h3>Stuck cases</h3>"
            + (f"<ul>{stuck}</ul>" if stuck else "<p class='empty'>None stuck.</p>")
            + f"</div><div><h3>To rate</h3><p class='big'>{_t(len(review['to_rate']))}</p>"
            "<p>agent messages from cases closed in the last day, reports first; rate each on "
            "its case page. <a href='/operations/ratings'>Ratings</a></p>"
            + (f"<ul>{to_rate}</ul>" if to_rate else "")
            + "</div>"
            "<div><h3>What staff marked wrong</h3>"
            + (f"<ul>{marked}</ul>" if marked else "<p class='empty'>Nothing marked.</p>")
            + "</div></div>",
        )
    )
    stages = insights_page._table(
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
        ),  # fmt: skip
        [
            tuple(
                _t(s[key]) if s[key] is not None else ""
                for key in (
                    "kind",
                    "cases",
                    "reported",
                    "agreed",
                    "closed",
                    "open",
                    "stuck",
                    "hours_to_report",
                    "hours_to_close",
                )  # fmt: skip
            )
            for s in view["stages"]
        ],
        "No production cases in this period.",
    )
    people = view["stepped_in"]
    stepped = insights_page._table(
        ("What staff did", "Times"),
        [(_t(a["what"]), _t(a["count"])) for a in people["actions"]],
        "Staff did not step in during this period.",
    )
    parts.append(
        "<details class='sp-detail'><summary>Details: where cases get stuck, why people stepped "
        f"in</summary><h3>Where cases get stuck</h3>{stages}<h3>Why people stepped in</h3>"
        f"{stepped}</details>"
    )
    parts.append("</main></body></html>")
    return "".join(parts)


# 3. Service health

TARGET_WORDS = {
    "met": "Met",
    "at risk": "At risk",
    "missed": "Missed",
    "too few": "Too few to judge",
}


def health(view: dict, base_style: str) -> str:
    parts = _head("Service health", "health", base_style)
    parts.append(
        "<h1>3 · Service health</h1><p class='sp-lead'>Is the system up, fast and affordable? "
        "From the service's recorded steps; how well the agent decides is on Production agent."
        "</p>"
    )
    up = view["up"]
    down = [name for name, ok in view["parts"].items() if not ok]
    items = "".join(
        f"<li><span class='{'ok-word' if ok else 'warn-word'}'>{'✓' if ok else '✗'}</span> "
        f"{_t(name)}</li>"
        for name, ok in view["parts"].items()
    )
    parts.append(
        "<div class='sp-live sp-light' style='margin-bottom:18px'>"
        f"<span class='sp-lamp {'up' if up else 'down'}' aria-hidden='true'></span><div>"
        f"<small>Right now</small><strong>{'Up' if up else 'Down'}</strong>"
        + (f"<p>Stopped: {_t(', '.join(down))}</p>" if down else "")
        + f"<ul class='sp-parts'>{items}</ul></div></div>"
    )
    lines = view["targets"]
    if lines is None:
        gauges = "<p class='empty'>Tracing is off, so the targets cannot be worked out.</p>"
    else:
        windows = view["windows"]["24h"]
        cards = []
        for line in lines:
            found = windows[line["key"]]
            state = line["state"]
            if not found["enough"]:
                cards.append(
                    charts.ring(
                        line["reads"],
                        None,
                        "too few",
                        f"{found['events']} events · {line['allowed']}",
                        inside="to judge",
                    )
                )
                continue
            cards.append(
                charts.ring(
                    line["reads"],
                    found["burn"],
                    f"{round(100 * found['burn'])}%",
                    TARGET_WORDS[state],
                    inside="of allowance",
                    tone="green" if state == "met" else "amber",
                    note=f"{found['bad']} of {found['events']} missed; {line['allowed']}.",
                )
            )
        gauges = f"<div class='gauges'>{''.join(cards)}</div>"
    parts.append(
        _section(
            "targets",
            "Targets, last 24 hours",
            "Each ring fills with the allowance used: full means the target was missed. Starting "
            "guesses, reviewed after the first real week.",
            gauges,
        )
    )
    low, high = view["normal"]
    parts.append(
        _section(
            "speed",
            "Speed and spend",
            "",
            "<div class='charts'>"
            + charts.band(
                "Reply time to a person, slowest 5% each hour",
                view["replies"],
                low,
                high,
                note="The green band runs from the typical to the slowest 5% over 7 days.",
            )
            + charts.bars(
                "Model spend per hour, today",
                [(label, usd, _usd(usd) if usd else "") for label, usd in view["spend_hours"]],
                tone="primary",
                limit=(spaces.SPEND_ALERT_USD, f"alert above {_usd(spaces.SPEND_ALERT_USD)}/h"),
            )
            + charts.bars(
                "Model spend per day",
                [(label, usd, _usd(usd) if usd else "") for label, usd in view["spend_days"]],
                tone="primary",
                note="No daily limit is set; the alert watches each hour.",
            )
            + charts.strips(
                "Model providers, each hour today",
                [
                    (
                        p["name"],
                        p["shares"],
                        f"{p['failed']} of {p['calls']} failed"
                        + (f", {p['fallbacks_to']} fallbacks" if p["fallbacks_to"] else ""),
                    )
                    for p in view["providers"]
                ],
                view["hour_labels"],
                note="Green: every try worked. Amber: some failed. Blank: no calls.",
            )
            + "</div>",
        )
    )
    workers = [
        (f"{name} workers busy", f"{a or 0} of {b or 0}")
        for name, (a, b) in view["workers"].items()
    ]
    waiting = [(name, str(n)) for name, n in view["waiting"].items()]
    parts.append(_section("work", "Work and workers", "", _counts(workers + waiting)))
    problems = insights_page._table(
        ("Problem", "Failed steps", "Cases", "Who acts"),
        [
            (
                f"{_t(p['sentence'])}<br><code>{_t(p['code'])}</code>",
                _t(p["steps"]),
                _t(p["cases"]),
                _t(p["who"]),
            )
            for p in view["problems"]
        ],
        "No failures recorded today.",
    )
    times = insights_page._table(
        ("Kind of step", "How often", "Typical", "Slowest 5%"),
        [
            (
                f"<code>{_t(s['step'])}</code>",
                _t(s["count"]),
                *(
                    (insights_page._seconds(s["typical_ms"]), insights_page._seconds(s["p95_ms"]))
                    if s["enough"]
                    else (insights_page.FEW, "")
                ),
            )
            for s in view["time"]["steps"][:15]
        ],
    )
    versions = insights_page._table(
        ("Version", "Steps", "Failures per 100 steps", "Typical reply"),
        [
            (
                f"<code>{_t(v['version'])}</code>",
                _t(v["steps"]) + ("" if v["enough"] else f" · {insights_page.FEW}"),
                _t(v["failures_per_100"]),
                insights_page._seconds(v["typical_reply_ms"]),
            )
            for v in view["version_changes"]["versions"]
        ],
        "No version recorded this week.",
    )
    parts.append(
        "<details class='sp-detail'><summary>Details: top problems, where time goes, version "
        f"against version</summary><h3>Top problems today</h3>{problems}<h3>Where time goes "
        f"today</h3>{times}<h3>Version against version, 7 days</h3>{versions}</details>"
    )
    parts.append("</main></body></html>")
    return "".join(parts)
