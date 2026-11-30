"""M156 (owner, 2026-11-22): the coordination agent's checked memory, offline with scripted models.

Case points from code, a memory writer whose quotes code checks, question limits (a named open
point, one question per point and person (M167), 3 rounds per person before the report, a case
limit), and the decider's working view. Since M157 the points design decides with the
tools redesign (`test_investigation_tools.py`): thinking plus one action. Scripted models check
mechanics, not reasoning quality; the old "notes" design stays the default.
"""

import asyncio

import investigation_support as tool
import pytest
from test_investigation_agent import REPORT, Models, ask, step

from wasel_core.coordination.investigation import agent as inv
from wasel_core.coordination.investigation import points as case_points
from wasel_runtime.settings import RuntimeSettings
from wasel_runtime.version import TOP_BEHAVIOUR

SCENARIO = "no-answer-bad-hour"


@pytest.fixture
def models():
    return Models()


def opened(tmp_path, models, *steps, memory="points"):
    play = tool.CasePlay(tool.find_case(SCENARIO), tmp_path / "state", models.factory)
    play.policy = play.policy.model_copy(update={"coordination_memory": memory})
    models.queue("decide", *steps)
    asyncio.run(play.open_case())
    return play


def act(name, **fields):
    """One points-design decision: thinking, then one action (M157)."""
    return {"thinking": "Scripted thinking.", "action": {"tool": name, **fields}}


def on(point, to, question):
    return act(
        "ask",
        to=to,
        point=point,
        question=question,
        answers=[
            {"answer": "Yes.", "changes": "cause"},
            {"answer": "No.", "changes": "nothing"},
        ],
    )


WAIT = act("wait_for_reply")
STAFF = act("hand_to_staff", issue="Scripted stop.")


def trace(play, kind):
    return [e.data for e in play.store.case_trace(tool.MERCHANT, play.case_id) if e.kind == kind]


def settle(point, message, quote, state="settled"):
    return {"point": point, "state": state, "message": message, "quote": quote, "why": "Scripted."}


def tools_of(seen):
    return [t["tool"] for t in seen["your_tools"]]


def test_notes_stays_the_default_and_shows_no_points(tmp_path, models):
    opened(
        tmp_path,
        models,
        step("ask", ask=[ask("parcel_holder", "What happened?")]),
        step("wait"),
        memory="notes",
    )
    first = models.m["decide"].seen[0]
    assert "points" not in first and "question_rounds" not in first
    assert "your_tools" not in first and "last_action" not in first
    assert models.m["write_memory"].seen == []
    assert RuntimeSettings.model_fields["coordination_memory"].default == "notes"
    assert "coordination_memory" in TOP_BEHAVIOUR  # the version fingerprint tells them apart


def test_the_case_starts_with_code_drawn_points_and_the_points_prompt(tmp_path, models):
    opened(tmp_path, models, STAFF)
    first = models.m["decide"].seen[0]
    ids = [p["id"] for p in first["points"]]
    # Core points for a rejected cancellation, then the optional next-delivery limit. M167: the
    # playbook's tests for "No Answer" stay in `playbook` until one is touched.
    assert ids == ["A1", "A2", "A3", "A4", "A6"]
    assert "K1" in case_points.catalogue("cancellation", first["playbook"])
    assert all(p["state"] == "open" for p in first["points"])
    assert first["question_rounds"]["limit_per_person"] == 3
    assert "enough_to_act" not in first
    assert "## Evidence and case context" in inv.prompts_for("cancellation", "points")["decide"]
    assert "## Evidence and case context" not in inv.prompts_for("cancellation")["decide"]


def test_a_question_must_name_an_open_point_and_is_recorded_against_it(tmp_path, models):
    play = opened(
        tmp_path,
        models,
        on("", "parcel_holder", "What happened?"),
        on("Z9", "parcel_holder", "What happened?"),
        on("A1: the holder's account", "parcel_holder", "What happened when you tried to deliver?"),
        on("new: whether the gate code works", "merchant", "Does the gate code work?"),
        WAIT,
    )
    seen = models.m["decide"].seen
    assert seen[1]["last_action"]["code"] == "point_missing"
    assert "Name in `point`" in seen[1]["last_action"]["detail"]
    assert seen[2]["last_action"]["code"] == "point_unknown"
    assert "Z9 is not a point" in seen[2]["last_action"]["detail"]
    assert [(a["point"], a["question"], a["to"]) for a in trace(play, "point_asked")] == [
        ("A1", "Q1", "parcel_holder"),
        ("X1", "Q2", "merchant"),
    ]
    assert trace(play, "point_added") == [
        {"point": "X1", "label": "whether the gate code works", "who": ["merchant"]}
    ]
    last = {p["id"]: p for p in seen[-1]["points"]}
    assert last["A1"]["state"] == "asked" and last["A1"]["asked"] == ["Q1"]
    assert last["X1"]["state"] == "asked"


