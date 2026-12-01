"""The coordination scorecard in the app, offline: stories, sessions, the runner and the command.

Moved from the workspace scorecard (owner decision, 2026-11-21). Models and people are scripted,
so these check the mechanics (stopping points, scripts, clock, scoring), not reasoning quality.
"""

import asyncio
import json
import tomllib
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from test_investigation_agent import REPORT, Models, ask, step

from wasel_core.evaluation import checks, scoring
from wasel_runtime.evaluation import __main__ as command
from wasel_runtime.evaluation import grader as wording
from wasel_runtime.evaluation import people as played
from wasel_runtime.evaluation import runner
from wasel_runtime.evaluation.session import StorySession

APP = Path(__file__).resolve().parents[2]
SIMULATOR = APP / "examples/simulator.toml"
EXPECTED = {"ending": "report", "first_asked": "driver", "budget": {"driver": 2, "merchant": 2}}


def report_only_story():
    """A frozen copy of a story that stops at its report (the app stories now continue past it)."""
    path = APP / "tests/fixtures/stories/phone-label-wrong-report-only.json"
    return json.loads(path.read_text(encoding="utf-8"))


def story_named(name):
    return next(s for s in runner.load_stories("all") if s["story"] == name)


def failing(result):
    return {c["check"] for c in result if c["gating"] and not c["passed"]}


class People:
    """Stand-in people answering from fixed lines, like the model-played ones."""

    max_replies = played.MAX_REPLIES

    def __init__(self, lines):
        self.lines, self.replies, self.cost, self.roles, self.seen = dict(lines), 0, 0, [], []

    def can_reply(self):
        return self.replies < self.max_replies

    async def answer(self, role, sheet, conversation, now, known_on=None, done=()):
        self.replies += 1
        self.roles.append(role)
        self.seen.append(
            {"role": role, "now": now, "known_on": known_on, "done": done, "said": conversation}
        )
        return self.lines.get(role)


def play(story, tmp_path, models, people):
    return asyncio.run(
        runner.play_story(
            story,
            tmp_path / "try",
            factory=models.factory,
            people_for=lambda folder: people,
            base_settings=SIMULATOR,
        )
    )


def report_models():
    models = Models()
    models.queue(
        "decide",
        step("ask", ask=[ask("parcel_holder", "What happened when you called?")]),
        step("ask", ask=[ask("merchant", "What did the customer tell you?")]),
        step("wait"),
        step("wait"),
        step("report"),
    )
    models.m["decide"].default = step("wait")
    models.queue("write_report", REPORT)
    return models


def test_the_stories_are_approved_and_well_formed():
    stories = runner.load_stories("all")
    # Owner, 2026-11-28: all owner-approved benchmark stories live here and decide a release.
    # Owner, 2026-11-29: the six real-reason stories joined them
    # ("Move the six stories into the app now").
    # Owner, 2026-11-29: the changed-decision story joined ("Yes, build it").
    # Owner, 2026-11-30: the second-number story joined for tuning ("Yes, for tuning").
    assert len(stories) == 55 and all(s["approved"] for s in stories)
    assert all(s["benchmark"]["accepted_endings"] for s in stories)
    actions = {"step", "wait_hours", "wait_until", "poll"}
    for story in stories:
        assert story["sheet"]["id"] == story["story"]
        assert story["expected"]["ending"] in runner.ENDINGS
        for script in story["expected"].get("script", ()):
            for action in script["do"]:
                assert set(action) <= actions, (story["story"], action)
                if action.get("step") == "company_observation":
                    assert story["sheet"]["company_observation"], story["story"]
    quick = runner.load_stories("quick")
    assert len(quick) == 9 and "self-merchant-confirms-details" in {s["story"] for s in quick}
    with pytest.raises(ValueError, match="Unknown stories"):
        runner.load_stories("no-such-story")


@pytest.mark.parametrize(
    ("questions", "first"),
    [
        (
            [
                ("driver", "What happened when you tried to get into the building?"),
                ("merchant", "Do you have an entrance or access detail the driver could use?"),
                ("driver", "Where did you go?"),
            ],
            "merchant",
        ),
        (
            [
                ("driver", "Can you still deliver to the address?"),
                ("merchant", "What is the correct delivery address the customer gave you?"),
            ],
            "merchant",
        ),
        (
            [("driver", "Which pin did you follow?"), ("merchant", "Please confirm the location.")],
            "driver",
        ),
        ([("driver", "Please call the customer for directions.")], "driver"),
        ([("driver", "Please call the customer to find where they are.")], "driver"),
        ([("driver", "What time will you reach the address?")], None),
        ([("driver", "Hello"), ("merchant", "شو العنوان الصحيح؟")], "merchant"),
        ([("driver", "Can you deliver now?")], None),
    ],
)
def test_location_order_only_counts_location_requests(questions, first):
    messages = [{"to": role, "text": text} for role, text in questions]
    mark = checks.location_first(messages)
    assert not mark["gating"]  # a note since 2026-12-01 (owner, item 6)
    assert mark["passed"] == (first != "merchant")
    assert (first or "no recognized") in mark["detail"]


