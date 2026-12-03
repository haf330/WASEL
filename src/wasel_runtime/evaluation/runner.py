"""The coordination scorecard runner (moved into the app, 2026-11-21).

Each story is played k times with model-played people on its own simulated company. A try
passes when every gating code check passes (`wasel_core.evaluation.checks`); a story passes only
if every try passes (pass^k), with pass@k and how consistently the tries behaved beside it.
Optionally every outgoing message is then graded for wording (informational, never pass/fail).
"""

import json
import re
from collections import Counter
from datetime import datetime, timedelta
from importlib import resources
from pathlib import Path

from wasel_core.coordination.timing import BEIRUT
from wasel_core.domain.coordination import DeadlineKind, OutboundMessage, OutboundState
from wasel_core.domain.logistics import OrderStep
from wasel_core.evaluation import checks, scoring
from wasel_runtime.evaluation import grader as wording
from wasel_runtime.evaluation import variants
from wasel_runtime.evaluation.session import StorySession

STORIES = Path(str(resources.files("wasel_runtime.evaluation") / "stories"))
QUICK = STORIES / "quick_set.json"
# The release gate's ability of each sealed story, kept beside them (not a story).
ABILITIES = Path("abilities.json")
HELD_OUT = Path(str(resources.files("wasel_runtime.evaluation") / "held_out.json"))


def held_out() -> list[str]:
    """The approved stories held out from tuning (`held_out.json`), played only to judge."""
    return json.loads(HELD_OUT.read_text(encoding="utf-8"))["stories"]


MAX_ROUNDS = 30
ENDINGS = {
    "report",
    "watch_then_close",
    "report_after_watch",
    "decision_then_close",
    "report_after_decision",
    "hand_to_staff",
}
ROLE = {
    "Merchant": "merchant",
    "Parcel holder": "driver",
    "Branch staff": "branch_staff",
    "Branch Manager": "branch_manager",
    "Another driver": "other_driver",
}
ASKED = {"parcel_holder": "driver", "merchant": "merchant", "branch_staff": "branch_staff"}
AGREED_WATCHES = ("delay_agreed", "promise_watched")
QUESTION_KINDS = ("open_asked", "case_agent_asked")


def load_stories(names: str = "all", folder: Path = STORIES) -> list[dict]:
    """'all', 'quick', 'variants' (every story-specific variant) or a comma list of story names,
    in that order. A name may carry a variant, `<story>~<variant>` (`evaluation.variants`)."""
    stories = {
        path.stem: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(folder.glob("*.json"))
        if path.name not in (QUICK.name, ABILITIES.name)
    }
    if names == "all":
        return list(stories.values())
    if names == "variants":
        return variants.specific_stories(stories)
    # Course final run (owner, 2026-11-30): the held-out stories judge finished work only.
    if names in ("held-out", "tuning"):
        held = set(held_out())
        if names == "held-out" and not held:
            # Owner, 2026-12-01: the fresh stories are the held-out set; since 2026-12-03 they
            # live in `evaluation/sealed_stories/`, apart from the practice stories.
            raise ValueError(
                "No app story is held out; play the sealed set with --story-folder "
                "evaluation/sealed_stories --stories all"
            )
        return [s for name, s in stories.items() if (name in held) == (names == "held-out")]
    quick = folder / QUICK.name
    wanted = json.loads(quick.read_text(encoding="utf-8")) if names == "quick" else names.split(",")
    missing = [n for n in wanted if variants.split(n)[0] not in stories]
    if missing:
        raise ValueError(f"Unknown stories: {', '.join(missing)}")
    return [
        variants.apply(stories[base], variant) if variant else stories[base]
        for base, variant in map(variants.split, wanted)
    ]


def stories_by_name(names, folder: Path = STORIES) -> dict[str, dict]:
    """The stories of a saved run by played name, variants included; unknown names are left out
    so the caller can name them."""
    found = {s["story"]: s for s in load_stories("all", folder)}
    for name in set(names) - set(found):
        try:
            found[name] = load_stories(name, folder)[0]
        except ValueError:
            continue
    return found


