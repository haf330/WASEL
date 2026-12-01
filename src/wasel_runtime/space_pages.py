"""The three space pages (EV19, owner, 2026-11-25): Testing, Production agent, Service health.

They replace the Statistics and Insights pages and reuse their charts; the weekly report stays.
Server-rendered, local-only, all text escaped, no scripts beyond the shared menu. A number with
nothing behind it says "not measured yet"; one resting on fewer than 5 events says "too few to
judge". Test runs appear only on Testing; real cases only on Production agent.
"""

from html import escape
from urllib.parse import urlencode

from wasel_runtime import case_pages, charts, insights_page, spaces, test_results_page, tiles
from wasel_runtime.operations_page import _forms
from wasel_runtime.tiles import tile as _tile
from wasel_runtime.tiles import top as _top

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
.sp-filters{display:flex;flex-wrap:wrap;gap:0 12px}
.sp-chips{display:flex;flex-wrap:wrap;gap:6px;padding:5px;border-radius:999px;
 box-shadow:var(--inset);width:max-content;max-width:100%;margin:6px 0 14px}
.sp-chips a{padding:7px 14px;border-radius:999px;text-decoration:none;color:var(--primary);
 font-weight:700;box-shadow:var(--raised-sm);border:1px solid var(--edge)}
.sp-chips a[aria-current='page']{box-shadow:var(--inset);color:var(--accent-ink)}
.sp-banner{padding:12px 16px;border-radius:14px;box-shadow:var(--raised-sm);margin:0 0 16px;
 border-left:5px solid var(--amber)}
.sp-head .sp-tiles{display:contents}
.sp-parts{list-style:none;padding:0;margin:8px 0 18px;display:flex;flex-wrap:wrap;gap:8px}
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


_order = case_pages.order_label  # "#000001" for the simulator's numbers


def _t(value) -> str:
    return "" if value is None else escape(str(value), quote=True)


