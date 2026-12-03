"""When timed coordination work may happen (owner M142, 2026-11-19).

Nothing timed goes out at night, and a promised step is checked soon after the latest time the
people's own words allow. The hours are starting values, not confirmed company rules.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from wasel_core.domain.policy import CoordinationTimings

BEIRUT = ZoneInfo("Asia/Beirut")
LOCAL_FORMAT = "%Y-%m-%d %H:%M"
MAX_WINDOW_DAYS = 30
_contact_timings: ContextVar[CoordinationTimings | None] = ContextVar(
    "scheduled_contact_timings", default=None
)


class ScheduledContactDeferred(Exception):
    def __init__(self, now: datetime, opening: datetime):
        super().__init__("Scheduled contact waits for working hours")
        self.now = now
        self.opening = opening


@contextmanager
def scheduled_contact(timings: CoordinationTimings | None):
    token = _contact_timings.set(timings)
    try:
        yield
    finally:
        _contact_timings.reset(token)


def is_scheduled_contact() -> bool:
    return _contact_timings.get() is not None


def check_contact_hours(now: datetime) -> None:
    timings = _contact_timings.get()
    if timings is not None and (opening := working_time(now, timings)) > now:
        raise ScheduledContactDeferred(now, opening)


def local_now(moment: datetime) -> str:
    """The local time a model reads times against, with the weekday."""
    return moment.astimezone(BEIRUT).strftime("%A %Y-%m-%d %H:%M")


def _at(day, minutes: int) -> datetime:
    return datetime.combine(day, time(minutes // 60, minutes % 60), tzinfo=BEIRUT)


def _start(timings) -> int:
    return timings.working_day_start_hour * 60


def _end(timings) -> int:
    return timings.working_day_end_hour * 60


def _last_check(timings) -> int:
    return _end(timings) - timings.end_of_day_check_minutes


def working_time(moment: datetime, timings) -> datetime:
    """Move a time that falls outside working hours to the next opening time."""
    local = moment.astimezone(BEIRUT)
    minutes = local.hour * 60 + local.minute
    if minutes < _start(timings):
        return _at(local.date(), _start(timings)).astimezone(UTC)
    if minutes >= _end(timings):
        return _at(local.date() + timedelta(days=1), _start(timings)).astimezone(UTC)
    return moment.astimezone(UTC)


# Owner, 2026-11-24 ("Yes, fix it"): "I'll go there now" gives the current minute, which is not
# after `now` by the time code reads it. A time this close before now, read as the words are
# given, means now; the usual record check after the step still follows.
NOW_TOLERANCE = timedelta(minutes=5)


def read_local(
    text: str | None, now: datetime, past_tolerance: timedelta = timedelta(0)
) -> datetime | None:
    """A model's local "YYYY-MM-DD HH:MM", or None if it is missing, unreadable, past or far.
    With `past_tolerance`, a time at most that long before now reads as now."""
    if not text:
        return None
    try:
        moment = datetime.strptime(text.strip(), LOCAL_FORMAT).replace(tzinfo=BEIRUT)
    except ValueError:
        return None
    if moment <= now and now - moment <= past_tolerance:
        return now.astimezone(UTC)
    if moment <= now or moment > now + timedelta(days=MAX_WINDOW_DAYS):
        return None
    return moment.astimezone(UTC)


def check_time(latest: datetime | None, now: datetime, timings) -> datetime:
    """When to look at the company record for a promised step.

    A stated latest time is checked `check_after_minutes` later. A window that runs to the end
    of the working day, or no stated time at all, is checked `end_of_day_check_minutes` before
    closing that day, so the person can still be reached the same evening.
    """
    if latest is None:
        today = now.astimezone(BEIRUT).date()
        check = _at(today, _last_check(timings))
        if check <= now:
            check = _at(today + timedelta(days=1), _last_check(timings))
        return check.astimezone(UTC)
    local = latest.astimezone(BEIRUT)
    minutes = local.hour * 60 + local.minute
    after = latest + timedelta(minutes=timings.check_after_minutes)
    after_minutes = minutes + timings.check_after_minutes
    if minutes < _start(timings):
        check = _at(local.date(), _start(timings))
    elif after_minutes < _end(timings):
        check = after
    elif minutes >= _end(timings):
        check = _at(local.date(), _last_check(timings))
    else:
        check = max(local, _at(local.date(), _last_check(timings)))
    if check <= now:
        check = working_time(now + timedelta(minutes=timings.check_after_minutes), timings)
    return check.astimezone(UTC)
