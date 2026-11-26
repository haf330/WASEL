"""M157 (owner, 2026-11-22): the coordination agent's tools redesign, offline with scripted models.

Shipped with the points memory under `coordination_memory = "points"`. One test group per choice:
T1 tool form, T2 tools per stage, T3 the lighter ask, T4 no overlapping tools, T5 action results,
T6 no memory writing in the decision, T7 the tool-list version. Scripted models check mechanics,
not reasoning quality; nothing here calls a live model.
"""

import asyncio
import json
import re
from pathlib import Path

import investigation_support as tool
import pytest
import test_coordination_staff as staff_support
from pydantic import ValidationError
from test_coordination_records import DRIVER, MERCHANT, person
from test_coordination_staff import seed
from test_investigation_agent import REPORT, Models
from test_investigation_points import STAFF, WAIT, act, on, opened, settle, tools_of, trace

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.coordination.investigation import actions
from wasel_core.coordination.investigation import agent as inv
from wasel_core.failures import CATALOG, RAW, REFUSAL_CODES, Source, classify
from wasel_runtime import version

staff_case = staff_support.staff_case
SRC = Path(__file__).resolve().parents[2] / "src"


@pytest.fixture
def models():
    return Models()


def schema_of(names, **variant):
    return actions.json_schema(actions.decision_model(tuple(names), **variant))


def shapes_in(schema) -> dict:
    """Each offered tool's schema, by its name."""
    found = {}
    for shape in schema["$defs"].values():
        name = shape.get("properties", {}).get("tool", {}).get("enum")
        if name:
            found[name[0]] = shape
    return found


def corrections(models) -> list[str]:
    """The problems code sent back to the decider (a correction round), as the model saw them."""
    found: list[str] = []
    original = models.m["decide"].complete

    async def complete(messages, context):
        for message in messages:
            text = message["content"]
            if (
                isinstance(text, str)
                and text.startswith("Return one JSON object")
                and (text not in found)
            ):
                found.append(text)
        return await original(messages, context)

    models.m["decide"].complete = complete
    return found


def confirmed_by_merchant(play, models):
    """The merchant answers the details check, so nobody else owes a reply."""
    models.queue("write_memory", {"updates": []})
    models.queue("decide", WAIT)
    asyncio.run(play.reply("merchant", "All correct."))


# T1: thinking plus one action, from separate tool shapes, in the structured answer.


def test_a_decision_is_thinking_plus_one_action_from_separate_tool_shapes():
    schema = schema_of(actions.STAGE_TOOLS["investigating"], card="delay")
    assert set(schema["properties"]) == {"thinking", "action"}
    assert schema["required"] == ["thinking", "action"]
    assert "anyOf" in schema["properties"]["action"] and "oneOf" not in json.dumps(schema)
    assert '"const"' not in json.dumps(schema)  # plain enums for strict-schema endpoints
    shapes = shapes_in(schema)
    assert set(shapes) == set(actions.STAGE_TOOLS["investigating"])
    for name, shape in shapes.items():
        assert shape["description"], f"{name} has no description"
    # Each shape has only its own fields.
    assert set(shapes["wait_for_reply"]["properties"]) == {"tool"}
    assert set(shapes["hand_to_staff"]["properties"]) == {"tool", "issue"}
    assert set(shapes["close_on_company_step"]["properties"]) == {"tool", "step_sequence", "reason"}
    assert set(shapes["watch_agreed_step"]["properties"]) == {"tool", "agreement"}
    assert set(shapes["report_to_manager"]["properties"]) == {
        "tool",
        "report_reason",
        "confirmed_pin",
    }


def test_the_points_decision_goes_through_the_structured_answer(tmp_path, models):
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    step = trace(play, "open_step")[0]["step"]
    assert step["next"] == "ask" and step["action"]["point"] == "A1"
    assert step["thinking"] == "Scripted thinking."
    # The prompt tells the decider to pick one action from `your_tools`, with no old forms.
    prompt = inv.prompts_for("cancellation", "points")["decide"]
    assert "`your_tools`" in prompt and "one `action`" in prompt
    for old in ("`not_done`", "`ledger`", "`tell`", "`handoff`", "`quiet_wait`", "`check`"):
        assert old not in prompt, old
    for card in inv.CARDS:
        assert "{{" not in inv.prompts_for(card, "points")["decide"]


