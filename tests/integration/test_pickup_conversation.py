"""Merchant pickup conversation with a scripted model: code decides what is sent."""

import asyncio
import json
from uuid import uuid4

import httpx
import pytest

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.domain.accounts import AccountContextRequest
from wasel_core.geography.execution import DependencyFailure
from wasel_core.memory.pickups import SQLitePickupRequests
from wasel_core.pickup.conversation import (
    PickupConversation,
    PickupTurn,
    template_language,
    turn_problem,
)
from wasel_core.pickup.coordinator import PickupCoordinator
from wasel_runtime.geography.usage import UsageLedger
from wasel_runtime.pickup_conversation import live_conversation
from wasel_runtime.settings import FilePolicy


def turn(
    action,
    cited=2,
    evidence=None,
    notes=(),
    language="english",
    reply="ok?",
    ready_time=None,
    vehicle=None,
    vehicle_evidence=None,
):
    return json.dumps(
        {
            "action": action,
            "cited_message": cited,
            "evidence": evidence,
            "notes": [{"kind": kind, "excerpt": excerpt} for kind, excerpt in notes],
            "language": language,
            "reply": reply,
            "ready_time": ready_time,
            "vehicle": vehicle,
            "vehicle_evidence": vehicle_evidence,
        }
    )


class ScriptedModel:
    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls = []

    async def complete(self, messages, context):
        self.calls.append(messages)
        output = self.outputs.pop(0)
        if isinstance(output, Exception):
            raise output
        return output


def context(company, sender="fixture-merchant-sender"):
    result = asyncio.run(
        company.resolve_account_context(
            AccountContextRequest(actor_reference=sender, source_channel="whatsapp")
        )
    )
    return result.context


def setup(company, database, settings, *outputs, orders=True, details=True):
    if orders:
        company.state.add_portal_order("fixture-merchant")
        company.state.add_portal_order("fixture-merchant")
    messaging = RecordingMessagingAdapter()
    coordinator = PickupCoordinator(
        company, SQLitePickupRequests(database), messaging, FilePolicy(settings).get_policy()
    )
    model = ScriptedModel(*outputs)
    conversation = PickupConversation(coordinator, model)
    reply = asyncio.run(conversation.start(context(company), uuid4()))
    if details:  # TM4: most tests start once the ready time and vehicle are known
        conversation.ready_time, conversation.vehicle = "at 4", "car"
    return conversation, model, messaging, reply


def say(conversation, text):
    return asyncio.run(conversation.receive(text))


def test_summary_shows_company_records_and_sends_nothing(company, database, simulator_settings):
    conversation, model, messaging, reply = setup(company, database, simulator_settings)
    assert reply.status == "awaiting_confirmation" and reply.request is None
    assert "SIMULATED" in reply.text and "Invented pickup street 1" in reply.text
    assert "عنوان الاستلام" in reply.text  # bilingual until the merchant's language is known
    for order in conversation.draft.orders:
        assert order.company_order_number in reply.text
    assert messaging.messages == [] and model.calls == []


def test_confirmation_sends_once_and_closes(company, database, simulator_settings):
    conversation, model, messaging, _ = setup(
        company, database, simulator_settings, turn("confirm", evidence="eh", language="arabizi")
    )
    reply = say(conversation, "eh ba3at")
    assert reply.status == "confirmed" and reply.request.state == "sent"
    assert reply.request.confirmation == "eh ba3at"
    assert "أُرسل" in reply.text and str(reply.request.pickup_reference) in reply.text
    [message] = messaging.messages
    assert "Merchant notes" not in message.text
    after = say(conversation, "yes again")
    assert after.status == "confirmed" and "اختر طلب استلام من القائمة" in after.text
    assert len(model.calls) == 1 and len(messaging.messages) == 1


