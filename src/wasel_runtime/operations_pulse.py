"""Today's counts, the latest real events and the pulse the operations script asks for
(lively plan L3, L5, L6), read from saved records only.

"Handled without a person" means a case closed with no staff action on it: never flagged,
never handed to staff, no staff resend or "mark as sent" of its messages, no other operations
action naming the case, and no broken message rule. A check is overdue when a case that does not
need a person has passed its next check time. Reads only; writes nothing.
"""

import hashlib
import json
from datetime import datetime, timedelta

from wasel_core.coordination.timing import BEIRUT
from wasel_core.domain.coordination import CoordinationCase
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_runtime import case_actions, live_checks
from wasel_runtime.case_views import _Snapshot, case_views, label

# The Overview's share handled without staff and its small trend cover this many days (Beirut).
TREND_DAYS = 7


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


def today(
    service,
    open_rows,
    *,
    now: datetime | None = None,
    include_trend=False,
    change_request_count: int | None = None,
) -> dict:
    """Counts for the Overview's top row. Needs you also counts open merchant change requests."""
    now = now or service.clock()
    day = now.astimezone(BEIRUT).date()
    first = day - timedelta(days=TREND_DAYS - 1)
    since = datetime.combine(first, datetime.min.time(), BEIRUT)
    by_day: dict = {}
    with service.database.transaction() as db:
        if change_request_count is None:
            (change_request_count,) = db.execute(
                "SELECT COUNT(*) FROM change_requests WHERE closed_at IS NULL"
            ).fetchone()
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
    closed, handled = by_day.get(day, (0, 0))
    counts = {
        "open": len(open_rows),
        "needs_you": sum(1 for row in open_rows if row["needs_you"]) + change_request_count,
        "overdue": sum(
            1
            for row in open_rows
            if not row["needs_you"] and row.get("next_check") and row["next_check"] < now
        ),
        "closed_today": closed,
        "handled_alone_today": handled,
        "closed_week": sum(closed for closed, _ in by_day.values()),
        "handled_alone_week": sum(handled for _, handled in by_day.values()),
    }
    if include_trend:
        days = [first + timedelta(days=offset) for offset in range(TREND_DAYS)]
        counts["closure_trend"] = [
            {
                "day": date.isoformat(),
                "closed": by_day.get(date, (0, 0))[0],
                "handled": by_day.get(date, (0, 0))[1],
            }
            for date in days
        ]
    return counts


# Lively plan L5: only real changes in saved records drive motion. Each event has a stable id,
# so the page can tell a new event from one it has already shown.
EVENTS = 12
_SCAN = 200


def _at(value) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _case_event(kind, case_id, order, at, text):
    return {
        "id": f"{kind}:{case_id}",
        "kind": kind,
        "at": at,
        "case_id": case_id,
        "order": order,
        "text": text,
    }