# T2: code offers only the tools the stage allows.


@pytest.mark.parametrize(
    ("stage", "manager_task", "expected"),
    [
        (
            "investigating",
            False,
            (
                "read_order_details",
                "read_earlier_cases",
                "read_transcript",
                "ask",
                "request_call",
                "answer_person",
                "report_to_manager",
                "watch_agreed_step",
                "wait_for_reply",
                "hand_to_staff",
                "close_on_company_step",
            ),
        ),
        ("report_with_manager", False, ("answer_person", "update_manager", "wait_for_reply")),
        ("decided", False, ("answer_person", "update_manager", "wait_for_reply")),
        # M216: a manager task may need the record itself (Story 11).
        ("investigating", True, ("read_order_details", "ask", "update_manager", "wait_for_reply")),
        (
            "following_up",
            False,
            (
                "read_order_details",
                "ask",
                "answer_person",
                "report_to_manager",
                "wait_for_reply",
                "close_on_company_step",
            ),
        ),
    ],
)
def test_each_stage_offers_exactly_its_tools(stage, manager_task, expected):
    found = actions.offered(
        stage,
        card="delay",
        manager_task=manager_task,
        reply_owed=True,
        report_required=False,
        ask_to=("merchant", "parcel_holder"),
    )
    assert set(found) == set(expected) | {"hand_to_staff"}  # hand to staff is always offered


def test_value_rules_take_tools_off_the_list():
    base = dict(manager_task=False, ask_to=("merchant", "parcel_holder"))
    cancellation = actions.offered(
        "investigating", card="cancellation", reply_owed=True, report_required=False, **base
    )
    assert "watch_agreed_step" not in cancellation  # M190: cancellations report the plan
    idle = actions.offered(
        "investigating", card="delay", reply_owed=False, report_required=False, **base
    )
    assert "wait_for_reply" not in idle
    required = actions.offered(
        "investigating", card="delay", reply_owed=True, report_required=True, **base
    )
    assert "watch_agreed_step" not in required and "close_on_company_step" not in required
    assert "ask" in required and "request_call" in required  # a reply is owed: it can wait
    # M211 (story 7): nothing could be waited for, so no new question or call request.
    due = actions.offered(
        "investigating", card="delay", reply_owed=False, report_required=True, **base
    )
    assert "ask" not in due and "request_call" not in due and "report_to_manager" in due
    nobody = actions.offered(
        "investigating",
        card="delay",
        manager_task=False,
        reply_owed=True,
        report_required=False,
        ask_to=("merchant",),
    )
    assert "ask" in nobody and "request_call" not in nobody  # a call request is the driver's
    early = actions.offered(
        "decided", card="delay", reply_owed=True, report_required=False, early_reply=True, **base
    )
    assert "report_to_manager" in early


def test_a_tool_not_offered_is_not_in_the_schema_and_is_sent_back(tmp_path, models):
    # At the start nobody owes a reply, so waiting is not offered.
    sent_back = corrections(models)
    play = opened(tmp_path, models, WAIT, STAFF)
    first = models.m["decide"].seen[0]
    assert "wait_for_reply" not in tools_of(first)
    assert len(sent_back) == 1 and "`wait_for_reply` is not offered" in sent_back[0]
    assert trace(play, "open_step")[0]["step"]["next"] == "hand_to_staff"
    with pytest.raises(ValidationError):
        actions.decision_model(("ask", "hand_to_staff")).model_validate(WAIT)


def test_waiting_is_offered_while_a_reply_is_owed(tmp_path, models):
    opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    seen = models.m["decide"].seen
    assert "wait_for_reply" not in tools_of(seen[0])
    assert "wait_for_reply" in tools_of(seen[1])


def test_ask_names_only_the_people_with_rounds_left(tmp_path, models, monkeypatch):
    monkeypatch.setattr(inv.case_points, "ROUNDS_PER_PERSON", 1)
    sent_back = corrections(models)
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.queue("write_memory", {"updates": []})
    # The driver used their one round, so `to` offers only the merchant.
    models.queue("decide", on("K1", "parcel_holder", "Which number?"), STAFF)
    asyncio.run(play.reply("holder", "Hmm."))
    assert sent_back and "parcel_holder" in sent_back[0]
    assert len([a for a in trace(play, "open_asked") if a["to"] == "parcel_holder"]) == 1


