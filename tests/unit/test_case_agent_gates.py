"""Loop rework step 3 (owner, 2026-11-28): the case agent's tools and the seven hard limits.

Pure checks on hand-built case files; no model and no store. Each test names the limit.
"""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from wasel_core.coordination.case_agent import tools as t
from wasel_core.coordination.case_agent.gates import Gates, Wake, _quote_in
from wasel_core.coordination.case_agent.times import work_out
from wasel_core.coordination.case_file import (
    CaseFile,
    Fact,
    Line,
    Person,
    Plan,
    Question,
    Step,
    Watch,
)
from wasel_core.failures import REFUSAL_CODES

NOW = datetime(2026, 12, 3, 13, 40, tzinfo=UTC)  # Thursday 15:40 Beirut


def line(n, by, text):
    return Line(number=n, said_by=by, text=text, at="Thursday 03 December, 15:00", ago="40 min ago")


def person(pid, role, lines=(), in_a_row=0, today=0, without_fact=0):
    return Person(
        id=pid,
        who=f"{role} ({pid})",
        role=role,
        language="English",
        state="they_wait_for_us",
        unanswered_in_a_row=in_a_row,
        replies_without_fact=without_fact,
        messages_today=today,
        conversation=tuple(lines),
    )


def case_file(*, people=None, plans=(), questions=(), steps=None):
    driver = person(
        "d",
        "driver",
        [line(1, "WASEL", "What happened at the door?"), line(2, "them", "Nobody answered at 10")],
    )
    merchant = person("m", "merchant", [line(3, "them", "The customer works until 5pm")])
    manager = person(
        "bm",
        "Branch Manager",
        [line(4, "WASEL", "Report"), line(5, "them", "Ok approved, go at 6")],
    )
    return CaseFile(
        order="SIM-1",
        now="Thursday 03 December, 15:40",
        woken_because="reply",
        changed_since_last_wake=(),
        steps=steps
        or (Step(number=1, status="Delayed", holder="Invented Driver", at="x", ago="y"),),
        usual_wait=None,
        people=people or (driver, merchant, manager),
        facts=(
            Fact(
                id="F1",
                text="Nobody answered",
                said_by="driver (d)",
                message=2,
                quote="Nobody answered",
                at="x",
            ),
            Fact(
                id="F2",
                text="Customer works until 5",
                said_by="merchant (m)",
                message=3,
                quote="until 5pm",
                at="x",
            ),
        ),
        replaced_facts_hidden=0,
        questions=questions,
        plans=plans,
        promises=(),
        timers=(),
        note=None,
        note_written=None,
        earlier_cases=(),
    )


def plan(state, number=1, changed=()):
    return Plan(number=number, state=state, text="Try after 5", made="x", changed_since=changed)


def send(**fields):
    base = {"to": "d", "text": "Can you try again after 5?", "purpose": "ask", "expects": "yes_no"}
    return t.SendMessage(**(base | fields))


def code(gates, name, call):
    refusal = gates.check(name, call)
    return None if refusal is None else refusal.code


def test_every_tool_is_listed_once_with_a_description_and_a_stable_version():
    specs = t.tool_specs()
    assert [s["name"] for s in specs] == list(t.TOOLS)
    assert all(s["description"] and s["parameters"]["type"] == "object" for s in specs)
    assert t.tools_version() == t.tools_version()
    assert t.tools_version().startswith("case-tools:")


def test_every_refusal_code_is_in_the_failure_catalogue():
    source = t.__file__.replace("tools.py", "gates.py")
    text = open(source, encoding="utf-8").read()
    import re

    for found in re.findall(r'refuse\(\s*"([a-z_]+)"', text):
        assert found in REFUSAL_CODES, found


def test_limit_1_never_a_customer():
    gates = Gates(case_file(), NOW, customers=frozenset({"03 222333"}))
    assert code(gates, "send_message", send(to="03 222333")) == "customer_contact"
    assert code(gates, "send_message", send(to="someone")) == "unknown_person"


def test_limit_2_branch_actions_need_the_current_approved_plan():
    instruct = send(purpose="instruct", text="Please deliver at 6", facts=["F2"])
    assert code(Gates(case_file(), NOW), "send_message", instruct) == "plan_needed"
    with_plan = instruct.model_copy(update={"for_plan": 1})
    assert code(Gates(case_file(plans=(plan("proposed"),)), NOW), "send_message", with_plan) == (
        "plan_not_approved"
    )
    two = (plan("approved", 1), plan("approved", 2))
    assert code(Gates(case_file(plans=two), NOW), "send_message", with_plan) == "plan_out_of_date"
    assert code(Gates(case_file(plans=(plan("approved"),)), NOW), "send_message", with_plan) is None


