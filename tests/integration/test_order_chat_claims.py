"""OC1–OC3 (owner, 2026-11-23): before a confirmation is recorded, an order-chat reply never
says the order is confirmed, that its details are saved, or that a summary is ready when none
is shown; such a reply is replaced by a fixed one. OC4: one reply language per order (an
Arabizi merchant may get English or Arabic). OC5 (extends SV15): absent optional address
detail never holds the summary. Scripted model transport through the real service; no model
or provider calls."""

import json
import sqlite3

import pytest
from test_semantic_intake import report
from test_service import DETAILS, MERCHANT
from test_service import world as service_world

from wasel_core.conversation.topics import TopicKind
from wasel_core.intake.semantic import AuditReport

world = service_world
ANSWERS = [text for _, _, text, _ in DETAILS]


def scripted(world, monkeypatch, *, draft=None, reply=None, language=None):
    """Wrap the service's scripted model: set the reading's draft, the reply call's text and
    the reading's response_language (a function of the proposal count) as given."""
    generate = world.model.generate

    def wrapped(messages, *, proposal, audit=False, **kwargs):
        if not proposal and not audit and reply is not None:
            world.model.replies += 1
            return {"content": reply}, {}
        message, usage = generate(messages, proposal=proposal, audit=audit, **kwargs)
        if proposal and not audit:
            arguments = json.loads(message["tool_calls"][0]["function"]["arguments"])
            if draft is not None:
                arguments["draft_reply"] = draft
            if language is not None:
                arguments["response_language"] = language(world.model.proposals)
            message["tool_calls"][0]["function"]["arguments"] = json.dumps(arguments)
        return message, usage

    monkeypatch.setattr(world.model, "generate", wrapped)


def confirmations(world):
    with sqlite3.connect(world.settings.application_database) as db:
        return db.execute("select count(*) from order_history").fetchone()[0]


@pytest.mark.parametrize(
    "text",
    ["شكرًا، وصلني تأكيدك.", "Thanks, your order is confirmed.", "Thanks for confirming!"],
)
def test_a_reply_never_acknowledges_a_confirmation_that_is_not_recorded(world, monkeypatch, text):
    """az-5: the merchant approved before any summary existed; the reply said it was received."""
    scripted(world, monkeypatch, reply=text)
    world.send(menu=TopicKind.ORDER)
    world.say(ANSWERS[0])
    world.say("Yes, I confirm, send it")
    assert text not in world.sent()[-1] and confirmations(world) == 0


@pytest.mark.parametrize(
    "draft",
    [
        "تم تسجيل اسم الزبون. أرسل رقم الهاتف.",
        "سجّلت اسم الزبون. شو رقم الهاتف؟",
        "I've saved the customer's name. What is the phone number?",
    ],
)
def test_a_draft_saying_details_are_saved_is_not_sent(world, monkeypatch, draft):
    """ar-2, ar-3 …: 'recorded' / 'saved' before the merchant approved any summary."""
    language = "ar" if any("؀" <= c <= "ۿ" for c in draft) else "en"
    scripted(world, monkeypatch, draft=draft, reply=draft, language=lambda n: language)
    world.send(menu=TopicKind.ORDER)
    world.say(ANSWERS[0])
    sent = world.sent()[-1]
    assert draft not in sent
    assert ("رقم الهاتف" if language == "ar" else "phone number") in sent  # still asks


def test_a_reply_announcing_a_summary_that_is_not_shown_is_replaced(world, monkeypatch):
    scripted(
        world,
        monkeypatch,
        draft="الملخص جاهز للمراجعة.",
        reply="الملخص جاهز للمراجعة.",
        language=lambda n: "ar",
    )
    world.send(menu=TopicKind.ORDER)
    world.say(ANSWERS[0])
    assert "الملخص جاهز" not in world.sent()[-1]


def test_a_shown_summary_may_still_be_referred_to():
    from wasel_core.intake.replies import reply_problem

    text = "Please review the full summary above. Is it correct?"
    assert reply_problem(text, language="en", summary_shown=True) is None
    assert (
        reply_problem("The summary is ready for review.", language="en", summary_shown=False)
        == "summary"
    )
    assert (
        reply_problem("The summary is ready for review.", language="en", summary_shown=True) is None
    )


@pytest.mark.parametrize(
    "text",
    [
        "Nothing is saved until you confirm the summary.",
        "The order has not been submitted.",
        "التفاصيل ما رح تنحفظ قبل ما تأكد.",
        "يرجى تأكيده أو إخباري بأي تعديل.",
        "What is the delivery address?",
    ],
)
def test_honest_replies_pass_the_check(text):
    from wasel_core.intake.replies import reply_problem

    language = "ar" if any("؀" <= c <= "ۿ" for c in text) else "en"
    assert reply_problem(text, language=language, summary_shown=False) is None


def test_the_order_keeps_the_language_of_its_first_reply(world, monkeypatch):
    """az-2, az-7, az-8: English chat, then an Arabic summary. An Arabizi merchant may get
    English, but the whole order then stays English, summary included."""
    scripted(world, monkeypatch, language=lambda n: "en" if n == 1 else "ar")
    world.send(menu=TopicKind.ORDER)
    world.say(ANSWERS[0])
    world.say(*ANSWERS[1:])
    world.say("That is all.")
    summary = world.sent()[-1]
    assert "Customer: Rana Khoury" in summary and "ملخص الطلب الكامل" not in summary


def test_a_reply_in_the_other_language_is_replaced(world, monkeypatch):
    """az-3: Arabic first, then an English reply. The fixed reply keeps the order's language."""
    english = "I have the customer's name. What is the phone number?"
    scripted(
        world,
        monkeypatch,
        draft=english,
        reply=english,
        language=lambda n: "ar" if n == 1 else "en",
    )
    world.send(menu=TopicKind.ORDER)
    world.say(ANSWERS[0])
    world.say(ANSWERS[1])
    sent = world.sent()[-1]
    assert english not in sent and any("؀" <= c <= "ۿ" for c in sent)