def test_the_memory_writer_settles_a_point_only_with_an_exact_quote(tmp_path, models):
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.queue(
        "write_memory",
        {"updates": [settle("A1", 3, "I called at ten and nobody answered")]},  # not in the reply
        {"updates": [settle("A1", 3, "called twice around 10am")]},
    )
    models.queue("decide", on("A1", "parcel_holder", "What happened exactly?"), STAFF)
    asyncio.run(play.reply("holder", "I called twice around 10am, no answer."))
    writer = models.m["write_memory"].seen
    assert [r["text"] for r in writer[0]["new_replies"]] == [
        "I called twice around 10am, no answer."
    ]
    assert writer[0]["questions"][0]["point"] == "A1"
    assert [u["quote"] for u in trace(play, "point_update")] == ["called twice around 10am"]
    assert trace(play, "memory_read")[-1]["upto"] == writer[0]["new_replies"][0]["number"]
    # The settled point cannot be asked again; the refusal quotes what it holds.
    seen = models.m["decide"].seen
    a1 = next(p for p in seen[-2]["points"] if p["id"] == "A1")
    assert a1["state"] == "settled" and a1["quote"] == "called twice around 10am"
    refused = seen[-1]["last_action"]
    assert refused["outcome"] == "refused" and refused["code"] == "point_settled"
    assert "Point A1 is settled" in refused["detail"]
    assert "called twice around 10am" in refused["detail"]


def test_a_vague_point_can_go_to_someone_else_then_is_unavailable(tmp_path, models):
    """M167: a person is asked about a point once; still vague after two people, unavailable."""
    play = opened(tmp_path, models, on("A4", "parcel_holder", "Can you deliver today?"), WAIT)
    models.queue("write_memory", {"updates": [settle("A4", 3, "maybe later", state="vague")]})
    models.queue("decide", on("A4", "merchant", "Can the customer receive it today?"), WAIT)
    asyncio.run(play.reply("holder", "maybe later"))
    models.queue("write_memory", {"updates": [settle("A4", 5, "we will see", state="vague")]})
    models.queue("decide", on("A4", "parcel_holder", "Today or not?"), STAFF)
    asyncio.run(play.reply("merchant", "we will see"))
    seen = models.m["decide"].seen
    a4 = next(p for p in seen[-2]["points"] if p["id"] == "A4")
    assert a4["state"] == "unavailable" and a4["why"] == "still vague after two questions"
    assert "Point A4 is unavailable" in seen[-1]["last_action"]["detail"]


def test_one_question_per_point_and_person(tmp_path, models):
    """M167 (owner, 2026-11-23): a re-ask in other words read as odd interrogation."""
    play = opened(tmp_path, models, on("K1", "parcel_holder", "Which number did you call?"), WAIT)
    models.queue("write_memory", {"updates": []}, {"updates": []})
    models.queue(
        "decide",
        on("K1", "parcel_holder", "Was it 03 000111?"),
        on("new: the number now the merchant gave one", "parcel_holder", "Was it 03 000222?"),
        WAIT,
    )
    asyncio.run(play.reply("holder", "Thanks."))
    seen = models.m["decide"].seen
    refused = seen[-2]["last_action"]
    assert refused["code"] == "point_asked_before"
    assert "already asked about K1: their reply is their answer" in refused["detail"]
    assert [a["point"] for a in trace(play, "point_asked")] == ["K1", "X1"]
    k1 = next(p for p in seen[-1]["points"] if p["id"] == "K1")
    assert k1["asked_of"] == ["parcel_holder"]  # shown once touched


def test_the_driver_is_asked_to_try_again_once_in_a_case(tmp_path, models):
    """M166 (owner, 2026-11-23): another call or a detail someone gave, for this trip, once."""
    retry = act(
        "request_call", point="C_PHONE: reach", request="Please call the customer again now."
    )
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.queue("write_memory", {"updates": []}, {"updates": []})
    models.queue("decide", retry, WAIT)
    asyncio.run(play.reply("holder", "No answer at 10."))
    models.queue("decide", retry, STAFF)
    asyncio.run(play.reply("holder", "Still no answer."))
    seen = models.m["decide"].seen
    assert seen[-1]["last_action"]["code"] == "call_requested"
    kinds = [a["question_kind"] for a in trace(play, "open_asked")]
    assert kinds == ["question", "request"]
    # A free description is not refused: it becomes a new point.
    assert trace(play, "point_added")[0]["label"] == "C_PHONE: reach"
    limits = seen[0]["role_limits"]
    assert inv.RETRY_ON_THIS_TRIP in limits["parcel_holder"]["can"]
    assert inv.WASEL_RETRY in limits["wasel"]["can"]
    assert inv.OLD_WASEL_CALL not in limits["wasel"]["can"]


def merchant_settles(point, models):
    """A scripted memory writer that settles `point` from any merchant reply (M168 needs a
    settled fact from someone else, owner 2026-11-24), and nothing from anyone else."""

    def reply(_):
        new = models.m["write_memory"].seen[-1]["new_replies"]
        return {
            "updates": [
                settle(point, r["number"], r["text"]) for r in new if r["from"] == "merchant"
            ]
        }

    return reply


def test_a_call_to_the_customer_may_serve_a_point_the_driver_could_not_answer(tmp_path, models):
    """M211 (story 7): the driver's "I don't know" left the point unavailable from him, and the
    call to the customer that could answer it was refused as `point_settled`."""
    play = opened(tmp_path, models, on("A1", "parcel_holder", "Is that pin the address?"), WAIT)
    models.queue("write_memory", {"updates": [settle("A1", 3, "I don't know", "unavailable")]})
    models.queue(
        "decide",
        act("request_call", point="A1", request="Please call the customer to confirm the place."),
        on("A1", "parcel_holder", "Are you sure you don't know?"),
        STAFF,
    )
    asyncio.run(play.reply("holder", "I don't know"))
    assert [a["question_kind"] for a in trace(play, "open_asked")] == ["question", "request"]
    refused = models.m["decide"].seen[-1]["last_action"]
    assert refused["outcome"] == "refused" and refused["code"] == "point_settled"  # a re-ask