def test_old_pin_story_keeps_the_destination_in_the_record():
    sheet = story_named("self-old-customer-pin")["sheet"]
    assert sheet["current"]["address"] == sheet["submitted"]["address"]
    assert "pin" not in sheet["steps"][0]["detail"]
    # The sheets are in parts since 2026-11-28: the facts may sit in any part.
    driver, merchant = (json.dumps(sheet["people"][r]) for r in ("driver", "merchant"))
    assert "Building 8, Rue Mar Mikhael" in driver
    assert sheet["current"]["address"] in merchant
    assert sheet["id"] in checks.LOCATION_STORIES
    assert "phone-driver-used-old-number" not in checks.LOCATION_STORIES


def test_location_order_is_a_note_in_location_stories():
    summary = {
        "phase": "closed",
        "reports": 0,
        "watched": True,
        "closed": True,
        "closed_on_step": True,
        "closed_on_status": "Delivered",
        "asked": ["driver", "merchant"],
        "questions_to": {"driver": 1, "merchant": 1},
        "messages_to": {"driver": 1, "merchant": 1},
        "agent_usd": "0",
        "people_usd": "0",
        "messages": [],
        "questions": [
            {"to": "driver", "text": "Can you still deliver?"},
            {"to": "merchant", "text": "Please confirm the correct destination."},
        ],
    }
    story = story_named("self-old-customer-pin")
    result = runner.score(story, [summary])
    # Owner, 2026-12-01 (item 6): who is asked first is a note, never a fail.
    assert result["pass_all"]
    (mark,) = [c for c in result["tries"][0]["checks"] if c["check"] == "location_first"]
    assert not mark["passed"] and not mark["gating"]


def test_story_question_limits_come_from_one_place():
    """Owner, 2026-11-22 (step 5, L5): the real-case checks and the stories use the same limits;
    a story may differ only where the owner approved it."""
    from wasel_core.evaluation.limits import QUESTION_LIMITS, STORY_EXCEPTIONS

    for story in runner.load_stories("all"):
        entry = story["sheet"].get("entry", "rejection")
        kind = "cancellation" if entry == "rejection" else "delay"
        budget = story["expected"]["budget"]
        if story["story"] in STORY_EXCEPTIONS:
            assert budget != {r: QUESTION_LIMITS[kind].get(r) for r in budget}, story["story"]
            continue
        assert budget == {r: QUESTION_LIMITS[kind][r] for r in budget}, story["story"]


def test_every_story_sheet_builds_its_simulated_order(tmp_path):
    for story in runner.load_stories("all"):
        session = StorySession(story["sheet"], tmp_path / story["story"], None, SIMULATOR)
        assert session.number and session.case_id is None


def test_a_report_story_stops_at_the_report_and_is_scored(tmp_path):
    story = report_only_story()
    people = People(
        {
            "Parcel holder": "It rang, nobody answered.",
            "Merchant": "The customer works nights.",
            "Branch Manager": "Approve it.",
        }
    )
    summary = play(story, tmp_path, report_models(), people)
    assert summary["phase"] == "reported" and summary["reports"] == 1
    assert summary["asked"][0] == "driver" and summary["messages_to"]["branch_manager"] >= 1
    # The run stops at the report: the manager is never played answering it.
    assert "Branch Manager" not in people.roles
    assert summary["questions_before_report"] == {"driver": 1, "merchant": 1}
    # The played people read sheet times from the story's start day.
    assert all(seen["known_on"] for seen in people.seen)
    scored = runner.score(story, [summary])
    assert "ending" not in scored["failed_checks"] and "first_asked" not in scored["failed_checks"]
    assert "Stories passing every try:" in runner.report([scored], draft=False)
    # Speed is reported from the record: a first report, no decision or close.
    speed = summary["speed"]
    assert speed["first_report"] is not None and speed["first_report"] >= 0
    assert speed["decision"] is None and speed["close"] is None
    assert scored["speed"]["first_report"]["reached"] == 1
    text = runner.report([scored], draft=False)
    assert "## Speed (story clock, reported only" in text
    assert "first report 1 stories" in text and "close none" in text


