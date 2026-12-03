"""Delay triage paths (owner, 2026-11-28, option A): a low-risk first delay is watched quietly in
code for 48 hours. Invented orders; models are scripted stand-ins, so this checks the code paths,
not live reasoning."""

import asyncio
from datetime import timedelta
from math import ceil

import pytest
import test_coordination_staff as staff_support
from test_coordination_records import DRIVER, MERCHANT
from test_investigation_agent import Models, ask, step

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.coordination.investigation import triage
from wasel_core.coordination.timing import BEIRUT
from wasel_core.domain.coordination import WakeReason

staff_case = staff_support.staff_case

POSTPONE = "Request Postpone طلب تأجيل"


def open_delay(fixture, reason):
    company, store, policy = fixture
    # Keep the 48-hour and 72-hour timeout checks in working hours.
    now = company.state.now().astimezone(BEIRUT)
    noon = now.replace(hour=12, minute=0, second=0, microsecond=0)
    if noon < now:
        noon += timedelta(days=1)
    company.state.advance(ceil((noon - now).total_seconds()))
    number = company.state.add_portal_order(MERCHANT)
    company.coordination.add_step(
        number, "Delayed", holder=DRIVER, branch_id="current", reason=reason
    )
    company.coordination.set_delivery_branch(number, "delivery")
    company.coordination.set_order_details(
        number,
        {
            "customer_name": "Invented Customer",
            "customer_phone": "03 111222",
            "address": "Invented street",
            "order_price": "10 USD",
        },
    )
    models, messaging = Models(), RecordingMessagingAdapter()
    coord = models.factory(store, messaging, company, policy, company.state.now)
    models.queue("decide", step("ask", ask=[ask("parcel_holder", "What happened?")]))
    models.m["decide"].default = step("wait")
    (case,) = asyncio.run(coord.poll_delays(MERCHANT))
    return company, store, number, models, messaging, coord, case


def kinds(store, case):
    return [e.kind for e in store.case_trace(MERCHANT, case.case_id)]


def changed(coord, store, case):
    current = store.load_case(MERCHANT, case.case_id)
    marker = coord._wake_marker(current, WakeReason.ORDER_CHANGED)
    asyncio.run(coord._wake(current, WakeReason.ORDER_CHANGED, marker))


def test_a_low_risk_first_delay_is_watched_quietly_with_no_model_and_no_message(staff_case):
    company, store, number, models, messaging, coord, case = open_delay(staff_case, POSTPONE)
    current = store.load_case(MERCHANT, case.case_id)
    assert current.delay_watch is not None and current.delay_watch.quiet
    assert not current.delay_watch.sources
    assert not models.m["decide"].seen
    assert not store.case_messages(MERCHANT, case.case_id)
    assert "quiet_watch_started" in kinds(store, case)
    (check,) = [d for d in store.case_deadlines(MERCHANT, case.case_id) if d.state == "pending"]
    assert check.kind == "timeline_check"
    hours = (check.due_at - company.state.now()).total_seconds() / 3600
    assert 47.9 < hours <= 48.01


def test_a_high_risk_first_delay_is_investigated_at_once(staff_case):
    company, store, number, models, messaging, coord, case = open_delay(
        staff_case, "Not Available غير موجود"
    )
    assert models.m["decide"].seen
    assert store.load_case(MERCHANT, case.case_id).delay_watch is None
    assert "quiet_watch_started" not in kinds(store, case)


def test_an_old_english_low_label_is_also_watched_quietly(staff_case):
    company, store, number, models, messaging, coord, case = open_delay(
        staff_case, "will be delivered next time"
    )
    assert store.load_case(MERCHANT, case.case_id).delay_watch.quiet
    assert not models.m["decide"].seen


def test_delivered_during_the_quiet_watch_closes_in_code(staff_case):
    company, store, number, models, messaging, coord, case = open_delay(staff_case, POSTPONE)
    company.state.advance(20 * 3600)
    company.coordination.add_step(number, "Picked Up", holder=DRIVER, branch_id="current")
    changed(coord, store, case)
    assert store.load_case(MERCHANT, case.case_id).is_open  # an ordinary step keeps watching
    company.coordination.add_step(number, "Delivered", holder=DRIVER, branch_id="current")
    changed(coord, store, case)
    closed = store.load_case(MERCHANT, case.case_id)
    assert not closed.is_open and "company step 3" in closed.closure_reason
    assert not any(m.seen for m in models.m.values())
    assert not store.case_messages(MERCHANT, case.case_id)


def test_a_new_delay_ends_the_quiet_watch_and_investigates_without_a_forced_report(staff_case):
    company, store, number, models, messaging, coord, case = open_delay(staff_case, POSTPONE)
    company.state.advance(20 * 3600)
    company.coordination.add_step(
        number, "Delayed", holder=DRIVER, branch_id="current", reason=POSTPONE
    )
    asyncio.run(coord.poll_delays(MERCHANT))
    current = store.load_case(MERCHANT, case.case_id)
    assert current.delay_watch is None
    assert current.delay_report_required is None
    assert models.m["decide"].seen
    assert store.case_messages(MERCHANT, case.case_id)
    assert "quiet_watch_started" in kinds(store, case)


def test_a_cancel_request_ends_the_quiet_watch_and_investigates(staff_case):
    company, store, number, models, messaging, coord, case = open_delay(staff_case, POSTPONE)
    company.state.advance(20 * 3600)
    company.coordination.add_step(
        number, "Request Cancel", holder=DRIVER, branch_id="current", reason=POSTPONE
    )
    changed(coord, store, case)
    current = store.load_case(MERCHANT, case.case_id)
    assert current.delay_watch is None and current.delay_report_required is None
    assert "quiet_watch_ended" in kinds(store, case)
    assert models.m["decide"].seen