def test_no_request_is_sent_while_a_newer_message_waits(company, database, simulator_settings):
    """MB1 (B6): the host says the merchant wrote again, so confirming waits for that text."""
    from wasel_core.conversation.topics import NewerMessage

    conversation, _, messaging, _ = setup(
        company,
        database,
        simulator_settings,
        turn("confirm", evidence="yes"),
        turn("confirm", cited=2, evidence="yes"),
    )
    before = list(conversation.transcript)
    conversation.newer_message = lambda: True
    with pytest.raises(NewerMessage):
        say(conversation, "yes")
    assert conversation.transcript == before and conversation.status == "awaiting_confirmation"
    assert messaging.messages == []
    conversation.newer_message = lambda: False
    assert say(conversation, "yes").status == "confirmed" and len(messaging.messages) == 1


def test_notes_are_labelled_exact_merchant_statements(company, database, simulator_settings):
    conversation, model, messaging, _ = setup(
        company,
        database,
        simulator_settings,
        turn("add_notes", notes=[("extra_packages", "2 more boxes")], reply="Noted. Send?"),
        turn(
            "confirm",
            cited=4,
            evidence="yes",
            notes=[("extra_packages", "2 more boxes")],
            ready_time="after 3pm",
        ),
    )
    reply = say(conversation, "I also have 2 more boxes")
    assert reply.status == "awaiting_confirmation" and reply.text == "Noted. Send?"
    assert messaging.messages == []
    reply = say(conversation, "yes, ready after 3pm. 2 more boxes as said")
    assert reply.request.state == "sent"
    assert [(n.kind, n.text) for n in reply.request.notes] == [
        ("ready_time", "after 3pm"),
        ("vehicle", "car"),
        ("extra_packages", "2 more boxes"),
    ]
    text = messaging.messages[0].text
    assert "Ready (merchant): after 3pm" in text and "Vehicle (merchant): car" in text
    assert "Merchant notes (merchant statements, not in company records):" in text
    assert "- extra packages: 2 more boxes" in text and "ready time" not in text
    assert "Ready: after 3pm · Vehicle: car" in reply.text


def test_cancel_sends_nothing_and_later_yes_is_ignored(company, database, simulator_settings):
    conversation, model, messaging, _ = setup(
        company, database, simulator_settings, turn("cancel", evidence="لا", language="arabic")
    )
    reply = say(conversation, "لا، بدي الغي")
    assert reply.status == "cancelled" and "تم الإلغاء" in reply.text
    assert say(conversation, "yes send").status == "cancelled"
    assert messaging.messages == [] and len(model.calls) == 1


@pytest.mark.parametrize(
    "bad",
    [
        turn("confirm", cited=1, evidence="yes"),  # cites WASEL's summary, not the merchant
        turn("confirm", evidence="yes"),  # "yes" is not in "no"
        turn("cancel", evidence="no", notes=[("other", "no")]),
        turn("add_notes", notes=[("extra_packages", "3 boxes")]),  # not in the message
        "not json",
    ],
)
def test_rejected_proposals_never_send(company, database, simulator_settings, bad):
    conversation, model, messaging, _ = setup(company, database, simulator_settings, bad, bad, bad)
    reply = say(conversation, "no")
    assert reply.status == "awaiting_confirmation" and reply.action is None
    assert "Nothing was sent" in reply.text
    assert len(model.calls) == 1 + conversation.limits.output_corrections
    assert messaging.messages == []
    corrections = model.calls[-1][-1]["content"]
    assert "error" in corrections


def test_correction_then_valid_proposal_is_applied(company, database, simulator_settings):
    conversation, model, messaging, _ = setup(
        company,
        database,
        simulator_settings,
        turn("confirm", cited=1, evidence="ok"),
        turn("confirm", evidence="ok"),
    )
    reply = say(conversation, "ok go ahead")
    assert reply.request.state == "sent" and len(model.calls) == 2
    assert "number 2" in model.calls[1][-1]["content"]


def test_earlier_yes_does_not_count(company, database, simulator_settings):
    conversation, model, messaging, _ = setup(
        company,
        database,
        simulator_settings,
        turn("unclear", reply="Send now?"),
        turn("confirm", cited=2, evidence="yes"),
        turn("confirm", cited=2, evidence="yes"),
        turn("confirm", cited=2, evidence="yes"),
    )
    say(conversation, "yes but wait")
    reply = say(conversation, "hmm")
    assert reply.action is None and messaging.messages == []


