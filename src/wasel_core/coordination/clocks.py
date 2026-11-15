"""Clock detection only: no model, messaging, scheduling loop or company policy inference."""

import hashlib
import json
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from wasel_core.domain.coordination import CaseTrigger, CoordinationTrigger
from wasel_core.domain.coordination_reads import ActiveCoordinationOrder
from wasel_core.domain.policy import CompanyPolicy

BEIRUT = ZoneInfo("Asia/Beirut")


def clock_fire_time(expiry: datetime) -> datetime:
    """M42: [21:00, 08:00) expiry waits until the next local 08:00, not 24 hours."""
    local = expiry.astimezone(BEIRUT)
    if local.hour >= 21 or local.hour < 8:
        day = local.date() + timedelta(days=int(local.hour >= 21))
        return datetime.combine(day, time(8), tzinfo=BEIRUT).astimezone(UTC)
    return expiry.astimezone(UTC)


def clock_triggers(
    order: ActiveCoordinationOrder, policy: CompanyPolicy, now: datetime
) -> tuple[tuple[CoordinationTrigger, ...], tuple[str, ...]]:
    """Return due crossings and missing-input codes. Repeated sweeps share the same identities.

    Late identity survives new steps. Inactivity identity includes the step sequence.
    A changed configured limit or clock basis constitutes a different crossing.
    """
    events, skipped = [], []
    clocks = []
    if order.first_registered_at is None or order.delivery_branch_id is None:
        skipped.append("late_missing_registration_or_delivery_branch")
    else:
        clocks.append(
            (
                CaseTrigger.LATE_LIMIT,
                order.first_registered_at,
                order.delivery_branch_id,
                policy.coordination_limits_for(order.delivery_branch_id).late_limit_hours,
            )
        )
    if order.last_step_at is None or order.current_branch_id is None:
        skipped.append("no_action_missing_step_or_current_branch")
    else:
        clocks.append(
            (
                CaseTrigger.NO_ACTION_LIMIT,
                order.last_step_at,
                order.current_branch_id,
                policy.coordination_limits_for(order.current_branch_id).no_action_limit_hours,
            )
        )
    for kind, start, branch, hours in clocks:
        expiry = start + timedelta(hours=hours)
        fire_at = clock_fire_time(expiry)
        if now < fire_at:
            continue
        basis = {
            "merchant_id": order.merchant_id,
            "order": order.company_order_number,
            "trigger": kind,
            "start": start.isoformat(),
            "branch": branch,
            "limit_hours": hours,
        }
        if kind == CaseTrigger.NO_ACTION_LIMIT:
            basis["step_sequence"] = order.current_step.sequence
        identity = hashlib.sha256(json.dumps(basis, sort_keys=True).encode()).hexdigest()
        events.append(
            CoordinationTrigger(
                merchant_id=order.merchant_id,
                company_order_number=order.company_order_number,
                trigger=kind,
                trigger_reference=f"clock:{identity}",
                step_sequence=order.current_step.sequence if order.current_step else 0,
                occurred_at=expiry,
                recorded_at=now,
                data={
                    "clock": basis,
                    "fire_at": fire_at.isoformat(),
                    "current_step": order.current_step.model_dump(mode="json")
                    if order.current_step
                    else None,
                    "source_reference": order.source_reference,
                },
            )
        )
    return tuple(events), tuple(skipped)