def test_limit_2_small_fixes_on_this_trip_need_no_approval():
    fix = send(purpose="instruct", text="Please call her again now", this_trip=True, facts=["F1"])
    assert code(Gates(case_file(), NOW), "send_message", fix) is None
    to_manager = fix.model_copy(update={"to": "bm"})
    assert code(Gates(case_file(), NOW), "send_message", to_manager) == "manager_channel"


def test_limit_3_no_repeat_of_an_answered_question():
    asked = Question(
        message=1,
        to="driver (d)",
        text="What happened at the door?",
        asked="x",
        expects="fact",
        state="answered",
        reply=2,
    )
    gates = Gates(case_file(questions=(asked,)), NOW)
    assert code(gates, "send_message", send(text="What happened at the door?")) == (
        "repeat_question"
    )
    assert code(gates, "send_message", send(text="Is the parcel still with you?")) is None


def test_limit_4_message_pace():
    busy = case_file(people=(person("d", "driver", in_a_row=2), person("m", "merchant")))
    assert code(Gates(busy, NOW), "send_message", send()) == "pace_unanswered"
    full_day = case_file(people=(person("d", "driver", today=5),))
    assert code(Gates(full_day, NOW), "send_message", send()) == "pace_daily"
    # Within one wake the counts grow with what this wake sent.
    gates = Gates(case_file(people=(person("d", "driver", in_a_row=1),)), NOW)
    gates.wake.sent.append(("d", "Hello?"))
    assert code(gates, "send_message", send()) == "pace_unanswered"


def test_limit_4_an_approved_plan_is_never_held_by_pace():
    busy = case_file(
        people=(person("d", "driver", in_a_row=3, today=6),), plans=(plan("approved"),)
    )
    go = send(
        purpose="instruct", text="The branch approved: deliver at 6", for_plan=1, facts=["F2"]
    )
    assert code(Gates(busy, NOW), "send_message", go) is None


def test_limit_4_the_manager_gets_one_report_and_two_updates():
    pending = case_file(plans=(plan("proposed"),))
    report = t.ReportPlan(what_happened="x", plan="y", decision_needed="z", facts=["F1"])
    assert code(Gates(pending, NOW), "report_plan", report) == "plan_pending"
    # An out-of-date plan is still open with the manager: a second report would be a second
    # open plan (tuning run 3, 2026-11-30).
    stale = case_file(plans=(plan("out_of_date", changed=("company step 2: In Warehouse",)),))
    assert code(Gates(stale, NOW), "report_plan", report) == "plan_pending"
    assert (
        code(
            Gates(stale, NOW),
            "update_manager",
            update := t.UpdateManager(
                text="It is back at the branch", why_it_changes_the_decision="moved", facts=["F2"]
            ),
        )
        is None
    )
    update = t.UpdateManager(
        text="The customer can take it at 6", why_it_changes_the_decision="time", facts=["F2"]
    )
    assert code(Gates(pending, NOW), "update_manager", update) is None
    two = (plan("proposed").model_copy(update={"manager_updates": 2}),)
    quiet = person("bm", "Branch Manager", [line(4, "WASEL", "Report"), line(6, "WASEL", "News")])
    unasked = case_file(plans=two, people=[quiet])
    assert code(Gates(unasked, NOW), "update_manager", update) == "manager_updates"
    # Owner, 2026-11-30: answering the manager's own question or task does not count.
    asked = person("bm", "Branch Manager", [line(4, "WASEL", "Report"), line(6, "them", "Why?")])
    assert code(Gates(case_file(plans=two, people=[asked]), NOW), "update_manager", update) is None
    # Owner, 2026-12-01: one answer per manager message; a second waits for news.
    answered = person(
        "bm",
        "Branch Manager",
        [line(4, "WASEL", "Report"), line(6, "them", "Why?"), line(7, "WASEL", "Not known")],
    )
    again = case_file(plans=(plan("proposed"),), people=[answered])
    assert code(Gates(again, NOW), "update_manager", update) == "manager_nothing_new"
    driver_news = person("d", "driver", [line(8, "them", "The customer answered now")])
    news = case_file(plans=(plan("proposed"),), people=[answered, driver_news])
    assert code(Gates(news, NOW), "update_manager", update) is None
    same_wake = Gates(case_file(plans=(plan("proposed"),), people=[asked]), NOW)
    same_wake.wake.sent.append(("bm", "Not known"))
    assert code(same_wake, "update_manager", update) == "manager_nothing_new"
    assert code(Gates(case_file(), NOW), "update_manager", update) == "no_plan"
    # Decision table row 21: news inside what was approved is an update after the decision.
    decided = case_file(plans=(plan("approved"),))
    assert code(Gates(decided, NOW), "update_manager", update) is None
    declined = case_file(plans=(plan("declined"),))
    assert code(Gates(declined, NOW), "update_manager", update) == "no_plan"


