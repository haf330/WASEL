"""The coordination scorecard runner (moved into the app, 2026-11-21).

Each story is played k times with model-played people on its own simulated company. A try
passes when every gating code check passes (`wasel_core.evaluation.checks`); a story passes only
if every try passes (pass^k), with pass@k and how consistently the tries behaved beside it.
Optionally every outgoing message is then graded for wording (informational, never pass/fail).
"""

import json
import re
import statistics
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from importlib import resources
from pathlib import Path

from wasel_core.coordination.timing import BEIRUT
from wasel_core.evaluation import checks
from wasel_runtime.evaluation import grader as wording
from wasel_runtime.evaluation.session import StorySession

STORIES = Path(str(resources.files("wasel_runtime.evaluation") / "stories"))
QUICK = STORIES / "quick_set.json"
MAX_ROUNDS = 30
ENDINGS = {"report", "watch_then_close", "report_after_watch", "decision_then_close"}
ROLE = {
    "Merchant": "merchant",
    "Parcel holder": "driver",
    "Branch staff": "branch_staff",
    "Branch Manager": "branch_manager",
    "Another driver": "other_driver",
}
ASKED = {"parcel_holder": "driver", "merchant": "merchant", "branch_staff": "branch_staff"}


def load_stories(names: str = "all", folder: Path = STORIES) -> list[dict]:
    """'all', 'quick' or a comma list of story names, in that order."""
    stories = {
        path.stem: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(folder.glob("*.json"))
        if path.name != QUICK.name
    }
    if names == "all":
        return list(stories.values())
    quick = folder / QUICK.name
    wanted = json.loads(quick.read_text(encoding="utf-8")) if names == "quick" else names.split(",")
    missing = [n for n in wanted if n not in stories]
    if missing:
        raise ValueError(f"Unknown stories: {', '.join(missing)}")
    return [stories[n] for n in wanted]


def settings_copy(base: Path, folder: Path, name: str) -> Path:
    """A copy of model settings `base` whose usage ledger and diagnostics live in `folder`, so a
    test run never writes to the service's own ledger. Everything else stays as configured."""
    path = folder / name
    if path.exists():
        return path
    text = base.read_text(encoding="utf-8")
    stem = Path(name).stem
    for key, filename in (
        ("usage_ledger", f"{stem}-usage.sqlite3"),
        ("diagnostics_file", f"{stem}-diagnostics.jsonl"),
    ):
        line = f"{key} = {json.dumps(str((folder / filename).resolve()))}"
        text, count = re.subn(rf"(?m)^{key}\s*=.*$", lambda _, line=line: line, text)
        if count != 1:
            raise ValueError(f"Expected one {key} setting in {base}.")
    folder.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# Playing one try


def phase(session: StorySession) -> str:
    if session.case_id is None:
        return "not_opened"
    case = session.store.load_case(session.merchant, session.case_id)
    proposals = session.store.case_proposals(session.merchant, session.case_id)
    if case.closed_at:
        return "closed"
    if any(str(p.state) in ("approved", "changed") for p in proposals):
        return "decided"
    if proposals:
        return "reported"
    if case.delay_watch:
        return "watching"
    return "open"


def _stop(expected: dict, now: str) -> bool:
    if now == "closed":
        return True
    if expected["ending"] == "report" and now in ("reported", "decided"):
        return True
    return expected["ending"] == "report_after_watch" and now == "reported"


def hours_until(now: datetime, started: datetime, *, day: int, time: str) -> float:
    """Hours from `now` to Beirut `time` (HH:MM) on the story's start day plus `day`, as the
    sheets say it ("tomorrow at 10:00" is day 1). Zero if that moment has passed."""
    hour, minute = (int(part) for part in time.split(":"))
    target = started.astimezone(BEIRUT).replace(hour=hour, minute=minute, second=0, microsecond=0)
    target += timedelta(days=day)
    return max((target - now).total_seconds() / 3600, 0.0)


async def wait_out(session, hours: float) -> None:
    """A story's wait runs its full length: `wait` stops early when the agent sends something,
    and a company event scripted after the wait must not come before its time."""
    target = session.company.state.now() + timedelta(hours=hours)
    for _ in range(MAX_ROUNDS):
        left = (target - session.company.state.now()).total_seconds() / 3600
        if left <= 0 or phase(session) == "closed":
            return
        await session.wait(left)


async def _apply(session: StorySession, sheet: dict, action: dict) -> None:
    if "step" in action:
        step = (
            sheet["company_observation"]
            if action["step"] == "company_observation"
            else action["step"]
        )
        session.company_step(
            step["status"], step["holder"], reason=step.get("reason"), detail=step.get("detail")
        )
    elif "wait_hours" in action:
        await wait_out(session, action["wait_hours"])
    elif "wait_until" in action:
        now = session.company.state.now()
        await wait_out(session, hours_until(now, session.started, **action["wait_until"]))
    elif action.get("poll"):
        await session.poll()


