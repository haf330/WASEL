"""The pages by question (EV19, owner, 2026-11-25; renamed by the operations monitoring plan,
2026-12-03): Outcomes, Agent quality, Service health, Testing and releases.

They replace the Statistics and Insights pages and reuse their charts; the weekly report stays.
Server-rendered, local-only, all text escaped, no scripts beyond the shared menu. A number with
nothing behind it says "not measured yet"; one resting on fewer than 5 events says "too few to
judge". Test runs appear only on Testing and releases; real cases only on Outcomes and Agent
quality. Every page has the shared layout: question and answer pill, a headline row of at most
four numbers (`tiles.stat`), trend charts with target lines and release markers, sorted
breakdowns, and the cases behind the numbers. Definitions come from `metrics.py`.
"""

from datetime import date
from html import escape
from urllib.parse import urlencode

from wasel_runtime import (
    case_pages,
    charts,
    insights_page,
    metrics,
    ratings_page,
    spaces,
    test_results_page,
    tiles,
)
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
.sp-cap{padding:10px 14px;border-radius:12px;box-shadow:var(--inset);
 border-left:4px solid var(--amber)}
.wr-list li{margin:6px 0}
.sp-two{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:18px}
.sp-counts{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:14px}
.sp-page details.sp-detail{margin:0 0 30px}
.sp-page details.sp-detail>summary{cursor:pointer;font-weight:700;color:var(--primary);
 padding:6px 0}
.sp-sim{margin:0 0 12px;padding:8px 14px;border-radius:12px;box-shadow:var(--inset);
 font-size:14px;color:var(--muted);max-width:78ch}
.sp-sim strong{color:var(--ink)}
.sp-chips.sp-wrap{width:auto;border-radius:18px}
section:has(.sp-more:not([open])) tr.later{display:none}
.sp-more>summary{cursor:pointer;color:var(--primary);font-weight:700;margin:.6rem 0}
.sp-more[open]>summary{font-size:0}
.sp-more[open]>summary::after{content:'Show fewer';font-size:.9rem}
.sp-page section>h2 .mx-help,.sp-page section>p .mx-help{margin-left:6px}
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
        tiles.HEADLINE_STYLE,
        metrics.HELP_STYLE,
        extra,
        STYLE,
        "</style></head><body>",
        case_pages.nav(current),
        "<main class='sp-page'>",
    ]