def test_limit_5_close_only_on_an_outcome_step():
    file = case_file(
        steps=(
            Step(number=1, status="Delayed", holder="d", at="x", ago="y"),
            Step(number=2, status="Delivered", holder="d", at="x", ago="y"),
        )
    )
    assert code(Gates(file, NOW), "close_case", t.CloseCase(step=1)) == "close_without_outcome"
    assert code(Gates(file, NOW), "close_case", t.CloseCase(step=2)) is None


def test_legacy_delay_status_also_supersedes_a_closure_step():
    file = case_file(
        steps=(
            Step(number=1, status="Cancel Confirmed", holder="d", at="x", ago="y"),
            Step(number=2, status="Delay", holder="d", at="x", ago="y"),
        )
    )
    assert code(Gates(file, NOW), "close_case", t.CloseCase(step=1)) == "close_without_outcome"


def test_limit_6_never_the_same_message_twice():
    gates = Gates(case_file(), NOW)
    again = send(text="What happened at the door?")
    assert code(gates, "send_message", again) == "already_sent"


def test_limit_7_messages_name_facts_that_exist():
    inform = send(purpose="inform", text="The customer is home after 5", expects="none")
    assert code(Gates(case_file(), NOW), "send_message", inform) == "facts_needed"
    wrong = inform.model_copy(update={"facts": ["F9"]})
    assert code(Gates(case_file(), NOW), "send_message", wrong) == "fact_unknown"
    assert (
        code(Gates(case_file(), NOW), "send_message", inform.model_copy(update={"facts": ["F2"]}))
        is None
    )


def test_a_quote_may_gain_or_lose_punctuation_at_its_ends_but_not_words():
    """Owner, 2026-12-04: a play went to staff after three refusals of a quote that only added a
    full stop the person never typed ("she just told me today morning.")."""
    gates = Gates(case_file(plans=(plan("proposed"),)), NOW)
    fact = t.RecordFact(text="No answer", message=2, quote="Nobody answered")
    for quote in ("Nobody answered.", '"Nobody answered!"', "…Nobody answered", "nobody answered,"):
        assert code(gates, "record_fact", fact.model_copy(update={"quote": quote})) is None, quote
    said = "she doesn't want to cancel, she just told me today morning"  # the play's message
    assert _quote_in("she doesn't want to cancel, she just told me today morning.", said)
    for quote in ("Nobody answered today.", ".", "Nobody, answered"):
        assert code(gates, "record_fact", fact.model_copy(update={"quote": quote})) == (
            "quote_not_found"
        ), quote


def test_three_messages_a_wake():
    gates = Gates(case_file(), NOW, wake=Wake(sent=[("m", "a"), ("m", "b"), ("bm", "c")]))
    assert code(gates, "send_message", send()) == "wake_message_cap"


def test_facts_and_decisions_must_quote_the_right_person():
    gates = Gates(case_file(plans=(plan("proposed"),)), NOW)
    ok = t.RecordFact(text="No answer", message=2, quote="Nobody answered")
    assert code(gates, "record_fact", ok) is None
    assert code(gates, "record_fact", ok.model_copy(update={"quote": "He was rude"})) == (
        "quote_not_found"
    )
    # Owner, 2026-11-30: the refusal shows the message's own words to copy.
    missing = gates.check("record_fact", ok.model_copy(update={"quote": "He was rude"}))
    assert "Nobody answered" in str(missing)
    assert code(gates, "record_fact", ok.model_copy(update={"message": 1})) == "not_their_message"
    decision = t.RecordDecision(plan=1, message=5, quote="approved", decision="approved")
    assert code(gates, "record_decision", decision) is None
    assert code(gates, "record_decision", decision.model_copy(update={"message": 3})) == (
        "not_their_message"
    )
    stale = Gates(
        case_file(plans=(plan("out_of_date", changed=("company step 2: In Warehouse",)),)), NOW
    )
    assert code(stale, "record_decision", decision) == "plan_out_of_date"


def test_reads_notes_and_staff_are_always_allowed():
    gates = Gates(case_file(), NOW)
    for name, call in (
        ("read_order", t.ReadOrder()),
        ("read_conversation", t.ReadConversation(person="d")),
        ("write_note", t.WriteNote(text="Waiting for the merchant.")),
        ("hand_to_staff", t.HandToStaff(reason="Stuck.")),
    ):
        assert gates.check(name, call) is None


def test_bad_arguments_fail_validation_not_the_gate():
    with pytest.raises(ValidationError):
        t.parse("send_message", {"to": "d", "text": "", "purpose": "ask", "expects": "fact"})
    with pytest.raises(KeyError):
        t.parse("call_customer", {})