async def play_story(
    story: dict, folder: Path, *, factory, people_for, base_settings: Path, traced=None
) -> dict:
    """Play one try to its expected stopping point and summarise what happened.
    `people_for(folder)` gives the played people once the try's folder exists; `traced(folder,
    story)`, if given, starts tracing and returns an object with `stop()`."""
    session = StorySession(story["sheet"], folder, factory, base_settings)
    people = people_for(folder)
    tracing = traced(folder, story["story"]) if traced else None
    try:
        await _play(session, story, people)
    finally:
        if tracing is not None:
            tracing.stop()
    return summarise(session)


async def _play(session: StorySession, story: dict, people) -> None:
    sheet, expected = story["sheet"], story["expected"]
    await session.open_case()
    scripts_done: set[int] = set()
    for _ in range(MAX_ROUNDS):
        if _stop(expected, phase(session)):
            return
        if await session.auto(people, until=lambda: _stop(expected, phase(session))):
            continue  # someone answered; the agent may have more to do
        now = phase(session)
        if _stop(expected, now):
            return
        script = next(
            (
                i
                for i, s in enumerate(expected.get("script", ()))
                if i not in scripts_done and s["when"] == now
            ),
            None,
        )
        if script is not None:
            scripts_done.add(script)
            for action in expected["script"][script]["do"]:
                await _apply(session, sheet, action)
            continue
        pending = session.pending()
        if not pending:
            return
        hours = (pending[0].due_at - session.company.state.now()).total_seconds() / 3600
        await session.wait(max(hours, 0) + 0.02)


def summarise(session: StorySession) -> dict:
    """A plain summary of one try: what the code checks read."""
    merchant = session.merchant
    case = session.store.load_case(merchant, session.case_id) if session.case_id else None
    proposals = session.store.case_proposals(merchant, session.case_id) if case else ()
    trace = session.trace()
    kinds = {e.kind for e in trace}
    transcript = session.transcript()
    messages = [
        {"to": ROLE.get(e["who"][3:], e["who"][3:]), "text": e["text"]}
        for e in transcript
        if e["who"].startswith("To ")
    ]
    asked = [ASKED.get(e.data.get("to"), e.data.get("to")) for e in trace if e.kind == "open_asked"]
    # The question budget is for questions before the first report.
    first_report = min((p.created_at for p in proposals), default=None)
    asked_before_report = [
        ASKED.get(e.data.get("to"), e.data.get("to"))
        for e in trace
        if e.kind == "open_asked" and (first_report is None or e.recorded_at < first_report)
    ]
    return {
        "phase": phase(session),
        "reports": len(proposals),
        "watched": "delay_agreed" in kinds,
        "decided": "decision_watch_started" in kinds
        or any(str(p.state) in ("approved", "changed") for p in proposals),
        "closed": bool(case and case.closed_at),
        "closed_on_step": bool(case and "company step" in (case.closure_reason or "")),
        "flag": case.flag_reason if case else None,
        "asked": asked,
        "questions_to": dict(Counter(asked)),
        "questions_before_report": dict(Counter(asked_before_report)),
        "messages_to": dict(Counter(m["to"] for m in messages)),
        "messages": messages,
        "reports_text": [m["text"] for m in messages if m["to"] == "branch_manager"],
        "transcript": transcript,
        "agent_usd": str(session.cost()),
        "people_usd": str(session.people_cost),
        "hours": round((session.company.state.now() - session.started).total_seconds() / 3600, 2),
    }


# Scoring


def _share(values) -> float:
    if not values:
        return 0.0
    return Counter(values).most_common(1)[0][1] / len(values)


def score(story: dict, tries: list[dict]) -> dict:
    """pass^k (every try), pass@k (any try) and consistency across the tries."""
    graded = [{"checks": checks.check_try(story["expected"], t), "summary": t} for t in tries]
    for one in graded:
        one["passed"] = checks.passed(one["checks"])
    same = {
        "ending": _share([t["phase"] for t in tries]),
        "first_asked": _share([t["asked"][0] if t["asked"] else None for t in tries]),
        "contacted": _share([tuple(sorted(t["messages_to"])) for t in tries]),
    }
    questions = [sum(t["questions_to"].values()) for t in tries]
    costs = [Decimal(t["agent_usd"]) + Decimal(t["people_usd"]) for t in tries]
    return {
        "story": story["story"],
        "approved": story.get("approved", False),
        "tries": graded,
        "pass_all": all(g["passed"] for g in graded),
        "pass_any": any(g["passed"] for g in graded),
        "consistency": round(statistics.mean(same.values()), 2),
        "same": same,
        "questions": [min(questions), max(questions)] if questions else [],
        "usd": [str(min(costs)), str(max(costs))] if costs else [],
        "failed_checks": sorted(
            {c["check"] for g in graded for c in g["checks"] if c["gating"] and not c["passed"]}
        ),
    }