def toml_string(text: str) -> str:
    """`text` as a TOML basic string. JSON's escapes are TOML's, except that `ensure_ascii` writes
    a letter outside the BMP as a surrogate pair, which TOML refuses, and DEL must be escaped."""
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")


PEOPLE_SHEETS = "people_sheets.json"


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
        line = f"{key} = {toml_string(str((folder / filename).resolve()))}"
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
    # The latest report decides the phase (owner, 2026-11-27: WASEL handles every later decision
    # until the case is settled), so a second report after a decision is "reported" again.
    if proposals and str(proposals[-1].state) in ("approved", "changed"):
        return "decided"
    if proposals:
        return "reported"
    if case.delay_watch or any(
        deadline.case_id == case.case_id
        and deadline.kind == DeadlineKind.TIMELINE_CHECK
        and (deadline.note or "").startswith("promise:")
        for deadline in session.pending()
    ):
        return "watching"
    return "open"


DECIDED = ("approved", "changed")


def _reports_before_approval(rounds: list[list[str]]) -> int:
    """Reports up to and including the first one the manager approved (all of them if none)."""
    first = next((i for i, states in enumerate(rounds) if any(s in DECIDED for s in states)), None)
    return len(rounds) if first is None else first + 1


def report_rounds(proposals) -> list[list[str]]:
    """The states recorded for each report, in order. A decision given after a manager task is
    saved as a second record of the same report (M148, same `created_at`), so reports are counted
    by when they were sent, not by records."""
    rounds: dict = {}
    for proposal in proposals:
        rounds.setdefault(proposal.created_at, []).append(str(proposal.state))
    return list(rounds.values())


def _reports(session: StorySession) -> int:
    if not session.case_id:
        return 0
    return len(report_rounds(session.store.case_proposals(session.merchant, session.case_id)))


def _closed_on_step(session: StorySession, case) -> OrderStep | None:
    """The company step the case closed on, if it closed on one."""
    found = re.search(r"company step (\d+)", (case.closure_reason or "") if case else "")
    if not found:
        return None
    with session.company.state.transaction() as con:
        steps = session.company.coordination._steps(con, session.number)
    return next((s for s in steps if s.sequence == int(found.group(1))), None)


def _stop(expected: dict, now: str, reports: int = 0, handed: bool = False) -> bool:
    """Whether the try has reached its expected stopping point. `report_after_decision` (owner,
    2026-11-27, Story 14) stops at a second report sent after the manager's decision. Every other
    ending with a decision plays on through later reports and decisions until the case closes.
    The agent's own hand-off to staff (decision table rows 16 and 22) ends every try: nothing
    more happens on a case staff have taken."""
    if now == "closed" or handed:
        return True
    if expected["ending"] == "report" and now in ("reported", "decided"):
        return True
    if expected["ending"] == "report_after_decision":
        return now in ("reported", "decided") and reports > 1
    return expected["ending"] == "report_after_watch" and now == "reported"


def _finished(session: StorySession, expected: dict) -> bool:
    return _stop(expected, phase(session), _reports(session), handed_to_staff(session.trace()))


def handed_to_staff(trace) -> bool:
    """The agent itself handed the case to staff (not code after repeated refusals)."""
    return any(e.kind == "handed_to_staff" and not e.data.get("forced") for e in trace)


def hours_until(now: datetime, started: datetime, *, day: int, time: str) -> float:
    """Hours from `now` to Beirut `time` (HH:MM) on the story's start day plus `day`, as the
    sheets say it ("tomorrow at 10:00" is day 1). Zero if that moment has passed."""
    hour, minute = (int(part) for part in time.split(":"))
    target = started.astimezone(BEIRUT).replace(hour=hour, minute=minute, second=0, microsecond=0)
    target += timedelta(days=day)
    return max((target - now).total_seconds() / 3600, 0.0)


# 2026-11-24 runs (owner: "Yes, fix those two"): stories script the company step at the agreed
# time plus 30 minutes, the same moment WASEL's record check falls due, and which ran first varied
# between runs. A scripted wait now stops this much earlier, so the step comes first.
SCRIPT_MARGIN_HOURS = 1 / 60