def test_unclear_and_off_topic_use_model_reply(company, database, simulator_settings):
    conversation, _, messaging, _ = setup(
        company,
        database,
        simulator_settings,
        turn("off_topic", reply="I can only help with this pickup. Send it?"),
        turn("unclear", cited=4, reply="Should I send it now?"),
    )
    assert say(conversation, "what's the weather").text.startswith("I can only help")
    assert say(conversation, "maybe").action == "unclear"
    assert messaging.messages == []


def test_model_failure_keeps_waiting(company, database, simulator_settings):
    conversation, _, messaging, _ = setup(
        company, database, simulator_settings, DependencyFailure("temporarily_unavailable")
    )
    reply = say(conversation, "yes")
    assert reply.status == "awaiting_confirmation" and "Nothing was sent" in reply.text
    assert messaging.messages == []


def test_held_request_closes_without_model(company, database, simulator_settings):
    conversation, model, messaging, reply = setup(
        company, database, simulator_settings, orders=False
    )
    assert reply.status == "closed" and reply.request.state == "held"
    assert "no orders awaiting pickup" in reply.text
    assert say(conversation, "yes").status == "closed"
    assert model.calls == [] and messaging.messages == []


def test_reply_in_another_language_is_accepted(company, database, simulator_settings):
    """Owner, 2026-11-01: same language is preferred, never a reason to reject."""
    conversation, model, messaging, _ = setup(
        company,
        database,
        simulator_settings,
        turn("unclear", language="arabizi", reply="Ma fhemet, بدك ابعت؟"),
    )
    reply = say(conversation, "stanna mesh akid")
    assert reply.text == "Ma fhemet, بدك ابعت؟" and reply.action == "unclear"
    assert len(model.calls) == 1 and messaging.messages == []


def test_fixed_reply_is_arabic_for_arabic_letters(company, database, simulator_settings):
    conversation, model, messaging, _ = setup(
        company,
        database,
        simulator_settings,
        turn("confirm", evidence="ايه", language="arabizi"),
    )
    reply = say(conversation, "ايه ابعت")
    assert reply.request.state == "sent" and "أُرسل" in reply.text
    assert len(model.calls) == 1


def test_conditional_yes_keeps_condition_and_does_not_send(company, database, simulator_settings):
    conversation, _, messaging, _ = setup(
        company,
        database,
        simulator_settings,
        turn("add_notes", ready_time="before 5", reply="Noted: before 5. Send?"),
    )
    reply = say(conversation, "yes if they can come before 5")
    assert reply.status == "awaiting_confirmation" and messaging.messages == []
    assert conversation.ready_time == "before 5" and conversation.notes == ()


def test_template_language_only_overrides_arabic_letters():
    assert template_language("ايه ابعت", "arabizi") == "arabic"
    assert template_language("eh ba3at", "arabic") == "arabic"  # model label kept
    assert template_language("ok ابعت", "english") == "english"


def test_turn_problem_requires_exact_quotes():
    proposal = PickupTurn.model_validate_json(turn("confirm", evidence="YES"))
    assert turn_problem(proposal, 2, "yes please") is None  # case-insensitive quote
    assert "evidence" in turn_problem(proposal, 2, "no")
    assert "carries no notes" in turn_problem(
        PickupTurn.model_validate_json(turn("off_topic", notes=[("other", "x")])), 2, "x"
    )


