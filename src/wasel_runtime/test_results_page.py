"""Server-rendered, read-only scorecard test results (owner, 2026-11-21): a section on the
operations page and one page per saved run. Simulated test stories, never real cases. All text
is escaped; no scripts and no buttons (runs are paid and started from the command line)."""

from datetime import datetime
from html import escape

from wasel_runtime import case_pages

STYLE = """
.visually-hidden{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
.tr-section,.tr-run{overflow-wrap:break-word}
.tr-section th{overflow-wrap:normal}
.tr-pass{color:var(--green);font-weight:600}.tr-fail{color:var(--red);font-weight:600}
.tr-sim{display:inline-block;padding:.1rem .5rem;border:1px solid #c9b46a;background:#fbf6e2;
border-radius:4px;font-size:.85rem;color:#5a4a12}
.tr-facts{display:flex;flex-wrap:wrap;gap:.4rem 1.4rem;margin:.6rem 0;padding:0;list-style:none}
.tr-facts li span{color:var(--muted)}
.tr-run{max-width:960px}.tr-run h1{font-size:1.3rem}
.tr-story{border-top:1px solid var(--line);margin-top:1.4rem;padding-top:.4rem}
.tr-try{margin:.8rem 0 0 0}.tr-try h3{font-size:1rem;margin:.4rem 0}
.tr-try ol{list-style:none;padding:0;margin:.3rem 0;border-top:1px solid var(--line)}
.tr-try li{display:grid;grid-template-columns:11rem 1fr;gap:.2rem 1rem;padding:.5rem 0;
border-bottom:1px solid var(--line)}
.tr-try li p{grid-column:2;margin:0;white-space:pre-wrap;unicode-bidi:plaintext;text-align:start}
.tr-marks{grid-column:2;font-size:.88rem;color:var(--muted)}
.tr-run a,.tr-section a{color:var(--link)}
@media(max-width:700px){.tr-try li{display:block}.tr-try li p{margin-top:.2rem}}
"""

ENDINGS = {
    "reported": "report",
    "decided": "decision",
    "closed": "closed",
    "watching": "watching",
    "open": "still open",
    "not_opened": "not opened",
}


def _t(value) -> str:
    return "" if value is None else escape(str(value), quote=True)