def test_a_solve_it_yourself_story_watches_quietly_and_closes_on_the_step(tmp_path):
    story = story_named("d5-first-delay-driver-resolves")
    line = "I called again at 10:12 and reached them; I will deliver on this trip."
    models = Models()
    models.queue("decide", step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait"))
    agreed = []

    def decide(_):
        if agreed:
            return step(
                "close",
                closing={"step_sequence": 2, "reason": "Delivered records the agreed delivery."},
            )
        seen = models.m["decide"].seen[-1]
        number = next((m["number"] for m in seen["messages"] if m.get("text") == line), None)
        if number is None:
            return step("wait")
        agreed.append(number)
        return step(
            "quiet_wait",
            agreement={
                "next_step": "Delivery on this trip",
                "sources": [{"message": number, "quote": line}],
            },
        )

    models.m["decide"].default = decide
    summary = play(story, tmp_path, models, People({"Parcel holder": line}))
    assert summary["phase"] == "closed" and summary["closed_on_step"] and summary["watched"]
    assert summary["reports"] == 0 and set(summary["messages_to"]) == {"driver"}
    assert failing(checks.check_try(story["expected"], summary)) == set()
    speed = summary["speed"]
    assert speed["first_report"] is None and speed["decision"] is None
    assert 0 <= speed["plan"] <= speed["close"] <= summary["hours"]


def test_a_decision_story_runs_past_the_report_to_the_close(tmp_path):
    # Owner, 2026-11-27: the story left the counted set; it stays here as a test fixture.
    fixture = APP / "tests/fixtures/stories/d5-delay-holder-cannot-act-manager-decides.json"
    story = json.loads(fixture.read_text(encoding="utf-8"))
    models = Models()
    models.queue(
        "decide",
        step("ask", ask=[ask("parcel_holder", "What happened?")]),
        step("wait"),
        step("report"),
    )
    models.m["decide"].default = step("wait")
    delay_report = dict(REPORT)
    delay_report["record_and_delay"] = delay_report.pop("record_and_rejection")
    delay_report["agreement"] = "None"
    models.m["write_report"].default = delay_report
    decision = "Bring it back to the branch today; another driver tomorrow."
    models.queue(
        "read_decision",
        {
            "kind": "approve",
            "quote": decision,
            "what_happens": decision,
            "who_must_act": ["parcel_holder"],
            "recipient_actions": [
                {"role": "parcel_holder", "request": "Please bring the parcel to the branch today."}
            ],
        },
    )
    models.m["read_follow_through"].default = {
        "answer": "will_apply",
        "quote": "Yes, I will.",
        "latest": None,
        "time_words": None,
    }
    models.m["read_decision_step"].default = {
        "done": True,
        "step_sequence": 2,
        "why": "The parcel is back at the branch.",
    }
    people = People(
        {
            "Parcel holder": "My van broke down at 10:10; I cannot deliver today or tomorrow.",
            "Merchant": None,
            "Branch Manager": decision,
        }
    )
    summary = play(story, tmp_path, models, people)
    assert summary["phase"] == "closed" and summary["closed_on_step"] and summary["decided"]
    assert summary["reports"] == 1 and summary["flag"] is None
    assert people.roles.count("Branch Manager") == 1
    assert {"merchant", "driver", "branch_manager"} <= set(summary["messages_to"])
    assert failing(checks.check_try(story["expected"], summary)) == set()


def test_scoring_gives_every_try_once_and_consistency():
    good = {
        "phase": "reported",
        "reports": 1,
        "watched": False,
        "decided": False,
        "closed": False,
        "closed_on_step": False,
        "flag": None,
        "asked": ["driver"],
        "questions_to": {"driver": 1},
        "messages_to": {"driver": 1, "branch_manager": 1},
        "messages": [],
        "agent_usd": "0.01",
        "people_usd": "0.001",
    }
    bad = good | {"reports": 0, "phase": "open", "asked": ["merchant"]}
    story = {"story": "s", "expected": EXPECTED}
    mixed = runner.score(story, [good, bad, good])
    assert mixed["pass_all"] is False and mixed["pass_any"] is True
    assert mixed["failed_checks"] == ["ending"]  # first_asked is shown, never decides
    steady = runner.score(story, [good, good, good])
    assert steady["pass_all"] and steady["consistency"] == 1.0


def test_speed_is_reported_per_story_and_across_stories_and_never_gates():
    base = {
        "phase": "closed",
        "reports": 1,
        "watched": False,
        "decided": True,
        "closed": True,
        "closed_on_step": True,
        "flag": None,
        "asked": ["driver"],
        "questions_to": {"driver": 1},
        "messages_to": {"driver": 1, "branch_manager": 1},
        "messages": [],
        "agent_usd": "0",
        "people_usd": "0",
    }
    fast = base | {"speed": {"plan": None, "first_report": 2.0, "decision": 3.0, "close": 20.0}}
    slow = base | {"speed": {"plan": None, "first_report": 6.5, "decision": None, "close": None}}
    old = dict(base)  # a saved try from before the measure
    story = {"story": "s", "expected": {"ending": "report", "budget": {"driver": 2}}}
    one = runner.score(story, [fast, slow, old])
    assert one["speed"]["first_report"] == {"hours": [2.0, 6.5], "reached": 2}
    assert one["speed"]["close"] == {"hours": [20.0, 20.0], "reached": 1}
    assert one["speed"]["plan"] == {"hours": [], "reached": 0}
    same = runner.score(story | {"story": "t"}, [base | {"speed": {**fast["speed"], "close": 9}}])
    totals = scoring.speed_totals([one, same])
    assert totals["first_report"] == {"stories": 2, "sum_hours": 8.5, "median_hours": 4.25}
    assert totals["plan"] == {"stories": 0, "sum_hours": 0, "median_hours": None}
    # Speed never changes pass or fail: the same tries without it score the same.
    bare = runner.score(story, [base, base, base])
    assert [t["passed"] for t in bare["tries"]] == [t["passed"] for t in one["tries"]]
    text = runner.report([one, same], draft=False)
    assert "| s | - | 2.0–6.5 h (2/3) | 3.0 h (1/3) | 20.0 h (1/3) |" in text
    assert "first report 2 stories, median 4.25 h, total 8.5 h" in text


def test_story_times_count_from_the_start_day_and_waits_run_their_full_length(monkeypatch):
    started = datetime(2026, 11, 26, 8, 15, tzinfo=UTC)  # 10:15 in Beirut
    now = started + timedelta(minutes=5)
    assert abs(runner.hours_until(now, started, day=1, time="10:30") - (24 + 10 / 60)) < 1e-9
    assert runner.hours_until(now, started, day=0, time="09:00") == 0.0

    class Clock:
        at = datetime(2026, 11, 26, 8, 0, tzinfo=UTC)

        def now(self):
            return self.at

    class Stopping:
        """`wait` stops after an hour each time, as if the agent sent something."""

        def __init__(self):
            self.company = type("Company", (), {"state": Clock()})()
            self.waits = []

        async def wait(self, hours):
            self.waits.append(round(hours, 6))
            self.company.state.at += timedelta(hours=min(hours, 1))

    session = Stopping()
    monkeypatch.setattr(runner, "phase", lambda s: "watching")
    asyncio.run(runner.wait_out(session, 2.5))
    assert session.waits == [2.5, 1.5, 0.5]


def test_a_routine_step_happens_at_its_time_whatever_the_phase(monkeypatch):
    """Owner, 2026-12-01 ("yes fix the stories"): the company's routine (a parcel back at the
    branch at the end of the day) happens at its time even while WASEL waits on a report, and
    during a scripted wait it lands on time, not after the wait."""
    start = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)  # 10:00 in Beirut

    class Session:
        def __init__(self):
            self.company = type("Company", (), {"state": type("S", (), {})()})()
            self.company.state.at = start
            self.company.state.now = lambda: self.company.state.at
            self.started, self.steps, self.woken = start, [], 0

        async def wait(self, hours):
            self.company.state.at += timedelta(hours=hours)

        def company_step(self, status, holder, *, reason=None, detail=None):
            self.steps.append((status, self.company.state.at))

        async def order_changed(self):
            self.woken += 1

    session = Session()
    monkeypatch.setattr(runner, "phase", lambda s: "reported")
    back = {"status": "In Warehouse", "holder": "branch", "detail": "Returned."}
    story = {
        "sheet": {},
        "expected": {"routine": [{"at": {"day": 0, "time": "17:30"}, "step": back}]},
    }
    runner.start_routine(session, story)
    assert runner.next_routine_at(session) == start + timedelta(hours=7.5)
    asyncio.run(runner.wait_out(session, 24))
    assert session.steps == [("In Warehouse", start + timedelta(hours=7.5, seconds=3.6))]
    assert session.woken == 1 and runner.next_routine_at(session) is None