def test_someone_elses_new_detail_allows_another_try_again(tmp_path, models):
    """M168 (owner, 2026-11-23): the one try-again was spent before the merchant gave the floor."""
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.m["write_memory"].default = merchant_settles("A3", models)
    models.queue("decide", act("request_call", point="A4", request="Please call again."), WAIT)
    asyncio.run(play.reply("holder", "No floor on the order."))
    models.queue("decide", on("A3", "merchant", "Do you know the floor?"), WAIT)
    asyncio.run(play.reply("holder", "I haven't called yet."))
    models.queue(
        "decide", act("request_call", point="A4", request="Please try the 3rd floor now."), WAIT
    )
    asyncio.run(play.reply("merchant", "3rd floor, flat on the left."))
    assert [a["question_kind"] for a in trace(play, "open_asked")] == [
        "question",
        "request",
        "question",
        "request",
    ]
    assert models.m["decide"].seen[-1]["last_action"]["outcome"] != "refused"


def test_a_try_again_with_a_new_detail_goes_past_the_drivers_rounds(tmp_path, models):
    """M169 (owner, 2026-11-23): the decider wrote the driver's try-again to the merchant once
    the driver's 3 rounds were used and `request_call` was gone."""
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.m["write_memory"].default = merchant_settles("A3", models)
    models.queue("decide", on("K1", "parcel_holder", "Which number did you call?"), WAIT)
    asyncio.run(play.reply("holder", "Hmm."))
    models.queue("decide", on("N5", "parcel_holder", "At what time?"), WAIT)
    asyncio.run(play.reply("holder", "Hmm."))
    models.queue("decide", on("A3", "merchant", "Do you know how to get in?"), WAIT)
    asyncio.run(play.reply("holder", "Hmm."))
    retry = act("request_call", point="A4", request="The main gate is at the front; try it now.")
    models.queue("decide", retry, WAIT)
    asyncio.run(play.reply("merchant", "The main gate is at the front."))
    seen = models.m["decide"].seen
    assert seen[-3]["question_rounds"]["used"]["parcel_holder"] == 3
    assert "request_call" not in tools_of(seen[-3])  # only the driver replied since
    assert "request_call" in tools_of(seen[-2])  # the merchant's new detail
    assert seen[-1]["last_action"]["outcome"] != "refused"
    assert [a["question_kind"] for a in trace(play, "open_asked")][-1] == "request"


def test_three_rounds_per_person_before_the_report(tmp_path, models):
    """AM4: 3 per person. A 4th (M160) was used and cost question limits; back to 3 (2026-11-23)."""
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    for question, point in (("Which number did you call?", "K1"), ("At what time?", "N5")):
        models.queue("write_memory", {"updates": []})
        models.queue("decide", on(point, "parcel_holder", question), WAIT)
        asyncio.run(play.reply("holder", "Hmm."))
    models.queue("write_memory", {"updates": []})
    models.queue("decide", STAFF)
    asyncio.run(play.reply("holder", "Hmm."))
    seen = models.m["decide"].seen
    assert seen[-1]["question_rounds"]["used"] == {"parcel_holder": 3}
    # T2: the driver used their rounds, so `ask` offers only the merchant, and no call request.
    tools = tools_of(seen[-1])
    assert "ask" in tools and "request_call" not in tools
    assert len([t for t in tool.CasePlay.transcript(play) if t["who"] == "To Parcel holder"]) == 3


def test_each_core_point_asks_for_one_fact():
    """2026-11-23: "whether, and why" left clear answers vague and opened follow-ups."""
    for kind in case_points.CORE:
        for _, label, _ in case_points.CORE[kind] + case_points.OPTIONAL[kind]:
            assert ", and why" not in label and "and by when" not in label, label
    prompt = (inv.HERE / "prompts" / "write_memory.md").read_text(encoding="utf-8")
    assert 'A clear "yes", "no", "I can" or "I can\'t" settles it' in prompt
    assert "have not yet done a step WASEL asked them to do" in prompt


def test_the_rounds_guard_stays_as_a_backstop(tmp_path, models, monkeypatch):
    """Code still checks a question the list would not offer (AM4), recording the point."""
    monkeypatch.setattr(case_points, "ROUNDS_PER_PERSON", 1)
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    monkeypatch.setattr(inv.CaseInvestigator, "_askable", lambda self, tools, stage, to: to)
    models.queue("write_memory", {"updates": []})
    models.queue("decide", on("E5", "parcel_holder", "Did you go to the address?"), STAFF)
    asyncio.run(play.reply("holder", "Hmm."))
    seen = models.m["decide"].seen
    assert seen[-1]["last_action"]["code"] == "rounds_used"
    e5 = next(p for p in seen[-1]["points"] if p["id"] == "E5")
    assert e5["state"] == "unavailable" and "question limit" in e5["why"]


def test_completed_points_do_not_block_an_allowed_question(tmp_path, models):
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    reply = "I called at 10, no answer. She works till 5. I pass there only mornings."
    models.queue(
        "write_memory",
        {
            "updates": [
                settle("A1", 3, "I called at 10, no answer"),
                settle("A2", 3, "She works till 5"),
                settle("A3", 3, "She works till 5"),
                settle("A4", 3, "I pass there only mornings"),
            ]
        },
    )
    models.queue(
        "decide",
        on(
            "new: whether this number is still current",
            "merchant",
            "Is their number still current?",
        ),
        WAIT,
    )
    asyncio.run(play.reply("holder", reply))
    seen = models.m["decide"].seen
    assert "ask" in tools_of(seen[-2]) and "request_call" in tools_of(seen[-2])
    assert seen[-1]["last_action"]["outcome"] == "done"
    assert "report_to_manager" in tools_of(seen[-1])