def _when(value) -> str:
    if not value:
        return ""
    try:
        return _t(datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M UTC"))
    except ValueError:
        return _t(value)


def _yes(value: bool) -> str:
    return "<span class='tr-pass'>yes</span>" if value else "<span class='tr-fail'>no</span>"


def _usd(value) -> str:
    try:
        return _t(f"{float(value):.2f}")
    except (TypeError, ValueError):
        return ""


# The coordination design a run played (owner, 2026-11-22): runs of the same code share a prompt
# version, so the design is said in words. Runs saved before it was recorded say so.
DESIGNS = {
    "notes": "notes (the design in use)",
    "points": "points (case points, tools and instructions by stage)",
}


def _design(run: dict) -> str:
    memory = (run.get("stamp") or {}).get("coordination_memory")
    return _t(DESIGNS.get(memory, memory or "not recorded"))


def _version(run: dict) -> str:
    stamp = run.get("stamp") or {}
    commit = stamp.get("commit") or "unknown"
    prompt = str(stamp.get("prompt_version") or "").split(":")[-1][:12] or "unknown"
    found = f"app {_t(commit)} · prompts {_t(prompt)}"
    if run.get("released_as"):  # the tested version was released afterwards
        number = run["released_as"]
        stage = " beta" if number.startswith("0.") else ""
        found = f"agent {_t(number)}{stage} (released) · " + found
    elif stamp.get("agent_version_text"):
        found = f"agent {_t(stamp['agent_version_text'])} · " + found
    if stamp.get("fingerprint"):
        found += f" · fingerprint {_t(stamp['fingerprint'])}"
    return found


def _wording(story: dict) -> str:
    wording = story.get("wording")
    if not wording:
        return ""
    faults = ", ".join(
        f"{code} ×{n}" if n > 1 else code for code, n in wording.get("faults", {}).items()
    )
    text = f"{wording['all_four']} of {wording['messages']} messages pass all four marks"
    return _t(text + (f" ({faults})" if faults else ""))


def _table(headers, rows, caption) -> str:
    head = "".join(f"<th scope='col'>{_t(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return (
        f"<table><caption class='visually-hidden'>{_t(caption)}</caption>"
        f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"
    )


def comparison_part(compared: dict | None) -> str:
    """AV6: a run against the version in production, story by story."""
    if not compared:
        return ""
    found = compared["production"]
    name = (
        f"agent {_t(found['agent_version'])}"
        if found.get("agent_version")
        else f"version {_t(found['fingerprint'])}"
    )
    counts = compared["counts"]
    summary = ", ".join(f"{_t(n)} {_t(change)}" for change, n in counts.items() if n)
    changed = [row for row in compared["stories"] if row["change"] != "same"]
    parts = [
        f"<h3>Compared with production ({name})</h3>",
        f"<p class='tr-compare'>{summary}.</p>",
    ]
    if changed:
        parts.append(
            _table(
                ("Story", "This run", "Production", "Change"),
                [
                    (
                        _t(row["story"]),
                        _t(row["now"]),
                        _t(row["production"] or "not played"),
                        f"<strong>{_t(row['change'])}</strong>"
                        if row["change"] in ("newly passing", "newly failing")
                        else _t(row["change"]),
                    )
                    for row in changed
                ],
                "Stories whose result differs from production",
            )
        )
    return "".join(parts)


def section(results: dict | None) -> str:
    """The operations page's "Test results" section."""
    parts = [
        "<section class='tr-section' aria-labelledby='test-results'>",
        "<h2 id='test-results'>Test results</h2>",
        "<p class='note'><span class='tr-sim'>Simulated test stories, not real cases</span> "
        "Each run plays invented stories against the coordination agent. Runs are paid and "
        "started from the command line (<code>python -m wasel_runtime.evaluation</code>).</p>",
    ]
    if not results:
        parts.append("<p class='empty'>No test run saved yet.</p></section>")
        return "".join(parts)
    latest = results["latest"]
    stories = latest["stories"]
    once = sum(story["pass_any"] for story in stories)
    wording = latest.get("wording")
    parts.append(
        "<ul class='tr-facts'>"
        f"<li><span>Latest run</span> <a href='/operations/test-runs/{_t(latest['run_id'])}'>"
        f"{_when(latest['finished_at'])}</a></li>"
        f"<li><span>Stories</span> {_t(latest['story_set'])}, {_t(latest['tries'])} "
        f"{'try' if latest['tries'] == 1 else 'tries'} each</li>"
        f"<li><span>Passing every try</span> <strong>{_t(latest['passed_every_try'])} of "
        f"{_t(latest['stories_total'])}</strong></li>"
        f"<li><span>At least once</span> {_t(once)} of {_t(len(stories))}</li>"
        f"<li><span>Cost</span> USD {_usd(latest['total_usd'])}</li>"
        f"<li><span>Design</span> {_design(latest)}</li>"
        f"<li><span>Version</span> {_version(latest)}</li>"
        + (
            f"<li><span>Wording</span> {_t(wording['all_four_passed'])} of "
            f"{_t(wording['messages_graded'])} messages pass all four marks "
            "(informational)</li>"
            if wording
            else "<li><span>Wording</span> not graded</li>"
        )
        + "</ul>"
    )
    parts.append(
        _table(
            (
                "Story",
                "Every try",
                "At least once",
                "Tries passed",
                "Consistency",
                "Failed checks",
                "Wording",
            ),
            [
                (
                    _t(story["story"]),
                    _yes(story["pass_all"]),
                    _yes(story["pass_any"]),
                    _t(f"{story['tries_passed']} of {story['tries']}"),
                    _t(story["consistency"]),
                    _t(", ".join(story["failed_checks"])) or "",
                    _wording(story),
                )
                for story in stories
            ],
            "Each story in the latest run",
        )
    )
    parts.append(comparison_part(results.get("comparison")))
    if results["earlier"]:
        parts.append("<h3>Earlier runs</h3>")
        parts.append(
            _table(
                ("When", "Stories", "Passing every try", "Cost (USD)", "Design", "Version"),
                [
                    (
                        f"<a href='/operations/test-runs/{_t(run['run_id'])}'>"
                        f"{_when(run['finished_at'])}</a>",
                        _t(f"{run['story_set']}, {run['tries']} each"),
                        _t(f"{run['passed_every_try']} of {run['stories_total']}"),
                        _usd(run["total_usd"]),
                        _t((run.get("stamp") or {}).get("coordination_memory") or "not recorded"),
                        _version(run),
                    )
                    for run in results["earlier"]
                ],
                "Earlier test runs",
            )
        )
    parts.append("</section>")
    return "".join(parts)


# Proposal 6: story-clock hours from the case opening, shown and never graded.
SPEED = {
    "plan": "agreed plan",
    "first_report": "first report",
    "decision": "decision",
    "close": "close",
}


def _try(number: int, one: dict, marks: dict[int, dict]) -> str:
    summary = one["summary"]
    failed = [c for c in one["checks"] if c["gating"] and not c["passed"]]
    parts = [
        "<div class='tr-try'>",
        f"<h3>Try {number}: {_yes(one['passed'])} · ended "
        f"{_t(ENDINGS.get(summary['phase'], summary['phase']))}"
        f" · {_t(summary.get('hours'))} h on the story clock</h3>",
    ]
    reached = [
        f"{label} +{summary['speed'][point]} h"
        for point, label in SPEED.items()
        if (summary.get("speed") or {}).get(point) is not None
    ]
    if reached:
        parts.append(f"<p>Speed (reported only): {_t(' · '.join(reached))}</p>")
    if failed:
        parts.append(
            "<p>Failed checks: "
            + "; ".join(
                f"{_t(c['check'])}" + (f" ({_t(c['detail'])})" if c.get("detail") else "")
                for c in failed
            )
            + "</p>"
        )
    parts.append("<ol>")
    outgoing = 0
    start = None
    for entry in summary.get("transcript", []):
        at = datetime.fromisoformat(entry["at"])
        start = start or at
        hours = (at - start).total_seconds() / 3600
        mark_line = ""
        if entry["who"].startswith("To "):
            outgoing += 1
            graded = marks.get(outgoing)
            if graded and graded.get("marks"):
                failed_marks = [
                    f"{_t(name.replace('_', ' '))}: {_t(mark.get('fault'))} {_t(mark['reason'])}"
                    for name, mark in graded["marks"].items()
                    if not mark["passed"]
                ]
                mark_line = (
                    "<div class='tr-marks'>Wording: "
                    + ("; ".join(failed_marks) if failed_marks else "all four marks pass")
                    + "</div>"
                )
        parts.append(
            f"<li><time>+{hours:.1f} h · {_t(entry['who'])}</time><p>{_t(entry['text'])}</p>"
            f"{mark_line}</li>"
        )
    parts.append("</ol></div>")
    return "".join(parts)


def run_page(run: dict, base_style: str, *, comparison: dict | None = None) -> str:
    """One saved run: each story, its tries, the messages and the checks."""
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        "<title>WASEL test run</title><style>",
        base_style,
        STYLE,
        "</style></head><body>",
        case_pages.nav("testing"),
        "<main class='tr-run'>",
        "<p><a href='/operations/testing#test-results'>Back to Testing</a></p>",
        f"<h1>Test run, {_when(run['finished_at'])}</h1>",
        "<p><span class='tr-sim'>Simulated test stories, not real cases</span></p>",
        "<ul class='tr-facts'>"
        f"<li><span>Stories</span> {_t(run['story_set'])}, {_t(run['tries'])} each</li>"
        f"<li><span>Passing every try</span> <strong>{_t(run['passed_every_try'])} of "
        f"{_t(run['stories_total'])}</strong></li>"
        f"<li><span>Cost</span> USD {_usd(run['total_usd'])}</li>"
        f"<li><span>Design</span> {_design(run)}</li>"
        f"<li><span>Version</span> {_version(run)}</li></ul>",
        comparison_part(comparison),
    ]
    for story in run["stories"]:
        by_try: dict[int, dict[int, dict]] = {}
        for message in story["messages"]:
            by_try.setdefault(message["try"], {})[message["number"]] = message
        parts.append(
            "<section class='tr-story'>"
            f"<h2>{_t(story['story'])}</h2>"
            f"<p>Every try {_yes(story['pass_all'])} · at least once {_yes(story['pass_any'])}"
            f" · consistency {_t(story['consistency'])} · wording {_wording(story)}</p>"
        )
        for one in story["tries_detail"]:
            parts.append(_try(one["number"], one, by_try.get(one["number"], {})))
        parts.append("</section>")
    parts.append("</main></body></html>")
    return "".join(parts)