@pytest.mark.parametrize(
    ("when", "expected"),
    [
        ({"kind": "by", "clock": "17:00"}, "Thursday 03 December, 17:00"),
        ({"kind": "after", "clock": "17:00"}, "Thursday 03 December, 21:00"),
        ({"kind": "around", "clock": "18:00"}, "Thursday 03 December, 18:30"),
        ({"kind": "by", "part_of_day": "morning", "day": "tomorrow"}, "Friday 04 December, 12:00"),
        ({"kind": "any_time", "day": "tomorrow"}, "Friday 04 December, 21:00"),
        ({"kind": "in", "minutes": 60}, "Thursday 03 December, 16:40"),
    ],
)
def test_time_words_become_deadlines_in_code(when, expected):
    worked = work_out(t.When(**when), NOW)
    assert worked.problem is None and worked.local == expected


def test_in_an_hour_counts_from_when_it_was_said():
    said = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)  # 14:00 Beirut
    worked = work_out(t.When(kind="in", minutes=60), NOW, said_at=said)
    assert worked.problem == "already passed" and worked.local == "Thursday 03 December, 15:00"


def test_a_passed_time_cannot_be_watched():
    gates = Gates(case_file(), NOW)
    watch = t.WatchPromise(
        person="m",
        step="Customer home",
        message=3,
        quote="until 5pm",
        by=t.When(kind="by", clock="09:00"),
    )
    assert code(gates, "watch_promise", watch) == "bad_time"
    later = watch.model_copy(update={"by": t.When(kind="by", clock="18:00")})
    assert code(gates, "watch_promise", later) is None


def test_limit_4_two_replies_with_no_new_fact_stop_the_questions_to_that_person():
    """Owner, 2026-12-01: after two replies that gave no fact, no third question or this-trip
    request to that person; answering them or carrying out an approved plan still goes."""
    stuck = case_file(people=(person("d", "driver", without_fact=2),), plans=(plan("approved"),))
    assert code(Gates(stuck, NOW), "send_message", send()) == "nothing_new"
    assert code(Gates(stuck, NOW), "send_message", send(purpose="answer", expects="none")) is None
    one = case_file(people=(person("d", "driver", without_fact=1),))
    assert code(Gates(one, NOW), "send_message", send()) is None


def _asked(message, reply, about, to="driver (d)"):
    return Question(
        message=message,
        to=to,
        text=f"Question {message}",
        asked="x",
        expects="fact",
        state="answered",
        reply=reply,
        about=about,
    )


def test_a_subject_closes_once_the_person_says_they_dont_know():
    # Owner, 2026-12-02 (run eea5ffd6): the merchant said "I don't know why she missed the call"
    # and WASEL asked the same thing three more times in new words.
    base = case_file(questions=(_asked(1, 2, "why the customer missed the call"),))
    unknown = base.model_copy(
        update={"facts": (base.facts[0].model_copy(update={"known": False}), base.facts[1])}
    )
    gates = Gates(unknown, NOW)
    again = send(text="Could you ask her after 14:00 why?", about="why customer missed the call")
    assert code(gates, "send_message", again) == "asked_enough"
    other = send(text="Is the parcel still with you?", about="where the parcel is")
    assert code(gates, "send_message", other) is None
    # A different person can still be asked once.
    merchant = send(to="m", text="Do you know why she missed it?", about=again.about)
    assert code(gates, "send_message", merchant) is None


def test_a_subject_closes_after_two_answers():
    twice = case_file(
        questions=(_asked(1, 2, "next attempt time"), _asked(6, 7, "next attempt time"))
    )
    asking = send(text="When could you go next?", about="next attempt time")
    assert code(Gates(twice, NOW), "send_message", asking) == "asked_enough"
    once = case_file(questions=(_asked(1, 2, "next attempt time"),))
    assert code(Gates(once, NOW), "send_message", asking) is None


def test_a_watched_promise_holds_reports_until_it_is_due():
    # Owner, 2026-12-02: the driver agreed his Saturday round; WASEL asked branch staff and then
    # reported it to the manager while the watch still ran.
    watching = case_file().model_copy(
        update={
            "watching": Watch(
                person="d", who="driver (d)", step="Saturday round", due="Sat 21:30", on=True
            )
        }
    )
    gates = Gates(watching, NOW)
    # Questions still go out (run 81d9f8e3: a held question weakened the later report).
    assert code(gates, "send_message", send(to="m", text="Where is it?")) is None
    report = t.ReportPlan(what_happened="x", plan="y", decision_needed="z", facts=["F1"])
    assert code(gates, "report_plan", report) == "watching"
    answer = send(to="m", purpose="answer", expects="none", text="It goes out on Saturday.")
    assert code(gates, "send_message", answer) is None
    over = watching.model_copy(
        update={"watching": watching.watching.model_copy(update={"on": False})}
    )
    assert code(Gates(over, NOW), "report_plan", report) is None
