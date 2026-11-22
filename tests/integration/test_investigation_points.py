"""M156 (owner, 2026-11-22): the coordination agent's checked memory, offline with scripted models.

Case points from code, a memory writer whose quotes code checks, question limits (a named open
point, one follow-up per point and person, 3 rounds per person before the report, a safety stop
for the case), "enough to act", and the decider's working view. Scripted models check mechanics,
not reasoning quality; the old "notes" design stays the default.
"""

import asyncio

import investigation_support as tool
import pytest
from test_investigation_agent import Models, ask, step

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


def on(point, to, question):
    return ask(to, question) | {"point": point}


def trace(play, kind):
    return [e.data for e in play.store.case_trace(tool.MERCHANT, play.case_id) if e.kind == kind]


def settle(point, message, quote, state="settled"):
    return {"point": point, "state": state, "message": message, "quote": quote, "why": "Scripted."}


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
    assert models.m["write_memory"].seen == []
    assert RuntimeSettings.model_fields["coordination_memory"].default == "notes"
    assert "coordination_memory" in TOP_BEHAVIOUR  # the version fingerprint tells them apart


def test_the_case_starts_with_code_drawn_points_and_the_points_prompt(tmp_path, models):
    opened(tmp_path, models, step("wait"))
    first = models.m["decide"].seen[0]
    ids = [p["id"] for p in first["points"]]
    # Core points for a rejected cancellation, then the playbook's tests for "No Answer".
    assert ids[:4] == ["A1", "A2", "A3", "A4"] and "K1" in ids and "E8" in ids
    assert all(p["state"] == "open" for p in first["points"])
    assert first["question_rounds"]["limit_per_person"] == 3
    assert first["enough_to_act"] is False
    assert "## Case points" in inv.prompts_for("cancellation", "points")["decide"]
    assert "## Case points" not in inv.prompts_for("cancellation")["decide"]


def test_a_question_must_name_an_open_point_and_is_recorded_against_it(tmp_path, models):
    play = opened(
        tmp_path,
        models,
        step("ask", ask=[ask("parcel_holder", "What happened?")]),
        step("ask", ask=[on("Z9", "parcel_holder", "What happened?")]),
        step("ask", ask=[on("A1", "parcel_holder", "What happened when you tried to deliver?")]),
        step(
            "ask",
            ask=[on("new: whether the gate code works", "merchant", "Does the gate code work?")],
        ),
        step("wait"),
    )
    seen = models.m["decide"].seen
    assert "Name in `point`" in seen[1]["not_done"][0]
    assert "Z9 is not a point" in seen[2]["not_done"][0]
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
    play = opened(
        tmp_path,
        models,
        step("ask", ask=[on("A1", "parcel_holder", "What happened?")]),
        step("wait"),
    )
    models.queue(
        "write_memory",
        {"updates": [settle("A1", 3, "I called at ten and nobody answered")]},  # not in the reply
        {"updates": [settle("A1", 3, "called twice around 10am")]},
    )
    models.queue(
        "decide",
        step("ask", ask=[on("A1", "parcel_holder", "What happened exactly?")]),
        step("wait"),
    )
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
    assert "Point A1 is settled" in seen[-1]["not_done"][0]
    assert "called twice around 10am" in seen[-1]["not_done"][0]


def test_a_vague_point_gets_one_follow_up_then_is_unavailable(tmp_path, models):
    play = opened(
        tmp_path,
        models,
        step("ask", ask=[on("A4", "parcel_holder", "Can you deliver today?")]),
        step("wait"),
    )
    models.queue("write_memory", {"updates": [settle("A4", 3, "maybe later", state="vague")]})
    models.queue(
        "decide", step("ask", ask=[on("A4", "parcel_holder", "By what time today?")]), step("wait")
    )
    asyncio.run(play.reply("holder", "maybe later"))
    models.queue("write_memory", {"updates": [settle("A4", 5, "we will see", state="vague")]})
    models.queue(
        "decide", step("ask", ask=[on("A4", "parcel_holder", "Today or not?")]), step("wait")
    )
    asyncio.run(play.reply("holder", "we will see"))
    seen = models.m["decide"].seen
    a4 = next(p for p in seen[-2]["points"] if p["id"] == "A4")
    assert a4["state"] == "unavailable" and a4["why"] == "still vague after a follow-up"
    assert "Point A4 is unavailable" in seen[-1]["not_done"][0]