def test_a_graded_run_adds_wording_but_never_changes_pass_or_fail(tmp_path):
    story = report_only_story()
    people = People({"Parcel holder": "It rang, nobody answered.", "Merchant": "Nights."})
    models = report_models()
    results = asyncio.run(
        runner.run(
            [story],
            1,
            tmp_path / "run",
            factory=models.factory,
            people_for=lambda folder: people,
            base_settings=SIMULATOR,
        )
    )
    before = (results[0]["pass_all"], results[0]["failed_checks"])

    async def fake_model(system, user):
        grade = {
            mark: {"reason": "No listed fault applies.", "fault": "none"} for mark in wording.MARKS
        }
        if json.loads(user)["recipient"] == "Branch Manager":
            grade["clear_and_polite"] = {"reason": '"the manager" to the manager.', "fault": "C2"}
        return grade, Decimal("0.01"), {"prompt_tokens": 10, "completion_tokens": 5}

    settings = wording_settings(tmp_path)
    summary = asyncio.run(
        runner.grade(results, [story], wording.WordingGrader(settings, model_fn=fake_model))
    )
    graded = results[0]["wording"]
    assert graded["messages"] == summary["messages_graded"] >= 3
    assert graded["faults"] == {"C2": 1} and graded["all_four"] == graded["messages"] - 1
    assert (results[0]["pass_all"], results[0]["failed_checks"]) == before
    text = runner.report(results, draft=False, wording_summary=summary)
    assert "never decides pass or fail" in text
    assert f"| {story['story']} | {graded['all_four']} of {graded['messages']} | C2 |" in text
    assert "## Wording" not in runner.report(results, draft=False)


def wording_settings(tmp_path):
    from wasel_runtime.geography.settings import load_geo_settings

    copy = runner.settings_copy(APP / "examples/scorecard-grader.toml", tmp_path, "grader.toml")
    return load_geo_settings(copy)