def test_cancellation_can_wait_then_report_without_contacting_an_unneeded_holder(tmp_path, models):
    play = opened(
        tmp_path, models, on("A3", "merchant", "What amount did you agree to collect?"), WAIT
    )
    assert trace(play, "action_result")[-1]["outcome"] == "waiting"
    models.queue("write_memory", {"updates": []})
    models.queue("decide", act("report_to_manager"))
    models.queue("write_report", REPORT)
    asyncio.run(play.reply("merchant", "30. The customer refused when asked to pay 40."))
    recipients = {message["who"] for message in play.transcript()}
    assert "To Branch Manager" in recipients
    assert "To Parcel holder" not in recipients


def test_the_case_question_limit_takes_asking_off_the_list(tmp_path, models, monkeypatch):
    monkeypatch.setattr(case_points, "ROUNDS_PER_CASE", 2)
    play = opened(
        tmp_path,
        models,
        on("A1", "parcel_holder", "What happened?"),
        on("A3", "merchant", "What did the customer tell you?"),
        WAIT,
    )
    models.queue("write_memory", {"updates": []})
    models.queue("decide", STAFF)
    asyncio.run(play.reply("holder", "Hmm."))
    assert "ask" not in tools_of(models.m["decide"].seen[-1])


def test_the_safety_stop_still_hands_the_case_to_staff(tmp_path, models, monkeypatch):
    """The backstop: an ask past the case limit goes to staff (AM4), with its own code."""
    monkeypatch.setattr(case_points, "ROUNDS_PER_CASE", 1)
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    monkeypatch.setattr(inv.CaseInvestigator, "_askable", lambda self, tools, stage, to: to)
    models.queue("write_memory", {"updates": []})
    models.queue("decide", on("K1", "parcel_holder", "Which number did you call?"))
    asyncio.run(play.reply("holder", "Hmm."))
    case = play.store.load_case(tool.MERCHANT, play.case_id)
    assert case.flag_reason == "question_limit"
    assert "safety stop" in trace(play, "open_handoff")[-1]["issue"]
    assert trace(play, "action_result")[-1]["code"] == "case_question_limit"


def test_the_working_view_keeps_new_messages_and_the_transcript_is_a_lookup(
    tmp_path, models, monkeypatch
):
    monkeypatch.setattr(inv.CaseInvestigator, "RECENT_MESSAGES", 1)
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.queue("write_memory", {"updates": []})
    models.queue("decide", act("read_transcript"), STAFF)
    asyncio.run(play.reply("holder", "I called, no answer."))
    seen = models.m["decide"].seen
    assert seen[-2]["messages_left_out"] >= 1 and len(seen[-2]["messages"]) < len(
        seen[-1]["messages"]
    )
    assert "messages_left_out" not in seen[-1]
    assert seen[-1]["last_action"]["tool"] == "read_transcript"


def test_the_transcript_lookup_is_refused_without_points(tmp_path, models):
    opened(tmp_path, models, step("check", check="transcript"), step("wait"), memory="notes")
    assert "Every message is already in `messages`" in models.m["decide"].seen[1]["not_done"][0]


def test_vague_needs_a_question_and_unavailable_needs_someone_who_could_know(tmp_path, models):
    """Live smoke check, 2026-11-22: an unasked point was marked vague and asked about; the
    merchant's "I don't know" made a driver-only point unavailable. Code drops both."""
    play = opened(
        tmp_path,
        models,
        on("A1", "parcel_holder", "What happened?"),
        on("A3", "merchant", "What did the customer tell you?"),
        WAIT,
    )
    models.queue(
        "write_memory",
        {
            "updates": [
                settle("A1", 3, "I called the number on my list twice"),
                settle("K1", 3, "the number on my list", state="vague"),  # nobody asked K1
            ]
        },
        {
            "updates": [
                settle("A3", 4, "can't take calls before 5pm"),
                settle("E5", 4, "I don't know if delivery was tried", state="unavailable"),
            ]
        },
    )
    models.queue("decide", WAIT, STAFF)
    asyncio.run(play.reply("holder", "I called the number on my list twice, nobody answered."))
    asyncio.run(
        play.reply(
            "merchant", "I don't know if delivery was tried. She can't take calls before 5pm."
        )
    )
    kept = {(u["point"], u["state"]) for u in trace(play, "point_update")}
    assert kept == {("A1", "settled"), ("A3", "settled")}
    dropped = {u["point"]: u["reason"] for u in trace(play, "point_update_dropped")}
    assert "nobody asked the parcel_holder about K1" in dropped["K1"]
    assert "merchant is not among who could know E5" in dropped["E5"]
    last = {p["id"]: p for p in models.m["decide"].seen[-1]["points"]}
    assert "K1" not in last and "E5" not in last  # still untouched tests: not listed (M167)


def test_the_screen_keeps_vague_on_an_asked_point_and_unavailable_from_who_could_know():
    points = case_points.catalogue("delay", {})
    write = case_points.MemoryWrite(
        updates=[
            settle("A5", 3, "tomorrow", state="vague"),
            settle("A1", 3, "I don't know", state="unavailable"),
        ]
    )
    kept, dropped = case_points.screen(
        write, points, {3: "parcel_holder"}, {("A5", "parcel_holder")}
    )
    assert [u.point for u in kept] == ["A5", "A1"] and dropped == []