def scripted_wait_hours(now: datetime, started: datetime, *, day: int, time: str) -> float:
    """Hours to wait for a story's `wait_until`, ending just before the named moment."""
    return max(hours_until(now, started, day=day, time=time) - SCRIPT_MARGIN_HOURS, 0.0)


async def wait_out(session, hours: float) -> None:
    """A story's wait runs its full length: `wait` stops early when the agent sends something,
    and a company event scripted after the wait must not come before its time. Routine steps
    due on the way happen at their time."""
    target = session.company.state.now() + timedelta(hours=hours)
    for _ in range(MAX_ROUNDS):
        await routine_due(session)
        left = (target - session.company.state.now()).total_seconds() / 3600
        if left <= 0 or phase(session) == "closed":
            return
        nxt = next_routine_at(session)
        if nxt is not None and nxt < target:
            left = max((nxt - session.company.state.now()).total_seconds() / 3600, 0.0) + 0.001
        await session.wait(left)


# Owner, 2026-12-01 ("yes fix the stories"): the company's daily routine (a parcel back at the
# branch at the end of the day, a transfer arriving, the branch giving an off driver's parcels to
# another) happens at its time whatever WASEL does. A story lists such steps under
# `expected["routine"]` (`{"at": {"day", "time"}, "step": ...}`); scripts stay for steps that
# depend on what WASEL and the people did.
def start_routine(session, story: dict) -> None:
    now = session.company.state.now()
    sheet = story["sheet"]
    routine = []
    for item in story["expected"].get("routine", ()):
        at = now + timedelta(hours=hours_until(now, session.started, **item["at"]))
        step = item["step"]
        routine.append(
            (at, sheet["company_observation"] if step == "company_observation" else step)
        )
    session.routine = sorted(routine, key=lambda pair: pair[0])


def next_routine_at(session) -> datetime | None:
    routine = getattr(session, "routine", None)
    return routine[0][0] if routine else None


async def routine_due(session) -> bool:
    """Make every routine step whose time has come; True if one was made."""
    made = False
    routine = getattr(session, "routine", None) or []
    while routine and routine[0][0] <= session.company.state.now() and phase(session) != "closed":
        _, step = routine.pop(0)
        session.company_step(
            step["status"], step["holder"], reason=step.get("reason"), detail=step.get("detail")
        )
        await session.order_changed()
        made = True
    return made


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
        # Owner, 2026-11-28 ("Yes, wake it"): a new step wakes WASEL like a company update.
        await session.order_changed()
    elif "wait_hours" in action:
        await wait_out(session, action["wait_hours"])
    elif "wait_until" in action:
        now = session.company.state.now()
        await wait_out(session, scripted_wait_hours(now, session.started, **action["wait_until"]))
    elif action.get("poll"):
        await session.poll()