def events(service, *, limit: int = EVENTS, runs: bool = True) -> list[dict]:
    """The latest real events, newest first: a case opened, moved to another stage, had its
    report prepared or decided, or closed; a version released; a test run saved (left out with
    `runs=False`: the Overview's Activity shows cases and releases, the Testing page the runs)."""
    found = []
    with service.database.transaction() as db:
        orders = {}
        for case_id, order, opened, closed, reason in db.execute(
            """SELECT case_id, company_order_number, json_extract(payload,'$.opened_at'),
                      closed_at, json_extract(payload,'$.closure_reason')
               FROM coordination_cases"""
        ):
            orders[case_id] = order
            found.append(_case_event("opened", case_id, order, _at(opened), "Case opened"))
            if closed:
                found.append(
                    _case_event("closed", case_id, order, _at(closed), f"Closed: {reason}")
                )
        rows = db.execute(
            """SELECT sequence, case_id, json_extract(payload,'$.recorded_at'),
                      json_extract(payload,'$.kind'), json_extract(payload,'$.data.stage')
               FROM coordination_trace
               WHERE json_extract(payload,'$.kind') IN ('open_step','decision_watch_started')
               ORDER BY sequence DESC LIMIT ?""",
            (_SCAN,),
        ).fetchall()
        for sequence, case_id, at, kind, stage in rows:
            if kind == "decision_watch_started":
                text = "Moved to Watching agreed step"
            else:
                before = db.execute(
                    """SELECT json_extract(payload,'$.data.stage') FROM coordination_trace
                       WHERE case_id=? AND sequence<? AND
                             json_extract(payload,'$.kind')='open_step'
                       ORDER BY sequence DESC LIMIT 1""",
                    (case_id, sequence),
                ).fetchone()
                previous = before[0] if before else "investigating"
                if not stage or stage == previous:
                    continue
                text = f"Moved to {label(stage)}"
            event = _case_event("stage", case_id, orders.get(case_id, ""), _at(at), text)
            found.append(event | {"id": f"stage:{sequence}"})
        for proposal_id, case_id, created, decided, state in db.execute(
            """SELECT proposal_id, case_id, json_extract(payload,'$.created_at'),
                      json_extract(payload,'$.decided_at'), state FROM coordination_proposals"""
        ):
            order = orders.get(case_id, "")
            event = _case_event("report", case_id, order, _at(created), "Report prepared")
            found.append(event | {"id": f"report:{proposal_id}"})
            if decided:
                event = _case_event(
                    "decision", case_id, order, _at(decided), f"Manager decided: {label(state)}"
                )
                found.append(event | {"id": f"decision:{proposal_id}"})
        # Staff actions plan step 1: a staff action on a case is a real event too.
        names = case_actions.ACTIONS
        for sequence, target, action, actor, at in db.execute(
            "SELECT sequence, target, action, actor, at FROM operations_actions WHERE "
            "result='done' AND action IN (" + ",".join("?" for _ in names) + ") "
            "ORDER BY sequence DESC LIMIT ?",
            (*names, _SCAN),
        ):
            text = f"{case_actions.LABELS[action]} · {actor}"
            event = _case_event("staff", target, orders.get(target, ""), _at(at), text)
            found.append(event | {"id": f"staff:{sequence}"})
        for release_id, fingerprint, at, by in db.execute(
            "SELECT release_id, fingerprint, released_at, released_by FROM releases"
        ):
            found.append(
                {
                    "id": f"release:{release_id}",
                    "kind": "release",
                    "at": _at(at),
                    "text": f"Version {fingerprint[:8]} released by {by}",
                }
            )
        runs_found = (
            db.execute(
                "SELECT run_id, finished_at, story_set, stories, passed_every_try "
                "FROM evaluation_runs"
            )
            if runs
            else ()
        )
        for run_id, at, story_set, stories, passed in runs_found:
            found.append(
                {
                    "id": f"run:{run_id}",
                    "kind": "run",
                    "at": _at(at),
                    "text": f"Test run ({story_set}): {passed} of {stories} stories passed",
                }
            )
    found = [event for event in found if event["at"] is not None]
    found.sort(key=lambda event: (event["at"], event["id"]), reverse=True)
    return found[:limit]


def working(service) -> bool:
    """The agent is really working right now: a reply turn or a case wake is running. A wake
    scheduled for later does not count."""
    health = service.health()
    return bool(health.get("active_turn_workers") or health.get("active_coordination_workers"))


def pulse(service) -> dict:
    """What the operations script asks for every 10 seconds while the page is visible."""
    from wasel_runtime import targets

    rows = case_views(service)
    found = events(service)
    lines = targets.for_service(service)
    shown = [
        (r["id"], r["stage"], r["needs_you"], r["flags"], r["next_check"], list(r["waiting"]))
        for r in rows
    ]
    counted = today(service, rows, include_trend=True)
    trend = counted.pop("closure_trend")
    # Target totals are shown too, so a change in them refreshes the page even when no target's
    # state changes (review 2026-11-22, finding 10).
    totals = [(line["key"], line["state"], line["events"], line["bad"]) for line in lines or []]
    signature = hashlib.sha256(
        json.dumps([shown, counted, trend, [e["id"] for e in found], totals], default=str).encode()
    ).hexdigest()[:16]
    return {
        "counts": counted,
        "working": working(service),
        "watching": any(row["next_check"] and not row["needs_you"] for row in rows),
        "events": [event | {"at": event["at"].isoformat()} for event in found],
        "targets": None if lines is None else {line["key"]: line["state"] for line in lines},
        "target_reads": None if lines is None else {line["key"]: line["reads"] for line in lines},
        "signature": signature,
    }