def test_quotes_are_checked_word_for_word_against_new_replies_only():
    points = case_points.catalogue("delay", {})
    write = case_points.MemoryWrite(
        updates=[
            settle("A1", 4, "Gonna pass by at 5"),
            settle("A5", 9, "tomorrow"),
            settle("Q7", 4, "x"),
        ]
    )
    problems = case_points.check_updates(
        write, points, {4: "OK — I’m  gonna pass   by at 5 today."}
    )
    assert len(problems) == 2
    assert "message 9 is not one of the new replies" in problems[0]
    assert "Q7 is not a point" in problems[1]


def test_points_fold_from_events_in_order():
    class Event:
        def __init__(self, kind, **data):
            self.kind, self.data = kind, data

    points = case_points.fold(
        case_points.catalogue("delay", {}),
        [
            Event("point_asked", point="A5", question="Q1", to="parcel_holder"),
            Event(
                "point_update",
                point="A5",
                state="vague",
                message=3,
                quote="tomorrow",
                why="no time",
            ),
            Event("point_asked", point="A5", question="Q2", to="parcel_holder"),
        ],
    )
    # A follow-up that is still waiting is "asked", not yet unavailable.
    assert points["A5"].state == "asked" and points["A5"].asked == ("Q1", "Q2")


def task(text):
    return {
        "kind": "task",
        "quote": text,
        "what_happens": None,
        "who_must_act": ["parcel_holder"],
        "task": text,
        "question_to_manager": None,
    }


def reported_with_a_task(tmp_path, models, text="Ask the driver if he can go back today."):
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.queue("write_memory", *({"updates": []} for _ in range(12)))
    models.queue("decide", WAIT)
    asyncio.run(play.reply("merchant", "Details are right."))
    models.queue("decide", act("report_to_manager"))
    models.queue("write_report", REPORT)
    asyncio.run(play.reply("holder", "I called at 10, no answer."))
    models.queue("read_decision", task(text))
    models.queue(
        "decide", on("new: whether he can go back", "parcel_holder", "Can you go back?"), WAIT
    )
    asyncio.run(play.reply("manager", text))
    return play


def driver_asks(play):
    return [a["to"] for a in trace(play, "open_asked")].count("parcel_holder")


def test_a_manager_task_allows_its_question_and_one_follow_up_per_person(tmp_path, models):
    """Owner, 2026-11-24 ("Yes, enforce it"): in a task the driver was asked about the route three
    times after "I haven't checked yet". The asked question plus one follow-up, then answer."""
    play = reported_with_a_task(tmp_path, models)
    models.queue("decide", on("new: the route", "parcel_holder", "Is a route available?"), WAIT)
    asyncio.run(play.reply("holder", "I don't know when the customer is home."))
    models.queue("decide", STAFF)
    asyncio.run(play.reply("holder", "I haven't checked yet."))
    seen = models.m["decide"].seen
    task_view = seen[-4]["question_rounds"]["manager_task"]
    assert task_view == {"limit_per_person": 2, "used": {"parcel_holder": 1}}
    assert seen[-1]["question_rounds"]["manager_task"]["used"] == {"parcel_holder": 2}
    ask_tool = next((t for t in seen[-1]["your_tools"] if t["tool"] == "ask"), None)
    assert ask_tool is None or "parcel_holder" not in ask_tool.get("to", [])
    assert driver_asks(play) == 3  # the first question, then the task's question and follow-up


def test_the_task_limit_refuses_a_third_question_and_a_new_task_starts_afresh(
    tmp_path, models, monkeypatch
):
    play = reported_with_a_task(tmp_path, models)
    models.queue("decide", on("new: the route", "parcel_holder", "Is a route available?"), WAIT)
    asyncio.run(play.reply("holder", "Maybe."))
    monkeypatch.setattr(inv.CaseInvestigator, "_askable", lambda self, tools, stage, to: to)
    models.queue("decide", on("new: the route now", "parcel_holder", "Could you check now?"), WAIT)
    asyncio.run(play.reply("holder", "I haven't checked yet."))
    codes = [(x.get("last_action") or {}).get("code") for x in models.m["decide"].seen]
    assert "task_question_limit" in codes, codes
    assert driver_asks(play) == 3
    monkeypatch.undo()
    models.queue("read_decision", task("Ask the driver what time he can come."))
    models.queue("decide", on("new: his time", "parcel_holder", "What time can you come?"), WAIT)
    asyncio.run(play.reply("manager", "Ask the driver what time he can come."))
    seen = models.m["decide"].seen
    assert seen[-2]["question_rounds"]["manager_task"]["used"] == {}
    assert seen[-1]["last_action"]["outcome"] != "refused"
    assert driver_asks(play) == 4


_KNOWS_THE_TIME = "Thanks. Did you and the customer agree on a time for the next delivery?"
_CHECKS_THE_TIME = (
    "Will you check with the customer and confirm whether they agreed to a delivery attempt"
    " after 5 today?",
    "Could you check with the customer now and confirm whether you agreed on a delivery attempt"
    " after 5 today?",
    "Have you now checked with the customer whether you agreed on an attempt after 5 today?",
    "Thanks for letting me know. Could you check with the customer now and confirm whether you"
    " agreed on an attempt after 5 today?",
)
_UNCHECKED = "I haven’t checked with them yet, so I don’t know."


def renew_task(play, models, *decisions):
    instruction = "I don’t know what to arrange. Please check and confirm the next step."
    models.queue("read_decision", task("Check and confirm the next step."))
    models.queue("decide", *decisions, WAIT)
    asyncio.run(play.reply("manager", instruction))


