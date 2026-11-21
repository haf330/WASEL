"""Evidence lifetime checks; models are scripted, not semantic accuracy tests."""

import asyncio
from types import SimpleNamespace

from test_investigation_agent import REPORT, Models, ask, started, step

from wasel_core.coordination.investigation import agent as inv


def test_late_attachment_does_not_renumber_known_messages():
    agent = object.__new__(inv.CaseInvestigator)
    events = []
    agent._events = lambda tools, kind: [e for e in events if e.kind == kind]
    agent._trace = lambda case, kind, **data: events.append(SimpleNamespace(kind=kind, data=data))
    messages = [SimpleNamespace(message_id="existing")]
    tools = SimpleNamespace(case=None, _messages=lambda: messages)
    assert agent._message_numbers(tools) == {"existing": 1}
    messages.insert(0, SimpleNamespace(message_id="older-attached-later"))
    assert agent._message_numbers(tools) == {"existing": 1, "older-attached-later": 2}
    assert len(events) == 2


def test_confirmation_uses_sent_snapshot_and_marks_changed_record(tmp_path, monkeypatch):
    models = Models()
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    sent_phone = models.m["decide"].seen[-1]["confirmations"][0]["details_sent"]["customer_phone"]
    original = inv.CaseInvestigator._load_confirm_values

    async def changed(self, tools):
        await original(self, tools)
        tools.confirm_values["customer_phone"] = "03 111222"

    monkeypatch.setattr(inv.CaseInvestigator, "_load_confirm_values", changed)
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("holder", "The details you sent are correct."))
    assert models.m["read_confirmation"].seen[-1]["details_sent"]["customer_phone"] == sent_phone
    row = next(
        r for r in models.m["decide"].seen[-1]["confirmations"] if r["role"] == "parcel_holder"
    )
    assert row["status"] == "record_changed_since_sent"
    assert row["status_for_sent_details"] == "confirmed"


def test_later_correction_is_read_after_confirmation(tmp_path):
    models = Models()
    play = started(
        tmp_path,
        models,
        step("ask", ask=[ask("merchant", "What did the customer say?")]),
        step("wait"),
    )
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("merchant", "The details are correct."))
    models.queue(
        "read_confirmation",
        {
            "status": "corrected",
            "corrections": [{"field": "customer_phone", "their_value": "03 111222"}],
        },
    )
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("merchant", "Correction: the phone is 03 111222."))
    row = next(r for r in models.m["decide"].seen[-1]["confirmations"] if r["role"] == "merchant")
    assert row["status"] == "corrected" and row["corrections"][0]["their_value"] == "03 111222"
    assert len(models.m["read_confirmation"].seen) == 2


def test_said_note_cannot_use_an_outgoing_question_as_evidence(tmp_path):
    models = Models()
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    models.queue(
        "decide",
        step("wait", notes=[{"kind": "said", "text": "Driver said X", "refs": [1]}]),
        step("wait"),
    )
    asyncio.run(play.reply("holder", "Details correct. I called."))
    assert "outgoing question" in models.m["decide"].seen[-1]["not_done"][0]


def test_unknown_report_is_classified_from_structure_not_heading(tmp_path):
    models = Models()
    play = started(
        tmp_path,
        models,
        step(
            "ask",
            ask=[
                ask("parcel_holder", "What happened?"),
                ask("merchant", "What did the customer say?"),
            ],
        ),
        step("wait"),
    )
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("holder", "Details correct. I cannot recall what happened."))
    models.queue("decide", step("report"))
    models.queue(
        "write_report",
        {**REPORT, "problem_clear": False, "cause": "Unknown: no account explains the failure."},
    )
    asyncio.run(play.reply("merchant", "Details correct. The customer did not tell me."))
    [report] = [e.data["text"] for e in play._trace() if e.kind == "report_details"]
    assert "Why it failed (not determined):" in report
    [call] = [e for e in play._trace() if e.kind == "call" and e.data["name"] == "write_report"]
    assert call.data["result"]["problem_clear"] is False
    assert inv.runtime_identity()["agent"] == "investigation"


# M99 (owner, 2026-11-14): R151/R153 read "I can't confirm ..." as confirmed.