# T3: the lighter ask, and requesting a call as its own tool.


def test_ask_carries_to_point_question_and_two_likely_answers():
    shape = shapes_in(schema_of(("ask", "hand_to_staff")))["ask"]
    assert set(shape["properties"]) == {"tool", "to", "holder_step", "point", "question", "answers"}
    assert shape["properties"]["question"]["maxLength"] == 160
    answers = shape["properties"]["answers"]
    assert answers["minItems"] == answers["maxItems"] == 2
    likely = actions.LikelyAnswer.model_json_schema()
    assert set(likely["properties"]) == {"answer", "changes"}  # `how` is dropped
    assert set(likely["properties"]["changes"]["enum"]) == {
        "cause",
        "report",
        "manager_decision",
        "nothing",
    }


def test_a_long_question_is_sent_back_before_anything_is_sent(tmp_path, models):
    sent_back = corrections(models)
    play = opened(
        tmp_path,
        models,
        on("A1", "parcel_holder", "Why " * 50),
        on("A1", "parcel_holder", "Why?"),
        WAIT,
    )
    assert sent_back and "In your `ask` action" in sent_back[0] and "160" in sent_back[0]
    assert [a["question"] for a in trace(play, "open_asked")] == ["Why?"]


def test_requesting_a_call_is_its_own_tool(tmp_path, models):
    play = opened(
        tmp_path,
        models,
        act("request_call", point="K1", request="Please call the number on the order now."),
        WAIT,
    )
    (asked,) = trace(play, "open_asked")
    assert asked["to"] == "parcel_holder" and asked["question_kind"] == "request"
    assert trace(play, "point_asked")[0]["point"] == "K1"


# T4: no overlapping tools.


def test_tools_do_not_overlap():
    every = set(actions.ALL_TOOLS)
    assert not any("order_steps" in name for name in every)  # the steps are read at each wake
    assert {"wait_for_reply", "watch_agreed_step", "hand_to_staff"} <= every
    assert {"answer_person", "update_manager", "report_to_manager"} <= every
    assert not {"tell", "report", "wait", "quiet_wait", "handoff", "check"} & every
    # Updating the manager comes only after the report; answering a person never reaches them.
    assert "update_manager" not in actions.STAGE_TOOLS["investigating"]
    answer = shapes_in(schema_of(("answer_person", "hand_to_staff")))["answer_person"]
    assert "branch_manager" not in answer["properties"]["to"]["enum"]


def test_answer_a_person_and_report_then_update_the_manager(tmp_path, models):
    play = opened(
        tmp_path,
        models,
        act("answer_person", to="merchant", note="We are looking into it."),
        on("A1", "parcel_holder", "What happened?"),
        WAIT,
    )
    assert trace(play, "action_result")[0]["outcome"] == "done"
    confirmed_by_merchant(play, models)
    reply = "I called at 10, no answer. She works till 5. I pass there only mornings."
    models.queue(
        "write_memory",
        {
            "updates": [
                settle("A1", 5, "I called at 10, no answer"),
                settle("A2", 5, "She works till 5"),
                settle("A3", 5, "She works till 5"),
                settle("A4", 5, "I pass there only mornings"),
            ]
        },
    )
    models.queue("decide", act("report_to_manager"))
    models.queue("write_report", REPORT)
    asyncio.run(play.reply("holder", reply))
    assert play.store.case_proposals(tool.MERCHANT, play.case_id)
    # A later wake with the report out offers the after-report tools only.
    models.queue("write_memory", {"updates": []})
    models.queue("decide", act("update_manager", note="The driver adds nothing new."), WAIT)
    asyncio.run(play.reply("merchant", "Any news?"))
    (later,) = [
        v
        for v in models.m["decide"].seen
        if v.get("last_action", {}).get("tool") == "report_to_manager"
    ]
    assert later["last_action"]["detail"].startswith("Sent as message")
    assert later["stage"] == "report_with_manager"
    assert set(tools_of(later)) == {
        "answer_person",
        "update_manager",
        "wait_for_reply",
        "hand_to_staff",
    }
    updated = [r for r in trace(play, "action_result") if r["tool"] == "update_manager"]
    assert updated and updated[0]["outcome"] == "done" and updated[0]["message"]