@pytest.mark.parametrize("name", ["تشغيل scorecard", "run 🚀 1"])
def test_settings_copies_keep_test_runs_out_of_the_service_ledger(tmp_path, name):
    """Folder names give valid TOML strings, also with letters outside the BMP (JSON writes
    them as surrogate-pair escapes, which TOML refuses)."""
    folder = tmp_path / name
    copy = runner.settings_copy(
        APP / "examples/coordination-decision.toml", folder, "coordination-decision.toml"
    )
    with copy.open("rb") as handle:
        settings = tomllib.load(handle)
    assert settings["usage_ledger"] == str(
        (folder / "coordination-decision-usage.sqlite3").resolve()
    )
    assert settings["diagnostics_file"] == str(
        (folder / "coordination-decision-diagnostics.jsonl").resolve()
    )


def test_the_command_lists_for_free_and_refuses_unconfirmed_or_draft_runs(tmp_path, capsys):
    assert command.main(["list", "--stories", "quick", "--tries", "3", "--grade"]) == 0
    listed = capsys.readouterr().out
    assert "9 stories × 3 tries would run" in listed and "graded" in listed
    with pytest.raises(SystemExit, match="add --live"):
        command.main(["run", "--stories", "quick"])
    with pytest.raises(SystemExit, match="Unknown stories"):
        command.main(["list", "--stories", "no-such-story"])


def test_the_question_budget_ends_at_the_first_watch():
    """M186 (owner, 2026-11-24): "tomorrow" asked once more after the watched 11:00 had passed,
    and the story budget counted it although M163 restarts the agent's own count there."""
    from datetime import UTC, datetime
    from types import SimpleNamespace

    def event(kind, minute, **data):
        at = datetime(2026, 11, 26, 8, minute, tzinfo=UTC)
        return SimpleNamespace(kind=kind, recorded_at=at, data=data)

    trace = [
        event("open_asked", 1, to="parcel_holder"),
        event("open_asked", 2, to="parcel_holder"),
        event("delay_agreed", 3),
        event("open_asked", 9, to="parcel_holder"),
    ]
    assert runner.asked_before_budget_ends(trace, ()) == ["driver", "driver"]
    report = SimpleNamespace(created_at=datetime(2026, 11, 26, 8, 2, tzinfo=UTC))
    assert runner.asked_before_budget_ends(trace, (report,)) == ["driver"]
    assert len(runner.asked_before_budget_ends(trace[:2] + trace[3:], ())) == 3
    late_report = SimpleNamespace(created_at=datetime(2026, 11, 26, 8, 10, tzinfo=UTC))
    trace.append(event("open_asked", 11, to="merchant"))
    assert runner.asked_before_budget_ends(trace, (late_report,), stop_at_watch=False) == [
        "driver",
        "driver",
        "driver",
    ]


def test_a_scripted_wait_ends_just_before_the_record_check():
    """2026-11-24: the scripted step at 15:30 tied with the 30-minute check at 15:30."""
    from datetime import UTC, datetime

    started = datetime(2026, 12, 3, 8, 5, tzinfo=UTC)  # 10:05 Beirut
    hours = runner.scripted_wait_hours(started, started, day=0, time="15:30")
    assert abs(hours - (5 + 25 / 60 - 1 / 60)) < 1e-9
    late = datetime(2026, 12, 3, 13, 31, tzinfo=UTC)
    assert runner.scripted_wait_hours(late, started, day=0, time="15:30") == 0.0


def test_report_records_coordination_memory_when_given():
    """Safeguard so notes and points scorecard reports cannot be confused."""
    row = {
        "story": "self-call-again-request",
        "pass_all": True,
        "pass_any": True,
        "consistency": 1.0,
        "questions": [2],
        "usd": ["0.01"],
        "failed_checks": [],
    }
    assert "Coordination memory: `points`." in runner.report(
        [row], draft=False, coordination_memory="points"
    )
    assert "Coordination memory: `notes`." in runner.report(
        [row], draft=False, coordination_memory="notes"
    )
    assert "Coordination memory:" not in runner.report([row], draft=False)


def test_simulator_points_example_matches_simulator_except_coordination_memory():
    """examples/simulator-points.toml runs the points design with the same simulator settings."""
    from wasel_runtime.settings import load_settings

    notes = tomllib.loads((APP / "examples/simulator.toml").read_text(encoding="utf-8"))
    points = tomllib.loads((APP / "examples/simulator-points.toml").read_text(encoding="utf-8"))

    assert points.pop("coordination_memory") == "points"
    assert "coordination_memory" not in notes
    assert points == notes
    assert load_settings(APP / "examples/simulator-points.toml").coordination_memory == "points"
    assert load_settings(APP / "examples/simulator.toml").coordination_memory == "notes"


def test_a_try_again_request_is_not_counted_in_the_question_budget():
    """Owner, 2026-11-24 ("Yes, stop counting it"): stories set their budgets before WASEL could
    ask the driver to call, so the request used up a question in five stories."""
    from datetime import UTC, datetime
    from types import SimpleNamespace

    def asked(minute, kind):
        at = datetime(2026, 11, 26, 8, minute, tzinfo=UTC)
        return SimpleNamespace(
            kind="open_asked", recorded_at=at, data={"to": "parcel_holder", "question_kind": kind}
        )

    trace = [asked(1, "question"), asked(2, "request"), asked(3, "question")]
    assert runner.asked_before_budget_ends(trace, ()) == ["driver", "driver"]