def test_live_model_records_usage_and_diagnostics(
    company, database, simulator_settings, tmp_path, monkeypatch
):
    settings = tmp_path / "pickup.toml"
    example = open("examples/pickup-luna.toml", encoding="utf-8").read()
    settings.write_text(example.replace("../data/", "").replace("../logs/", ""))
    UsageLedger.initialize(tmp_path / "pickup-usage.sqlite3", None)
    monkeypatch.setenv("OPENROUTER_API_KEY", "TEST-KEY")
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        route = bodies[-1]["provider"]["only"][0]
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-6-luna",
                "provider": {"openai": "OpenAI", "azure": "Azure"}[route],
                "choices": [{"message": {"content": turn("confirm", evidence="yes")}}],
                "usage": {"prompt_tokens": 900, "completion_tokens": 60, "cost": "0.0001"},
            },
        )

    company.state.add_portal_order("fixture-merchant")
    messaging = RecordingMessagingAdapter()
    coordinator = PickupCoordinator(
        company,
        SQLitePickupRequests(database),
        messaging,
        FilePolicy(simulator_settings).get_policy(),
    )
    conversation = live_conversation(coordinator, settings, transport=httpx.MockTransport(handler))
    asyncio.run(conversation.start(context(company), uuid4()))
    conversation.ready_time, conversation.vehicle = "at 4", "car"
    reply = say(conversation, "yes")
    assert reply.request.state == "sent"
    assert bodies[0]["response_format"]["json_schema"]["name"] == "pickup_turn"
    # SV35: OpenAI first, without the zero-data-retention limits (owner direction).
    assert bodies[0]["provider"]["only"] == ["openai"]
    assert "zdr" not in bodies[0]["provider"] and "data_collection" not in bodies[0]["provider"]
    assert UsageLedger(tmp_path / "pickup-usage.sqlite3", None).reserved_usd > 0
    [line] = (tmp_path / "pickup-diagnostics.jsonl").read_text().splitlines()
    report = json.loads(line)
    assert report["action"] == "confirm" and report["requested_model"] == "openai/gpt-6-luna"
    assert any(event["kind"] == "model" for event in report["events"])
    monkeypatch.delenv("OPENROUTER_API_KEY")
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
        live_conversation(coordinator, settings)


def test_a_request_waits_for_the_ready_time_and_the_vehicle(company, database, simulator_settings):
    """TM4–TM5 (owner, 2026-11-18): nothing is sent until the merchant gave both; the
    vehicle is offered as two buttons; the merchant is told what was sent."""
    conversation, model, messaging, start = setup(
        company,
        database,
        simulator_settings,
        turn("confirm", evidence="yes"),
        turn("add_notes", cited=4, ready_time="at 4", reply="Noted: at 4. Car or motorcycle?"),
        turn(
            "add_notes",
            cited=6,
            vehicle="motorcycle",
            vehicle_evidence="Motorcycle",
            reply="Noted. Send it now?",
        ),
        turn("confirm", cited=8, evidence="yes"),
        details=False,
    )
    assert "car or a motorcycle" in start.text
    assert [c.title for c in start.choices] == ["Car / سيارة", "Motorcycle / موتو"]
    held = say(conversation, "yes")
    assert held.status == "awaiting_confirmation" and messaging.messages == []
    assert "When will the orders be ready?" in held.text and held.choices
    timed = say(conversation, "ready at 4")
    assert conversation.ready_time == "at 4" and timed.choices  # vehicle still missing
    chosen = say(conversation, "Motorcycle")
    assert conversation.vehicle == "motorcycle" and chosen.choices == ()
    sent = say(conversation, "yes")
    assert sent.request.state == "sent"
    assert "Ready: at 4 · Vehicle: motorcycle" in sent.text
    assert "Vehicle (merchant): motorcycle" in messaging.messages[0].text


def test_ready_time_and_vehicle_must_be_the_merchants_words():
    bad = PickupTurn.model_validate_json(
        turn("add_notes", ready_time="at 5", vehicle="car", vehicle_evidence="car")
    )
    assert "ready_time" in turn_problem(bad, 2, "ready at 4, send a car")
    wrong_place = PickupTurn.model_validate_json(turn("add_notes", notes=[("vehicle", "car")]))
    assert "not in notes" in turn_problem(wrong_place, 2, "send a car")


def test_a_tap_on_the_last_detail_is_not_a_yes(company, database, simulator_settings):
    """Live 2026-11-18: the model read a lone "Motorcycle" tap as confirm. Code asks first."""
    conversation, _, messaging, _ = setup(
        company,
        database,
        simulator_settings,
        turn("confirm", evidence="Motorcycle", vehicle="motorcycle", vehicle_evidence="Motorcycle"),
        turn("confirm", cited=4, evidence="yes"),
        details=False,
    )
    conversation.ready_time = "at 4 pm"
    asked = say(conversation, "Motorcycle")
    assert asked.status == "awaiting_confirmation" and messaging.messages == []
    assert asked.text.endswith("Shall I send the pickup request now?")
    assert say(conversation, "yes").request.state == "sent"