@pytest.fixture
def repeated_task_check(tmp_path, models):
    """Replay the merchant's wording from saved try 2 through the normal action loop."""
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.m["write_memory"].default = {"updates": []}
    models.queue(
        "decide",
        on("new: whether a next delivery time was agreed", "merchant", _KNOWS_THE_TIME),
        WAIT,
    )
    asyncio.run(play.reply("holder", "I called at 10, no answer."))
    models.queue("decide", act("report_to_manager"))
    models.queue("write_report", REPORT)
    asyncio.run(play.reply("merchant", "I don’t know if we agreed. They’ll be home after 5 today."))
    renew_task(play, models, on("X1", "merchant", _CHECKS_THE_TIME[0]))
    # The manager renews the task while the merchant's first check is still pending.
    renew_task(play, models)
    models.queue("decide", on("X1", "merchant", _CHECKS_THE_TIME[1]), WAIT)
    asyncio.run(
        play.reply(
            "merchant",
            "I haven’t checked with them yet, so I don’t know if they agreed. "
            "They’ll be home after 5 today.",
        )
    )
    return play


@pytest.mark.parametrize("second_reply", [_UNCHECKED, "بعد ما سألت الزبون."])
def test_repeated_customer_check_refuses_saved_asks_and_moves_on_after_restart(
    repeated_task_check, models, second_reply
):
    play = repeated_task_check
    models.queue("decide", WAIT)
    asyncio.run(play.reply("merchant", second_reply))
    play.store = tool.SQLiteCoordinationStore(
        tool.SQLiteDatabase(play.store.database.path, dataset="synthetic")
    )

    renew_task(
        play,
        models,
        on("X1", "merchant", _CHECKS_THE_TIME[2]),
        act("update_manager", note="The merchant hasn't confirmed an agreed attempt."),
    )
    assert trace(play, "action_result")[-3]["code"] == "task_check_repeated"
    update = trace(play, "action_result")[-2]
    assert (update["tool"], update["outcome"]) == ("update_manager", "done")
    assert update["message"] is not None
    renew_task(play, models, on("X1", "merchant", _CHECKS_THE_TIME[3]))
    assert trace(play, "action_result")[-2]["code"] == "task_check_repeated"
    merchant_asks = [a["question"] for a in trace(play, "open_asked") if a["to"] == "merchant"]
    assert merchant_asks == [_KNOWS_THE_TIME, *_CHECKS_THE_TIME[:2]]


def test_repeated_customer_check_allows_distinct_question_and_recipient(
    repeated_task_check, models
):
    play = repeated_task_check
    models.queue("decide", WAIT)
    asyncio.run(play.reply("merchant", _UNCHECKED))

    different = "Could you check with the customer whether they prefer tomorrow instead?"
    renew_task(
        play,
        models,
        on("X1", "merchant", different),
        on("X1", "parcel_holder", _CHECKS_THE_TIME[2]),
    )
    assert [a["question"] for a in trace(play, "open_asked")[-2:]] == [
        different,
        _CHECKS_THE_TIME[2],
    ]


def test_new_settled_evidence_reopens_customer_check(repeated_task_check, models):
    play = repeated_task_check
    models.queue("decide", WAIT)
    asyncio.run(play.reply("merchant", _UNCHECKED))
    quote = "The customer texted me that 17:30 works today."

    def new_evidence(_):
        (message,) = models.m["write_memory"].seen[-1]["new_replies"]
        return {"updates": [settle("A3", message["number"], quote)]}

    models.m["write_memory"].default = new_evidence
    models.queue("decide", on("X1", "merchant", _CHECKS_THE_TIME[2]), WAIT)
    asyncio.run(play.reply("holder", quote))
    assert trace(play, "open_asked")[-1]["question"] == _CHECKS_THE_TIME[2]


def test_customer_check_about_today_can_be_asked_on_a_new_day(repeated_task_check, models):
    play = repeated_task_check
    models.queue("decide", WAIT)
    asyncio.run(play.reply("merchant", _UNCHECKED))

    play.company.state.advance(24 * 3600)
    renew_task(play, models, on("X1", "merchant", _CHECKS_THE_TIME[2]))
    assert trace(play, "open_asked")[-1]["question"] == _CHECKS_THE_TIME[2]


def test_an_ok_from_someone_else_does_not_reopen_a_try_again(tmp_path, models):
    """Owner, 2026-11-24 ("Yes, do both"): in a run the merchant's "ok" and "I haven't checked"
    each reopened the driver's try-again request."""
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.m["write_memory"].default = {"updates": []}
    models.queue("decide", act("request_call", point="A4", request="Please call again."), WAIT)
    asyncio.run(play.reply("holder", "Nobody was home."))
    models.queue("decide", on("A3", "merchant", "When can the customer receive it?"), WAIT)
    asyncio.run(play.reply("holder", "I haven't called yet."))
    again = act("request_call", point="new: another try", request="Please call again now.")
    models.queue("decide", again, STAFF)
    asyncio.run(play.reply("merchant", "ok"))
    assert models.m["decide"].seen[-1]["last_action"]["code"] == "call_requested"
    assert [a["question_kind"] for a in trace(play, "open_asked")].count("request") == 1