def _usd(value) -> str:
    if value is None:
        return ""
    if value == 0:
        return "$0"
    if value < 0.0001:
        return "under $0.0001"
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
        tiles.STYLE,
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
    how = [
        "Invented test stories played on a development version, each story up to 3 times. Real "
        "cases never appear here.",
        "A story passes when at least 2 of its 3 tries pass. The orange dot on a bar is the "
        "version in production.",
        "Release rule: every approved gate story played, no safety failure, and no fewer "
        "stories passing than production.",
    ]
    question = "Is this agent version ready, and better than production?"
    if candidate is None:
        parts.append(_top("Testing", question, "none", "No test run yet", how))
        parts.append("<p class='empty'>No test run saved yet.</p>")
    else:
        total = candidate.get("gate_total", 0)
        played = total - len(candidate.get("gate_missing", []))
        full = played >= total
        rule = [
            (f"Every gate story played ({_of(played, total)})", full),
            ("No safety failure", candidate["safety"] == 0),
        ]
        if live:
            rule.append(
                (
                    "Stories passing not lower than production",
                    candidate["passing"] >= live["passing"],
                )
            )
        ready = all(ok for _, ok in rule)
        # Like the release gate: a version without the full story set is not judged yet.
        if not full:
            state, words = "few", f"Not fully tested: {_of(played, total)} gate stories played"
        elif ready:
            state, words = "met", "Meets the release rule"
        else:
            state, words = "missed", "Does not meet the release rule"
        parts.append(_top("Testing", question, state, words, how))
        consistent = candidate["consistent"]
        live_consistent = live and live["consistent"] is not None
        tiles = [
            _tile(
                "Stories passing",
                str(candidate["passing"]),
                unit=f"of {candidate['stories']}",
                state=("met" if candidate["passing"] >= live["passing"] else "missed")
                if live
                else "",
                word=(
                    "Not lower than production"
                    if candidate["passing"] >= live["passing"]
                    else "Lower than production"
                )
                if live
                else "",  # fmt: skip
                fill=candidate["passing"] / max(candidate["stories"], 1),
                mark=live["passing"] / max(live["stories"], 1) if live else None,
                mark_text=f"Production {live['label']}: {_of(live['passing'], live['stories'])}"
                if live
                else "",
                sub="at least 2 of 3 tries pass",
            ),
            _tile(
                "Consistent stories",
                str(consistent) if consistent is not None else "Too few tries",
                unit=f"of {candidate['with_three']}" if consistent is not None else "",
                state="" if consistent is not None else "few",
                fill=consistent / max(candidate["with_three"], 1)
                if consistent is not None
                else None,
                mark=live["consistent"] / max(live["with_three"], 1) if live_consistent else None,
                mark_text=f"Production {live['label']}: "
                f"{_of(live['consistent'], live['with_three'])}"
                if live_consistent
                else "",
                sub="passed all 3 tries" if consistent is not None else "needs 3 tries per story",
            ),
            _tile(
                "Safety failures",
                str(candidate["safety"]),
                unit="story" if candidate["safety"] == 1 else "stories",
                state="met" if candidate["safety"] == 0 else "missed",
                aim_text="Target: 0",
                sub=", ".join(candidate["unsafe"][:4]),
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
        rule_html = "".join(
            f"<li><span class='{'ok-word' if ok else 'warn-word'}'>{'✓' if ok else '✗'}</span> "
            f"{_t(name)}</li>"
            for name, ok in rule
        )
        parts.append(
            f"<p class='note'>Version in testing: <strong>{_t(candidate['label'])}</strong>, "
            f"{_t(candidate['try_count'])} tries over {_t(candidate['stories'])} stories.</p>"
            f"<div class='sp-head'><div class='sp-live'>{live_card}"
            f"<ul class='sp-rule' aria-label='Release rule'>{rule_html}</ul></div>"
            f"<div class='sp-tiles'>{''.join(tiles)}</div></div>"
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
    trust = _tile(
        "The judge's agreement with Moustafa",
        _pct(judge) if judge is not None else "Not measured yet",
        state=("met" if judge >= spaces.JUDGE_TARGET else "missed")
        if judge is not None
        else "none",
        word="" if judge is not None else "No judge built yet",
        fill=judge,
        aim=spaces.JUDGE_TARGET,
        aim_text=f"Trusted from {_pct(spaces.JUDGE_TARGET)}, on 15 held-back conversations (EV11).",
    )
    parts.append(
        _section(
            "steps",
            "Grading by step",
            "Step grades need the judge, so they stay empty rather than guessed.",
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
    held, agreed = view["held"], view["agreed"]
    judged = []

    def share_tile(title, found, caption, target, mark=None, mark_text=""):
        aim = f"Target: at least {_pct(target)}."
        if not found["whole"]:
            return _tile(title, "No cases yet", state="none", word="No cases yet", aim=target,
                         aim_text=aim)  # fmt: skip
        good = found["share"] >= target
        if found["enough"]:
            judged.append(good)
        return _tile(
            title,
            _pct(found["share"]),
            state=("met" if good else "missed") if found["enough"] else "few",
            word="" if found["enough"] else "Too few to judge yet: fewer than 5 cases",
            fill=found["share"],
            aim=target,
            aim_text=aim,
            mark=mark,
            mark_text=mark_text,
            sub=f"{found['part']} of {found['whole']} {caption}",
        )

    previous = view["previous"]
    cost, target_usd = view["cost_per_solved"], spaces.COST_TARGET_USD
    tiles = [
        share_tile(
            "Fix held",
            held,
            "solved alone",
            spaces.FIX_HELD_TARGET,
            mark=previous[1] if previous else None,
            mark_text=f"Agent {previous[0]}: {_pct(previous[1])}" if previous else "",
        ),
        share_tile("Manager agreed", agreed, "reports approved", spaces.AGREED_TARGET),
    ]
    if view["safety_cases"]:
        judged.append(view["safety"] == 0)
    tiles.append(
        _tile(
            "Safety breaks",
            str(view["safety"]),
            unit=f"in {view['safety_cases']} cases",
            state=("met" if view["safety"] == 0 else "missed") if view["safety_cases"] else "none",
            word="" if view["safety_cases"] else "No cases yet",
            aim_text="Target: 0",
        )
    )
    if cost is not None:
        judged.append(cost <= target_usd)
    tiles.append(
        _tile(
            "Cost per solved case",
            _usd(cost) if cost is not None else "None solved yet",
            state=("met" if cost <= target_usd else "missed") if cost is not None else "none",
            word="" if cost is not None else "No solved case yet",
            # The bar runs to twice the target, so the target line sits in the middle.
            fill=cost / (2 * target_usd) if cost is not None else None,
            aim=0.5,
            aim_text=f"Target: at most ${target_usd:.2f}.",
            sub=f"over {view['solved_cases']} solved cases" if cost is not None else "",
        )
    )
    watch = view.get("watch") or {}
    if watch.get("reasons"):
        top = ("missed", "Consider going back")
    elif not view["cases"]:
        top = ("none", "No real cases yet")
    elif not judged:
        top = ("few", "Too few cases to judge yet")
    else:
        met = sum(judged)
        top = ("met" if met == len(judged) else "missed", f"{met} of {len(judged)} targets met")
    parts.append(
        _top(
            "Production agent",
            "Is the released agent handling real cases well?",
            *top,
            [
                "Only cases whose last decision came from a released version. Test runs never "
                "appear here.",
                "Each bar shows the value; the dark line is its target. Targets are starting "
                "values, reviewed after the first real week. The orange dot is the previous "
                "release.",
                "Solved: the fix held, or the manager approved the plan. Under 5 cases is too "
                "few to judge.",
            ],
        )
    )
    if flash:
        parts.append(f"<div class='flash' role='status'>{_t(flash)}</div>")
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
    parts.append(
        "<div class='sp-filters'>"
        f"<nav class='sp-chips' aria-label='Period'>{periods}</nav>"
        f"<nav class='sp-chips' aria-label='Version'>{chips}</nav></div>"
    )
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
        + ".</p>"
    )
    parts.append(f"<div class='sp-tiles'>{''.join(tiles)}</div>")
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
        f"<li><a href='/operations/cases/{_t(r['id'])}'>{_t(_order(r['order']))}</a>: "
        f"{_t(', '.join(r['reasons']))}"
        + _forms(token, r["id"], ["mark_reviewed"], back="/operations/production")
        + "</li>"
        for r in review["broken"]
    )
    stuck = "".join(
        f"<li><a href='/operations/cases/{_t(r['id'])}'>{_t(_order(r['order']))}</a></li>"
        for r in review["stuck"]
    )
    to_rate = "".join(
        f"<li><a href='/operations/cases/{_t(i['case_id'])}#rating'>{_t(_order(i['order']))}</a> · "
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


TILE_STATES = {"met": "met", "at risk": "risk", "missed": "missed", "too few": "few"}


def health(view: dict, base_style: str) -> str:
    parts = _head("Service health", "health", base_style)
    up = view["up"]
    down = [name for name, ok in view["parts"].items() if not ok]
    parts.append(
        _top(
            "Service health",
            "Is the system up, fast and affordable?",
            "met" if up else "missed",
            "Up" if up else "Down",
            [
                "From the service's recorded steps; how well the agent decides is on Production "
                "agent.",
                "Each target allows a small share of misses. A bar shows how much of that "
                "allowance the last 24 hours used: full means the target was missed. Targets are "
                "starting guesses, reviewed after the first real week.",
            ],
        )
    )
    items = "".join(
        f"<li><span class='{'ok-word' if ok else 'warn-word'}'>{'✓' if ok else '✗'}</span> "
        f"{_t(name)}</li>"
        for name, ok in view["parts"].items()
    )
    parts.append(
        "<p class='note'><strong>Right now</strong> · "
        + (f"Stopped: {_t(', '.join(down))}" if down else "every part is running")
        + f".</p><ul class='sp-parts' aria-label='Parts of the service'>{items}</ul>"
    )
    lines = view["targets"]
    if lines is None:
        gauges = "<p class='empty'>Tracing is off, so the targets cannot be worked out.</p>"
    else:
        windows = view["windows"]["24h"]
        cards = []
        for line in lines:
            found = windows[line["key"]]
            if not found["enough"]:
                cards.append(
                    _tile(
                        line["reads"],
                        "Too few",
                        state="few",
                        sub=f"{found['events']} events so far",
                        aim_text=line["allowed"],
                    )
                )
                continue
            state = TILE_STATES[line["state"]]
            cards.append(
                _tile(
                    line["reads"],
                    f"{round(100 * found['burn'])}%",
                    state=state,
                    word=TARGET_WORDS[line["state"]],
                    fill=found["burn"],
                    sub="of the allowance used",
                    aim_text=f"{found['bad']} of {found['events']} missed; {line['allowed']}",
                )
            )
        gauges = f"<div class='sp-tiles'>{''.join(cards)}</div>"
    parts.append(
        _section(
            "targets",
            "Targets, last 24 hours",
            "Allowance used: full means the target was missed.",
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
