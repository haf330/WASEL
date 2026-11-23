"""Order changes step 3: the change conversation after a New Order pick (AM3, AM4, AM6, AM11,
AM12; assumed against the simulator, T003). Scripted model answers, the local simulator and
real SQLite; no model calls. Sending the change (step 4) is in
`test_service_order_change_send.py`."""

import asyncio
import json
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_semantic_intake import report
from test_service import MERCHANT, expand

from wasel_core.conversation.front_door import Incoming
from wasel_core.conversation.topics import TopicKind
from wasel_core.intake.state import Intake, Proposal
from wasel_core.memory.database import SQLiteDatabase
from wasel_runtime.change_task import CANCEL_PASSED, NOTHING_CHANGED
from wasel_runtime.service import Service


def first_line(text):
    return text.splitlines()[0]


def change(field, value, excerpt):
    return {"field": field, "value": value, "kind": "correction", "excerpt": excerpt}


# The scripted merchant: what each message means. Values are cited from the message itself.
SCRIPT = {
    "Ahmad moved, deliver to Achrafieh, Sassine street": (
        [change("original_address", "Achrafieh, Sassine street", "Achrafieh, Sassine street")],
        "finished",
    ),
    "price 30 USD": ([change("order_price", "30", "price 30 USD")], "finished"),
    "and his number is +96171123456": (
        [change("customer_phone", "+96171123456", "+96171123456")],
        "finished",
    ),
    "غيّر العنوان: الحمرا، شارع بلس": (
        [change("original_address", "الحمرا، شارع بلس", "الحمرا، شارع بلس")],
        "finished",
    ),
    "bado 1 kis bas": ([change("parcel_count", 1, "1")], "finished"),
    "leave it at the door": (
        [change("special_instructions", "leave it at the door", "leave it at the door")],
        "no_change",
    ),
    "never mind, leave it": ([], "cancel"),
    "cancel the whole order": ([], "cancel_order"),
}
ARABIC = {"غيّر العنوان: الحمرا، شارع بلس", "نعم"}


class ChangeModel:
    def __init__(self):
        self.prompts = []

    def generate(self, messages, *, proposal, audit=False, **kwargs):
        self.prompts.append(messages[0]["content"])
        raw = json.loads(messages[-1]["content"])
        if audit:
            return {"content": report(raw.get("request", raw)).model_dump_json()}, {}
        if not proposal:
            return {"content": "Noted."}, {}
        checked = "completion_check" in raw
        if checked:
            raw = json.loads(messages[1]["content"])
        context = expand(raw["request"], raw["shared_values"], raw["reference_key"])
        talk = context["conversation"]
        latest = [m for m in talk if m["role"] == "merchant"][-1]
        language = "ar" if latest["text"] in ARABIC else "en"
        answer = {"changes": [], "response_language": language}
        cite = [{"message_id": latest["id"], "excerpt": latest["text"]}]
        summaries = [m["id"] for m in talk if m["id"].startswith("summary-")]
        if latest["text"] in ("Yes", "نعم", "Yes to the first one"):
            chosen = summaries[0] if latest["text"] == "Yes to the first one" else summaries[-1]
            answer |= {
                "review_decision": "approve",
                "review_reference": chosen.removeprefix("summary-"),
                "review_evidence": cite,
            }
        elif latest["text"] in SCRIPT:
            changes, intent = SCRIPT[latest["text"]]
            answer["changes"] = [
                {
                    "field": c["field"],
                    "value": c["value"],
                    "kind": c["kind"],
                    "evidence": [{"message_id": latest["id"], "excerpt": c["excerpt"]}],
                }
                for c in changes
            ]
            if intent != "no_change":
                answer |= {"intent": intent, "intent_evidence": cite}
        if checked:
            answer |= {"intent": "finished", "intent_evidence": cite}
        call = {"id": "p", "function": {"name": "propose_order_changes"}}
        call["function"]["arguments"] = json.dumps(answer)
        return {"tool_calls": [call]}, {}


@pytest.fixture
def world(simulator_settings, company, creation_request):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    w = SimpleNamespace(n=0, company=company, model=ChangeModel())

    def build():
        w.service = Service(simulator_settings, endpoint=w.model, company=w.company)
        return w.service

    def send(text="", **fields):
        w.n += 1
        routed = w.service.receive(
            Incoming(person=MERCHANT, text=text, dedupe_key=f"in-{w.n}", **fields)
        )
        if routed.route == "held":
            w.service.runtime.run_bursts(force=True)
        return routed

    def order(name="Ahmad", address="Hamra", price="25", parcels=1):
        draft = creation_request.order.model_copy(
            update={
                "customer_name": name,
                "original_address": address,
                "order_price": Decimal(price),
                "parcel_count": parcels,
                "draft_id": uuid4(),
            }
        )
        request = type(creation_request).model_validate(
            creation_request.model_dump()
            | {
                "order": draft.model_dump(),
                "submission_reference": uuid4(),
                "confirmation": creation_request.confirmation.model_dump()
                | {"order_fingerprint": type(creation_request.confirmation).fingerprint_for(draft)},
            }
        )
        return asyncio.run(company.create_order(request)).company_order_number

    w.build, w.send, w.order = build, send, order
    w.texts = lambda: [m.text for m in w.service.messaging.messages]
    w.active = lambda: w.service.memory.active(MERCHANT)
    build()
    return w


def staff_requests(world):
    """The operations page's Change requests (step 5): status and her exact words."""
    with world.service.database.transaction() as con:
        rows = con.execute("SELECT status, merchant_words FROM change_requests ORDER BY rowid")
        return [tuple(row) for row in rows]


