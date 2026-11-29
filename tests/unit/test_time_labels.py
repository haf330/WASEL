"""Loop rework step 2: time worked out in code, as plain labels (owner, 2026-11-28)."""

from datetime import UTC, datetime, timedelta

from wasel_core.coordination.time_labels import ago, duration, local, until, usual_wait
from wasel_core.domain.logistics import OrderStep, ParcelHolder

NOW = datetime(2026, 12, 3, 13, 40, tzinfo=UTC)  # Thursday 15:40 in Beirut
DRIVER = ParcelHolder(kind="person", reference="driver-7", display_name="Invented Driver")
LINE = ParcelHolder(kind="virtual", reference="warehouse-3", display_name="Warehouse line")


def step(n, status, hours_ago, reason=None, holder=DRIVER, *, detail=None):
    return OrderStep(
        sequence=n,
        status=status,
        holder=holder,
        occurred_at=NOW - timedelta(hours=hours_ago),
        reason=reason,
        detail=detail,
    )


def test_spans_read_in_plain_words():
    assert duration(timedelta(minutes=45)) == "45 min"
    assert duration(timedelta(hours=2, minutes=10)) == "2 h 10 min"
    assert duration(timedelta(hours=3)) == "3 h"
    assert duration(timedelta(days=1)) == "1 day"
    assert duration(timedelta(days=3, hours=4, minutes=20)) == "3 days 4 h"
    assert ago(NOW - timedelta(seconds=20), NOW) == "just now"
    assert ago(NOW - timedelta(hours=2, minutes=10), NOW) == "2 h 10 min ago"
    assert until(NOW + timedelta(minutes=30), NOW) == "in 30 min"
    assert until(NOW - timedelta(hours=1), NOW) == "passed 1 h ago"


def test_times_are_beirut_local_with_the_weekday():
    assert local(NOW) == "Thursday 03 December, 15:40"


def test_a_postpone_is_within_the_usual_time_then_longer_than_usual():
    early = [step(1, "Delayed", 30, "Request Postpone طلب تأجيل"), step(2, "In Warehouse", 28)]
    label = usual_wait(early, NOW)
    assert (
        label.startswith("No new attempt for 1 day 6 h") and "still within the usual time" in label
    )
    late = [step(1, "Delayed", 80, "Request Postpone طلب تأجيل"), step(2, "In Warehouse", 78)]
    assert "longer than usual" in usual_wait(late, NOW)
    # The label carries no figures from the export, only the wait itself.
    assert "72" not in usual_wait(late, NOW) and "%" not in usual_wait(late, NOW)


def test_a_refusal_waits_longer_before_it_is_unusual():
    steps = [step(1, "Delayed", 100, "لا يريد الاستلام - Cancel By Customer", holder=LINE)]
    assert "still within the usual time" in usual_wait(steps, NOW)


def test_no_label_after_a_new_attempt_or_for_an_unknown_reason():
    tried = [step(1, "Delayed", 90, "No Answer لم يرد"), step(2, "Out For Delivery", 10)]
    assert usual_wait(tried, NOW) is None
    assert usual_wait([step(1, "Delayed", 90, "Some new label")], NOW) is None


def test_raw_dispatch_clears_the_wait_label_while_custody_does_not():
    delay = step(1, "Delayed", 90, "No Answer لم يرد")
    for detail in ("To Be Delivered", "To Be Delivered | Note: loaded for the retry"):
        assert usual_wait([delay, step(2, "Picked Up", 10, detail=detail)], NOW) is None
    for detail in ("In Warehouse", "In Return", "Delayed", "Note mentions To Be Delivered"):
        assert "No new attempt" in usual_wait([delay, step(2, "Picked Up", 10, detail=detail)], NOW)


def test_an_open_cancel_request_gets_its_own_label():
    steps = [step(1, "Delayed", 100, "No Answer لم يرد"), step(2, "Request Cancel", 80)]
    assert usual_wait(steps, NOW) == (
        "The cancel request has been open 3 days 8 h; that is longer than usual."
    )