def test_one_follow_up_per_point_and_person(tmp_path, models):
    play = opened(
        tmp_path,
        models,
        step("ask", ask=[on("K1", "parcel_holder", "Which number did you call?")]),
        step("wait"),
    )
    models.queue("write_memory", {"updates": []}, {"updates": []})
    models.queue(
        "decide", step("ask", ask=[on("K1", "parcel_holder", "Was it 03 000111?")]), step("wait")
    )
    asyncio.run(play.reply("holder", "Thanks."))
    models.queue(
        "decide", step("ask", ask=[on("K1", "parcel_holder", "Which one exactly?")]), step("wait")
    )
    asyncio.run(play.reply("holder", "OK."))
    assert (
        "already asked of the parcel_holder with one follow-up"
        in models.m["decide"].seen[-1]["not_done"][0]
    )
    assert [a["question"] for a in trace(play, "point_asked")] == ["Q1", "Q2"]


def test_three_rounds_per_person_before_the_report(tmp_path, models):
    play = opened(
        tmp_path,
        models,
        step("ask", ask=[on("A1", "parcel_holder", "What happened?")]),
        step("wait"),
    )
    for question, point in (("Which number did you call?", "K1"), ("At what time?", "N5")):
        models.queue("write_memory", {"updates": []})
        models.queue(
            "decide", step("ask", ask=[on(point, "parcel_holder", question)]), step("wait")
        )
        asyncio.run(play.reply("holder", "Hmm."))
    models.queue("write_memory", {"updates": []})
    models.queue(
        "decide",
        step("ask", ask=[on("E5", "parcel_holder", "Did you go to the address?")]),
        step("wait"),
    )
    asyncio.run(play.reply("holder", "Hmm."))
    seen = models.m["decide"].seen
    assert "has had 3 questions, the limit before the report" in seen[-1]["not_done"][0]
    assert seen[-1]["question_rounds"]["used"] == {"parcel_holder": 3}
    e5 = next(p for p in seen[-1]["points"] if p["id"] == "E5")
    assert e5["state"] == "unavailable" and "question limit" in e5["why"]
    assert len([t for t in tool.CasePlay.transcript(play) if t["who"] == "To Parcel holder"]) == 3


def test_enough_to_act_refuses_further_questions(tmp_path, models):
    play = opened(
        tmp_path,
        models,
        step("ask", ask=[on("A1", "parcel_holder", "What happened?")]),
        step("wait"),
    )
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
        step("ask", ask=[on("K1", "parcel_holder", "Which number did you call?")]),
        step("wait"),
    )
    asyncio.run(play.reply("holder", reply))
    seen = models.m["decide"].seen
    assert seen[-2]["enough_to_act"] is True
    assert "you have enough to act" in seen[-1]["not_done"][0]


def test_the_safety_stop_hands_the_case_to_staff(tmp_path, models, monkeypatch):
    monkeypatch.setattr(case_points, "ROUNDS_PER_CASE", 2)
    play = opened(
        tmp_path,
        models,
        step(
            "ask",
            ask=[
                on("A1", "parcel_holder", "What happened?"),
                on("A3", "merchant", "What did the customer tell you?"),
            ],
        ),
        step("wait"),
    )
    models.queue("write_memory", {"updates": []})
    models.queue(
        "decide", step("ask", ask=[on("K1", "parcel_holder", "Which number did you call?")])
    )
    asyncio.run(play.reply("holder", "Hmm."))
    case = play.store.load_case(tool.MERCHANT, play.case_id)
    assert case.flag_reason == "question_limit"
    assert "safety stop" in trace(play, "open_handoff")[-1]["issue"]


def test_the_working_view_keeps_new_messages_and_the_transcript_is_a_lookup(
    tmp_path, models, monkeypatch
):
    monkeypatch.setattr(inv.CaseInvestigator, "RECENT_MESSAGES", 1)
    play = opened(
        tmp_path,
        models,
        step("ask", ask=[on("A1", "parcel_holder", "What happened?")]),
        step("wait"),
    )
    models.queue("write_memory", {"updates": []})
    models.queue("decide", step("check", check="transcript"), step("wait"))
    asyncio.run(play.reply("holder", "I called, no answer."))
    seen = models.m["decide"].seen
    assert seen[-2]["messages_left_out"] >= 1 and len(seen[-2]["messages"]) < len(
        seen[-1]["messages"]
    )
    assert "messages_left_out" not in seen[-1]


def test_the_transcript_lookup_is_refused_without_points(tmp_path, models):
    opened(tmp_path, models, step("check", check="transcript"), step("wait"), memory="notes")
    assert "Every message is already in `messages`" in models.m["decide"].seen[1]["not_done"][0]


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
    assert not case_points.enough_to_act(points)
