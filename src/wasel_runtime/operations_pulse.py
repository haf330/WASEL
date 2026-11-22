"""Today's counts for the operations header, read from saved records only (lively plan L6).

"Handled without a person" means a case closed with no staff action on it: never flagged,
never handed to staff, no staff resend or "mark as sent" of its messages, no other operations
action naming the case, and no broken message rule. The streak counts days in a row (Beirut)
on which at least one case closed and every closed case was handled without a person; a day
with no closed case neither adds to it nor breaks it. Reads only; writes nothing.
"""

from datetime import datetime, timedelta

from wasel_core.coordination.timing import BEIRUT
from wasel_core.domain.coordination import CoordinationCase
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_runtime import live_checks
from wasel_runtime.case_views import _Snapshot

# How far back the streak looks. A longer streak is shown as "at least" this many days.
STREAK_DAYS = 60


def _needed_a_person(db, store, case: CoordinationCase) -> bool:
    if case.flagged_at is not None:
        return True
    key = case.merchant_id, case.case_id
    for event in store.case_trace(*key):
        if event.kind == "send_confirmed_by_staff":
            return True
        if event.kind == "open_handoff" and event.data.get("next_owner") == "staff":
            return True
    acted = db.execute(
        """SELECT 1 FROM operations_actions WHERE result='done' AND (target=? OR target IN
           (SELECT message_id FROM coordination_message_cases WHERE case_id=?)) LIMIT 1""",
        (str(case.case_id), str(case.case_id)),
    ).fetchone()
    if acted:
        return True
    return bool(live_checks.for_case(db, store, case)["needs_you"])


def today(service, open_rows, *, now: datetime | None = None) -> dict:
    """Counts for the header strip: open, needs you, closed today, handled without a person
    today, and the streak in days."""
    now = now or service.clock()
    day = now.astimezone(BEIRUT).date()
    since = datetime.combine(day - timedelta(days=STREAK_DAYS), datetime.min.time(), BEIRUT)
    by_day: dict = {}
    with service.database.transaction() as db:
        store = SQLiteCoordinationStore(_Snapshot(db))
        for (raw,) in db.execute(
            "SELECT payload FROM coordination_cases WHERE closed_at IS NOT NULL"
        ):
            case = CoordinationCase.model_validate_json(raw)
            if case.closed_at < since or case.closed_at > now:
                continue
            closed_day = case.closed_at.astimezone(BEIRUT).date()
            alone = not _needed_a_person(db, store, case)
            closed, handled = by_day.get(closed_day, (0, 0))
            by_day[closed_day] = (closed + 1, handled + alone)
    streak = 0
    for offset in range(STREAK_DAYS + 1):
        closed, handled = by_day.get(day - timedelta(days=offset), (0, 0))
        if not closed:
            continue
        if handled < closed:
            break
        streak += 1
    closed, handled = by_day.get(day, (0, 0))
    return {
        "open": len(open_rows),
        "needs_you": sum(1 for row in open_rows if row["needs_you"]),
        "closed_today": closed,
        "handled_alone_today": handled,
        "streak_days": streak,
    }
