"""Time worked out in code (owner, 2026-11-28): the agent says what people said, code says when.

No general calculator: the only numbers the agent needs worked out are deadlines and waits, and
code does both. The conventions are today's (`decide` prompt and the readers): a start time is
not a deadline, so "after 5 pm" runs to the end of the working day; "morning" ends at noon;
"around 5" allows half an hour; "in an hour" counts from when the words were sent.
"""

from datetime import date, datetime, time, timedelta

from wasel_core.coordination.case_agent.tools import When
from wasel_core.coordination.time_labels import local, until
from wasel_core.coordination.timing import BEIRUT, working_time
from wasel_core.domain.records import Record

PART_ENDS = {"morning": time(12, 0), "afternoon": time(17, 0)}
AROUND = timedelta(minutes=30)


class WorkedOut(Record):
    deadline: datetime | None
    local: str | None
    when: str | None
    problem: str | None = None


def _day(words: str, base: datetime) -> date | None:
    today = base.astimezone(BEIRUT).date()
    if words == "today":
        return today
    if words == "tomorrow":
        return today + timedelta(days=1)
    try:
        return date.fromisoformat(words)
    except ValueError:
        return None


def _clock(text: str | None) -> time | None:
    if not text:
        return None
    try:
        hour, minute = (int(part) for part in text.split(":"))
        return time(hour, minute)
    except ValueError:
        return None


def work_out(when: When, now: datetime, *, said_at: datetime | None = None, day_end_hour=21):
    """The deadline the words give, as a UTC instant with its local label, or a problem."""
    base = said_at or now
    end = time(day_end_hour % 24, 0) if day_end_hour < 24 else time(23, 59)
    if when.kind == "in":
        if not when.minutes:
            return WorkedOut(deadline=None, local=None, when=None, problem='"in" needs minutes')
        moment = base + timedelta(minutes=when.minutes)
    else:
        day = _day(when.day, base)
        if day is None:
            return WorkedOut(deadline=None, local=None, when=None, problem="unreadable day")
        clock = _clock(when.clock)
        if when.clock and clock is None:
            return WorkedOut(deadline=None, local=None, when=None, problem="unreadable time")
        if when.kind == "by" and clock:
            at = clock
        elif when.kind == "around" and clock:
            at = (datetime.combine(day, clock) + AROUND).time()
        elif when.kind in ("by", "around") and when.part_of_day in PART_ENDS:
            at = PART_ENDS[when.part_of_day]
        else:  # after a time, an evening, or no time given: the end of the working day
            at = end
        moment = datetime.combine(day, at, tzinfo=BEIRUT)
    if moment <= now:
        return WorkedOut(
            deadline=moment, local=local(moment), when=until(moment, now), problem="already passed"
        )
    return WorkedOut(deadline=moment, local=local(moment), when=until(moment, now))


def day_only_checkpoint(
    when: When, now: datetime, *, message_at: datetime, timings
) -> datetime | None:
    """A future date without a time gets an earlier record check, not a delivery deadline."""
    if when.kind == "in" or when.clock is not None or when.part_of_day is not None:
        return None
    sent = message_at.astimezone(BEIRUT)
    day = _day(when.day, sent)
    if day is None or day <= sent.date():
        return None
    midnight = datetime.combine(day, time.min, tzinfo=BEIRUT)
    last_minute = midnight + timedelta(hours=timings.working_day_end_hour, minutes=-1)
    checkpoint = min(datetime.combine(day, sent.time(), tzinfo=BEIRUT), last_minute)
    return working_time(max(now, checkpoint), timings)
