# ruff: noqa: F811  (the `world` fixture is imported from test_service)
"""Order being sent, step 1 (AM17, AM18; assumed against the simulator, T003): the Change an
order list also shows her confirmed new orders still being sent, from WASEL's own record, and
picking one keeps her words without a model call. Starting the change once the company has
the order is step 2. The local simulator and real SQLite; scripted model only."""

import asyncio
import json
from datetime import timedelta

from test_service import DETAILS, MERCHANT, world  # noqa: F401  (pytest fixture)

from wasel_core.conversation.topics import SAY, TopicKind
from wasel_core.memory.submissions import SQLiteSubmissions
from wasel_core.submission import OrderSubmitter
from wasel_runtime.change_task import (
    BEING_SENT,
    CHOOSE,
    JUST_SENT,
    KEPT,
    KEPT_ASK,
    KEPT_CLOSED,
    KEPT_MORE,
    NO_ORDERS,
    NOT_CREATED,
)
from wasel_runtime.simulator.submission import PreparedSimulatorCreation

SHOWN = "Here is the order for Rana Khoury as it is now:"
NAME, LINE = "Rana Khoury", "Rana Khoury · Synthetic Area Alpha, building A · USD 20"


def first(text):
    return text.split("\n\n")[0]


def confirm(world):
    """A confirmed new order whose send job has not run: its result is pending."""
    world.send(menu=TopicKind.ORDER)
    world.say(*(text for _, _, text, _ in DETAILS))
    world.say("That is all.")
    world.say("Yes")
    assert world.service.health()["jobs"] == {"queued": 1}


def open_change(world):
    assert world.send(menu=TopicKind.CHANGE).route == "started"
    return world.service.messaging.messages[-1]


def test_an_order_being_sent_is_listed_instead_of_no_orders(world):
    confirm(world)
    asked = open_change(world)
    assert first(CHOOSE) in asked.text and first(NO_ORDERS) not in asked.text
    assert f"1. {LINE} · {BEING_SENT}" in asked.text  # one order still asks which (AM5)
    assert [(c.choice_id, c.title) for c in asked.choices] == [(f"{SAY}1", f"1. {NAME}")]
    assert asked.choices[0].description.endswith(BEING_SENT)


def test_picking_it_keeps_her_words_without_a_model_call(world):
    confirm(world)
    open_change(world)
    calls = (world.model.proposals, world.model.replies, world.model.audits)
    world.say("the price is 30 not 20")  # typed before the pick
    world.say("1")
    assert first(KEPT).format(name=NAME) in world.sent()[-1]
    world.say("and her number is 03 123 456")
    assert first(KEPT_MORE) in world.sent()[-1]
    assert (world.model.proposals, world.model.replies, world.model.audits) == calls
    topic = world.service.memory.active(MERCHANT)
    assert topic.kind == TopicKind.CHANGE
    kept = json.loads(world.service.memory.order_state(topic.topic_id))["kept"]
    assert kept["words"] == ["the price is 30 not 20", "and her number is 03 123 456"]
    assert kept["name"] == NAME
    assert world.service.health()["jobs"] == {"queued": 1}  # sending is untouched


def test_a_pick_with_no_words_asks_what_to_change(world):
    confirm(world)
    open_change(world)
    world.say("1")
    assert first(KEPT_ASK).format(name=NAME) in world.sent()[-1]


def test_a_kept_change_survives_a_restart(world):
    confirm(world)
    open_change(world)
    world.say("1")
    world.build()
    world.say("price 30")
    assert first(KEPT_MORE) in world.sent()[-1]


def test_a_result_after_the_list_lists_again_with_the_company_order(world):
    confirm(world)
    open_change(world)
    world.service.work_once()  # created while the list was shown
    world.say("1")
    again = world.sent()[-1]
    assert first(JUST_SENT) in again
    assert f"1. {LINE}" in again and BEING_SENT not in again  # listed once, from the company


def test_an_unknown_result_is_still_being_sent(world):
    service = world.service
    lost = PreparedSimulatorCreation(world.company.for_scenario("lost_reply"))
    service.jobs.submitter = OrderSubmitter(SQLiteSubmissions(service.database), lost)
    confirm(world)
    service.work_once()
    assert "We are checking and will message you." in world.sent()[-1]
    assert f"{LINE} · {BEING_SENT}" in open_change(world).text
    world.say("1")
    assert first(KEPT_ASK).format(name=NAME) in world.sent()[-1]
    world.now += timedelta(seconds=61)
    service.work_once()  # the single lookup finds it created; the kept change starts (AM18)
    assert "Order number: " in world.sent()[-2]
    assert SHOWN in world.sent()[-1]


def test_another_merchants_order_being_sent_is_never_listed(world):
    confirm(world)
    world.company.accounts.set_permissions(
        "fixture-merchant-actor", ("fixture-merchant-beta",), True
    )
    text = open_change(world).text
    assert NAME not in text and first(NO_ORDERS) in text


# Step 2 (AM18, AM19): the kept change starts once the creation result is reported.


def keep(world, *words):
    confirm(world)
    reference = world.service.memory.orders_being_sent(MERCHANT)[0]
    open_change(world)
    if words:
        world.say(*words)
    world.say("1")
    return reference


def saved_state(world):
    topic = world.service.memory.active(MERCHANT)
    return topic, json.loads(world.service.memory.order_state(topic.topic_id))


