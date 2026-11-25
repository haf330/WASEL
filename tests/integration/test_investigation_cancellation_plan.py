"""M190 (owner, 2026-11-25): a rejected cancellation is worked like a delay, offline.

The people may agree a plan; instead of watching it, the agent reports it to the Branch Manager,
who approves it and lifts the cancel request, or not. After a yes the usual decision flow tells
people, confirms and watches the agreed step until the company record shows it. Points design
only; the notes design keeps M82. Scripted models check mechanics, not reasoning quality.
"""

import asyncio

import investigation_support as tool
from test_coordination_records import DRIVER
from test_investigation_agent import REPORT, Models
from test_investigation_points import WAIT, act, on, opened, trace

from wasel_core.coordination.investigation import actions
from wasel_core.coordination.investigation import agent as inv

PLAN = "I will deliver it today at 17:30."


def plan_report(models, quote=PLAN, sources=None):
    """A points cancellation where the driver's reply is put to the manager as a plan."""

    def decide(_):
        seen = models.m["decide"].seen[-1]
        if seen.get("last_action", {}).get("tool") == "report_to_manager":
            return WAIT
        number = next(m["number"] for m in seen["messages"] if m.get("text") == PLAN)
        return act(
            "report_to_manager",
            agreement={
                "next_step": "The driver delivers today at 17:30",
                "sources": sources or [{"message": number, "quote": quote}],
                "latest": None,
                "time_words": "today at 17:30",
            },
        )

    return decide


def reported(tmp_path, models, **kwargs):
    models.m["write_memory"].default = {"updates": []}
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.queue("decide", WAIT)
    asyncio.run(play.reply("merchant", "Details are right."))
    models.m["decide"].default = plan_report(models, **kwargs)
    models.queue("write_report", {**REPORT, "agreement": "The driver delivers today at 17:30."})
    asyncio.run(play.reply("holder", PLAN))
    models.m["decide"].default = WAIT
    return play


def results(play):
    return [r for r in trace(play, "action_result") if r["tool"] == "report_to_manager"]


def test_a_cancellation_reports_instead_of_watching_and_may_carry_a_plan():
    found = actions.offered(
        "investigating",
        card="cancellation",
        manager_task=False,
        reply_owed=True,
        report_required=False,
        ask_to=("merchant", "parcel_holder"),
    )
    assert "watch_agreed_step" not in found and "report_to_manager" in found
    shape = actions.OFFERED[actions.decision_model(found, card="cancellation")]
    assert "agreement" in shape["report_to_manager"].model_fields
    (described,) = [
        t for t in actions.describe(found, "cancellation") if t["tool"] == "report_to_manager"
    ]
    assert "lifts the cancel request" in described["use"]
    delay = actions.OFFERED[actions.decision_model(found, card="delay")]
    assert "agreement" not in delay["report_to_manager"].model_fields


def test_an_agreed_plan_is_checked_and_reaches_the_report(tmp_path):
    models = Models()
    play = reported(tmp_path, models)
    assert play.store.case_proposals(tool.MERCHANT, play.case_id)
    (plan,) = [e["agreement"] for e in trace(play, "plan_agreed")]
    assert plan["agreed_by"] == [{"role": "parcel_holder", "words": PLAN}]
    assert plan["time_words"] == "today at 17:30"
    (checked,) = models.m["read_commitment"].seen
    assert checked["cited"][0]["reply"] == PLAN
    (writer,) = models.m["write_report"].seen
    assert writer["agreed_plan"]["next_step"] == "The driver delivers today at 17:30"
    report = [e["text"] for e in play.transcript() if e["who"] == "To Branch Manager"][-1]
    assert "Agreed plan: The driver delivers today at 17:30." in report
    # Owner, 2026-11-25: "yes, only for plan reports".
    assert inv.PLAN_QUESTION in report and "What should happen with this order?" not in report
    details = [e["text"] for e in trace(play, "report_details")][-1]
    assert details.endswith(inv.PLAN_QUESTION)


def test_a_cancellation_report_without_a_plan_keeps_the_open_question(tmp_path):
    models = Models()
    models.m["write_memory"].default = {"updates": []}
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.queue("decide", WAIT)
    asyncio.run(play.reply("merchant", "Details are right."))
    models.queue("decide", act("report_to_manager"), WAIT)
    models.queue("write_report", REPORT)
    asyncio.run(play.reply("holder", "I called twice around 10am, no answer."))
    report = [e["text"] for e in play.transcript() if e["who"] == "To Branch Manager"][-1]
    assert "What should happen with this order?" in report and inv.PLAN_QUESTION not in report


