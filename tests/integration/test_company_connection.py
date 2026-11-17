"""SV50 company connection plumbing (decisions CC1–CC3): the coordination agent reads company
updates from a saved position, page by page, through WASEL's proposed contract, against a
pretend Talabetak that misbehaves on purpose. Scripted models; invented data; no network."""

import asyncio
from types import SimpleNamespace

import pytest
import test_coordination_staff as staff_support
from test_coordination_records import MERCHANT
from test_investigation_agent import Models, ask, step

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.domain.logistics import LogisticsReadStatus
from wasel_runtime.company_api.client import ContractCompany
from wasel_runtime.company_api.fake import PretendTalabetak, PretendTransport

staff_case = staff_support.staff_case
DRIVER = {"kind": "person", "reference": "driver-7", "display_name": "Invented Driver"}
DETAILS = {
    "customer_name": "Invented Customer",
    "customer_phone": "03 111222",
    "address": "Invented street",
    "order_price": "10 USD",
}


@pytest.fixture
def world(staff_case):
    simulator, store, policy = staff_case
    clock = simulator.state.now
    pretend = PretendTalabetak(clock=clock)
    pretend.add_contact("C-MER", MERCHANT, "merchant", "synthetic:merchant", MERCHANT)
    pretend.add_contact("C-DRV", "driver-7", "parcel_holder", "synthetic:driver-7", MERCHANT)
    pauses = []

    async def pause(seconds):
        pauses.append(seconds)

    def connection(token="test-token"):
        return ContractCompany(
            "http://pretend.test",
            token,
            simulator,
            transport=PretendTransport(pretend),
            clock=clock,
            pause=pause,
        )

    models, messaging = Models(), RecordingMessagingAdapter()
    models.m["decide"].default = step("wait")

    def coordinator(company=None):
        return models.factory(store, messaging, company or connection(), policy, clock)

    w = SimpleNamespace(
        pretend=pretend,
        store=store,
        models=models,
        messaging=messaging,
        pauses=pauses,
        connection=connection,
        coordinator=coordinator,
        n=0,
    )
    w.coord = coordinator()

    def order(*, delayed=True):
        w.n += 1
        number = f"ORD-TEST-{1000 + w.n}"
        pretend.add_order(
            number,
            MERCHANT,
            details=DETAILS,
            delivery_branch_id="delivery",
            merchant_contact_id="C-MER",
            holder_contacts=[{"holder_reference": "driver-7", "contact_id": "C-DRV"}],
        )
        pretend.add_step(number, "Out for Delivery", holder=DRIVER, branch_id="current")
        if delayed:
            pretend.add_step(
                number,
                "Delayed",
                holder=DRIVER,
                reason="No Answer",
                branch_id="current",
                event="order.delayed",
            )
        return number

    w.order = order
    w.poll = lambda coord=None: asyncio.run((coord or w.coord).poll_events(MERCHANT))
    w.cases = lambda number: store.cases_for_order(MERCHANT, number)
    return w


def test_a_delay_opens_one_case_and_the_position_is_saved(world):
    number = world.order()
    world.models.queue("decide", step("ask", ask=[ask("parcel_holder", "What happened?")]))
    poll = world.poll()
    assert (poll.status, poll.handled, poll.repeated) == (LogisticsReadStatus.FOUND, 1, 0)
    (case,) = world.cases(number)
    assert case.is_open
    assert any(
        m.recipient.recipient_reference == "synthetic:driver-7" for m in world.messaging.messages
    )
    assert world.store.feed_cursor(MERCHANT) == "cursor-1"
    again = world.poll()  # nothing new: no second case, no second question
    assert (again.events, len(world.cases(number))) == (0, 1)


def test_long_lists_are_read_page_by_page_and_repeats_are_ignored(world):
    world.pretend.page_size = 1
    world.pretend.faults.repeat_last_event = True
    first, second, third = world.order(), world.order(), world.order()
    poll = world.poll()
    assert poll.pages == 3 and poll.handled == 3 and poll.repeated == 2
    assert all(len(world.cases(n)) == 1 for n in (first, second, third))
    assert world.store.feed_cursor(MERCHANT) == "cursor-3"


def test_a_short_failure_is_retried_with_the_companys_wait(world):
    world.order()
    world.pretend.faults.fail = [503, 0]  # temporarily down, then a dropped connection
    world.pretend.faults.retry_after_seconds = 7
    poll = world.poll()
    assert poll.status == LogisticsReadStatus.FOUND and poll.handled == 1
    assert world.pauses[:2] == [7, 2]