def test_watch_an_agreed_step_on_a_delay(staff_case):
    company, store, policy = staff_case
    policy = policy.model_copy(update={"coordination_memory": "points"})
    seed(company, DRIVER, "delay")
    models, messaging = Models(), RecordingMessagingAdapter()
    models.m["write_memory"].default = {"updates": []}
    coord = models.factory(store, messaging, company, policy, company.state.now)
    models.queue("decide", on("A1", "parcel_holder", "What happened?"), WAIT)
    (case,) = asyncio.run(coord.poll_delays(MERCHANT))
    quote = "I reached the customer. We agreed I will deliver on this trip."

    def agree(_):
        seen = models.m["decide"].seen[-1]
        assert "watch_agreed_step" in tools_of(seen)
        number = next(m["number"] for m in seen["messages"] if m.get("text") == quote)
        return act(
            "watch_agreed_step",
            agreement={
                "next_step": "Delivery on this trip",
                "sources": [{"message": number, "quote": quote}],
            },
        )

    models.m["decide"].default = agree
    asyncio.run(coord.receive(person("synthetic:driver-7"), quote, dedupe_key="agreement"))
    assert store.load_case(MERCHANT, case.case_id).delay_watch is not None
    results = [
        e.data for e in store.case_trace(MERCHANT, case.case_id) if e.kind == "action_result"
    ]
    assert results[-1]["tool"] == "watch_agreed_step" and results[-1]["outcome"] == "waiting"
    # M163: following up the watched step starts a new question count.
    assert models.m["decide"].seen[-1]["question_rounds"]["used"] == {"parcel_holder": 1}
    models.m["decide"].default = WAIT
    asyncio.run(coord.receive(person("synthetic:driver-7"), "On my way now.", dedupe_key="later"))
    assert models.m["decide"].seen[-1]["question_rounds"]["used"] == {}


def watch_attempt(staff_case, read):
    """A points delay where the decider watches the driver's reply; `read` is the scripted
    M183 commitment check (a dict, or an exception class to fail the call)."""
    company, store, policy = staff_case
    policy = policy.model_copy(update={"coordination_memory": "points"})
    seed(company, DRIVER, "delay")
    models, messaging = Models(), RecordingMessagingAdapter()
    models.m["write_memory"].default = {"updates": []}
    if isinstance(read, dict):
        models.m["read_commitment"].default = read
    else:
        models.m["read_commitment"].default = None  # no scripted answer: the call fails
    coord = models.factory(store, messaging, company, policy, company.state.now)
    models.queue("decide", on("A1", "parcel_holder", "Could you make 17:30 today?"), WAIT)
    (case,) = asyncio.run(coord.poll_delays(MERCHANT))
    quote = "Yes, 17:30 works."

    def agree(_):
        seen = models.m["decide"].seen[-1]
        if seen.get("last_action", {}).get("tool") == "watch_agreed_step":
            return WAIT
        number = next(m["number"] for m in seen["messages"] if m.get("text") == quote)
        return act(
            "watch_agreed_step",
            agreement={
                "next_step": "Delivery at 17:30 today",
                "sources": [{"message": number, "quote": quote}],
            },
        )

    models.m["decide"].default = agree
    asyncio.run(coord.receive(person("synthetic:driver-7"), quote, dedupe_key="reply"))
    results = [
        e.data for e in store.case_trace(MERCHANT, case.case_id) if e.kind == "action_result"
    ]
    events = [e.kind for e in store.case_trace(MERCHANT, case.case_id)]
    return store.load_case(MERCHANT, case.case_id), models, results, events


