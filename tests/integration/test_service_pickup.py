"""SV3 pickup in the single service: the pickup chat behind the front door with its state
saved per topic. Scripted model answers, the local simulator and real SQLite; no model or
provider calls."""

import asyncio
from types import SimpleNamespace

import pytest
from test_pickup_conversation import ScriptedModel, turn
from test_service import MERCHANT, Model

from wasel_core.conversation.front_door import Incoming
from wasel_core.conversation.topics import TopicKind
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.pickup.conversation import PickupConversation
from wasel_runtime.pickup_task import CHOOSE_AGAIN, UNAVAILABLE
from wasel_runtime.service import Service

BRANCH = "synthetic:fixture-branch-manager"


@pytest.fixture
def world(simulator_settings, company):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    company.state.add_portal_order("fixture-merchant")
    company.state.add_portal_order("fixture-merchant")
    w = SimpleNamespace(n=0, model=ScriptedModel(), company=company)

    def build(pickup=True):
        w.service = Service(
            simulator_settings,
            endpoint=Model(),
            company=company,
            pickup_conversation=(lambda coordinator: PickupConversation(coordinator, w.model))
            if pickup
            else None,
        )
        return w.service

    def send(text="", **fields):
        w.n += 1
        routed = w.service.receive(
            Incoming(person=MERCHANT, text=text, dedupe_key=f"in-{w.n}", **fields)
        )
        if routed.route == "held":
            w.service.runtime.run_bursts(force=True)
        return routed

    w.build, w.send = build, send
    w.sent = lambda service=None: [
        (m.recipient.recipient_reference, m.text) for m in (service or w.service).messaging.messages
    ]
    build()
    return w


def test_pickup_chat_sends_the_request_to_the_branch_and_closes(world):
    assert world.send(menu=TopicKind.PICKUP).route == "started"
    person, summary = world.sent()[-1]
    assert person == MERCHANT.recipient_reference and summary.removeprefix(
        "SIMULATED - no real pickup\n"
    ).startswith("Pickup request")
    assert "SIMULATED" in summary and world.service.memory.active(MERCHANT) is not None
    buttons = world.service.messaging.messages[-1].choices
    assert [c.choice_id for c in buttons] == ["topic:say:Car", "topic:say:Motorcycle"]
    # TM4: the ready time as text, the vehicle as a tap on its button, then the yes.
    world.model.outputs.append(turn("add_notes", ready_time="at 4", reply="Car or motorcycle?"))
    world.send("ready at 4")
    world.model.outputs.append(
        turn("add_notes", cited=4, vehicle="car", vehicle_evidence="Car", reply="Send it now?")
    )
    assert world.send(choice="topic:say:Car").route == "task"  # a tap is not held (B3)
    assert world.sent()[-1][1].endswith("Send it now?")
    world.model.outputs.append(turn("confirm", cited=6, evidence="yes"))
    world.send("yes")
    (notice,) = [text for who, text in world.sent() if who == BRANCH]
    assert "Invented pickup street 1" in notice
    assert world.sent()[-1][0] == MERCHANT.recipient_reference
    assert world.service.memory.active(MERCHANT) is None  # confirmed: the topic is closed
    assert world.send("yes again").route == "held"
    assert len([1 for who, _ in world.sent() if who == BRANCH]) == 1 and not world.model.outputs


def test_an_open_pickup_chat_continues_after_a_restart(world):
    world.send(menu=TopicKind.PICKUP)
    topic = world.service.memory.active(MERCHANT)
    world.model.outputs.append(
        turn(
            "add_notes",
            ready_time="at 4",
            vehicle="car",
            vehicle_evidence="car",
            reply="Shall I send it?",
        )
    )
    world.send("at 4 by car")
    before = world.sent()
    world.build()  # a new service object on the same database
    world.model.outputs.append(turn("confirm", cited=4, evidence="yes"))
    world.send("yes")
    assert world.service.memory.active(MERCHANT) is None
    assert [who for who, _ in world.sent()] == [BRANCH, MERCHANT.recipient_reference]
    assert world.service.memory.order_state(topic.topic_id) is None  # cleared on close
    assert before[-1][1].endswith("Shall I send it?")
    # The model saw the whole saved conversation, not a fresh one.
    seen = str(world.model.calls[-1])
    assert "at 4 by car" in seen and "Shall I send it?" in seen


def test_cancel_sends_nothing(world):
    world.send(menu=TopicKind.PICKUP)
    world.model.outputs.append(turn("cancel", evidence="no"))
    world.send("no")
    assert BRANCH not in [who for who, _ in world.sent()]
    assert world.service.memory.active(MERCHANT) is None


