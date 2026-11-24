"""M142 timing rules: working hours and checks after the latest time people gave."""

from datetime import UTC, datetime

import pytest

from wasel_core.coordination.timing import (
    BEIRUT,
    NOW_TOLERANCE,
    check_time,
    read_local,
    working_time,
)
from wasel_core.domain.policy import CoordinationTimings

TIMINGS = CoordinationTimings()


def local(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=BEIRUT).astimezone(UTC)


def shown(moment):
    return moment.astimezone(BEIRUT).strftime("%d %H:%M")


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (local(19, 10), "19 10:00"),
        (local(19, 20, 59), "19 20:59"),
        (local(19, 21), "20 08:00"),
        (local(19, 23, 30), "20 08:00"),
        (local(20, 3), "20 08:00"),
    ],
)
def test_timed_work_waits_for_working_hours(moment, expected):
    assert shown(working_time(moment, TIMINGS)) == expected


@pytest.mark.parametrize(
    ("latest", "expected"),
    [
        (local(19, 17), "19 17:30"),  # "by 5 pm"
        (local(19, 21), "19 20:30"),  # "after 5 pm today": the window runs to the day's end
        (local(19, 20, 45), "19 20:45"),  # a deadline in the last half hour: at the deadline
        (local(20, 12), "20 12:30"),  # "tomorrow morning"
        (local(20, 21), "20 20:30"),  # "tomorrow"
        (local(20, 2), "20 08:00"),  # a night deadline: the next opening
        (None, "19 20:30"),  # no time given: the end of this working day
    ],
)
def test_the_check_comes_after_the_latest_time(latest, expected):
    assert shown(check_time(latest, local(19, 10), TIMINGS)) == expected


def test_no_time_given_late_in_the_evening_checks_the_next_evening():
    assert shown(check_time(None, local(19, 20, 40), TIMINGS)) == "20 20:30"


def test_an_end_of_day_check_already_passed_moves_into_working_hours():
    assert shown(check_time(local(19, 21), local(19, 20, 50), TIMINGS)) == "20 08:00"


@pytest.mark.parametrize(
    ("text", "valid"),
    [
        ("2026-11-19 17:00", True),
        ("2026-11-19 09:00", False),  # already past
        ("2027-01-30 17:00", False),  # beyond 30 days
        ("tomorrow", False),
        (None, False),
    ],
)
def test_model_times_are_read_strictly(text, valid):
    assert (read_local(text, local(19, 10)) is not None) == valid


def test_the_working_day_must_make_sense():
    with pytest.raises(ValueError):
        CoordinationTimings(working_day_start_hour=21, working_day_end_hour=8)


def test_a_now_time_reads_as_now_only_with_the_tolerance():
    """Owner, 2026-11-24: "I'll go there now" gave the current minute and was refused as past,
    which stalled a case."""
    now = datetime(2026, 11, 26, 8, 17, 15, tzinfo=UTC)  # 10:17:15 in Beirut
    assert read_local("2026-11-26 10:17", now) is None
    assert read_local("2026-11-26 10:17", now, NOW_TOLERANCE) == now
    assert read_local("2026-11-26 10:13", now, NOW_TOLERANCE) == now
    assert read_local("2026-11-26 10:05", now, NOW_TOLERANCE) is None  # really past
    later = read_local("2026-11-26 10:45", now, NOW_TOLERANCE)
    assert later == datetime(2026, 11, 26, 8, 45, tzinfo=UTC)