def test_stated_unknown_is_not_confirmed_and_is_not_asked_again(tmp_path):
    models = Models()
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    models.queue(
        "read_confirmation",
        {"status": "not_confirmed", "corrections": [], "unconfirmed": ["customer_name"]},
    )
    models.queue("decide", step("ask", ask=[ask("parcel_holder", "Where is the parcel now?")]))
    models.m["decide"].default = step("wait")
    asyncio.run(play.reply("holder", "I called the number. I can't confirm the customer name."))
    row = next(
        r for r in models.m["decide"].seen[-1]["confirmations"] if r["role"] == "parcel_holder"
    )
    assert row["status"] == "not_confirmed" and row["unconfirmed"] == ["customer_name"]
    last = [e for e in play.transcript() if e["who"] == "To Parcel holder"][-1]["text"]
    assert "Where is the parcel now?" in last
    assert inv.CONFIRM_AGAIN[0] not in last


def test_details_check_reminder_follows_an_arabic_question(tmp_path):
    # Quick-set rerun 2026-11-21 (phone-company-record-wrong): an Arabic question to a driver who
    # had written in Arabic ended with the English details-check line.
    models = Models()
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    models.queue("read_confirmation", {"status": "not_addressed", "corrections": []})
    question = "هل الرقم الذي تتواصل معه هو 03 112222؟"
    models.queue("decide", step("ask", ask=[ask("parcel_holder", question)]))
    models.m["decide"].default = step("wait")
    asyncio.run(play.reply("holder", "رقم غلط"))
    last = [e for e in play.transcript() if e["who"] == "To Parcel holder"][-1]["text"]
    assert question in last
    assert inv.CONFIRM_AGAIN[1] in last
    assert inv.CONFIRM_AGAIN[0] not in last


def test_details_check_reminder_goes_on_one_question_per_person(tmp_path):
    # M154 (owner, 2026-11-21): with the line on every question, people kept answering "I can't
    # confirm the order details" and the decider asked why, costing questions.
    models = Models()
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    models.m["read_confirmation"].default = {"status": "not_addressed", "corrections": []}
    models.queue("decide", step("ask", ask=[ask("parcel_holder", "What time did you call?")]))
    models.m["decide"].default = step("wait")
    asyncio.run(play.reply("holder", "I called, nobody answered."))
    models.queue("decide", step("ask", ask=[ask("parcel_holder", "Can you go after 5 today?")]))
    asyncio.run(play.reply("holder", "Around 10am."))
    sent = [e["text"] for e in play.transcript() if e["who"] == "To Parcel holder"]
    second = next(t for t in sent if "What time did you call?" in t)
    third = next(t for t in sent if "Can you go after 5 today?" in t)
    assert inv.CONFIRM_AGAIN[0] in second
    assert inv.CONFIRM_AGAIN[0] not in third and inv.CONFIRM_AGAIN[1] not in third


def test_confirmed_rows_keep_their_earlier_shape(tmp_path):
    models = Models()
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("holder", "The details are correct."))
    row = next(
        r for r in models.m["decide"].seen[-1]["confirmations"] if r["role"] == "parcel_holder"
    )
    assert row["status"] == "confirmed" and "unconfirmed" not in row


def test_unconfirmed_fields_go_with_not_confirmed_only():
    import pytest
    from pydantic import ValidationError

    from wasel_core.coordination.investigation import base

    base.ConfirmationRead(status="not_confirmed", unconfirmed=("order_price",))
    for bad in (
        {"status": "not_confirmed"},
        {"status": "confirmed", "unconfirmed": ("order_price",)},
        {"status": "not_confirmed", "unconfirmed": ("order_price", "order_price")},
        {"status": "not_confirmed", "unconfirmed": ("address",) * 5},
    ):
        with pytest.raises(ValidationError):
            base.ConfirmationRead(**bad)
    assert "not_confirmed" in inv.PROMPT["read_confirmation"]
    assert "never confirming it" in inv.PROMPT["read_confirmation"]
    schema = base.ConfirmationRead.model_json_schema()
    assert schema["properties"]["unconfirmed"]["maxItems"] == 4
