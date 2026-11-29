"""Time worked out in code for the case file (loop rework step 2, owner 2026-11-28).

The agent reads plain labels, never computes elapsed time or deadlines itself. Typical company
timings from the September export stay in `usual_times.json`; the agent sees only whether a
wait is within or past the usual time, never the numbers (owner: they drift once WASEL acts, and
a model may anchor on them).
"""

import json
from datetime import datetime, timedelta
from pathlib import Path

from wasel_core.coordination.investigation.triage import is_new_attempt
from wasel_core.coordination.timing import BEIRUT

USUAL = json.loads((Path(__file__).parent / "usual_times.json").read_text(encoding="utf-8"))
# Steps that show the parcel was tried again or the case moved on; "In Warehouse" does not.
ATTEMPT_STATUSES = ("To Be Delivered", "Out For Delivery", "Delayed", "Delivered")


def local(moment: datetime) -> str:
    """A saved instant as Beirut local time with the weekday."""
    return moment.astimezone(BEIRUT).strftime("%A %d %B, %H:%M")


def duration(span: timedelta) -> str:
    """A span in plain words: "45 min", "2 h 10 min", "3 days 4 h"."""
    minutes = max(0, int(span.total_seconds() // 60))
    days, rest = divmod(minutes, 24 * 60)
    hours, mins = divmod(rest, 60)
    if days:
        unit = "day" if days == 1 else "days"
        return f"{days} {unit} {hours} h" if hours else f"{days} {unit}"
    if hours:
        return f"{hours} h {mins} min" if mins else f"{hours} h"
    return f"{mins} min"


def ago(then: datetime, now: datetime) -> str:
    if now - then < timedelta(minutes=1):
        return "just now"
    return f"{duration(now - then)} ago"


def until(due: datetime, now: datetime) -> str:
    if due <= now:
        return f"passed {duration(now - due)} ago"
    return f"in {duration(due - now)}"


def local_midnight(now: datetime) -> datetime:
    day = now.astimezone(BEIRUT).date()
    return datetime(day.year, day.month, day.day, tzinfo=BEIRUT)


def usual_wait(steps, now: datetime) -> str | None:
    """Whether the company's current wait is within its usual time, in words; None if unknown.

    Measures from the latest Delayed step with no later attempt, or from an open Request Cancel.
    """
    if not steps:
        return None
    current = steps[-1]
    if current.status == "Request Cancel":
        rule = USUAL["request_cancel_open"]
        waited = now - current.occurred_at
        hours = waited.total_seconds() / 3600
        state = "longer than usual" if hours > rule["late_after_hours"] else "within the usual time"
        return f"The cancel request has been open {duration(waited)}; that is {state}."
    delays = [s for s in steps if s.status == "Delayed"]
    if not delays:
        return None
    last = delays[-1]
    if any(
        (s.status in ATTEMPT_STATUSES or is_new_attempt(s))
        for s in steps
        if s.sequence > last.sequence
    ):
        return None
    rule = USUAL["after_delay"].get(last.reason or "")
    if rule is None:
        return None
    waited = now - last.occurred_at
    hours = waited.total_seconds() / 3600
    late = hours > rule["late_after_hours"]
    state = "longer than usual" if late else "still within the usual time"
    return f"No new attempt for {duration(waited)} since the delay ({last.reason}): {state}."