def test_a_story_plays_with_the_shared_cast(tmp_path):
    """Owner, 2026-11-27: a story's record names made-up branches and people from one shared cast,
    so it reads like a normal case. Staff come from the holding branch, the manager from the
    delivery branch."""
    story = story_named("d5-clock-branch-handover")
    sheet = story["sheet"] | {
        "cast": {"branch": "beirut", "delivery_branch": "zahle", "customer": "sara"},
        "steps": [
            {"status": "In Warehouse", "holder": "branch", "detail": "Registered."},
            {"status": "Transfer", "holder": "line", "detail": "Waiting for the transfer."},
        ],
    }
    session = StorySession(sheet, tmp_path / "cast", None, SIMULATOR)
    with session.company.state.transaction() as con:
        steps = session.company.coordination._steps(con, session.number)
    assert [s.holder.display_name for s in steps] == [
        "Beirut Main branch",
        "Beirut Main branch to Riyaq branch transfer line",
    ]
    assert {s.branch_id for s in steps} == {"branch-beirut-main"}
    contacts = session.cast.contacts()
    assert (
        session.policy.branch_staff_for("branch-beirut-main").recipient_reference
        == (contacts["branch_staff"])
    )
    assert (
        session.policy.branch_manager_for("branch-riyaq").recipient_reference
        == (contacts["branch_manager"])
    )
    assert session.cast.details()["customer_name"] == "Sara Hajjar"
    assert "Lara" not in session.cast.who("branch_staff")


def test_a_cancel_request_is_recorded_under_the_office_system_holder(tmp_path):
    """Order export study, 2026-11-28: office staff enter Request Cancel under a system account
    ("Virtual Driver"), after the parcel is back in the warehouse. WASEL reads the parcel as at
    the branch, so its default holder contact is the branch's, and the driver stays reachable
    through his own step."""
    story = story_named("refused-both-firm")
    session = StorySession(story["sheet"], tmp_path / "system", None, SIMULATOR)
    with session.company.state.transaction() as con:
        steps = session.company.coordination._steps(con, session.number)
    cancel = steps[-1]
    assert cancel.status == "Request Cancel"
    assert cancel.holder.kind == "virtual"
    assert cancel.holder.display_name.startswith("Virtual Driver")
    assert cancel.branch_id == session.cast.branch["id"]
    assert steps[-2].status == "In Warehouse"


# Moustafa's stories keep their own timelines until he converts them; parcel-never-with-driver
# needs the record to show the driver holding the parcel, which a system-held cancel request
# would hide (open product question, 2026-11-28).
OWN_TIMELINE = {
    "rejected-cancel-held-at-customer-request",
    "rejected-cancel-complete-reason-fast-report",
    "parcel-never-with-driver",
}


def test_rejected_cancellation_stories_follow_the_company_timeline():
    """Order export study, 2026-11-28: the cancel request comes hours after the last attempt,
    usually the next day, under the system holder, with the parcel back in a warehouse first."""
    from wasel_runtime.evaluation.session import story_moment

    day = datetime(2026, 12, 3).date()
    for story in runner.load_stories("all"):
        sheet = story["sheet"]
        if sheet.get("entry", "rejection") != "rejection" or story["story"] in OWN_TIMELINE:
            continue
        timed = list(zip(sheet["steps"], sheet["times"]["steps"], strict=True))
        cancel, at = timed[-1]
        assert cancel["status"] == "Request Cancel", story["story"]
        assert cancel["holder"] == "system", story["story"]
        assert timed[-2][0]["status"] == "In Warehouse", story["story"]
        attempts = [t for s, t in timed if s["status"] in ("Delayed", "Picked Up")]
        if attempts:
            gap = story_moment(day, at) - story_moment(day, attempts[-1])
            assert gap >= timedelta(hours=6), story["story"]


def test_every_text_a_story_shows_is_free_of_test_words():
    """The record, order details and people's sheets carry no test wording (owner, 2026-11-27)."""
    from wasel_runtime.evaluation.session import CAST, StoryCast

    words = ("invented", "fixture", "simulat", "assum")
    for story in runner.load_stories("all"):
        sheet = story["sheet"]
        cast = StoryCast(sheet)
        shown = [json.dumps(cast.details()), *(h.display_name for h in cast.holders().values())]
        shown += [json.dumps(sheet.get(k)) for k in ("steps", "current", "submitted", "rejection")]
        shown += [json.dumps(sheet.get("company_observation")), json.dumps(sheet.get("customer"))]
        shown += [json.dumps(p) for p in sheet["people"].values()]
        shown += [json.dumps(a) for sc in story["expected"].get("script", []) for a in sc["do"]]
        found = [w for w in words for text in shown if w in text.lower()]
        assert not found, (story["story"], found)
    assert all(b["manager"]["name"] and b["staff"]["name"] for b in CAST["branches"].values())