def test_a_question_with_stray_letters_is_refused_not_a_crash(tmp_path, models):
    """2026-11-24 run: a request with a stray "或" failed the message check outside the refusal
    path and ended the whole scorecard run."""
    stray = act("request_call", point="A4", request="If you can, call the customer或 now.")
    play = opened(tmp_path, models, stray, STAFF)
    seen = models.m["decide"].seen
    assert seen[-1]["last_action"]["code"] == "bad_text"
    assert "Rewrite the message" in seen[-1]["last_action"]["detail"]
    assert trace(play, "open_asked") == []


def merchant_reply_marks(point, state, models):
    """A scripted memory writer giving `point` the `state` from any merchant reply."""

    def reply(_):
        new = models.m["write_memory"].seen[-1]["new_replies"]
        return {
            "updates": [
                settle(point, r["number"], r["text"], state=state)
                for r in new
                if r["from"] == "merchant"
            ]
        }

    return reply


def test_a_reply_that_does_not_answer_gets_one_clear_re_ask(tmp_path, models):
    """M187 (owner, 2026-11-24: "Yes, allow one re-ask"): the merchant's bare "ok" left the
    point vague and the agent reported instead of asking once more."""
    play = opened(tmp_path, models, on("A3", "merchant", "When can the customer receive it?"), WAIT)
    models.m["write_memory"].default = merchant_reply_marks("A3", "vague", models)
    again = on("A3", "merchant", "Sorry, to be clear: what time can the customer receive it?")
    models.queue("decide", again, WAIT)
    asyncio.run(play.reply("merchant", "ok"))
    assert models.m["decide"].seen[-1]["last_action"]["outcome"] != "refused"
    third = on("A3", "merchant", "And what time exactly?")
    models.queue("decide", third, STAFF)
    asyncio.run(play.reply("merchant", "ok"))
    codes = [(s.get("last_action") or {}).get("code") for s in models.m["decide"].seen]
    assert codes[-1] in ("point_asked_before", "point_settled")
    assert [a["to"] for a in trace(play, "open_asked")].count("merchant") == 2


def test_i_dont_know_still_finishes_the_point(tmp_path, models):
    play = opened(tmp_path, models, on("A3", "merchant", "When can the customer receive it?"), WAIT)
    models.m["write_memory"].default = merchant_reply_marks("A3", "unavailable", models)
    models.queue("decide", on("A3", "merchant", "Do you know the time?"), STAFF)
    asyncio.run(play.reply("merchant", "I don't know."))
    assert models.m["decide"].seen[-1]["last_action"]["outcome"] == "refused"
    assert [a["to"] for a in trace(play, "open_asked")].count("merchant") == 1


def test_not_yet_after_a_try_again_waits_once_for_the_result(tmp_path, models):
    """Owner, 2026-11-24 ("Yes, build that"): the driver's "not yet" ended the no-reply timer, so
    WASEL could only ask again ("Will you call now?") or report. The result is still owed: WASEL
    may wait for it once on a fresh timer, then the timer leads to the report."""
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.m["write_memory"].default = {"updates": []}
    models.queue("decide", act("request_call", point="A4", request="Please call again."), WAIT)
    asyncio.run(play.reply("holder", "Nobody was home."))
    models.queue("decide", WAIT)
    asyncio.run(play.reply("holder", "I haven't called yet."))
    seen = models.m["decide"].seen
    assert "wait_for_reply" in tools_of(seen[-1])
    assert seen[-1]["last_action"]["outcome"] == "waiting"
    assert len(trace(play, "step_result_wait")) == 1
    holder = trace(play, "step_result_wait")[0]["thread_id"]
    pending = [
        d
        for d in play.store.case_deadlines(tool.MERCHANT, play.case_id)
        if str(d.thread_id) == holder and d.state.value == "pending"
    ]
    assert pending
    # A second reply without the result does not start another wait (the merchant's pending
    # reply in this case still offers waiting).
    models.queue("decide", WAIT)
    asyncio.run(play.reply("holder", "Still haven't."))
    assert len(trace(play, "step_result_wait")) == 1


def test_a_cancellation_call_not_yet_made_waits_once_then_the_card_says_report(tmp_path, models):
    """Story 3 live play, 2026-11-26 (owner: "Fixes 1 and 4 first"): on a rejected cancellation
    the call to the customer is an `ask` (M193). The driver said he had not called, nothing was
    left to wait for, and the case went to staff. Now the call's result is waited for once, and
    the instructions say to report the call as asked for and not made when it ends."""
    call = on("A6", "parcel_holder", "Will you call the customer now and tell me what they say?")
    play = opened(tmp_path, models, call, WAIT)
    models.m["write_memory"].default = {"updates": []}
    models.queue("decide", WAIT)
    asyncio.run(play.reply("holder", "I haven't called the customer."))
    seen = models.m["decide"].seen
    assert "wait_for_reply" in tools_of(seen[-1])
    assert seen[-1]["last_action"]["outcome"] == "waiting"
    assert len(trace(play, "step_result_wait")) == 1
    # The probe replay of 2026-11-26: the reminder then told the driver no call was needed.
    models.m["write_message"].default = {"text": "Just checking on the call.", "arabic_text": None}
    models.m["decide"].default = WAIT
    play.wait_due(2)
    (reminder,) = [
        s
        for s in models.m["write_message"].seen
        if s.get("kind") == "reminder" and s["to"] == "parcel_holder"
    ]
    assert "never withdraw it" in reminder["their_last_reply"].lower()
    # M208, probe 3: the reminder only said "I don't have an update yet". It gets the request.
    assert "Will you call the customer now" in reminder["request_to_repeat"]
    assert "Ask them again" in reminder["their_last_reply"]
    prompt = inv.prompts_for("cancellation", "points")["decide"]
    assert "then report that you asked and it was not done" in prompt
    # M209, probe 3: the merchant was asked only after the 24-hour wait for the call.
    assert "at the latest when the driver says they have not called, before waiting" in prompt