def test_a_plan_resting_on_availability_is_sent_back(tmp_path):
    models = Models()
    models.m["read_commitment"].default = {"kind": "availability_or_offer", "why": "An offer."}
    models.m["write_memory"].default = {"updates": []}
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.queue("decide", WAIT)
    asyncio.run(play.reply("merchant", "Details are right."))
    calls = []

    def decide(n):
        calls.append(n)
        return plan_report(models)(n) if len(calls) == 1 else WAIT

    models.m["decide"].default = decide
    asyncio.run(play.reply("holder", PLAN))
    (refused,) = results(play)
    assert refused["outcome"] == "refused" and refused["code"] == "not_committed"
    assert not play.store.case_proposals(tool.MERCHANT, play.case_id)
    assert not trace(play, "plan_agreed")


def test_a_plan_must_quote_incoming_words(tmp_path):
    models = Models()
    models.m["write_memory"].default = {"updates": []}
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.queue("decide", WAIT)
    asyncio.run(play.reply("merchant", "Details are right."))
    calls = []

    def decide(n):
        calls.append(n)
        return plan_report(models, quote="I will deliver tomorrow.")(n) if len(calls) == 1 else WAIT

    models.m["decide"].default = decide
    asyncio.run(play.reply("holder", PLAN))
    (refused,) = results(play)
    assert refused["code"] == "quote_not_found"
    assert not play.store.case_proposals(tool.MERCHANT, play.case_id)


def test_after_a_yes_the_agreed_step_is_watched_until_the_record_shows_it(tmp_path):
    models = Models()
    play = reported(tmp_path, models)
    yes = "Yes, go ahead. I lifted the cancel request."
    models.queue(
        "read_decision",
        {
            "kind": "approve",
            "quote": yes,
            "what_happens": "The driver delivers today at 17:30.",
            "who_must_act": ["parcel_holder"],
            "recipient_actions": [
                {"role": "parcel_holder", "request": "Please deliver it today at 17:30."}
            ],
            "latest": None,
            "time_words": None,
        },
    )
    asyncio.run(play.reply("manager", yes))
    models.m["read_follow_through"].default = {
        "answer": "will_apply",
        "quote": "Yes, I will.",
        "latest": None,
        "time_words": None,
    }
    asyncio.run(play.reply("holder", "Yes, I will."))
    assert trace(play, "decision_watch_started")
    assert play.store.load_case(tool.MERCHANT, play.case_id).is_open
    delivered = play.company.coordination.add_step(
        play.number, "Delivered", holder=DRIVER, branch_id="current"
    ).sequence
    models.m["read_decision_step"].default = {
        "done": True,
        "step_sequence": delivered,
        "why": "Delivered as agreed.",
    }
    play.wait_due(24)
    case = play.store.load_case(tool.MERCHANT, play.case_id)
    assert not case.is_open and f"company step {delivered}" in case.closure_reason


def test_after_a_no_people_are_told_and_the_case_closes(tmp_path):
    models = Models()
    play = reported(tmp_path, models)
    no = "No, cancel it."
    models.queue(
        "read_decision",
        {
            "kind": "decline",
            "quote": no,
            "what_happens": "The branch will cancel the order.",
            "who_must_act": [],
            "recipient_actions": [],
            "latest": None,
            "time_words": None,
        },
    )
    asyncio.run(play.reply("manager", no))
    case = play.store.load_case(tool.MERCHANT, play.case_id)
    assert not case.is_open
    closings = [s for s in models.m["write_message"].seen if s.get("kind") == "closing"]
    assert closings


def test_the_points_prompts_carry_the_plan_rule():
    decide = inv.prompts_for("cancellation", "points", "investigating")["decide"]
    assert "settle a plan with the people before reporting" in decide
    assert "lifts the cancel request" in decide
    report = inv.prompts_for("cancellation", "points")["write_report"]
    assert "`agreement`: the plan people agreed" in report
    assert (
        "`agreement`: the plan people agreed" not in inv.prompts_for("cancellation")["write_report"]
    )
    decided = inv.prompts_for("cancellation", "points", "decided")["decide"]
    assert "early_driver_reply" in decided


def test_a_rejected_cancellation_report_never_suggests_a_return():
    """M195 (owner, 2026-11-25): "No, never suggest return". Points cancellation reports only;
    delay reports and the frozen notes design are unchanged."""
    line = "never suggest a return, cancelling the order, or keeping the cancel request open"
    assert line in inv.prompts_for("cancellation", "points")["write_report"]
    assert line not in inv.prompts_for("delay", "points")["write_report"]
    assert line not in inv.prompts_for("cancellation", "notes")["write_report"]