def test_created_starts_the_change_chat_with_her_kept_words(world):
    keep(world, "the price is 30 not 20")
    proposals = world.model.proposals
    shown = len(world.sent())
    world.service.work_once()
    after = world.sent()[shown:]
    assert after[0].startswith("New order\n\nYour order is confirmed. Order number: ")
    assert after[1].startswith(SHOWN)  # the change chat, right after the result
    assert world.model.proposals > proposals  # her kept words were read as her message
    topic, state = saved_state(world)
    assert topic.kind == TopicKind.CHANGE and "kept" not in state and "picked" in state
    assert state["picked"]["number"] in after[0]


def test_a_kept_change_acts_on_its_result_only_once(world):
    reference = keep(world)
    world.service.work_once()
    topic, state = saved_state(world)
    task = world.service.door.handlers[TopicKind.CHANGE]
    assert asyncio.run(task.result_arrived(topic, reference, "created")) is None
    assert saved_state(world)[1] == state


def test_not_created_adds_one_line_and_closes(world):
    service = world.service
    rejected = PreparedSimulatorCreation(world.company.for_scenario("rejected"))
    service.jobs.submitter = OrderSubmitter(SQLiteSubmissions(service.database), rejected)
    keep(world, "the price is 30 not 20")
    proposals = world.model.proposals
    shown = len(world.sent())
    service.work_once()
    after = world.sent()[shown:]
    assert len(after) == 2 and first(NOT_CREATED).format(name=NAME) in after[1]
    assert world.model.proposals == proposals  # nothing read, nothing changed
    assert service.memory.active(MERCHANT) is None


def test_a_result_that_did_not_start_the_change_starts_it_on_her_next_message(world, monkeypatch):
    task = world.service.door.handlers[TopicKind.CHANGE]

    async def broken(*args):
        raise RuntimeError("model down")

    keep(world, "the price is 30 not 20")
    monkeypatch.setattr(task, "result_arrived", broken)
    world.service.work_once()
    assert "Order number: " in world.sent()[-1]  # the result itself was delivered
    assert len(world.service.door.result_errors) == 1
    assert "kept" in saved_state(world)[1]
    world.say("and her number is 03 123 456")
    assert any(text.startswith(SHOWN) for text in world.sent()[-3:])
    assert "picked" in saved_state(world)[1]


def test_a_model_failure_in_the_first_change_turn_keeps_her_words(world, monkeypatch):
    keep(world, "the price is 30 not 20")
    working = world.model.generate
    failures = []

    def down(*args, **kwargs):
        failures.append(1)
        raise RuntimeError("model down")

    monkeypatch.setattr(world.model, "generate", down)
    world.service.work_once()
    assert failures and len(world.service.door.result_errors) == 1
    assert "Order number: " in world.sent()[-1]  # the result itself was delivered
    kept = saved_state(world)[1]["kept"]
    assert kept["words"] == ["the price is 30 not 20"]
    monkeypatch.setattr(world.model, "generate", working)
    world.say("and her number is 03 123 456")
    assert any(text.startswith(SHOWN) for text in world.sent()[-3:])
    state = saved_state(world)[1]
    assert "kept" not in state and "picked" in state


def test_a_created_order_with_an_unreported_result_is_listed_once(world):
    confirm(world)
    reference = world.service.memory.orders_being_sent(MERCHANT)[0]
    world.service.work_once()
    world.service.memory.set_result(reference, "pending")  # created, report not yet saved
    text = open_change(world).text
    assert text.count(NAME) == 1 and BEING_SENT not in text


# Step 3 (AM20): a change kept for an order whose result stays unknown closes after 24 idle
# hours with its own notice, and a later result starts nothing.


def test_a_kept_change_closes_after_a_day_and_a_later_result_starts_nothing(world):
    service = world.service
    lost = PreparedSimulatorCreation(world.company.for_scenario("lost_reply"))
    service.jobs.submitter = OrderSubmitter(SQLiteSubmissions(service.database), lost)
    keep(world, "the price is 30 not 20")
    service.work_once()  # unknown: the order is still being checked
    world.now += timedelta(hours=23)
    assert service.runtime.run_due() == 0  # still waiting
    world.now += timedelta(hours=1, seconds=1)
    assert service.runtime.run_due() == 1
    closed = world.sent()[-1]
    assert first(KEPT_CLOSED[0]).format(name=NAME) in closed
    assert "Nothing was changed." in closed
    assert service.memory.active(MERCHANT) is None
    proposals = world.model.proposals
    service.work_once()  # the single lookup now finds it created
    assert "Order number: " in world.sent()[-1]
    assert world.model.proposals == proposals and service.memory.active(MERCHANT) is None


def test_an_idle_change_that_kept_nothing_keeps_the_usual_notice(world):
    confirm(world)
    world.service.work_once()  # created: listed from the company, nothing kept
    open_change(world)
    world.now += timedelta(hours=24, seconds=1)
    assert world.service.runtime.run_due() == 1
    assert "closed because it was not finished" in world.sent()[-1]


def test_a_brace_in_the_customer_name_does_not_break_the_notice(world):
    task = world.service.door.handlers[TopicKind.CHANGE]
    keep(world)
    topic, state = saved_state(world)
    state["kept"]["name"] = "Rana {VIP}"
    world.service.memory.save_order_state(topic.topic_id, json.dumps(state))
    english, _ = task.closing_notice(topic)
    assert english.format().startswith("The order for Rana {VIP} is still being checked")