def test_an_arabic_script_merchant_gets_arabic_even_if_the_reading_says_english(world, monkeypatch):
    """NC4 still holds for Arabic script: such a merchant is answered in Arabic."""
    scripted(world, monkeypatch, language=lambda n: "en")
    world.send(menu=TopicKind.ORDER)
    world.say("عندي طلب لـ سامر حنا")
    topic = world.service.memory.active(MERCHANT)
    state = json.loads(world.service.memory.order_state(topic.topic_id))
    assert state["conversation"]["intake"]["state"]["reply_language"] == "ar"


def no_repair(raw):
    """The held order's repair step reads again; the scripted reading changes nothing."""
    call = {"id": "r", "function": {"name": "propose_order_changes"}}
    call["function"]["arguments"] = json.dumps({"changes": [], "response_language": "en"})
    return {"tool_calls": [call]}, {}


def absent_clarified_address(request):
    base = report(request).model_dump(mode="json")
    base["omissions"] = [
        {
            "field": "clarified_address",
            "source": "absent",
            "evidence": [],
            "explanation": "Address remains unclarified; adequacy cannot be established.",
            "verdict": "uncertain",
        }
    ]
    return AuditReport.model_validate(base)


def test_absent_optional_address_detail_does_not_hold_the_summary(world, monkeypatch):
    """az-5: the reviewer held the order because no clarified address was given."""
    generate = world.model.generate

    def reviewer(messages, *, proposal, audit=False, **kwargs):
        if audit:
            raw = json.loads(messages[-1]["content"])
            return {
                "content": absent_clarified_address(raw.get("request", raw)).model_dump_json()
            }, {}
        last = json.loads(messages[-1]["content"])
        if proposal and "request" not in last and "completion_check" not in last:
            return no_repair(messages)
        return generate(messages, proposal=proposal, audit=audit, **kwargs)

    monkeypatch.setattr(world.model, "generate", reviewer)
    world.send(menu=TopicKind.ORDER)
    world.say(*ANSWERS)
    world.say("That is all.")
    assert "Customer: Rana Khoury" in world.sent()[-1]
    topic = world.service.memory.active(MERCHANT)
    assert '"clarified_address"' in world.service.memory.order_state(topic.topic_id)  # on record


def test_a_quoted_address_finding_still_holds_the_summary(world, monkeypatch):
    """A finding that quotes the merchant (a correction intake missed) is a real conflict."""
    generate = world.model.generate

    def reviewer(messages, *, proposal, audit=False, **kwargs):
        if audit:
            raw = json.loads(messages[-1]["content"])
            request = raw.get("request", raw)
            item = absent_clarified_address(request).model_dump(mode="json")
            merchant = next(m for m in request["conversation"] if m["role"] == "merchant")
            item["omissions"][0] |= {
                "source": "merchant",
                "evidence": [{"message_id": merchant["id"], "excerpt": merchant["text"][:10]}],
            }
            return {"content": AuditReport.model_validate(item).model_dump_json()}, {}
        last = json.loads(messages[-1]["content"])
        if proposal and "request" not in last and "completion_check" not in last:
            return no_repair(messages)
        return generate(messages, proposal=proposal, audit=audit, **kwargs)

    monkeypatch.setattr(world.model, "generate", reviewer)
    world.send(menu=TopicKind.ORDER)
    world.say(*ANSWERS)
    world.say("That is all.")
    assert not any("Customer: Rana Khoury" in text for text in world.sent())


def completion_answer(messages, intent):
    """Answer the completion check: the first reading again, with the given intent."""
    from test_service import expand

    first = json.loads(messages[1]["content"])
    talk = expand(first["request"], first["shared_values"], first["reference_key"])
    latest = [m for m in talk["conversation"] if m["role"] == "merchant"][-1]
    answer = json.loads(messages[-2]["tool_calls"][0]["function"]["arguments"])
    answer |= {
        "intent": intent,
        "intent_evidence": [{"message_id": latest["id"], "excerpt": latest["text"]}],
    }
    call = {"id": "c", "function": {"name": "propose_order_changes"}}
    call["function"]["arguments"] = json.dumps(answer)
    return {"tool_calls": [call]}, {}


@pytest.mark.parametrize("intent", ["finished", "continue"])
def test_a_reading_that_completes_the_order_but_says_no_change_is_asked_once(
    world, monkeypatch, intent
):
    """az-2: the address arrived as the fourth detail; the reading said no_change and no summary
    was shown. Code asks that reading once to mark the order finished, or continue if the
    merchant said more is coming. The model still decides."""
    generate, checks = world.model.generate, []

    def wrapped(messages, *, proposal, audit=False, **kwargs):
        if proposal and "completion_check" in json.loads(messages[-1]["content"]):
            checks.append(1)
            return completion_answer(messages, intent)
        return generate(messages, proposal=proposal, audit=audit, **kwargs)

    monkeypatch.setattr(world.model, "generate", wrapped)
    world.send(menu=TopicKind.ORDER)
    world.say(*ANSWERS[:2])
    assert checks == []  # not complete yet: no check
    world.say(*ANSWERS[2:])
    assert checks == [1]
    shown = any("Customer: Rana Khoury" in text for text in world.sent())
    assert shown == (intent == "finished")
    topic = world.service.memory.active(MERCHANT)
    trace = json.loads(world.service.memory.order_state(topic.topic_id))["conversation"]
    assert trace["intake"]["state"]["trace"][-1]["completion_check"] == intent
