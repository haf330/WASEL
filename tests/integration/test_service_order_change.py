"""Order changes step 2: the "Change an order" menu task in the single service (AM1, AM5, AM9,
AM10; assumed against the simulator, T003). The local simulator and real SQLite; no model
calls. The change conversation itself is tested in `test_service_order_change_chat.py`."""

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_service import MERCHANT, Model

from wasel_core.conversation.front_door import Incoming
from wasel_core.conversation.topics import SAY, TopicKind
from wasel_core.domain.logistics import ParcelHolder
from wasel_core.memory.database import SQLiteDatabase
from wasel_runtime.change_task import (
    CHOOSE,
    MAX_LISTED,
    NO_ORDERS,
    NOT_CHANGEABLE,
    READ_FAILED,
    UNAVAILABLE,
)
from wasel_runtime.service import Service

DRIVER = ParcelHolder(kind="person", reference="synthetic:driver", display_name="Driver")


def first_line(text):
    """The English line; the front door may put the topic label before it."""
    return text.splitlines()[0]


@pytest.fixture
def world(simulator_settings, company, creation_request):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    w = SimpleNamespace(n=0, company=company)

    def build(company_used=company):
        w.service = Service(simulator_settings, endpoint=Model(), company=company_used)
        return w.service

    def send(text="", **fields):
        w.n += 1
        routed = w.service.receive(
            Incoming(person=MERCHANT, text=text, dedupe_key=f"in-{w.n}", **fields)
        )
        if routed.route == "held":
            w.service.runtime.run_bursts(force=True)
        return routed

    def order(name="Ahmad", address="Hamra", price="25"):
        draft = creation_request.order.model_copy(
            update={
                "customer_name": name,
                "original_address": address,
                "order_price": Decimal(price),
                "draft_id": uuid4(),
            }
        )
        request = creation_request.model_copy(
            update={"order": draft, "submission_reference": uuid4()}
        )
        request = type(creation_request).model_validate(
            request.model_dump()
            | {
                "confirmation": request.confirmation.model_dump()
                | {"order_fingerprint": type(request.confirmation).fingerprint_for(draft)}
            }
        )
        return asyncio.run(company.create_order(request)).company_order_number

    w.build, w.send, w.order = build, send, order
    w.last = lambda: w.service.messaging.messages[-1]
    build()
    return w


def test_always_asks_which_order_even_when_one_fits(world):
    world.order()
    assert world.send(menu=TopicKind.CHANGE).route == "started"
    asked = world.last()
    assert CHOOSE.split("\n")[0] in asked.text
    assert "1. Ahmad · Hamra · USD 25" in asked.text  # stands on its own without buttons
    assert [(c.choice_id, c.title) for c in asked.choices] == [(f"{SAY}1", "1. Ahmad")]
    assert asked.choices[0].description == "Hamra · USD 25"
    assert world.service.memory.active(MERCHANT).kind == TopicKind.CHANGE


def test_lists_only_her_unfinished_orders_that_wasel_sent(world):
    world.order("Ahmad", "Hamra", "25")
    delivered = world.order("Rami", "Jounieh", "10")
    world.company.coordination.add_step(delivered, "New Order", holder=DRIVER)
    world.company.coordination.add_step(delivered, "Delivered", holder=DRIVER)
    world.company.state.add_portal_order("fixture-merchant")  # website order: no details
    world.company.state.add_portal_order("fixture-merchant-beta")  # another merchant
    world.order("Lina", "Achrafieh", "40")
    world.send(menu=TopicKind.CHANGE)
    titles = [c.title for c in world.last().choices]
    assert titles == ["1. Lina", "2. Ahmad"]  # newest first


def test_no_changeable_orders_says_so_and_closes(world):
    world.company.state.add_portal_order("fixture-merchant")
    world.send(menu=TopicKind.CHANGE)
    assert first_line(NO_ORDERS) in world.last().text
    assert world.service.memory.active(MERCHANT) is None


def test_lists_at_most_ten_newest(world):
    for n in range(MAX_LISTED + 2):
        world.order(f"Customer {n}")
    world.send(menu=TopicKind.CHANGE)
    asked = world.last()
    assert len(asked.choices) == MAX_LISTED
    assert asked.choices[0].title == f"1. Customer {MAX_LISTED + 1}"


def test_typed_words_before_picking_keep_the_question_open(world):
    world.order()
    world.send(menu=TopicKind.CHANGE)
    world.send("Ahmad moved, deliver to Achrafieh")
    again = world.last()
    assert "pick the order" in again.text and [c.title for c in again.choices] == ["1. Ahmad"]
    assert world.service.memory.active(MERCHANT).kind == TopicKind.CHANGE
    world.send("5")  # not on the list
    assert "pick the order" in world.last().text


@pytest.mark.parametrize("answer", ["1", " 1 ", "١"])
def test_picking_a_new_order_reads_its_status_first(world, answer):
    world.order()
    world.send(menu=TopicKind.CHANGE)
    world.send(answer)
    assert "Here is the order for Ahmad as it is now" in world.last().text
    assert world.service.memory.active(MERCHANT).kind == TopicKind.CHANGE  # the change chat


def test_a_tap_picks_like_typing_the_number(world):
    world.order()
    world.send(menu=TopicKind.CHANGE)
    world.send(choice=world.last().choices[0].choice_id)
    assert "Here is the order for Ahmad as it is now" in world.last().text


def test_an_order_that_moved_on_after_listing_is_not_changed_here(world):
    number = world.order()
    world.send(menu=TopicKind.CHANGE)
    world.company.coordination.add_step(number, "New Order", holder=DRIVER)
    world.company.coordination.add_step(number, "Picked Up", holder=DRIVER)
    world.send("1")
    said = world.last().text
    assert first_line(NOT_CHANGEABLE).format(name="Ahmad", status="Picked Up") in said
    assert world.service.memory.active(MERCHANT) is None


def test_an_order_that_finished_after_listing_cannot_be_picked(world):
    number = world.order()
    world.send(menu=TopicKind.CHANGE)
    world.company.coordination.add_step(number, "New Order", holder=DRIVER)
    world.company.coordination.add_step(number, "Canceled", holder=DRIVER)
    world.send("1")
    assert "can no longer be changed here" in world.last().text


def test_company_read_failure_is_said_plainly(world):
    world.order()
    unavailable = world.company.for_scenario("unavailable")

    class FailingList:
        def __getattr__(self, name):
            return getattr(world.company, name)

        async def list_open_orders(self, request):
            return await unavailable.list_open_orders(request)

    world.build(FailingList())
    world.send(menu=TopicKind.CHANGE)
    assert first_line(READ_FAILED) in world.last().text
    assert world.service.memory.active(MERCHANT) is None


def test_a_company_without_changes_says_unavailable(world):
    class ReadsOnly:
        def __getattr__(self, name):
            if name in ("list_open_orders", "change_order", "lookup_change"):
                raise AttributeError(name)
            return getattr(world.company, name)

    world.build(ReadsOnly())
    world.send(menu=TopicKind.CHANGE)
    assert first_line(UNAVAILABLE) in world.last().text


def test_a_restart_keeps_the_list_question(world):
    world.order()
    world.send(menu=TopicKind.CHANGE)
    world.build()
    world.send("1")
    assert "Here is the order for Ahmad as it is now" in world.last().text
