"""Owner, 2026-12-02 (run eea5ffd6): what in the case file ends questions and holds a watch."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

from wasel_core.coordination.case_file import _watching, doesnt_know
from wasel_core.domain.coordination import InboundMessage

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def test_a_reply_that_only_says_they_dont_know_is_not_a_new_fact():
    for quote in (
        "I don’t know why she missed the call, and I haven’t asked her.",
        "I haven't asked her, and I don't know what she'll say.",
        "I can’t check with her, so I don’t know why she missed the call.",
        "I still don't know.",
    ):
        assert doesnt_know(quote), quote
    for quote in (
        "No, they haven’t told me when they can receive it.",
        "I don't have the parcel now",
        "She works night shifts and sleeps in the morning.",
        "",
        None,
    ):
        assert not doesnt_know(quote), quote


def _event(at, due):
    data = {"person": "d", "step": "Saturday round", "due": due.isoformat()}
    return NS(kind="promise_watched", recorded_at=at, data=data)


def _history(*steps):
    return NS(steps=[NS(occurred_at=at, status=status) for at, status in steps])


def test_a_watch_is_on_until_due_or_news():
    people = [NS(id="d", who="driver Rami")]
    trace = [_event(NOW - timedelta(hours=1), NOW + timedelta(days=2))]
    quiet = _watching(
        trace, _history((NOW - timedelta(minutes=30), "In Warehouse")), [], people, NOW
    )
    assert quiet.on and quiet.who == "driver Rami"
    late = _watching(trace, _history(), [], people, NOW + timedelta(days=3))
    assert not late.on
    delayed = _watching(trace, _history((NOW - timedelta(minutes=5), "Delayed")), [], people, NOW)
    assert not delayed.on
    reply = InboundMessage.model_construct(received_at=NOW - timedelta(minutes=5))
    assert not _watching(trace, _history(), [reply], people, NOW).on
    assert _watching([], _history(), [], people, NOW) is None