def test_a_commitment_check_lets_a_committed_step_be_watched(staff_case):
    """M183 (owner, 2026-11-24): the check reads the reply with WASEL's question before it."""
    case, models, results, events = watch_attempt(
        staff_case, {"kind": "commitment", "why": "They said they will."}
    )
    assert case.delay_watch is not None
    (seen,) = models.m["read_commitment"].seen
    assert seen["cited"][0]["from"] == "parcel_holder"
    assert seen["cited"][0]["reply"] == "Yes, 17:30 works."
    assert "Could you make 17:30 today?" in seen["cited"][0]["wasel_asked_before"]
    assert "commitment_checked" in events


def test_availability_or_an_offer_refuses_the_watch(staff_case):
    case, _, results, _ = watch_attempt(
        staff_case, {"kind": "availability_or_offer", "why": "A yes to could you."}
    )
    assert case.delay_watch is None
    refused = [r for r in results if r["tool"] == "watch_agreed_step"][0]
    assert refused["outcome"] == "refused" and refused["code"] == "not_committed"
    assert "Ask the person who will act once" in refused["detail"]


def test_a_failed_commitment_check_still_watches(staff_case):
    """Owner, 2026-11-24: "Yes, still watch"; the failure is traced."""
    case, _, _, events = watch_attempt(staff_case, None)
    assert case.delay_watch is not None
    assert "commitment_check_failed" in events


# T5: every action returns its result, with fixed refusal codes.


def test_every_action_returns_its_result_to_the_next_decision(tmp_path, models):
    play = opened(
        tmp_path,
        models,
        on("A1", "parcel_holder", "What happened?"),
        on("A2", "parcel_holder", "Why?"),
        WAIT,
    )
    seen = models.m["decide"].seen
    assert "last_action" not in seen[0]
    done = seen[1]["last_action"]
    asked = next(m for m in seen[1]["messages"] if "What happened?" in m.get("text", ""))
    assert done == {
        "tool": "ask",
        "outcome": "done",
        "code": None,
        "detail": f"Sent as message {done['message']}.",
        "message": done["message"],
    }
    assert done["message"] == asked["number"]
    refused = seen[2]["last_action"]
    assert refused["outcome"] == "refused" and refused["code"] == "reply_pending"
    waiting = trace(play, "action_result")[-1]
    assert waiting["tool"] == "wait_for_reply" and waiting["outcome"] == "waiting"


def test_refusal_codes_are_fixed_names_in_the_failure_catalogue():
    text = "\n".join(p.read_text(encoding="utf-8") for p in SRC.rglob("*.py"))
    used = set(re.findall(r'refuse\(\s*"([a-z_]+)"', text))
    used |= set(inv.CaseInvestigator.DEFAULT_CODES.values()) | {"case_question_limit"}
    assert used and used <= set(REFUSAL_CODES)
    for code in REFUSAL_CODES:
        assert (Source.REFUSAL, code) in RAW
        assert classify(Source.REFUSAL, code).code == f"action.{code}" in CATALOG
    with pytest.raises(ValueError):
        actions.refuse("made_up", "text")
    # A refusal is still the plain text the "notes" design reads.
    assert actions.refuse("point_settled", "Point A1 is settled.") == "Point A1 is settled."


def test_three_refusals_in_a_row_go_to_staff(tmp_path, models):
    play = opened(
        tmp_path,
        models,
        on("Z1", "parcel_holder", "What happened?"),
        on("Z2", "parcel_holder", "What happened?"),
        on("Z3", "parcel_holder", "What happened?"),
    )
    assert [r["code"] for r in trace(play, "action_result")] == ["point_unknown"] * 3
    assert "Three actions in a row were refused" in trace(play, "open_handoff")[-1]["issue"]


# T6: the decision carries no memory writing; the report reads points, quotes and messages.