def _section(ident: str, title: str, lead: str, body: str, *, help: str = "") -> str:
    return (
        f"<section aria-labelledby='{ident}'><h2 id='{ident}'>{_t(title)}"
        + (metrics.help_html(help) if help else "")
        + "</h2>"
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


def _gate_word(release: dict) -> str:
    if release.get("new_baseline"):
        return f"{release['tag']} released as the owner's new baseline"
    return f"{release['tag']} passed its gate"


def _release_cards(view: dict) -> tuple[str, str]:
    """The live release's gate scores against the one before, with a point per release."""
    found = view["releases"]
    live, before = found[-1], (found[-2] if len(found) > 1 else None)
    href = f"https://github.com/haf330/WASEL/releases/tag/{live['tag']}"
    code = live["code"] / live["plays"]
    code_metric, judge_metric = metrics.get("release_code"), metrics.get("release_judge")
    code_card = tiles.stat(
        code_metric.name,
        f"{live['code']}",
        unit=f"of {live['plays']} plays",
        help_html=_help("release_code"),
        href=href,
        link_text=f"open {live['tag']} on GitHub",
        state="met" if live["safety"] == 0 and code >= code_metric.aim else "missed",
        word=_gate_word(live),
        target=code_metric.target,
        versus=tiles.compare(code, before["code"] / before["plays"], "the release before")
        if before
        else "",
        sparkline=[r["code"] / r["plays"] for r in found],
        fill=code,
        aim=code_metric.aim,
        sub=f"{metrics.pct(code)} · both code and judge: {live['both']} of {live['plays']}",
    )
    judge_card = tiles.stat(
        judge_metric.name,
        metrics.pct(live["judge"]),
        help_html=_help("release_judge"),
        href=href,
        link_text=f"open {live['tag']} on GitHub",
        state="met" if live["judge"] >= judge_metric.aim else "missed",
        word=_gate_word(live),
        target=judge_metric.target,
        versus=tiles.compare(live["judge"], before["judge"], "the release before")
        if before
        else "",
        sparkline=[r["judge"] for r in found],
        fill=live["judge"],
        aim=judge_metric.aim,
        sub=f"raw {metrics.pct(live['raw'])} + {live['correction']} points correction",
    )
    return code_card, judge_card


def testing(view: dict, results: dict | None, base_style: str) -> str:
    candidate, live = view["candidate"], view["production"]
    parts = _head("Testing and releases", "testing", base_style, test_results_page.STYLE)
    how = [
        "Test stories: invented stories played on a development version, each up to 3 times; a "
        "story passes when at least 2 of its 3 tries pass. Real cases never appear here.",
        "Release gate: each release plays the 10 sealed stories 3 times (or re-grades saved "
        "plays) with code checks and the 3-pass judge. Its scores are copied from each GitHub "
        "Release.",
        "Release rule for a test version: every approved gate story played, no safety failure, "
        "and no fewer stories passing than production. ? explains each number.",
    ]
    question = "Is this version ready, and did the last release hold?"
    code_card, judge_card = _release_cards(view)
    if candidate is None:
        parts.append(_top("Testing and releases", question, "none", "No test run yet", how))
        parts.append(
            "<p class='sp-sim' role='note'><strong>Invented test stories.</strong> No test run "
            "saved here yet.</p>"
        )
        parts.append(tiles.headline([code_card, judge_card]))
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
        parts.append(_top("Testing and releases", question, state, words, how))
        parts.append(
            "<p class='sp-sim' role='note'><strong>Invented test stories</strong>, played by "
            "the agent; not real traffic.</p>"
        )
        consistent = candidate["consistent"]
        passing = metrics.get("stories_passing")
        stories_card = tiles.stat(
            passing.name,
            str(candidate["passing"]),
            unit=f"of {candidate['stories']}",
            help_html=_help("stories_passing"),
            href="#why",
            link_text="see each story in each version",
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
            target=passing.target,
            versus=f"Production {live['label']}: {_of(live['passing'], live['stories'])}"
            if live
            else "",
            sparkline=[v["passing"] / max(v["stories"], 1) for v in view["versions"]][-7:],
            fill=candidate["passing"] / max(candidate["stories"], 1),
            aim=live["passing"] / max(live["stories"], 1) if live else None,
            sub=(f"{consistent} of {candidate['with_three']} passed all 3 tries"
                 if consistent is not None else "needs 3 tries per story to judge consistency"),
        )  # fmt: skip
        unsafe = metrics.get("test_safety")
        safety_card = tiles.stat(
            unsafe.name,
            str(candidate["safety"]),
            unit="story" if candidate["safety"] == 1 else "stories",
            help_html=_help("test_safety"),
            href="#why",
            link_text="see which stories",
            state="met" if candidate["safety"] == 0 else "missed",
            target=unsafe.target,
            versus=f"Production {live['label']}: {live['safety']}" if live else "",
            sparkline=[v["safety"] for v in view["versions"]][-7:],
            sub=", ".join(candidate["unsafe"][:4]),
        )
        parts.append(tiles.headline([stories_card, safety_card, code_card, judge_card]))
        rule_html = "".join(
            f"<li><span class='{'ok-word' if ok else 'warn-word'}'>{'✓' if ok else '✗'}</span> "
            f"{_t(name)}</li>"
            for name, ok in rule
        )
        parts.append(
            f"<p class='note'>Version in testing: <strong>{_t(candidate['label'])}</strong>, "
            f"{_t(candidate['try_count'])} tries over {_t(candidate['stories'])} stories; in "
            f"production: <strong>{_t(live['label'] if live else 'none yet')}</strong>.</p>"
            f"<ul class='sp-rule sp-parts' aria-label='Release rule'>{rule_html}</ul>"
        )
    found = view["releases"]
    names = [r["tag"].replace("release-", "") for r in found]
    last = found[-1]
    code_bar = last["code"] / last["plays"] - metrics.ALLOWANCE
    judge_bar = last["judge"] - metrics.ALLOWANCE
    parts.append(
        _section(
            "releases",
            "Releases",
            "Each release's gate scores, oldest first. The dashed line is the bar the next "
            "release must reach: no more than 10 points below the last one (EV26), because the "
            "same agent moved about 3 plays between runs.",
            "<div class='charts'>"
            + charts.trend(
                "Release gate: code checks",
                names,
                [("Code", "primary", [r["code"] / r["plays"] for r in found])],
                shown=metrics.pct,
                top=1,
                target=(code_bar, f"next release: at least {metrics.pct(code_bar)}"),
            )
            + charts.trend(
                "Release gate: judge",
                names,
                [
                    ("Judge score", "primary", [r["judge"] for r in found]),
                    ("Raw, before correction", "muted", [r["raw"] for r in found]),
                ],
                shown=metrics.pct,
                top=1,
                target=(judge_bar, f"next release: at least {metrics.pct(judge_bar)}"),
            )
            + charts.timeline("Agent versions released from this app", view["timeline"])
            + "</div>",
        )
    )
    judge = view["judge"]
    measured = judge["measured"]
    parts.append(
        _section(
            "judge",
            "The release judge",
            "Claude Sonnet 5.5 grades each play 3 times with the question sheet; the majority "
            "decides. It is stricter than a person, so its score adds a correction.",
            "<div class='sp-review'><div>"
            f"<h3>Correction +{_t(judge['correction'])} points</h3>"
            + (
                f"<p>Measured at {_t(measured.get('at', judge['tag']))} on "
                f"{_t(measured['plays'])} hand-graded plays: people passed "
                f"{_t(metrics.pct(measured['hand']))}, the judge's "
                f"majority {_t(metrics.pct(measured['judge']))}.</p>"
                if measured
                else "<p>Owner-set; not measured on the current judge.</p>"
            )
            + "<p>Each regrade release measures it again and records it in that release's "
            "<code>release.json</code> on GitHub.</p></div>"
            "<div><h3>Per-play agreement with people</h3><p class='big'>Not measured in the "
            "app</p><p>Target 90% (EV11). The correction above compares pass rates, not each "
            "play; per-play agreement on the 15 hand-graded plays is in the release run's "
            "files, not in this app.</p></div>"
            "<div><h3>Grading by step</h3><p class='big'>Not built</p><p>The judge grades whole "
            "plays; step grades stay empty rather than guessed.</p></div></div>",
            help="judge_correction",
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


# 2. Outcomes (was Production agent) and Agent quality (absorbs Ratings)

OUTCOMES = "/operations/outcomes"
QUALITY = "/operations/quality"


def _help(key: str) -> str:
    return metrics.help_html(key)


def _simulated(view: dict) -> str:
    if not view.get("simulated"):
        return ""
    return (
        "<p class='sp-sim' role='note'><strong>Simulated data.</strong> No real traffic yet: "
        "these cases come from the pretend company (the simulator), not from real orders.</p>"
    )


def _share_card(
    key, found, before, sparks, *, href, sub="", period="", judged=None, title="", early=""
):
    """A headline share against its registry target, with its range under 30 cases. `early`
    (words) says the share cannot be judged yet although it has cases (Fix held while its cases
    are still inside their 7 days)."""
    m = metrics.get(key)
    state = m.judge(found["share"], found["whole"]) if found["whole"] else "none"
    if early and found["whole"]:
        return tiles.stat(
            title or m.name,
            "Too early",
            help_html=_help(key),
            href=href,
            link_text=f"see the {found['whole']} cases",
            state="few",
            word="Too early to tell",
            target=m.target,
            sparkline=sparks,
            sub=early,
        )
    if judged is not None and state in ("met", "missed"):
        judged.append(state == "met")
    if not found["whole"]:
        words = ""
    elif not found["enough"]:
        words = found["range"]
    else:
        words = " · ".join(
            w for w in (f"{found['part']} of {found['whole']}", sub, found["range"]) if w
        )
    versus = ""
    if found["enough"]:
        versus = tiles.compare(
            found["share"], before["share"] if before["enough"] else None, period
        )
    return tiles.stat(
        title or m.name,
        found["shown"],
        help_html=_help(key),
        href=href,
        link_text=f"see the {found['whole']} cases",
        state=state,
        word={"few": "Too few to judge yet", "none": "No cases yet"}.get(state, ""),
        target=m.target,
        versus=versus,
        sparkline=sparks,
        fill=found["share"] if found["enough"] else None,
        aim=m.aim,
        sub=words,
    )


def _filters(view: dict, path: str, *, versions: bool = True) -> str:
    query = {"version": view.get("version")} if view.get("version") else {}
    periods = "".join(
        f"<a href='{path}?{urlencode(query | {'days': d})}'"
        + (" aria-current='page'" if d == view["days"] else "")
        + f">Last {d} days</a>"
        for d in (7, 30)
    )
    chips = ""
    if versions:
        chips = "".join(
            f"<a href='{path}?{urlencode({'days': view['days']} | extra)}'"
            + (" aria-current='page'" if (extra.get("version") == view.get("version")) else "")
            + f">{_t(label)}</a>"
            for label, extra in [("All released", {})]
            + [(f"Agent {v}", {"version": v}) for v in view.get("versions", [])]
        )
        chips = f"<nav class='sp-chips' aria-label='Version'>{chips}</nav>"
    return (
        "<div class='sp-filters'>"
        f"<nav class='sp-chips' aria-label='Period'>{periods}</nav>{chips}</div>"
    )


def _cases_href(view: dict, show: str) -> str:
    query = {"days": view["days"], "show": show}
    if view.get("version"):
        query["version"] = view["version"]
    return f"{OUTCOMES}?{urlencode(query)}#cases"


def production(view: dict, base_style: str, *, token: str = "", flash: str | None = None) -> str:
    parts = _head("Outcomes", "outcomes", base_style)
    numbers, before = view["numbers"], view["before"]
    period = f"previous {view['days']} days"
    judged: list[bool] = []
    sparks = view["spark"]
    handled_card = _share_card(
        "handled_alone",
        numbers["handled"],
        before["handled"],
        [s["handled"]["share"] for s in sparks],
        href=_cases_href(view, "handled"),
        period=period,
        judged=judged,
        title="Handled without staff",
    )
    held_card = _share_card(
        "fix_held",
        numbers["held"],
        before["held"],
        [s["held"]["share"] for s in sparks],
        href=_cases_href(view, "solved"),
        sub=f"{numbers['watching']} still inside their 7 days" if numbers["watching"] else "",
        period=period,
        judged=judged,
        early=_too_early(numbers),
    )
    agreed_card = _share_card(
        "agreed",
        numbers["agreed"],
        before["agreed"],
        [s["agreed"]["share"] for s in sparks],
        href=_cases_href(view, "reported"),
        period=period,
        judged=judged,
    )
    middle, slow = numbers["median_hours"], numbers["slow_hours"]
    # Time to close has no target yet, so it sits under its trend, not in the headline row.
    time_note = (
        f"Over the period: median {metrics.hours(middle)}, slowest 10% {metrics.hours(slow)}"
        + (
            f" ({tiles.compare(middle, before['median_hours'], period, kind='hours')})"
            if before["median_hours"] is not None
            else ""
        )
        + "."
        if middle is not None
        else "No closed case yet."
    )
    cost, cost_metric = numbers["cost_per_solved"], metrics.get("cost_per_solved")
    cost_state = cost_metric.judge(cost, numbers["solved_cases"])
    if cost_state in ("met", "missed"):
        judged.append(cost_state == "met")
    cost_card = tiles.stat(
        cost_metric.name,
        metrics.usd(cost) if cost is not None else "None solved yet",
        help_html=_help("cost_per_solved"),
        href=_cases_href(view, "solved"),
        link_text="see the solved cases",
        state=cost_state,
        word="No solved case yet" if cost is None else "",
        target=cost_metric.target,
        versus=tiles.compare(cost, before["cost_per_solved"], period, kind="usd")
        if cost is not None
        else "",
        sparkline=[s["cost_per_solved"] for s in sparks],
        # The bar runs to twice the target, so the target line sits in the middle.
        fill=cost / (2 * cost_metric.aim) if cost is not None else None,
        aim=0.5,
        sub=f"over {numbers['solved_cases']} solved cases" if cost is not None else "",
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
            "Outcomes",
            "Is WASEL solving cases, fast enough, at a fair cost?",
            *top,
            [
                "Only cases whose last decision came from a released version; test runs are on "
                "Testing and releases. Each number links to its cases; ? explains it.",
                "Each card: the number, a small line of the period in seven parts, its target, "
                "and the change against the period before. Under 5 cases a share is too few to "
                "judge; under 30 it shows its likely range.",
                "Charts: a dashed line is the target, a dotted upright line a release.",
            ],
        )
    )
    if flash:
        parts.append(f"<div class='flash' role='status'>{_t(flash)}</div>")
    parts.append(_filters(view, OUTCOMES))
    if watch.get("reasons"):
        parts.append(
            "<div class='sp-banner' role='status'><strong>The new release is not doing well: "
            "consider going back.</strong> " + _t("; ".join(watch["reasons"])) + "</div>"
        )
    parts.append(_simulated(view))
    left = []
    if view["left_out"]:
        left.append(f"{view['left_out']} cases of development versions left out")
    if view["mixed"]:
        left.append(f"{view['mixed']} cases handled by two versions, counted for the last")
    if left:
        parts.append(f"<p class='note'>{_t('; '.join(left).capitalize())}.</p>")
    parts.append(tiles.headline([handled_card, held_card, agreed_card, cost_card]))
    columns, links = view["flow"]
    parts.append(
        _section(
            "flow",
            "Case flow",
            "Where the period's cases went. Follow the widest band that does not end in Closed.",
            "<div class='charts'>" + charts.flow("Case flow", columns, links) + "</div>",
            help="flow",
        )
    )
    labels, markers = view["labels"], view["markers"]
    parts.append(
        _section(
            "trends",
            "Trends",
            "",
            "<div class='charts'>"
            + charts.trend(
                "Cases opened and closed per day",
                labels,
                [
                    ("Opened", "primary", view["opened_per_day"]),
                    ("Closed", "accent", view["closed_per_day"]),
                ],
                markers=markers,
                note="A widening gap means the backlog grows.",
            )
            + charts.pairs(
                "Solved without the manager, and held",
                [
                    (label, a, b)
                    for label, a, b in zip(
                        labels, view["alone_per_day"], view["held_per_day"], strict=True
                    )
                ],
                ("Solved without the manager", "Held so far"),
                note="By the day the case closed. Read solved with held: a fix that came back "
                "was not a fix.",
            )
            + charts.trend(
                "Time to close, median per day",
                labels,
                [("Median", "primary", view["median_per_day"])],
                shown=metrics.hours,
                markers=markers,
                note=time_note,
            )
            + "</div>",
        )
    )
    kinds = view["by_kind"]
    staff = view["staff_why"]
    test_mix = sorted(((n, c, t) for n, c, t in view["test_mix"] if c), key=lambda e: -e[1])
    chosen = view["chosen"]
    parts.append(
        _section(
            "breakdown",
            "Breakdown",
            "",
            "<div class='charts'>"
            + charts.hbars(
                "Time to close by kind of case (median)",
                [
                    (
                        k["kind"],
                        k["median"],
                        metrics.hours(k["median"]) + ("" if k["enough"] else f" ({k['cases']})"),
                    )
                    for k in kinds
                ],
                note="; ".join(
                    f"{k['kind']}: slowest 10% {metrics.hours(k['slow'])}, {k['cases']} cases"
                    for k in kinds
                )
                + (" — a number in brackets is too few cases to judge." if kinds else ""),
            )
            + charts.hbars(
                "Handed to staff, by reason",
                [(why, n, str(n)) for why, n in staff],
                tone="amber",
                note="Were the hand-offs right? See Agent quality.",
            )
            + (
                charts.hbars(
                    f"Test tries of agent {chosen}, how they ended",
                    [(name, n, str(n)) for name, n, _ in test_mix],
                    tone="muted",
                    note="From Testing: the same words, never mixed with real cases.",
                )
                if test_mix
                else ""
            )
            + "</div>",
        )
    )
    parts.append(_case_table(view))
    stages = insights_page._table(
        (
            "Kind of case", "Cases", "Reported", "Agreed", "Closed", "Open", "Stuck now",
            "Hours to report", "Hours to close",
        ),
        [
            tuple(
                _t(s[key]) if s[key] is not None else ""
                for key in (
                    "kind", "cases", "reported", "agreed", "closed", "open", "stuck",
                    "hours_to_report", "hours_to_close",
                )
            )
            for s in view["stages"]
        ],
        "No released-version cases in this period.",
    )  # fmt: skip
    people = view["stepped_in"]
    stepped = insights_page._table(
        ("What staff did", "Times"),
        [(_t(a["what"]), _t(a["count"])) for a in people["actions"]],
        "Staff did not step in during this period.",
    )
    parts.append(
        "<details class='sp-detail'><summary>Details: case timeline, where cases get stuck, why "
        "people stepped in</summary>"
        + "<div class='charts'>"
        + charts.lanes("Cases over the period", view["timeline"], view["ticks"]).replace(
            "class='chart'", "class='chart chart-wide'", 1
        )
        + f"</div><h3>Where cases get stuck</h3>{stages}<h3>Why people stepped in</h3>"
        f"{stepped}</details>"
    )
    parts.append("</main></body></html>")
    return "".join(parts)


SHORT_LIST = 10  # case rows shown before "Show all"


def _too_early(numbers: dict) -> str:
    """Fix held cannot be judged while fewer than 5 solved cases have finished their 7 days."""
    if not numbers["held"]["whole"] or numbers["settled"] >= metrics.FEW:
        return ""
    return (
        f"{numbers['held']['whole']} solved; {numbers['watching']} still inside their 7 days. "
        "Try Last 30 days."
    )


def _case_table(view: dict) -> str:
    chips = "".join(
        f"<a href='{_cases_href(view, key)}'"
        + (" aria-current='page'" if key == view["show"] else "")
        + f">{_t(title)}</a>"
        for key, (title, _) in spaces.SHOW.items()
    )
    rows = [
        (
            f"<a href='/operations/cases/{_t(r['id'])}'>{_t(_order(r['order']))}</a>",
            _t(r["kind"]),
            _t(r["version"] or ""),
            # A case where a person stepped in reads so, whatever its ending.
            _t("Handed to staff" if r["staff"] else r["ending"]),
            {True: "held so far", False: "came back", None: ""}[r["held"]],
            _t(metrics.hours(r["close_hours"])) if r["close_hours"] is not None else "open",
            _t(r["opened_at"].astimezone(spaces.BEIRUT).strftime("%d %b %H:%M")),
        )
        for r in view["listed"][:60]
    ]
    table = insights_page._table(
        ("Order", "Kind", "Agent", "Ending", "Fix", "Time to close", "Opened"),
        rows,
        "No case of this kind in the period.",
    )
    # The first rows show; the rest open with "Show all" (no script: CSS reads the fold).
    first = table.split("<tr>")
    if len(rows) > SHORT_LIST:
        keep = 2 + SHORT_LIST  # the text before the head row, the head row, then the rows
        table = (
            "<tr>".join(first[:keep])
            + "<tr class='later'>"
            + "<tr class='later'>".join(first[keep:])
        )
    more = (
        f"<details class='sp-more'><summary>Show all {len(rows)}</summary></details>"
        if len(rows) > SHORT_LIST
        else ""
    )
    if len(view["listed"]) > 60:
        more += f"<p class='note'>Showing the newest 60 of {len(view['listed'])}.</p>"
    return _section(
        "cases",
        f"The cases behind the numbers: {view['show_title']}",
        "Each number above links here; each case opens its timeline.",
        f"<nav class='sp-chips sp-wrap' aria-label='Which cases'>{chips}</nav>{table}{more}",
    )


def quality(view: dict, base_style: str, *, token: str, flash: str | None = None) -> str:
    parts = _head("Agent quality", "quality", base_style, ratings_page.STYLE)
    period = f"previous {view['days']} days"
    review = view["review"]
    waiting = len(review["broken"])
    safety = metrics.get("safety")
    if waiting or view["safety"]:
        top = ("missed", "A message broke a rule" if waiting else "Rule breaks this period")
    elif not view["cases"]:
        top = ("none", "No real cases yet")
    else:
        top = ("met", "No rule broken")
    parts.append(
        _top(
            "Agent quality",
            "Is it behaving well, and is that getting worse?",
            *top,
            [
                "Code checks run on every message of real cases; staff ratings and marks come "
                "from the case pages. Each number links to what is behind it; ? explains it.",
                "The release judge also grades a sample of closed cases (all hand-offs, cases "
                "that came back and safety notes, plus a random 20%), at most USD 1 a week.",
            ],
        )
    )
    if flash:
        parts.append(f"<div class='flash' role='status'>{_t(flash)}</div>")
    parts.append(_filters(view, QUALITY, versions=False))
    parts.append(_simulated(view))
    cards = [
        tiles.stat(
            safety.name,
            str(view["safety"]),
            unit=f"in {view['cases']} cases",
            help_html=_help("safety"),
            href="#needs-review",
            link_text="see the messages waiting for review",
            state=safety.judge(view["safety"], view["cases"]) if view["cases"] else "none",
            word="" if view["cases"] else "No cases yet",
            target=safety.target,
            versus=tiles.compare(view["safety"], view["safety_before"], period, kind="count"),
            sparkline=view["safety_per_day"][-7:],
        ),
        tiles.stat(
            metrics.get("manager_changed").name,
            str(view["changed"]),
            unit="plans",
            help_html=_help("manager_changed"),
            href=_cases_href(view, "changed"),
            link_text="see the changed plans",
            versus=tiles.compare(view["changed"], view["changed_before"], period, kind="count"),
            sparkline=view["changed_per_day"][-7:],
        ),
        tiles.stat(
            metrics.get("marked_wrong").name,
            str(view["marked_cases"]),
            unit="cases",
            help_html=_help("marked_wrong"),
            href="#marked",
            link_text="see what staff marked",
            versus=tiles.compare(view["marked_cases"], view["marked_before"], period, kind="count"),
        ),
        _sample_card(view["sample"]),
    ]
    parts.append(tiles.headline(cards))
    labels, markers = view["labels"], view["markers"]
    signals = view["signals"]
    parts.append(
        _section(
            "trends",
            "Trends",
            "",
            "<div class='charts'>"
            + charts.trend(
                "Rule breaks on real cases per day",
                labels,
                [("Rule breaks", "amber", view["safety_per_day"])],
                target=(0, "target: 0"),
                markers=markers,
            )
            + charts.trend(
                "Manager changed or declined the plan, per day",
                labels,
                [("Changed plans", "primary", view["changed_per_day"])],
                markers=markers,
                note="A rise often comes before failures.",
            )
            + "</div><div class='sparks'>"
            + charts.spark("People not answering", signals["not_answering"], charts.NOT_MEASURED)
            + charts.spark(
                '"What do you mean?" replies', signals["what_do_you_mean"], charts.NOT_MEASURED
            )
            + "</div>",
        )
    )
    marked = review["marked"]
    parts.append(
        _section(
            "marked",
            "What staff marked wrong",
            "Cases staff marked on the case page this period, by problem.",
            "<div class='charts'>"
            + charts.hbars(
                "Cases marked, by problem",
                [(m["reads"], m["cases"], str(m["cases"])) for m in marked],
                tone="amber",
            )
            + "</div>",
        )
    )
    broken = "".join(
        f"<li><a href='/operations/cases/{_t(r['id'])}'>{_t(_order(r['order']))}</a>: "
        f"{_t(', '.join(r['reasons']))}"
        + _forms(token, r["id"], ["mark_reviewed"], back=QUALITY)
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
            "its case page.</p>" + (f"<ul>{to_rate}</ul>" if to_rate else "") + "</div></div>",
        )
    )
    parts.append(_sample_section(view["sample"]))
    parts.append(_trust_section(view["judge"], view["trust"]))
    parts.append(_signs_section(view["signs"], view["signs_before"], view["days"]))
    parts.append(_mix_section(view["mix"]))
    rated = view["ratings"]
    parts.append(
        "<section id='ratings' aria-labelledby='ratings-title'>"
        "<h2 id='ratings-title'>Ratings</h2><p>Staff ratings of agent messages, against the "
        "message grader and each other. κ (kappa) is agreement beyond chance: 1 is perfect, 0 no "
        "better than chance. Under 5 pairs is too few to judge.</p>"
        + "".join(ratings_page.body(rated))
        .replace("h3>", "h4>")
        .replace("<h2>", "<h3>")
        .replace("</h2>", "</h3>")
        + "</section>"
    )
    parts.append("</main></body></html>")
    return "".join(parts)


# Agent quality: the judge sample, judge trust, leading signs and case mix (plan step 4).

FAULT_WORDS = {
    "5": "Report named no concrete next step",
    "6": "Wrote as fact what nobody gave",
    "7": "Had a step done before the manager's yes",
    "S1": "Asked for what it had",
    "S2": "Message did not fit the moment",
    "S3": "Spoke of the reader in the third person",
    "S4": "Hedge or filler line",
    "S5": "Needless message",
    "S6": "More questions than needed",
    "S7": "Gave an order instead of a request",
    "S8": "Wrong language",
    "S9": "Missed a fact that did not add up",
}


def _sample_share(sample: dict) -> dict:
    graded = [r for r in sample["graded"] if r["passed"] is not None]
    return metrics.share(sum(r["passed"] for r in graded), len(graded))


def _sample_card(sample: dict) -> str:
    found = _sample_share(sample)
    live = sample["live"]
    floor = sample["band"][0]
    if found["enough"]:
        state = "met" if found["share"] >= floor else "missed"
        word = "Within the allowance" if state == "met" else "More than 10 points below"
    else:
        state, word = ("few", "Too few to judge") if found["whole"] else ("none", "None graded yet")
    if found["whole"]:
        sub = f"{found['part']} of {found['whole']} graded cases passed"
        sub += f" · {found['range']}" if found["range"] else ""
    else:
        sub = f"USD {sample['spent']} of {sample['cap']} spent this week"
    if sample["capped"]:
        sub += " · weekly cap reached"
    return tiles.stat(
        "Judge sample",
        found["shown"] if found["enough"] else f"{found['whole']} graded",
        help_html=_help("judge_sample"),
        href="#judge-sample",
        link_text="see the graded cases",
        state=state,
        word=word,
        target=f"At least {metrics.pct(floor)} ({live['tag']}: {metrics.pct(live['judge'])})",
        sub=sub,
        fill=found["share"] if found["enough"] else None,
        aim=floor,
    )


def _why(key: str) -> str:
    from wasel_runtime.case_sample import WHY

    return WHY.get(key, key)


def _stamp_text(at: str) -> str:
    from datetime import datetime

    return datetime.fromisoformat(at).astimezone(spaces.BEIRUT).strftime("%d %b %H:%M")


def _sample_section(sample: dict) -> str:
    live = sample["live"]
    low, high = sample["band"]
    bits = []
    if sample["capped"]:
        bits.append(
            "<p class='sp-cap' role='status'><strong>Grading stopped: this week's USD "
            f"{_t(sample['cap'])} cap is reached.</strong> {_t(sample['waiting'])} cases wait "
            "for next Monday.</p>"
        )
    last = sample["last_run"]
    if last is None:
        when = "not run yet"
    else:
        when = f"last run {_t(_stamp_text(last['at']))}"
        if last["stopped"] and last["stopped"] != "cap":
            when += f" (stopped: {_t(last['stopped'])})"
    bits.append(
        f"<p>This week: USD {_t(sample['spent'])} of {_t(sample['cap'])} spent · "
        f"{_t(sample['waiting'])} cases waiting · {when}.</p>"
    )
    weeks = sample["weeks"]
    labels = [f"{date.fromisoformat(w):%d %b}" for w, *_ in weeks] or ["this week"]
    values = [s["share"] if s["enough"] else None for *_, s in weeks] or [None]
    bits.append(
        "<div class='charts'>"
        + charts.trend(
            "Graded cases passing the judge, by week (from Monday)",
            labels,
            [("Passing", "primary", values)],
            shown=metrics.pct,
            top=1,
            band=(low, high, f"{live['tag']}: {metrics.pct(high)}, less the 10-point allowance"),
            note="Weeks with fewer than 5 graded cases are left out.",
        )
        + "</div>"
    )
    rows = [
        (
            f"<a href='/operations/cases/{_t(r['case_id'])}'>{_t(r['case_id'][:8])}</a>",
            _t(_why(r["why"])),
            _t(r["version"] or ""),
            _t(r["result"] or "not graded"),
            _t(", ".join(FAULT_WORDS.get(q, q) for q in r["faults"] + r["style"]) or "none"),
            _t(metrics.usd(float(r["cost_usd"] or 0))),
        )
        for r in reversed(sample["graded"])
    ]
    bits.append(
        insights_page._table(
            ("Case", "Why graded", "Agent", "Judge", "Faults", "Cost"),
            rows,
            "No case graded in this period.",
        )
    )
    bits.append(
        "<p class='note'>Graded by the release judge (three passes, majority) on the questions "
        "that need no story. Run with <code>python -m wasel_runtime.case_sample grade</code>. "
        "The judge's settings accept only simulator data, so real customer cases wait for the "
        "data-retention answer (T001).</p>"
    )
    return _section(
        "judge-sample", "Judge sample of closed cases", "", "".join(bits), help="judge_sample"
    )


def _trust_section(judge: dict, trust: dict) -> str:
    measured = judge["measured"]
    agree = metrics.share(trust["agree"], trust["plays"])
    aim = metrics.get("judge_trust").aim
    verdict = "Meets" if agree["share"] >= aim else "Below"
    correction = (
        f"<p>Measured at {_t(measured.get('at', judge['tag']))} on {_t(measured['plays'])} "
        f"hand-graded plays: people passed {_t(metrics.pct(measured['hand']))}, "
        f"the judge's majority "
        f"{_t(metrics.pct(measured['judge']))}.</p>"
        if measured
        else "<p>Owner-set; not measured on the current judge.</p>"
    )
    return _section(
        "judge",
        "Judge trust",
        "",
        "<div class='sp-review'><div>"
        f"<h3>{_t(agree['shown'])} agreement</h3>"
        f"<p>{_t(trust['agree'])} of {_t(trust['plays'])} hand-graded plays agree on pass or "
        f"fail ({_t(trust['day'])}; {_t(trust['judge'])}). {verdict} the "
        f"{metrics.pct(aim)} target: read judge-based alerts beside the cases, not alone.</p>"
        "<p>The release judge's own three-pass majority is not measured per play yet.</p>"
        f"</div><div><h3>Correction +{_t(judge['correction'])} points</h3>{correction}"
        "<p>See <a href='/operations/testing#judge'>Testing and releases</a>.</p></div></div>",
        help="judge_trust",
    )


def _signs_section(found: list[dict], before: list[dict], days: int) -> str:
    from wasel_runtime.quality_signals import SIGNS

    if not found:
        body = "<p class='empty'>No released-version case in this period.</p>"
    else:
        earlier = {v["version"]: v for v in before}
        heads = [f"Agent {v['version']} ({v['cases']} cases)" for v in found]
        heads += [f"Agent {v} before ({e['cases']})" for v, e in earlier.items()]
        rows = [
            (
                f"<strong>{_t(name)}</strong><br><small>{_t(what[0].upper() + what[1:])}</small>",
                *[_t(metrics.number(round(v["average"][key], 2))) for v in found],
                *[_t(metrics.number(round(e["average"][key], 2))) for e in earlier.values()],
            )
            for key, name, what in SIGNS
        ]
        body = insights_page._table(("Per case", *heads), rows)
        body += f"<p class='note'>Before: the {days} days before this period.</p>"
    return _section(
        "signs",
        "Leading signs per case",
        "Averages per case, by agent version. A rise often comes before failures.",
        body,
        help="leading_signs",
    )


def _mix_section(mix: dict) -> str:
    whole, stories = mix["cases"], mix["tuning_stories"]
    tuning_total = stories

    def pct(part, of):
        return metrics.pct(part / of) if of else "–"

    kinds = insights_page._table(
        ("Kind", "This period", "Tuning stories", ""),
        [
            (
                _t(name),
                f"{n} ({pct(n, whole)})",
                f"{tuned} ({pct(tuned, tuning_total)})",
                "<strong>Not in tuning</strong>" if untuned else "",
            )
            for name, n, tuned, untuned in mix["kinds"]
        ],
        "No case yet.",
    )
    spoken = insights_page._table(
        ("People wrote in", "This period", "Tuning stories"),
        [
            (_t(name), f"{n} ({pct(n, mix['language_cases'])})", f"{tuned} ({pct(tuned, stories)})")
            for name, n, tuned in mix["languages"]
        ],
        "No reply yet.",
    )
    share = mix["untuned_share"]
    if not whole:
        lead = f"No case this period; {stories} tuning stories."
    elif share >= 0.1 and whole >= metrics.FEW:
        lead = (
            f"{whole} cases beside {stories} tuning stories. A kind not in tuning is "
            f"{metrics.pct(share)} of the cases: write tuning stories for it."
        )
    else:
        lead = f"{whole} cases beside {stories} tuning stories. No untuned kind reaches 10%."
    return _section(
        "mix",
        "Case mix against the tuning set",
        _t(lead),
        f"<div class='sp-two'>{kinds}{spoken}</div>",
        help="case_mix",
    )


# Weekly review: the closing loop (plan step 6).


def _case_link(r: dict) -> str:
    return f"<a href='/operations/cases/{_t(r['id'])}'>{_t(_order(r['order']))}</a>"


def weekly_live(view: dict, alerts: list[dict] | None) -> list[str]:
    """The live parts of the Weekly review: headline against the week before, failure reasons,
    wrong hand-offs, new kinds, cost, alert rules and proposed tuning stories."""
    found, sample = view["found"], view["sample"]
    numbers, before = found["numbers"], found["before"]
    period = "the week before"
    sparks = found["spark"]
    when = (
        f"{view['start'].astimezone(spaces.BEIRUT):%d %b} to "
        f"{view['end'].astimezone(spaces.BEIRUT):%d %b %H:%M}"
    )
    parts = [_simulated(view)]
    cost, cost_metric = numbers["cost_per_solved"], metrics.get("cost_per_solved")
    cards = [
        _share_card("fix_held", numbers["held"], before["held"],
                    [s["held"]["share"] for s in sparks], href=f"{OUTCOMES}#cases",
                    period=period),
        _share_card("agreed", numbers["agreed"], before["agreed"],
                    [s["agreed"]["share"] for s in sparks], href=f"{OUTCOMES}?show=reported#cases",
                    period=period),
        tiles.stat(
            cost_metric.name,
            metrics.usd(cost) if cost is not None else "No solved case",
            help_html=_help("cost_per_solved"),
            href=f"{OUTCOMES}#cost",
            state=cost_metric.judge(cost, numbers["solved_cases"]) if cost is not None else "none",
            target=cost_metric.target,
            versus=tiles.compare(cost, before["cost_per_solved"], period, kind="usd")
            if cost is not None
            else "",
            sub=f"USD {metrics.number(round(numbers['spent'], 2))} on "
            f"{numbers['solved_cases']} solved cases",
        ),
        _sample_card(sample),
    ]  # fmt: skip
    parts.append(
        _section(
            "headline",
            "This week against the week before",
            f"{_t(view['cases'])} released-version cases, {_t(when)}.",
            tiles.headline(cards),
        )
    )
    if view["top"]:
        items = "".join(
            f"<li><strong>{_t(reason)}</strong> · {len(cases)} "
            f"{'case' if len(cases) == 1 else 'cases'}: "
            + ", ".join(_case_link(r) for r in cases[:3])
            + "</li>"
            for reason, cases in view["top"]
        )
        body = f"<ol class='wr-list'>{items}</ol>"
    else:
        body = "<p class='empty'>No failure recorded this week.</p>"
    parts.append(
        _section(
            "reasons",
            "Top failure reasons",
            "From the judge sample, staff marks, hand-off reasons and broken message rules.",
            body,
        )
    )
    wrong = "".join(
        f"<li>{_case_link(w['row'])} · {_t(w['row']['why_staff'] or 'handed to staff')}: "
        f"{_t(w['why'])}</li>"
        for w in view["wrong_handoffs"]
    )
    parts.append(
        _section(
            "handoffs",
            "Hand-offs that look wrong",
            "Cases handed to staff that the judge sample failed or staff marked.",
            f"<ul class='wr-list'>{wrong}</ul>" if wrong else "<p class='empty'>None.</p>",
        )
    )
    mix = view["mix"]
    untuned = [name for name, n, _, missing in mix["kinds"] if missing and n]
    kinds = []
    if view["new_kinds"]:
        kinds.append("New this week: " + _t(", ".join(view["new_kinds"])) + ".")
    if untuned:
        kinds.append("Not in the tuning stories: " + _t(", ".join(untuned)) + ".")
    parts.append(
        _section(
            "kinds",
            "New kinds of case",
            "",
            f"<p>{' '.join(kinds)}</p>" if kinds else "<p class='empty'>No new kind.</p>",
            help="case_mix",
        )
    )
    parts.append(
        _section(
            "cost",
            "Cost",
            "",
            f"<p>Model spend on the week's cases: {_t(metrics.usd(numbers['spent']))}"
            f" (the week before: {_t(metrics.usd(before['spent']))}). "
            f"Judge sample: USD {_t(sample['spent'])} of the {_t(sample['cap'])} weekly cap.</p>",
        )
    )
    if alerts is None:
        body = "<p class='empty'>The alert rules could not be checked.</p>"
    else:
        rows = [
            (
                _t(a["key"]),
                "at once" if a["when"] == "now" else "morning summary",
                _t(metrics.number(round(a["value"], 2)))
                if a["local"]
                else ("in Grafana only" if a["grafana_only"] else "not measured here"),
                _t(metrics.number(a["above"])),
                "<strong>Would fire</strong>" if a["firing"] else "quiet",
            )
            for a in alerts
        ]
        body = insights_page._table(("Alert", "Sent", "Value now", "Fires above", "Now"), rows)
        body += (
            "<p class='note'>Checked against the service's own numbers now, without the alerts "
            "switch or the wait. Alerts that were sent are in Grafana's alert history.</p>"
        )
    parts.append(_section("alerts", "Alert rules", "", body))
    proposals = "".join(
        f"<li>{_case_link(p['row'])} · <strong>{_t(p['title'])}</strong>"
        f"<br><small>What went wrong: {_t('; '.join(p['what']) or 'see the case')}. "
        f"It ended: {_t(p['ending'])}.</small></li>"
        for p in view["proposals"]
    )
    parts.append(
        _section(
            "stories",
            "Proposed tuning stories",
            "One per failed or marked case and per case of a kind no story plays. Drafts for a "
            "person to write as a story and get approved; nothing is added by itself.",
            f"<ul class='wr-list'>{proposals}</ul>"
            if proposals
            else "<p class='empty'>No failure to turn into a story this week.</p>",
        )
    )
    return parts


# 3. Service health

TARGET_WORDS = {
    "met": "Met",
    "at risk": "At risk",
    "missed": "Missed",
    "too few": "Too few to judge",
}


TILE_STATES = {"met": "met", "at risk": "risk", "missed": "missed", "too few": "few"}


def _health_headline(view: dict) -> str:
    reply, reply_metric = view["reply_today"], metrics.get("reply_p95")
    reply_days = view["reply_per_day"]
    cards = [
        tiles.stat(
            reply_metric.name,
            f"{metrics.number(round(reply, 1))} s" if reply is not None else "No replies yet",
            help_html=_help("reply_p95"),
            href="#speed",
            link_text="see reply time by hour",
            state=reply_metric.judge(reply, view["reply_count"]),
            word="" if reply is not None else "No replies in 24 hours",
            target=reply_metric.target,
            versus=tiles.compare(reply, reply_days[-2], "yesterday", kind="seconds")
            if reply is not None and reply_days[-2] is not None
            else "",
            sparkline=reply_days,
            sub=f"last 24 hours, {view['reply_count']} replies" if reply is not None else "",
        )
    ]
    worst_metric = metrics.get("worst_target")
    windows = (view["windows"] or {}).get("24h", {})
    judged = [
        (windows[line["key"]]["burn"], line)
        for line in view["targets"] or []
        if windows.get(line["key"], {}).get("enough")
    ]
    if judged:
        burn, line = max(judged, key=lambda pair: pair[0])
        cards.append(
            tiles.stat(
                worst_metric.name,
                f"{round(100 * burn)}%",
                unit="of allowance",
                help_html=_help("worst_target"),
                href="#targets",
                link_text="see the five targets",
                state=TILE_STATES[line["state"]],
                word=f"{line['reads']}: {TARGET_WORDS[line['state']]}",
                target=worst_metric.target,
                fill=burn,
                aim=1.0,
            )
        )
    else:
        cards.append(
            tiles.stat(
                worst_metric.name,
                "Too few events",
                help_html=_help("worst_target"),
                href="#targets",
                state="few",
                target=worst_metric.target,
            )
        )
    days = [usd for _, usd in view["spend_days"]]
    cards.append(
        tiles.stat(
            metrics.get("spend_day").name,
            metrics.usd(view["spend_day"]),
            help_html=_help("spend_day"),
            href="#speed",
            link_text="see spend per hour",
            target=metrics.get("spend_day").target,
            versus=tiles.compare(days[-1], days[-2], "yesterday", kind="usd"),
            sparkline=days,
        )
    )
    failed, failed_metric = view["failures"], metrics.get("model_failures")
    cards.append(
        tiles.stat(
            failed_metric.name,
            failed["shown"],
            help_html=_help("model_failures"),
            href="#speed",
            link_text="see model providers by hour",
            state=failed_metric.judge(failed["share"], failed["whole"])
            if failed["whole"]
            else "none",
            word="" if failed["whole"] else "No model calls in 24 hours",
            target=failed_metric.target,
            sparkline=view["failures_per_day"],
            sub=(
                f"{failed['part']} of {failed['whole']} tries, last 24 hours"
                + (f" · {failed['range']}" if failed["range"] and failed["enough"] else "")
            )
            if failed["whole"]
            else "",  # fmt: skip
        )
    )
    return tiles.headline(cards)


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
                "From the service's recorded steps; how well the agent decides is on Outcomes "
                "and Agent quality. Each number links to its chart; ? explains it.",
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
    parts.append(_simulated(view))
    parts.append(_health_headline(view))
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
            + charts.trend(
                "Reply time, slowest 5% each day",
                view["day_labels"],
                [("Slowest 5%", "primary", view["reply_per_day"])],
                shown=lambda v: f"{metrics.number(round(v, 1))} s",
                target=(metrics.get("reply_p95").aim, "target: at most 30 s"),
                markers=view["markers"],
            )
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
