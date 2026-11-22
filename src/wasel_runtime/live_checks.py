"""The scorecard's checks on real coordination cases, read from saved data (owner, 2026-11-22).

Worked out when the operations page is read: no model call, no new table, no change to the
agent. `wasel_core.evaluation.live` holds the checks; this reads a case's messages, questions and
reports from the application database. Test runs live in their own databases and never appear.
"""

from datetime import datetime, timedelta

from wasel_core.domain.coordination import CoordinationCase, OutboundMessage
from wasel_core.evaluation.live import case_checks

REVIEW = "mark_reviewed"
STUCK = ("agent_stalled", "wake_failed")


def reviewed_at(db, case_id) -> datetime | None:
    """When staff last marked this case's broken rules as reviewed."""
    row = db.execute(
        "SELECT MAX(at) FROM operations_actions WHERE action=? AND target=? AND result='done'",
        (REVIEW, str(case_id)),
    ).fetchone()
    return datetime.fromisoformat(row[0]) if row and row[0] else None


def for_case(db, store, case: CoordinationCase) -> dict:
    """The checks on one case, with the "needs you" reasons not yet reviewed."""
    key = case.merchant_id, case.case_id
    roles = {str(p.thread_id): str(p.role) for p in store.participants(*key)}
    messages = []
    # Only messages that may have reached the person: sent, delivery unknown, or marked sent by
    # staff. A claim not yet sent, or a failed send, reached no one (review 2026-11-22, 8).
    # Messages staff sent from the case page are theirs, not the agent's (staff actions step 2).
    for thread_id, payload in db.execute(
        "SELECT m.thread_id, m.payload FROM coordination_message_cases l "
        "JOIN coordination_messages m ON l.message_id=m.message_id "
        "WHERE l.case_id=? AND m.direction='outbound' AND m.dedupe_key NOT LIKE 'staff:%' "
        "AND (m.state IN ('sent','unknown') "
        "OR EXISTS (SELECT 1 FROM coordination_marked_sent s WHERE s.message_id=m.message_id)) "
        "ORDER BY m.sequence",
        (str(case.case_id),),
    ):
        message = OutboundMessage.model_validate_json(payload)
        messages.append(
            {
                "to": roles.get(thread_id, "unknown"),
                "text": message.request.text,
                "at": message.claimed_at,
            }
        )
    asked = [
        (str(event.data.get("to")), event.recorded_at)
        for event in store.case_trace(*key)
        if event.kind == "open_asked"
    ]
    first_report = min((p.created_at for p in store.case_proposals(*key)), default=None)
    found = case_checks(case.trigger, messages, asked, first_report)
    reviewed = reviewed_at(db, case.case_id)
    found["reviewed_at"] = reviewed
    found["open_reasons"] = [
        broken for broken in found["needs_you"] if reviewed is None or broken["last_at"] > reviewed
    ]
    found["stuck"] = case.flag_reason in STUCK
    return found


def quality(service, *, days: int = 7) -> dict:
    """Open cases and cases closed in the last `days`: how many broke a message rule, went over
    a question limit, or got stuck; and the open cases whose broken rules wait for review."""
    from wasel_core.memory.coordination import SQLiteCoordinationStore
    from wasel_runtime.case_views import _Snapshot

    since = (service.clock() - timedelta(days=days)).isoformat()
    counted = {"cases": 0, "rule_broken": 0, "over_limit": 0, "stuck": 0}
    waiting = []
    with service.database.transaction() as db:
        store = SQLiteCoordinationStore(_Snapshot(db))
        for (raw,) in db.execute(
            "SELECT payload FROM coordination_cases WHERE closed_at IS NULL OR closed_at>=?",
            (since,),
        ):
            case = CoordinationCase.model_validate_json(raw)
            found = for_case(db, store, case)
            counted["cases"] += 1
            counted["rule_broken"] += bool(found["needs_you"])
            counted["over_limit"] += any(b["check"] == "question_budget" for b in found["broken"])
            counted["stuck"] += found["stuck"]
            if case.is_open and found["open_reasons"]:
                waiting.append(
                    {
                        "id": str(case.case_id),
                        "order": case.company_order_number,
                        "reasons": [b["reads"] for b in found["open_reasons"]],
                        "message": found["open_reasons"][0]["messages"][-1]["text"],
                    }
                )
    return counted | {"days": days, "waiting": waiting}