def picked(world, **order):
    world.order(**order)
    world.send(menu=TopicKind.CHANGE)
    before = len(world.texts())
    world.send("1")
    return world.texts()[before:]


def test_a_pick_shows_the_order_as_it_is_and_asks_what_to_change(world):
    said = picked(world)
    assert len(said) == 1
    assert "Here is the order for Ahmad as it is now" in said[0]
    assert "Address: Hamra" in said[0] and "Price: 25 USD" in said[0]
    assert "What would you like to change?" in said[0]
    assert world.active().kind == TopicKind.CHANGE


def test_the_shown_order_uses_the_known_language_and_no_english_possessive(world):
    world.service.memory.set_language(MERCHANT, "ar")
    said = picked(world, name="سامي نصر")
    assert "هذا طلب سامي نصر كما هو الآن" in said[0]
    assert "Here is" not in said[0] and "'s" not in said[0]


def test_an_address_change_shows_what_changed_then_the_full_summary(world):
    picked(world)
    before = len(world.texts())
    world.send("Ahmad moved, deliver to Achrafieh, Sassine street")
    said = world.texts()[before:]
    changes = next(i for i, t in enumerate(said) if "Changes to the order for Ahmad" in t)
    summary = next(i for i, t in enumerate(said) if "Full order summary" in t)
    assert changes == summary - 1  # AM12: the short message comes just before the summary
    assert "Address: Achrafieh, Sassine street (was: Hamra)" in said[changes]
    assert "Price" not in said[changes]  # only what changed
    assert "\nAddress: Achrafieh, Sassine street" in said[summary]  # AM13
    assert "Order price (excluding delivery charge): 25 USD" in said[summary]
    world.send("Yes")
    assert world.active() is None
    world.service.work_once()  # step 4 sends it and reports the company's answer
    final = world.texts()[-1]
    assert "Done. The order for Ahmad was changed:" in final
    assert "Address: Achrafieh, Sassine street (was: Hamra)" in final


def test_words_typed_before_the_pick_are_read_as_the_change(world):
    world.order()
    world.send(menu=TopicKind.CHANGE)
    world.send("Ahmad moved, deliver to Achrafieh, Sassine street")
    before = len(world.texts())
    world.send("1")
    said = world.texts()[before:]
    assert "Here is the order for Ahmad as it is now" in said[0]
    assert any("Address: Achrafieh, Sassine street (was: Hamra)" in t for t in said)
    assert any("Full order summary" in t for t in said)


def test_a_second_change_before_yes_joins_the_first_and_only_the_newest_summary_counts(world):
    picked(world)
    world.send("price 30 USD")
    world.send("and his number is +96171123456")
    combined = [t for t in world.texts() if "Changes to the order for Ahmad" in t][-1]
    assert "Price: 30 USD (was: 25 USD)" in combined
    assert "Phone: +96171123456 (was: +12025550123)" in combined
    world.send("Yes to the first one")  # AM3: the older summary can no longer be confirmed
    assert world.active() is not None
    world.send("Yes")
    assert world.active() is None
    world.service.work_once()
    final = world.texts()[-1]
    assert "Price: 30 USD (was: 25 USD)" in final and "+96171123456" in final


def test_an_arabic_change_gets_arabic_change_lines_and_summary(world):
    picked(world)
    before = len(world.texts())
    world.send("غيّر العنوان: الحمرا، شارع بلس")
    said = world.texts()[before:]
    assert any("التعديلات على طلب Ahmad" in t and "(كان: Hamra)" in t for t in said)
    assert any("ملخص الطلب الكامل" in t for t in said)


def test_an_arabizi_change_lowers_the_parcel_count(world):
    picked(world, parcels=2)
    world.send("bado 1 kis bas")
    assert any("Parcels: 1 (was: 2)" in t for t in world.texts())


def test_a_detail_outside_the_six_is_not_changed(world):
    picked(world)
    world.send("leave it at the door")
    assert not any("Full order summary" in t for t in world.texts())
    assert world.active().kind == TopicKind.CHANGE


def test_never_mind_closes_with_nothing_changed(world):
    picked(world)
    world.send("never mind, leave it")
    assert first_line(NOTHING_CHANGED) in world.texts()[-1]
    assert world.active() is None


def test_cancel_the_whole_order_ends_for_staff_not_as_a_change(world):
    picked(world)
    world.send("cancel the whole order")
    assert first_line(CANCEL_PASSED) in world.texts()[-1]
    assert staff_requests(world) == [("New Order", "cancel the whole order")]
    assert world.active() is None


def test_a_restart_in_the_middle_continues_the_change(world):
    picked(world)
    world.send("price 30 USD")
    world.build()
    world.send("Yes")
    world.service.work_once()
    assert "Price: 30 USD (was: 25 USD)" in world.texts()[-1]


def test_the_change_chat_gets_the_change_instructions(world):
    picked(world)
    world.send("price 30 USD")
    assert any("Changing an order already sent" in p for p in world.model.prompts)


def test_cancel_order_is_refused_outside_a_change_chat(creation_request):
    intake = Intake(creation_request.account_context, defer_geography=True)
    intake.transcript.append({"id": "m1", "role": "merchant", "text": "cancel the whole order"})
    intake.interpretation_pending = True
    proposal = Proposal(
        changes=[],
        intent="cancel_order",
        intent_evidence=[{"message_id": "m1", "excerpt": "cancel the whole order"}],
    )
    with pytest.raises(ValueError, match="only when changing"):
        intake.apply(proposal)
