"""What the second reader is shown before a send (offline audit, 2026-11-29).

A scripted model and a reader that passes every draft; these check the brief, not judgment.
"""

import asyncio
import json

import investigation_support as tool
from test_case_agent_wake import ASK, WAIT, Harness, Reader, calls, ok


def started(tmp_path):
    h = Harness(tmp_path / "case")
    h.wake.reader = Reader(*[ok() for _ in range(30)])
    h.model.queue(calls(("send_message", {"to": h.pid("driver"), **ASK}), WAIT))
    h.run()
    h.reply("driver", "Nobody answered, she is home after 4.")
    n = len(h.store.case_messages(tool.MERCHANT, h.case.case_id))
    h.model.queue(
        calls(("record_fact", {"text": "Home after 4", "message": n, "quote": "after 4"}), WAIT)
    )
    h.run("reply_from_parcel_holder")
    return h


def report(h, plan):
    args = {
        "what_happened": "No answer.",
        "plan": plan,
        "decision_needed": "Do you approve?",
        "facts": ["F1"],
    }
    h.model.queue(calls(("report_plan", args), WAIT))
    h.run("reply_from_branch_manager")
    return h.wake.reader.briefs[-1]


def decide(h, words, decision):
    h.reply("branch_manager", words)
    message = len(h.store.case_messages(tool.MERCHANT, h.case.case_id))
    plan = len(h.file().plans)
    args = {"plan": plan, "message": message, "quote": words, "decision": decision}
    h.model.queue(calls(("record_decision", args), WAIT))
    h.run("reply_from_branch_manager")


def update(h, text):
    args = {"text": text, "why_it_changes_the_decision": "A new slot.", "facts": ["F1"]}
    h.model.queue(calls(("update_manager", args), WAIT))
    h.run("reply_from_branch_manager")
    return h.wake.reader.briefs[-1]


def send(h, **args):
    h.model.queue(calls(("send_message", args), WAIT))
    h.run("reply_from_branch_manager")
    return json.loads(h.results()[0]["content"]), h.wake.reader.briefs[-1]


def test_reports_and_updates_show_the_manager_conversation(tmp_path):
    h = started(tmp_path)
    report(h, "Deliver Friday 16:00-18:00.")
    decide(h, "No, she is never home Friday.", "declined")
    second = report(h, "Deliver Friday 16:00-18:00 again.")
    theirs = [(m["by"], m["text"]) for m in second["their_latest_messages"]]
    assert ("them", "No, she is never home Friday.") in theirs
    assert any(by == "WASEL" and "Deliver Friday 16:00-18:00." in t for by, t in theirs)
    assert all("Branch Manager" not in m["by"] for m in second["others_latest_messages"])
    h.reply("driver", "I can also try Friday 16:00.")  # news: one answer per manager message
    later = update(h, "The driver can also try Friday 16:00.")
    assert any("again" in m["text"] for m in later["their_latest_messages"])


def test_a_manager_update_shows_the_plan_they_are_deciding_on(tmp_path):
    h = started(tmp_path)
    report(h, "Deliver Friday 16:00-18:00 with the same driver.")
    brief = update(h, "The driver can do Saturday instead.")
    assert brief["plan_waiting_for_the_manager"] == {
        "proposed": "Deliver Friday 16:00-18:00 with the same driver.",
        "state": "proposed",
    }
    assert brief["approved_plan"] is None


def test_an_instruction_says_whether_it_is_a_this_trip_fix_or_a_plan(tmp_path):
    h = started(tmp_path)
    driver = h.pid("driver")
    common = {"to": driver, "purpose": "instruct", "expects": "yes_no", "facts": ["F1"]}
    result, brief = send(h, text="Please call her once more.", this_trip=True, **common)
    assert result["state"] == "sent"
    assert brief["instruction_kind"].startswith("a step the driver who has the parcel")
    assert brief["approved_plan"] is None
    report(h, "Deliver Friday 16:00-18:00.")
    decide(h, "Approved.", "approved")
    _, brief = send(h, text="Please deliver Friday 16:00-18:00.", for_plan=1, **common)
    assert brief["instruction_kind"] == "carries out approved plan 1"
    _, brief = send(h, to=driver, purpose="ask", expects="fact", text="Did you reach her?")
    assert brief["instruction_kind"] is None


def test_the_record_step_keeps_its_detail_and_holder(tmp_path):
    h = started(tmp_path)
    current = asyncio.run(h.history()).current_step
    h.company.coordination.add_step(
        h.number, "Picked Up", holder=current.holder, detail="In Return | Note: On the way back."
    )
    step = h.file().steps[-1]
    _, brief = send(
        h,
        to=h.pid("driver"),
        purpose="inform",
        expects="none",
        text="Thanks, noted that it is on its way back.",
        facts=["F1"],
    )
    assert brief["company_record_now"] == (
        f"Picked Up; detail: In Return | Note: On the way back.; with: {step.holder}"
    )


def test_a_message_that_did_not_send_shows_its_state(tmp_path):
    """Run fa80d29f (2026-12-01): the reader called "my messages to Omar failed" unsupported
    because it could not see that the sends failed."""
    from wasel_core.domain.messaging import MessageSendResult, MessageStatus
    from wasel_core.domain.records import utc_now

    h = Harness(tmp_path / "case")
    h.wake.reader = Reader(*[ok() for _ in range(30)])

    async def fail(request):
        h.messaging.messages.append(request)
        return MessageSendResult(
            message_reference=request.message_reference,
            input_fingerprint=request.fingerprint(),
            status=MessageStatus.FAILED,
            recorded_at=utc_now(),
            reason="The message could not be delivered.",
        )

    real = h.messaging.send_text
    h.messaging.send_text = fail
    h.model.queue(calls(("send_message", {"to": h.pid("driver"), **ASK}), WAIT))
    h.run()
    h.messaging.send_text = real
    again = {**ASK, "text": "Are you still on your round with the parcel?"}
    h.model.queue(calls(("send_message", {"to": h.pid("driver"), **again}), WAIT))
    h.run()
    brief = h.wake.reader.briefs[-1]
    first, *_ = brief["their_latest_messages"]
    assert first["by"] == "WASEL" and first["send"] == "failed"
    assert brief["draft"] == again["text"]