async def run(
    stories, tries: int, output: Path, *, factory, people_for, base_settings, traced=None
) -> list[dict]:
    results = []
    for story in stories:
        summaries = []
        for n in range(tries):
            summaries.append(
                await play_story(
                    story,
                    output / story["story"] / f"try-{n + 1}",
                    factory=factory,
                    people_for=people_for,
                    base_settings=base_settings,
                    traced=traced,
                )
            )
        results.append(score(story, summaries))
    return results


# Wording (informational)


def wording_items(results: list[dict], stories: list[dict]) -> list[dict]:
    """Every outgoing message of every try, with what the grader needs to judge it."""
    by_name = {s["story"]: s for s in stories}
    items = []
    for result in results:
        story = by_name[result["story"]]
        for number, one in enumerate(result["tries"], start=1):
            items.extend(
                wording._items_from_transcript(
                    one["summary"]["transcript"],
                    source_prefix=f"{story['story']} try-{number}",
                    story_name=story["story"],
                    try_num=number,
                    story_doc=story,
                )
            )
    return items


def wording_by_story(summary: dict) -> dict[str, dict]:
    """Per story: messages graded, how many passed all four marks, and the fault codes found."""
    out: dict[str, dict] = {}
    for graded in summary["results"]:
        one = out.setdefault(
            graded["story"], {"messages": 0, "all_four": 0, "errors": 0, "faults": Counter()}
        )
        one["messages"] += 1
        if graded["error"]:
            one["errors"] += 1
            continue
        one["all_four"] += graded["all_passed"]
        for mark in wording.MARKS:
            if fault := graded["marks"][mark].get("fault"):
                one["faults"][fault] += 1
    return {
        story: one | {"faults": dict(sorted(one["faults"].items()))} for story, one in out.items()
    }


async def grade(results: list[dict], stories: list[dict], wording_grader) -> dict:
    """Grade every outgoing message (PAID with a live grader) and add `wording` to each story's
    result. It never changes pass/fail."""
    summary = await wording_grader.grade_all(wording_items(results, stories))
    per_story = wording_by_story(summary)
    for result in results:
        result["wording"] = per_story.get(
            result["story"], {"messages": 0, "all_four": 0, "errors": 0, "faults": {}}
        )
    return summary


# Report


def _wording_lines(results: list[dict], summary: dict) -> list[str]:
    not_graded = f"; not graded: {summary['errors']}" if summary["errors"] else ""
    lines = [
        "",
        "## Wording (grader, informational: never decides pass or fail)",
        "",
        f"Rubric {summary['rubric_version']}, {summary['model']}. Messages passing all four marks: "
        f"{summary['all_four_passed']} of {summary['messages_graded']}{not_graded}; "
        f"USD {summary['total_usd']}. Each message's reasons are in `wording_report.md`.",
        "",
        "| Story | All four pass | Fault codes |",
        "| --- | --- | --- |",
    ]
    for r in results:
        w = r.get("wording") or {}
        faults = ", ".join(
            f"{code} ×{n}" if n > 1 else code for code, n in w.get("faults", {}).items()
        )
        lines.append(
            f"| {r['story']} | {w.get('all_four', 0)} of {w.get('messages', 0)} | {faults} |"
        )
    return lines


def report(results: list[dict], *, draft: bool, wording_summary: dict | None = None) -> str:
    lines = ["# Coordination scorecard", ""]
    if draft:
        lines += [
            "**Draft endings (not approved): this run checks the runner, not the agent.**",
            "",
        ]
    passed = sum(r["pass_all"] for r in results)
    lines += [
        f"Stories passing every try: {passed} of {len(results)}; passing at least once: "
        f"{sum(r['pass_any'] for r in results)}.",
        "",
        "| Story | Every try | At least once | Consistency | Questions | USD | Failed checks |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in results:
        every, once = ("yes" if r[key] else "no" for key in ("pass_all", "pass_any"))
        lines.append(
            f"| {r['story']} | {every} | {once} | {r['consistency']} | {r['questions']} "
            f"| {r['usd']} | {', '.join(r['failed_checks'])} |"
        )
    if wording_summary is not None:
        lines += _wording_lines(results, wording_summary)
    return "\n".join(lines) + "\n"