def test_a_longer_outage_keeps_the_position_and_catches_up_after_a_restart(world):
    first = world.order()
    world.poll()
    second = world.order()
    world.pretend.faults.fail = [503, 503, 503]  # every retry fails
    poll = world.poll()
    assert poll.status == LogisticsReadStatus.TEMPORARILY_UNAVAILABLE
    assert world.store.feed_cursor(MERCHANT) == "cursor-1" and not world.cases(second)
    restarted = world.coordinator()  # WASEL restarts while the company recovers
    caught_up = world.poll(restarted)
    assert caught_up.handled == 1 and len(world.cases(second)) == 1
    assert len(world.cases(first)) == 1


def test_an_expired_position_starts_again_records_a_gap_and_rereads_active_orders(world):
    world.order()
    world.poll()
    for _ in range(3):
        world.order()
    world.pretend.faults.oldest_kept_sequence = 4  # events 2 and 3 are no longer kept
    poll = world.poll()
    assert poll.expired and poll.status == LogisticsReadStatus.NO_INFORMATION
    assert [gap["reason"] for gap in world.store.feed_gaps(MERCHANT)] == ["cursor_expired"]
    assert world.store.feed_cursor(MERCHANT) is None
    assert "/v1/coordination/orders" in world.pretend.requests  # active orders re-read
    resumed = world.poll()
    assert resumed.status == LogisticsReadStatus.FOUND and resumed.handled == 1


def test_a_rejected_cancellation_opens_a_case_with_the_merchant_contact(world):
    number = world.order(delayed=False)
    sequence = world.pretend.add_step(
        number, "Request Cancel", holder=DRIVER, reason="Customer did not answer."
    )
    world.pretend.add_event(
        "cancellation.rejected",
        number,
        {
            "step_sequence": sequence,
            "merchant_contact_id": "C-MER",
            "merchant_reply": "Please try again; the customer still wants it.",
        },
    )
    poll = world.poll()
    assert poll.handled == 1
    (case,) = world.cases(number)
    assert case.trigger == "rejected_cancellation"


def test_a_later_change_wakes_the_open_case(world):
    number = world.order()
    world.poll()
    seen = len(world.models.m["decide"].seen)
    world.pretend.add_step(number, "Delivered", holder=DRIVER, event="order.changed")
    world.poll()
    reasons = [call["wake"]["reason"] for call in world.models.m["decide"].seen[seen:]]
    assert "new_company_step" in reasons  # how the agent is told about "order_changed"


def test_an_update_that_cannot_be_translated_stops_the_read_without_skipping_it(world):
    number = world.order(delayed=False)
    world.pretend.add_event(
        "cancellation.rejected",
        number,
        {"step_sequence": 1, "merchant_contact_id": "C-UNKNOWN", "merchant_reply": "No"},
    )
    poll = world.poll()
    assert poll.status == LogisticsReadStatus.INVALID_COMPANY_DATA
    assert world.store.feed_cursor(MERCHANT) is None and not world.cases(number)


def test_denied_access_is_reported_as_denied(world):
    world.order()
    poll = world.poll(world.coordinator(world.connection(token="wrong")))
    assert poll.status == LogisticsReadStatus.ACCESS_DENIED
    assert world.store.feed_cursor(MERCHANT) is None


def test_a_history_that_changes_while_paging_is_read_again(world):
    number = world.order()
    world.pretend.page_size = 1
    world.pretend.faults.change_snapshot = 1
    from wasel_core.domain.logistics import CompanyOrderReadRequest

    connection = world.connection()
    context = asyncio.run(world.coord._context(MERCHANT))
    request = CompanyOrderReadRequest(company_order_number=number, account_context=context)
    result = asyncio.run(connection.read_order_history(request))
    assert result.status == LogisticsReadStatus.FOUND
    assert [s.status for s in result.history.steps] == ["Out for Delivery", "Delayed"]
    assert result.history.holder_contact().recipient_reference == "synthetic:driver-7"


def test_active_orders_keep_an_unknown_holder_unknown(world):
    world.order()
    from wasel_core.domain.coordination_reads import ActiveCoordinationOrdersRequest

    context = asyncio.run(world.coord._context(MERCHANT))
    request = ActiveCoordinationOrdersRequest(account_context=context)
    result = asyncio.run(world.connection().list_active_coordination_orders(request))
    assert result.status == LogisticsReadStatus.FOUND and result.matches_request(request)
    (order,) = result.orders
    assert order.current_step.status == "Delayed" and order.current_step.holder.kind == "unknown"