def test_forty_eight_quiet_hours_end_the_watch_and_investigate(staff_case):
    company, store, number, models, messaging, coord, case = open_delay(staff_case, POSTPONE)
    company.state.advance(47 * 3600)
    asyncio.run(coord.run_due())
    assert store.load_case(MERCHANT, case.case_id).delay_watch is not None
    assert not models.m["decide"].seen
    company.state.advance(2 * 3600)
    asyncio.run(coord.run_due())
    current = store.load_case(MERCHANT, case.case_id)
    assert current.delay_watch is None and current.delay_report_required is None
    ended = [e for e in store.case_trace(MERCHANT, case.case_id) if e.kind == "quiet_watch_ended"]
    assert ended and ended[-1].data["why"] == "timeout"
    assert models.m["decide"].seen


@pytest.mark.parametrize(("reason", "rank"), [(POSTPONE, 1), ("No Answer لم يرد", 0), ("Other", 0)])
def test_competing_wakes_put_high_risk_first(staff_case, reason, rank):
    company, store, number, models, messaging, coord, case = open_delay(staff_case, reason)
    assert triage.case_rank(store, case) == rank


# One 24-hour extension when a new attempt is recorded (owner, 2026-11-28, "Yes, 24 h once").


def attempt(company, number, detail="To Be Delivered"):
    company.coordination.add_step(
        number, "Picked Up", holder=DRIVER, branch_id="current", detail=detail
    )


def trace_of(store, case, kind):
    return [e for e in store.case_trace(MERCHANT, case.case_id) if e.kind == kind]


def test_a_new_attempt_at_hour_48_extends_the_watch_once_and_hour_72_investigates(staff_case):
    company, store, number, models, messaging, coord, case = open_delay(staff_case, POSTPONE)
    company.state.advance(30 * 3600)
    attempt(company, number, "To Be Delivered | Note: second try")
    changed(coord, store, case)
    company.state.advance(19 * 3600)
    asyncio.run(coord.run_due())
    current = store.load_case(MERCHANT, case.case_id)
    assert current.delay_watch is not None and current.delay_watch.quiet
    (extended,) = trace_of(store, case, "quiet_watch_extended")
    assert extended.data["hours"] == 24
    assert not models.m["decide"].seen and not store.case_messages(MERCHANT, case.case_id)
    # A second attempt inside the extra 24 hours does not extend it again.
    company.state.advance(10 * 3600)
    attempt(company, number)
    changed(coord, store, case)
    company.state.advance(15 * 3600)
    asyncio.run(coord.run_due())
    current = store.load_case(MERCHANT, case.case_id)
    assert current.delay_watch is None and current.delay_report_required is None
    assert len(trace_of(store, case, "quiet_watch_extended")) == 1
    assert trace_of(store, case, "quiet_watch_ended")[-1].data == {"why": "timeout", "hours": 72}
    assert models.m["decide"].seen


def test_without_a_recorded_new_attempt_hour_48_investigates_as_before(staff_case):
    company, store, number, models, messaging, coord, case = open_delay(staff_case, POSTPONE)
    company.state.advance(30 * 3600)
    attempt(company, number, "In Transit")  # a Picked Up step that is not a new attempt
    changed(coord, store, case)
    company.state.advance(19 * 3600)
    asyncio.run(coord.run_due())
    assert store.load_case(MERCHANT, case.case_id).delay_watch is None
    assert not trace_of(store, case, "quiet_watch_extended")
    assert models.m["decide"].seen


def test_delivery_during_the_extension_closes_in_code(staff_case):
    company, store, number, models, messaging, coord, case = open_delay(staff_case, POSTPONE)
    company.state.advance(40 * 3600)
    attempt(company, number)
    changed(coord, store, case)
    company.state.advance(9 * 3600)
    asyncio.run(coord.run_due())
    assert trace_of(store, case, "quiet_watch_extended")
    company.state.advance(5 * 3600)
    company.coordination.add_step(number, "Delivered", holder=DRIVER, branch_id="current")
    changed(coord, store, case)
    assert not store.load_case(MERCHANT, case.case_id).is_open
    assert not any(m.seen for m in models.m.values())


def test_a_completed_exchange_closes_the_quiet_watch(staff_case):
    company, store, number, models, messaging, coord, case = open_delay(staff_case, POSTPONE)
    company.state.advance(20 * 3600)
    company.coordination.add_step(number, "Delivered & Return", holder=DRIVER, branch_id="current")
    changed(coord, store, case)
    closed = store.load_case(MERCHANT, case.case_id)
    assert not closed.is_open and "Delivered & Return" in closed.closure_reason
    assert not any(m.seen for m in models.m.values())


def test_a_picked_up_step_with_detail_delayed_is_not_a_new_delay(staff_case):
    company, store, number, models, messaging, coord, case = open_delay(staff_case, POSTPONE)
    company.state.advance(20 * 3600)
    attempt(company, number, "Delayed")
    changed(coord, store, case)
    current = store.load_case(MERCHANT, case.case_id)
    assert current.delay_watch is not None and current.delay_watch.quiet
    assert not models.m["decide"].seen


def test_cancel_confirmed_ends_the_quiet_watch(staff_case):
    company, store, number, models, messaging, coord, case = open_delay(staff_case, POSTPONE)
    company.state.advance(20 * 3600)
    company.coordination.add_step(number, "Cancel Confirmed", holder=DRIVER, branch_id="current")
    changed(coord, store, case)
    assert store.load_case(MERCHANT, case.case_id).delay_watch is None
    assert models.m["decide"].seen