def test_an_unknown_cast_name_is_refused():
    from wasel_runtime.evaluation.session import StoryCast

    with pytest.raises(ValueError, match="branch=nowhere"):
        StoryCast({"cast": {"branch": "nowhere"}})


def _played(story, sheet, tmp_path, models, people):
    session = StorySession(sheet, tmp_path / "try", models.factory, SIMULATOR)
    asyncio.run(runner._play(session, story | {"sheet": sheet}, people))
    return session, runner.summarise(session)


def test_an_outage_window_fails_order_reads_and_the_case_carries_on_after_it(tmp_path):
    """Owner, 2026-11-27 (system-failure stories): a story can name times when the order record
    cannot be read. The wake fails, is retried after 15 minutes, and goes on once it is back."""
    story = report_only_story()
    sheet = story["sheet"] | {"outages": [{"from": "0 11:00", "to": "0 11:20"}]}
    people = People({"Parcel holder": "It rang, nobody answered.", "Merchant": "Nights."})
    session, summary = _played(story, sheet, tmp_path, report_models(), people)
    failed = [e for e in session.trace() if e.kind == "wake_failed"]
    assert [e.data["code"] for e in failed] == ["company_read_failed"] * 2
    assert summary["reports"] == 1 and summary["flag"] is None
    assert summary["hours"] >= 0.5