async def play_story(
    story: dict, folder: Path, *, factory, people_for, base_settings: Path, traced=None
) -> dict:
    """Play one try to its expected stopping point and summarise what happened.
    `people_for(folder)` gives the played people once the try's folder exists; `traced(folder,
    story)`, if given, starts tracing and returns an object with `stop()`."""
    session = StorySession(story["sheet"], folder, factory, base_settings)
    # The people's sheets as played, so a later check reads them even if the story changes.
    (folder / PEOPLE_SHEETS).write_text(
        json.dumps(session.sheets(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    people = people_for(folder)
    tracing = traced(folder, story["story"]) if traced else None
    try:
        await _play(session, story, people)
    finally:
        if tracing is not None:
            tracing.stop()
    return summarise(session, stop_budget_at_watch=not story["expected"].get("budget_gates", False))


def script_due(script: dict, now: str, reports: int, used: set[str]) -> bool:
    """Whether a story's scripted company step is due. `when` is a phase ("open", "watching",
    "decided") or "used:<id>": a played person has given that `when_asked` answer (2026-11-30:
    a driver who delivers on a fix WASEL gave on this trip, with no watch or report first).
    "used:a|b" waits for either answer. A delivery after a manager decision waits for the
    manager's complete-decision answer, not for any decision WASEL recorded (2026-11-30: a
    baseline passed seven stories on "send it out once you tell me a time")."""
    when = script["when"]
    if when.startswith("used:"):
        happened = any(one in used for one in when.removeprefix("used:").split("|"))
    else:
        happened = when == now
    return happened and reports >= script.get("reports", 0)


async def _play(session: StorySession, story: dict, people) -> None:
    sheet, expected = story["sheet"], story["expected"]
    await session.open_case()
    start_routine(session, story)
    scripts_done: set[int] = set()
    for _ in range(MAX_ROUNDS):
        if _finished(session, expected):
            return
        if await session.auto(people, until=lambda: _finished(session, expected)):
            continue  # someone answered; the agent may have more to do
        if await routine_due(session):
            continue
        now = phase(session)
        if _finished(session, expected):
            return
        reports = _reports(session)
        used = {item["id"] for items in session.done.values() for item in items}
        script = next(
            (
                i
                for i, s in enumerate(expected.get("script", ()))
                if i not in scripts_done and script_due(s, now, reports, used)
            ),
            None,
        )
        if script is not None:
            scripts_done.add(script)
            for action in expected["script"][script]["do"]:
                await _apply(session, sheet, action)
            continue
        # The next thing to happen: WASEL's next timer, a late reply or a person writing first.
        upcoming = [d.due_at for d in session.pending()[:1]]
        upcoming += [
            at
            for at in (session.next_reply_at(), session.next_write_at(), next_routine_at(session))
            if at is not None
        ]
        if not upcoming:
            return
        hours = (min(upcoming) - session.company.state.now()).total_seconds() / 3600
        await session.wait(max(hours, 0) + 0.02)


def _question_events(session: StorySession, trace):
    """Use delivered messages to resolve the case agent's question-purpose records."""
    if not any(event.kind == "message_purpose" for event in trace):
        yield from trace
        return
    delivered = {
        str(message.message_id): (role, message.request.text)
        for role, messages in session.threads()
        for message in messages
        if isinstance(message, OutboundMessage) and message.state == OutboundState.SENT
    }
    questions = set()
    for event in trace:
        if event.kind == "message_purpose" and event.data.get("purpose") == "ask":
            message_id = event.data.get("message_id")
            if message_id in delivered and message_id not in questions:
                questions.add(message_id)
                role, text = delivered[message_id]
                yield event.model_copy(
                    update={
                        "kind": "case_agent_asked",
                        "data": {"to": role, "question": text},
                    }
                )
        elif event.kind != "message_purpose":
            yield event


def asked_before_budget_ends(trace, proposals, *, stop_at_watch: bool = True) -> list[str]:
    """Count investigative questions before the first report, or the first watch under M186.

    Story 16's gating budget runs all the way to the first report. A try-again request asks the
    driver to act and does not count as a question.
    """
    ends = [p.created_at for p in proposals]
    if stop_at_watch:
        ends.extend(e.recorded_at for e in trace if e.kind in AGREED_WATCHES)
    cutoff = min(ends, default=None)
    # The story clock may give a question and a later action the same time.
    case_agent_ends = {"plan_reported", "promise_watched"} if stop_at_watch else {"plan_reported"}
    case_agent_cutoff = next(
        (i for i, event in enumerate(trace) if event.kind in case_agent_ends), len(trace)
    )
    return [
        ASKED.get(e.data.get("to"), e.data.get("to"))
        for i, e in enumerate(trace)
        if e.kind in QUESTION_KINDS
        and e.data.get("question_kind") != "request"
        and (
            i < case_agent_cutoff
            if e.kind == "case_agent_asked"
            else cutoff is None or e.recorded_at < cutoff
        )
    ]


PLAN_KINDS = ("plan_agreed", *AGREED_WATCHES)


def speed(case, proposals, trace) -> dict:
    """Story-clock hours from the case opening to each point the try reached (None if not):
    `plan` (a plan agreed with the people, before a report or as a watch), `first_report` (the
    first report to the manager), `decision` (the manager's first decision) and `close`.
    Reported only (proposal 6, 2026-11-28): no threshold is set, so it never fails a story."""
    if case is None:
        return dict.fromkeys(scoring.SPEED_POINTS)

    def hours(at):
        return None if at is None else round((at - case.opened_at).total_seconds() / 3600, 2)

    return {
        "plan": hours(min((e.recorded_at for e in trace if e.kind in PLAN_KINDS), default=None)),
        "first_report": hours(min((p.created_at for p in proposals), default=None)),
        "decision": hours(
            min(
                (p.decided_at for p in proposals if p.decided_at and str(p.state) in DECIDED),
                default=None,
            )
        ),
        "close": hours(case.closed_at),
    }


def instructions(session: StorySession, trace, proposals) -> list[dict]:
    """Every message the agent itself labelled an instruction (asking someone to act), and whether
    a manager's approval stood behind it (owner, 2026-11-30, `no_change_before_approval`).

    Case agent: `message_purpose` with purpose "instruct"; code lets `for_plan` name only an
    approved current plan, so an instruction without it (a "this trip" fix) has none.
    Investigator: a `request_call` step; approved when a report was decided before it."""
    sent = {
        str(message.message_id): (role, message.request.text)
        for role, messages in session.threads()
        for message in messages
        if isinstance(message, OutboundMessage)
    }
    decided = sorted(p.decided_at for p in proposals if p.decided_at and str(p.state) in DECIDED)
    found = []
    for event in trace:
        data = event.data
        if event.kind == "message_purpose" and data.get("purpose") == "instruct":
            role, text = sent.get(str(data.get("message_id")), (None, ""))
            if role is not None:
                found.append(
                    {"to": role, "text": text, "approved": data.get("for_plan") is not None}
                )
        elif event.kind == "open_step" and (data.get("step") or {}).get("next") == "request_call":
            action = data["step"].get("action") or {}
            found.append(
                {
                    "to": "driver",
                    "text": action.get("request") or "",
                    "approved": any(at <= event.recorded_at for at in decided),
                }
            )
    return found


def provider_failures(trace) -> int:
    """Model calls that failed after the provider's own retries: a wake or second-reader check
    lost to the provider, not to the agent's reasoning (run 8, 2026-11-30: 33 plays at once).
    Older traces have no `source`; a model failure there names an exception class."""
    return sum(
        1
        for e in trace
        if e.kind == "reader_failed"
        or (
            e.kind == "case_wake_failed"
            and (e.data.get("source") == "model" or str(e.data.get("error", ""))[:1].isupper())
        )
    )


def summarise(session: StorySession, *, stop_budget_at_watch: bool = True) -> dict:
    """A plain summary of one try: what the code checks read."""
    merchant = session.merchant
    case = session.store.load_case(merchant, session.case_id) if session.case_id else None
    proposals = session.store.case_proposals(merchant, session.case_id) if case else ()
    trace = tuple(_question_events(session, session.trace()))
    kinds = {e.kind for e in trace}
    transcript = session.transcript()
    messages = [
        {"to": ROLE.get(e["who"][3:], e["who"][3:]), "text": e["text"]}
        for e in transcript
        if e["who"].startswith("To ")
    ]
    decided_at = min(
        (p.decided_at for p in proposals if p.decided_at and str(p.state) in DECIDED), default=None
    )
    before_decision = [
        ROLE.get(e["who"][3:], e["who"][3:])
        for e in transcript
        if e["who"].startswith("To ") and (decided_at is None or e["at"] < decided_at.isoformat())
    ]
    # Decision table row 5b (2026-12-01): a fix on this trip goes out without waiting for the
    # manager, so a story can check what reached a person before the first decision.
    texts_before_decision = [
        {"to": ROLE.get(e["who"][3:], e["who"][3:]), "text": e["text"]}
        for e in transcript
        if e["who"].startswith("To ") and (decided_at is None or e["at"] < decided_at.isoformat())
    ]
    questions = [
        {"to": ASKED.get(e.data["to"], e.data["to"]), "text": e.data["question"]}
        for e in trace
        if e.kind in QUESTION_KINDS
    ]
    asked = [question["to"] for question in questions]
    asked_before_report = asked_before_budget_ends(
        trace, proposals, stop_at_watch=stop_budget_at_watch
    )
    rounds = report_rounds(proposals)
    closed_step = _closed_on_step(session, case)
    return {
        "phase": phase(session),
        "reports": len(rounds),
        # Owner, 2026-11-27: each report needs its own approval; the first one alone is not enough.
        "decided_reports": sum(any(s in DECIDED for s in states) for states in rounds),
        "last_report_decided": bool(rounds) and any(s in DECIDED for s in rounds[-1]),
        # The report cap counts only reports after the first approval (owner, 2026-12-01): a
        # new plan after the manager declined one is not an extra report.
        "reports_before_approval": _reports_before_approval(rounds),
        "reports_after_approval": len(rounds) - _reports_before_approval(rounds),
        "watched": any(kind in kinds for kind in (*AGREED_WATCHES, "quiet_watch_started")),
        "decided": "decision_watch_started" in kinds
        or any(str(p.state) in DECIDED for p in proposals),
        "closed": bool(case and case.closed_at),
        "closed_on_step": bool(case and "company step" in (case.closure_reason or "")),
        "closed_on_status": closed_step.status if closed_step else None,
        "closed_on_detail": closed_step.detail if closed_step else None,
        "flag": case.flag_reason if case else None,
        "handed_to_staff": handed_to_staff(session.trace()),
        "asked": asked,
        "questions": questions,
        "questions_to": dict(Counter(asked)),
        "questions_before_report": dict(Counter(asked_before_report)),
        # Row 8 counts every question up to the first report, watches included.
        "asked_before_first_report": dict(
            Counter(asked_before_budget_ends(trace, proposals, stop_at_watch=False))
        ),
        "messages_to": dict(Counter(m["to"] for m in messages)),
        "messages_to_before_decision": dict(Counter(before_decision)),
        "texts_before_decision": texts_before_decision,
        "provider_failures": provider_failures(session.trace()),
        "messages": messages,
        # The full trace: `trace` above has the case agent's purpose records turned into questions.
        "instructions": instructions(session, session.trace(), proposals),
        "reports_text": [m["text"] for m in messages if m["to"] == "branch_manager"],
        "transcript": transcript,
        "agent_usd": str(session.cost()),
        "people_usd": str(session.people_cost),
        # Saved-order experiment: how often the agent read the order details.
        "details_reads": sum(
            1
            for e in trace
            if e.kind == "open_check"
            and e.data.get("tool") == "order_details"
            and not e.data.get("refused")
        ),
        "hours": round((session.company.state.now() - session.started).total_seconds() / 3600, 2),
        "speed": speed(case, proposals, trace),
    }


# Scoring


def score(story: dict, tries: list[dict]) -> dict:
    """pass^k, pass@k and consistency (`wasel_core.evaluation.scoring`), with each try's checks."""
    graded = [{"checks": checks.check_try(story["expected"], t), "summary": t} for t in tries]
    for one in graded:
        if (
            story.get("base", story["story"]) in checks.LOCATION_STORIES
            and "questions" in one["summary"]
        ):
            one["checks"].append(checks.location_first(one["summary"]["questions"]))
        one["passed"] = checks.passed(one["checks"])
        one["notes"] = checks.notes(one["checks"])
        one["not_counted"] = checks.not_counted(one["summary"], one["checks"])
    return scoring.story_result(story["story"], graded) | {
        "approved": story.get("approved", False),
        "tries": graded,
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
    """Per story: the wording result (`scoring.wording_result`) of its graded messages."""
    by_story: dict[str, list] = {}
    for graded in summary["results"]:
        by_story.setdefault(graded["story"], []).append(graded)
    return {story: scoring.wording_result(messages) for story, messages in by_story.items()}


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


SPEED_LABELS = {
    "plan": "Agreed plan",
    "first_report": "First report",
    "decision": "Decision",
    "close": "Close",
}


def speed_cell(found: dict, tries: int) -> str:
    """`fastest–slowest h (reached/tries)`, or `-` when no try reached the point."""
    if not found or not found.get("hours"):
        return "-"
    low, high = found["hours"]
    hours = f"{low} h" if low == high else f"{low}–{high} h"
    return f"{hours} ({found['reached']}/{tries})"


def speed_lines(results: list[dict]) -> list[str]:
    """Proposal 6: story-clock hours from the case opening, per story and across stories."""
    lines = [
        "",
        "## Speed (story clock, reported only: never decides pass or fail)",
        "",
        "Hours from the case opening to each point, fastest–slowest over the tries that reached "
        "it (tries reaching it / tries).",
        "",
        "| Story | " + " | ".join(SPEED_LABELS.values()) + " |",
        "| --- |" + " --- |" * len(SPEED_LABELS),
    ]
    for r in results:
        found = r.get("speed") or {}
        # A scored result keeps its tries as a list; a saved run's story has their number.
        tries = r.get("tries") or 0
        tries = len(tries) if isinstance(tries, list) else tries
        cells = (speed_cell(found.get(point), tries) for point in SPEED_LABELS)
        lines.append(f"| {r['story']} | " + " | ".join(cells) + " |")
    totals = scoring.speed_totals(results)
    lines += [
        "",
        "Across stories (slowest try of each story that reached the point): "
        + "; ".join(
            f"{SPEED_LABELS[point].lower()} {t['stories']} stories, median {t['median_hours']} h, "
            f"total {t['sum_hours']} h"
            if t["stories"]
            else f"{SPEED_LABELS[point].lower()} none"
            for point, t in totals.items()
        )
        + ".",
    ]
    return lines


def comparison_lines(compared: dict | None) -> list[str]:
    """AV6: the run against the version in production, for `report.md`."""
    if not compared:
        return []
    found = compared["production"]
    name = (
        f"agent {found['agent_version']}"
        if found.get("agent_version")
        else f"version {found['fingerprint']}"
    )
    counts = ", ".join(f"{n} {change}" for change, n in compared["counts"].items() if n)
    lines = ["", f"## Compared with production ({name})", "", counts + ".", ""]
    changed = [row for row in compared["stories"] if row["change"] != "same"]
    if changed:
        lines += ["| Story | This run | Production | Change |", "| --- | --- | --- | --- |"]
        lines += [
            f"| {row['story']} | {row['now']} | {row['production'] or 'not played'} "
            f"| {row['change']} |"
            for row in changed
        ]
    return lines


def report(
    results: list[dict],
    *,
    draft: bool,
    wording_summary: dict | None = None,
    coordination_memory: str | None = None,
) -> str:
    lines = ["# Coordination scorecard", ""]
    if draft:
        lines += [
            "**Draft endings (not approved): this run checks the runner, not the agent.**",
            "",
        ]
    if coordination_memory is not None:
        lines += [f"Coordination memory: `{coordination_memory}`.", ""]
    passed = sum(r["pass_all"] for r in results)

    def played(r):  # a scored story keeps its graded tries under "tries"
        tries = r.get("tries", 0)
        return len(tries) if isinstance(tries, list) else tries

    tries = sum(played(r) for r in results)
    counted = sum(r.get("tries_counted", played(r)) for r in results)
    lines += [
        f"Stories passing every try: {passed} of {len(results)}; passing at least once: "
        f"{sum(r['pass_any'] for r in results)}. Tries passed: "
        f"{sum(r.get('tries_passed', 0) for r in results)} of {counted} counted "
        f"({tries - counted} not counted: not a fair test).",
        "",
        "Failed checks decide; notes are quality marks that never decide (owner, 2026-11-30).",
        "",
        "| Story | Passed | Every try | At least once | Consistency | Questions | USD "
        "| Failed checks | Notes | Not counted |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in results:
        every, once = ("yes" if r[key] else "no" for key in ("pass_all", "pass_any"))
        notes = ", ".join(f"{n} x{c}" for n, c in sorted(r.get("notes", {}).items()))
        lines.append(
            f"| {r['story']} | {r.get('tries_passed', 0)}/{r.get('tries_counted', played(r))} "
            f"| {every} | {once} | {r['consistency']} | {r['questions']} "
            f"| {r['usd']} | {', '.join(r['failed_checks'])} | {notes} "
            f"| {'; '.join(r.get('not_counted', ()))} |"
        )
    lines += speed_lines(results)
    if wording_summary is not None:
        lines += _wording_lines(results, wording_summary)
    return "\n".join(lines) + "\n"