def test_the_report_writes_wasel_asked_not_you_asked():
    """M207, probe 3 (owner, 2026-11-26): the report to the manager wrote "You asked the driver
    to call" and "your follow-up" for WASEL's own requests."""
    text = (
        "You asked the merchant when the customer could receive it. You asked the driver to "
        "call the customer now; they said they had not called, and your follow-up received no "
        "further reply."
    )
    assert inv._wasel_voice(text) == (
        "WASEL asked the merchant when the customer could receive it. WASEL asked the driver to "
        "call the customer now; they said they had not called, and WASEL's follow-up received no "
        "further reply."
    )
    assert inv._wasel_voice("None") == "None"
    assert 'never "you asked"' in inv.prompts_for("cancellation", "points")["write_report"]


def test_a_wait_is_still_offered_to_another_reply_while_the_step_result_wait_runs(tmp_path, models):
    """Story 1 replay, 2026-11-26 (owner: "Yes, fix both"): the driver said "I'll call now", the
    one wait for the call's result began, and the merchant's reply then left no wait to offer, so
    the case reported before the call came back."""
    call = on("A6", "parcel_holder", "Will you call the customer now and tell me what they say?")
    play = opened(tmp_path, models, call, WAIT)
    models.m["write_memory"].default = {"updates": []}
    models.queue("decide", WAIT)
    asyncio.run(play.reply("holder", "Yes, I'll call them now."))
    assert len(trace(play, "step_result_wait")) == 1
    models.queue("decide", WAIT)
    asyncio.run(play.reply("merchant", "The details match."))
    assert "wait_for_reply" in tools_of(models.m["decide"].seen[-1])


def test_the_wake_names_its_reply_and_marks_it_handled_after_the_first_action(tmp_path, models):
    """Story 3 no-call probe, 2026-11-26: Luna read "woken by a merchant reply" as a reply missing
    from its view once its own question was the newest message, and ran to the step limit."""
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.m["write_memory"].default = {"updates": []}
    models.queue("decide", on("A6", "merchant", "What did the customer tell you?"), WAIT)
    asyncio.run(play.reply("holder", "Nobody was home."))
    first, second = models.m["decide"].seen[-2:]
    assert first["wake"]["reply_message"] > 0 and "handled" not in first["wake"]
    assert second["wake"]["reply_message"] == first["wake"]["reply_message"]
    assert "already used that reply" in second["wake"]["handled"]


def test_a_read_alone_does_not_mark_the_waking_reply_handled(tmp_path, models):
    """Reviewer, 2026-11-26: only an action that is not a read uses the reply that woke the case;
    a refused action does not either."""
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.m["write_memory"].default = {"updates": []}
    models.queue(
        "decide",
        act("read_transcript"),
        on("A1", "parcel_holder", "What happened?"),  # refused: already asked
        on("A6", "merchant", "What did the customer tell you?"),
        WAIT,
    )
    asyncio.run(play.reply("holder", "Nobody was home."))
    first, after_read, after_refusal, after_ask = models.m["decide"].seen[-4:]
    assert after_refusal["last_action"]["outcome"] == "refused"
    for seen in (first, after_read, after_refusal):
        assert "handled" not in seen["wake"]
    assert "already used that reply" in after_ask["wake"]["handled"]


def test_a_cancellation_question_other_than_the_call_is_not_waited_on(tmp_path, models):
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.m["write_memory"].default = {"updates": []}
    models.queue("decide", STAFF)
    asyncio.run(play.reply("holder", "Hmm."))
    assert trace(play, "step_result_wait") == []


def test_a_try_again_answered_with_its_result_is_not_waited_on(tmp_path, models):
    """The reply settled the request's point: nothing is owed, so no extra wait is offered."""
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.m["write_memory"].default = {"updates": []}
    models.queue("decide", act("request_call", point="A4", request="Please call again."), WAIT)
    asyncio.run(play.reply("holder", "Nobody was home."))

    def settles(_):
        new = models.m["write_memory"].seen[-1]["new_replies"]
        return {"updates": [settle("A4", new[-1]["number"], new[-1]["text"])]}

    models.m["write_memory"].default = settles
    models.queue("decide", WAIT)
    asyncio.run(play.reply("holder", "I called, no answer again."))
    assert trace(play, "step_result_wait") == []


def test_a_point_given_by_its_label_is_read_as_its_id():
    """2026-11-25 (owner: "Yes, fix it"): the writer copied a point's label instead of its id
    three times in a row in live plays, the 40-character limit refused it with only "too long",
    and each case stopped. An exact label (any case, spacing or full stop) now maps to its id;
    anything else still goes back with the "use an `id`" correction."""
    points = case_points.catalogue("delay", {})
    label = points["A1"].label
    long_label = case_points.MemoryWrite(
        updates=[
            settle(f"  {label.upper()}. ", 4, "I called"),
            settle("A made-up name " * 4, 4, "x"),
        ]
    )
    fixed = case_points.with_ids(long_label, points)
    assert [u.point for u in fixed.updates] == ["A1", "A made-up name " * 4]
    problems = case_points.check_updates(fixed, points, {4: "I called, no answer."})
    assert len(problems) == 1 and "use an `id` from `points`" in problems[0]
    assert case_points.with_ids(fixed, points).updates[0] is fixed.updates[0]