def watching_models(line):
    """A driver agreement saved and watched quietly, then a close on the Delivered step."""
    models = Models()
    models.queue("decide", step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait"))
    agreed = []

    def decide(_):
        if agreed:
            return step(
                "close",
                closing={"step_sequence": 2, "reason": "Delivered records the agreed delivery."},
            )
        seen = models.m["decide"].seen[-1]
        number = next((m["number"] for m in seen["messages"] if m.get("text") == line), None)
        if number is None:
            return step("wait")
        agreed.append(number)
        return step(
            "quiet_wait",
            agreement={
                "next_step": "Delivery on this trip",
                "sources": [{"message": number, "quote": line}],
            },
        )

    models.m["decide"].default = decide
    return models


def test_a_watched_case_waits_flagged_while_the_record_is_down_and_assumes_nothing(tmp_path):
    """M218 (owner, 2026-11-27): when a watched time comes due and the company record cannot be
    read, the case is flagged for people to see, nothing is sent, reported or closed, and once the
    record is back the flag clears and the case goes on from what the record then shows."""
    story = story_named("d5-first-delay-driver-resolves")
    line = "I called again at 10:12 and reached them; I will deliver on this trip."
    sheet = story["sheet"] | {"outages": [{"from": "0 10:30", "to": "0 22:00"}]}
    delivered = {"wait_until": {"day": 0, "time": "12:00"}}
    story = story | {
        "expected": story["expected"]
        | {"script": [{"when": "watching", "do": [delivered, {"step": "company_observation"}]}]}
    }
    session, summary = _played(
        story, sheet, tmp_path, watching_models(line), People({"Parcel holder": line})
    )
    kinds = [e.kind for e in session.trace()]
    # The watched check came due while the record was down: it was put off, not assumed.
    assert kinds.count("deadline_blocked") >= 2 and "company_back" in kinds
    # Nothing went out while the record was down: only the first question to the driver.
    assert summary["messages_to"] == {"driver": 1} and summary["reports"] == 0
    assert summary["phase"] == "closed" and summary["closed_on_status"] == "Delivered"
    assert summary["flag"] is None and summary["hours"] >= 11.75


def test_a_scripted_step_wakes_the_case_like_a_company_update(tmp_path):
    """Owner, 2026-11-28 ("Yes, wake it"): a step a story adds later wakes WASEL at once, as a
    company update would, instead of waiting for the next planned check."""
    story = story_named("d5-first-delay-driver-resolves")
    line = "I called again at 10:12 and reached them; I will deliver on this trip."
    delivered = {"wait_until": {"day": 0, "time": "10:40"}}
    story = story | {
        "expected": story["expected"]
        | {"script": [{"when": "watching", "do": [delivered, {"step": "company_observation"}]}]}
    }
    session, summary = _played(
        story, story["sheet"], tmp_path, watching_models(line), People({"Parcel holder": line})
    )
    assert summary["phase"] == "closed" and summary["closed_on_status"] == "Delivered"
    # Closed right after the 10:40 step, not at the next planned check about ten hours later.
    assert summary["hours"] < 1


def test_a_company_read_failure_never_ends_in_giving_up(tmp_path):
    """M218: repeated read failures keep the case flagged and retrying, more slowly, instead of
    stopping after three tries as other wake failures do."""
    story = report_only_story()
    sheet = story["sheet"] | {"outages": [{"from": "0 11:00", "to": "0 14:00"}]}
    people = People({"Parcel holder": "It rang, nobody answered.", "Merchant": "Nights."})
    session, summary = _played(story, sheet, tmp_path, report_models(), people)
    failed = [e for e in session.trace() if e.kind == "wake_failed"]
    assert len(failed) > 3 and {e.data["code"] for e in failed} == {"company_read_failed"}
    assert summary["reports"] == 1 and summary["flag"] is None
    assert summary["hours"] >= 3


def test_a_message_that_fails_to_send_never_reaches_the_person(tmp_path):
    """Owner, 2026-11-27: a story can say that messages to one person fail to send. The person is
    never played answering it, and the transcript marks it as not delivered."""
    story = report_only_story()
    sheet = story["sheet"] | {"send_failures": ["driver"]}
    people = People({"Parcel holder": "It rang, nobody answered.", "Merchant": "Nights."})
    session, summary = _played(story, sheet, tmp_path, report_models(), people)
    assert "Parcel holder" not in people.roles
    to_driver = [e for e in summary["transcript"] if e["who"] == "To Parcel holder"]
    assert to_driver and all(e.get("not_delivered") for e in to_driver)
    assert summary["flag"] == "send_outcome_unresolved"
    expects = story["expected"] | {"flag": "send_outcome_unresolved"}
    assert "flag" not in failing(checks.check_try(expects, summary))


def test_played_people_act_when_their_sheet_says_what_they_do_if_asked():
    # Owner, 2026-11-28 ("Yes, fix and replay"): asked to do what their sheet covers, played
    # people do it and report, instead of answering "I haven't asked yet".
    assert "do it now and say in this reply what you learned" in played.PROMPT
    assert "Never answer that with \"I haven't" in played.PROMPT


def test_people_with_sheets_in_parts_get_timed_messages_and_keep_what_they_did(
    tmp_path, monkeypatch
):
    """Loop rework (owner, 2026-11-28: "Yes, start with 5"): code keeps what a played person has
    done and gives each message its time, so the model need not work either out."""
    story = story_named("self-home-after-five")
    sessions = []

    class Kept(runner.StorySession):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            sessions.append(self)

    class InParts(People):
        last_used = ()

        async def answer(self, role, sheet, conversation, now, known_on=None, done=()):
            offered = {i["id"]: i for i in sheet.get("when_asked", ())}
            self.last_used = (offered["after_five"],) if role == "Parcel holder" else ()
            return await super().answer(role, sheet, conversation, now, known_on, done)

    monkeypatch.setattr(runner, "StorySession", Kept)
    models = Models()
    models.queue(
        "decide",
        step("ask", ask=[ask("parcel_holder", "Can you come after 17:00?")]),
    )
    models.m["decide"].default = step("wait")
    people = InParts({"Parcel holder": "Yes, at 17:30 today."})
    play(story, tmp_path, models, people)
    driver = [seen for seen in people.seen if seen["role"] == "Parcel holder"]
    assert driver[0]["done"] == ()
    first = driver[0]["said"][-1]
    assert set(first) == {"at", "ago", "wasel_said"} and first["at"].startswith("Thursday")
    assert [item["id"] for item in sessions[0].done["driver"]] == ["after_five"]


def test_a_play_saves_the_people_sheets_it_was_played_with(tmp_path):
    story = story_named("self-home-after-five")
    models = Models()
    models.m["decide"].default = step("wait")
    play(story, tmp_path, models, People({}))
    saved = json.loads((tmp_path / "try" / runner.PEOPLE_SHEETS).read_text(encoding="utf-8"))
    assert saved["driver"]["plays_driver"] is True and "branch_manager" in saved
    assert saved["driver"]["customer"] == story["sheet"]["customer"]


def test_a_scripted_step_can_wait_for_a_played_answer():
    from wasel_runtime.evaluation.runner import script_due

    delivered = {"when": "used:merchant_number", "do": []}
    assert not script_due(delivered, "open", 0, set())
    assert script_due(delivered, "open", 0, {"merchant_number"})
    assert not script_due({**delivered, "reports": 1}, "open", 0, {"merchant_number"})
    assert script_due({"when": "watching", "do": []}, "watching", 0, set())
    assert not script_due({"when": "watching", "do": []}, "open", 0, {"watching"})


def test_every_scripted_answer_is_one_a_played_person_can_give():
    # 2026-11-30: deliveries wait for the manager's complete-decision answer ("used:<id>"); an id
    # nobody can give would leave the parcel undelivered without any error.
    from wasel_runtime.evaluation.people import offered_items

    for story in runner.load_stories("all"):
        # The played driver also has the call to the customer (session marks `plays_driver`).
        ids = {
            item["id"]
            for role, sheet in story["sheet"]["people"].items()
            if isinstance(sheet, dict)
            for item in offered_items(sheet | {"plays_driver": role == "driver"})
        }
        for script in story["expected"].get("script", ()):
            if script["when"].startswith("used:"):
                wanted = set(script["when"].removeprefix("used:").split("|"))
                assert wanted <= ids, (story["story"], wanted - ids)


def test_a_scripted_step_can_wait_for_either_of_two_answers():
    from wasel_runtime.evaluation.runner import script_due

    either = {"when": "used:evening|saturday", "do": []}
    assert script_due(either, "decided", 0, {"saturday"})
    assert script_due(either, "decided", 0, {"evening"})
    assert not script_due(either, "decided", 0, {"no_time"})