def test_no_request_is_sent_while_a_newer_message_waits(world):
    world.send(menu=TopicKind.PICKUP)
    service = world.service

    class Interrupted(ScriptedModel):
        async def complete(self, messages, context):
            if not self.calls:  # the merchant writes again while the model is thinking
                service.memory.hold_inbound(
                    MERCHANT, "late", "wait, not today", None, service.clock()
                )
            return await super().complete(messages, context)

    world.model = Interrupted(
        turn("confirm", evidence="yes"), turn("cancel", cited=2, evidence="not today")
    )
    world.send("yes")
    assert BRANCH not in [who for who, _ in world.sent()]  # stopped before sending (B6)
    assert service.memory.active(MERCHANT) is not None
    assert [m.text for m in service.memory.pending(MERCHANT)] == ["yes", "wait, not today"]
    service.runtime.run_bursts(force=True)
    assert len(world.model.calls) == 2 and "wait, not today" in str(world.model.calls[1])
    assert BRANCH not in [who for who, _ in world.sent()]
    assert service.memory.active(MERCHANT) is None


def test_without_a_pickup_model_the_menu_choice_gets_a_fixed_reply(world):
    world.build(pickup=False)
    assert world.send(menu=TopicKind.PICKUP).route == "started"
    assert world.sent()[-1][1].endswith(UNAVAILABLE)
    assert world.service.memory.active(MERCHANT) is None


def test_nothing_to_collect_closes_at_once_without_saved_state(simulator_settings, company):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    model = ScriptedModel()
    service = Service(
        simulator_settings,
        endpoint=Model(),
        company=company,
        pickup_conversation=lambda coordinator: PickupConversation(coordinator, model),
    )
    service.receive(Incoming(person=MERCHANT, text="", dedupe_key="a", menu=TopicKind.PICKUP))
    assert service.memory.active(MERCHANT) is None and not model.calls
    assert len(service.messaging.messages) == 1


def test_lost_pickup_state_asks_to_choose_again(world):
    world.send(menu=TopicKind.PICKUP)
    topic = world.service.memory.active(MERCHANT)
    with world.service.database.transaction(write=True) as con:
        con.execute("DELETE FROM topic_order_state WHERE topic_id=?", (str(topic.topic_id),))
    world.send("yes")
    assert world.sent()[-1][1].endswith(CHOOSE_AGAIN)
    assert world.service.memory.active(MERCHANT) is None and not world.model.calls


def test_pickup_conversation_save_and_load_round_trip(world):
    first = PickupConversation(world.service.pickups, ScriptedModel(turn("unclear", reply="?")))
    account = asyncio.run(world.service._account_context(MERCHANT))
    from uuid import uuid4

    asyncio.run(first.start(account, uuid4()))
    asyncio.run(first.receive("what time?"))
    again = PickupConversation(world.service.pickups, ScriptedModel())
    again.load(first.save())
    assert again.save() == first.save() and again.draft == first.draft
    assert again.status == "awaiting_confirmation" and len(again.transcript) == 3
    with pytest.raises(ValueError, match="Unknown saved pickup"):
        again.load({"format": "other"})


def test_a_failed_pickup_turn_is_tried_again_not_answered_with_reply_again(world):
    """K3: the pickup model's unusable answers no longer make WASEL ask the merchant to reply
    again; the message waits for the automatic retry and the failure is recorded."""
    world.send(menu=TopicKind.PICKUP)
    before = world.sent()
    world.model.outputs.extend(["not json"] * 3)
    world.send("yes")
    assert world.sent() == before
    [failure] = world.service.memory.turn_failures()
    assert "pickup model" in failure["reason"] and failure["messages"] == ["yes"]
    assert world.service.memory.pending(MERCHANT)  # kept for the retry


def test_pickup_turns_are_recorded_by_the_running_service(world):
    """Tracing 2f: the service records each pickup turn under the message that started it."""
    world.send(menu=TopicKind.PICKUP)
    world.model.outputs.append(turn("add_notes", ready_time="at 4", reply="Car or motorcycle?"))
    world.send("ready at 4")
    world.service.tracing.flush()
    store = world.service.tracing.store
    with store._connect() as db:
        [trace_id] = {
            row[0] for row in db.execute("SELECT trace_id FROM spans WHERE name='pickup_turn'")
        }
    spans = {s["name"]: s for s in store.trace(trace_id)}
    pickup = spans["pickup_turn"]
    assert pickup["attributes"]["wasel.pickup_status"] == "awaiting_confirmation"
    assert pickup["attributes"]["wasel.finished"] is False
    assert spans[store.trace(trace_id)[0]["name"]]["parent_id"] is None  # an entry step on top


def test_health_and_the_operations_page_show_unrecorded_steps(world, monkeypatch):
    """Tracing 2g: a failed recording write is counted where staff look, never hidden."""
    from wasel_runtime.operations import Operations
    from wasel_runtime.operations_page import render

    tracing = world.service.tracing
    monkeypatch.setattr(tracing.store, "write", lambda spans: (_ for _ in ()).throw(OSError()))
    world.send(menu=TopicKind.PICKUP)
    tracing.flush()
    health = world.service.health()["tracing"]
    assert health["on"] is True and health["recording_failures"] >= 1
    page = render(Operations(world.service).view(), token="t")
    assert "Tracing" in page and "steps not recorded:" in page