def test_the_decision_writes_no_notes_and_the_report_reads_the_points(
    tmp_path, models, monkeypatch
):
    proposed = []
    original = inv.CaseInvestigator._run

    async def spied(self, tools, action):
        if action.tool == "propose_to_manager":
            proposed.append(action)
        return await original(self, tools, action)

    monkeypatch.setattr(inv.CaseInvestigator, "_run", spied)
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    confirmed_by_merchant(play, models)
    reply = "I called at 10, no answer. She works till 5. I pass there only mornings."
    models.queue(
        "write_memory",
        {
            "updates": [
                settle("A1", 4, "I called at 10, no answer"),
                settle("A3", 4, "She works till 5"),
                settle("A4", 4, "I pass there only mornings"),
                settle("A2", 4, "no answer", state="unavailable"),
            ]
        },
    )
    models.queue("decide", act("report_to_manager"))
    models.queue("write_report", REPORT)
    asyncio.run(play.reply("holder", reply))
    schema = schema_of(actions.STAGE_TOOLS["investigating"])
    assert "notes" not in json.dumps(schema) and "ledger" not in json.dumps(schema)
    for event in trace(play, "open_step"):
        assert set(event["step"]) <= {"thinking", "next", "action", "ask"}
    decided = models.m["decide"].seen[-1]
    assert "your_notes" not in decided
    assert all("known" not in q for q in decided["questions_asked"])
    (written,) = models.m["write_report"].seen
    assert "your_notes" not in written and "question_rounds" not in written
    a1 = next(p for p in written["points"] if p["id"] == "A1")
    assert a1["quote"] == "I called at 10, no answer" and a1["state"] == "settled"
    assert any(m.get("text") == reply for m in written["messages"])
    assert written["decision_basis"] == "Scripted thinking."
    prompt = inv.prompts_for("cancellation", "points")["write_report"]
    assert "**Case points.**" in prompt
    assert "**Case points.**" not in inv.prompts_for("cancellation")["write_report"]
    # What is still unknown comes from the points.
    (action,) = proposed
    assert any("Why delivery failed" in u and "unavailable" in u for u in action.unknowns)


# T7: the tool list has its own version.


def test_the_tool_list_has_its_own_version_in_the_prompt_and_the_fingerprint(tmp_path, models):
    found = actions.tool_list()
    assert actions.tools_version(found) == actions.TOOLS_VERSION
    found["variants"]["delay:staff"]["$defs"]["HandToStaff"]["description"] += " Changed."
    assert actions.tools_version(found) != actions.TOOLS_VERSION
    changed_stages = actions.tool_list()
    changed_stages["stages"] = {**changed_stages["stages"], "decided": ("wait_for_reply",)}
    assert actions.tools_version(changed_stages) != actions.TOOLS_VERSION
    assert version.prompts()["coordination_tools"] == actions.TOOLS_VERSION
    assert inv.runtime_identity()["tools_version"] == actions.TOOLS_VERSION
    play = opened(tmp_path, models, STAFF)
    (step,) = trace(play, "open_step")
    assert step["tools_version"] == actions.TOOLS_VERSION
    assert "hand_to_staff" in step["tools"] and "wait_for_reply" not in step["tools"]


def test_ask_offers_only_people_the_case_can_reach():
    """2026-11-24 run: branch staff with no contact were offered and the case stalled."""
    every = ("merchant", "parcel_holder", "branch_staff", "branch_manager")
    reachable = {
        "merchant": {"can_be_contacted": True},
        "branch_manager": {"can_be_contacted": True},
    }
    assert inv.contactable(every, reachable) == ("merchant", "parcel_holder", "branch_manager")
    with_staff = reachable | {"branch_staff": {"can_be_contacted": True}}
    assert inv.contactable(every, with_staff) == every
    silent = {"merchant": {"can_be_contacted": False}}
    assert inv.contactable(("merchant", "parcel_holder"), silent) == ("parcel_holder",)


def test_a_points_cancellation_with_a_branch_holder_uses_the_tools_schema(staff_case):
    """2026-11-24 run: d5-cancellation-branch-holder crashed because the notes-era staff schema
    replaced the points tools schema for a cancellation with branch staff."""
    from test_coordination_staff import BRANCH

    company, store, policy = staff_case
    policy = policy.model_copy(update={"coordination_memory": "points"})
    seed(company, BRANCH, "rejection")
    models, messaging = Models(), RecordingMessagingAdapter()
    models.m["write_memory"].default = {"updates": []}
    coord = models.factory(store, messaging, company, policy, company.state.now)
    models.queue("decide", STAFF)
    (case,) = asyncio.run(coord.poll_rejections(MERCHANT))
    results = [
        e.data for e in store.case_trace(MERCHANT, case.case_id) if e.kind == "action_result"
    ]
    assert results and results[-1]["tool"] == "hand_to_staff"
