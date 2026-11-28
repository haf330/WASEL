"""Delay triage (owner, 2026-11-28, order export proposal 5, option A).

A low-risk first delay gets a quiet watch: no questions for up to 48 hours. Delivered closes the
case in code; a new delay, a cancel request or the end of the 48 hours starts the investigation.
Everything else is high risk and is investigated at once, as before. Deterministic: no model.
"""

import json
from datetime import timedelta
from pathlib import Path

from wasel_core.coordination.tools import AgentAction
from wasel_core.coordination.watching import is_cancellation
from wasel_core.domain.coordination import CaseTrigger, DelayWatch

RISK = json.loads((Path(__file__).parent / "delay_risk.json").read_text())
LOW_RISK = frozenset(RISK["low_risk_first_delay"])
QUIET_HOURS = RISK["quiet_watch_hours"]
ENDS_QUIET = frozenset(RISK["ends_quiet_watch"])
CLOSES_QUIET = frozenset(RISK["closes_quiet_watch"])
DELAY_STATUSES = ("Delayed", "Delay")

# The made-up English labels older stories still use, read as the company's own labels until
# those stories are converted (2026-11-28, order export findings, proposal 1).
OLD_LABELS = {
    "No Answer": "No Answer لم يرد",
    "Customer not at address": "Not Available غير موجود",
    "Customer refused": "لا يريد الاستلام - Cancel By Customer",
    "will be delivered next time": "سيتم توصيله في المرة الثانية",
    "Wrong Number": "Wrong Number رقم غلط",
    "Numerous Postpone": "Numerous Postpone تأجيل أكثر من مرة",
}


def label(reason: str | None) -> str | None:
    text = " ".join((reason or "").split()) or None
    return OLD_LABELS.get(text, text)


def delay_risk(delay_reasons) -> str:
    """'low' only for exactly one delay whose label is on the low-risk list; else 'high'.
    An unknown or missing label is high risk: the rule never guesses."""
    reasons = list(delay_reasons)
    if len(reasons) != 1:
        return "high"
    return "low" if label(reasons[0]) in LOW_RISK else "high"


def history_risk(history) -> str:
    return delay_risk(s.reason for s in history.steps if s.status in DELAY_STATUSES)


def case_rank(store, case) -> int:
    """Order for competing wakes: 0 (high risk, and every non-delay case) before 1 (low risk).
    Read from the saved triggers, so no company read is needed."""
    triggers = store.case_triggers(case.merchant_id, case.case_id)
    if any(t.trigger != CaseTrigger.DELAY for t in triggers):
        return 0
    reasons = [((t.data or {}).get("step") or {}).get("reason") for t in triggers]
    return 1 if delay_risk(reasons) == "low" else 0


def quiet_started(store, case) -> bool:
    return any(
        e.kind == "quiet_watch_started" for e in store.case_trace(case.merchant_id, case.case_id)
    )


async def quiet_first_move(case, tools, trace) -> str | None:
    """Run the quiet watch in code. Returns the wake's finished status, or None to investigate."""
    store = tools.store
    if case.trigger != CaseTrigger.DELAY or is_cancellation(store, case):
        return None
    current = store.load_case(tools.merchant_id, case.case_id)
    watch = current.delay_watch
    now = tools.clock()
    if watch is None:
        if quiet_started(store, case) or history_risk(tools.history) != "low":
            return None
        if store.case_messages(tools.merchant_id, case.case_id):
            return None
        step = tools.history.current_step.sequence
        quiet = DelayWatch(
            next_step="The next delivery attempt (quiet watch of a low-risk first delay).",
            quiet=True,
            agreed_at_step=step,
            trigger_references=tuple(
                t.trigger_reference for t in store.case_triggers(tools.merchant_id, case.case_id)
            ),
            agreed_at=now,
            latest_at=now + timedelta(hours=QUIET_HOURS),
            check_at=now + timedelta(hours=QUIET_HOURS),
        )
        store.watch_delay(tools.merchant_id, case.case_id, quiet, at=now)
        trace(
            "quiet_watch_started",
            reason=label(_delay_reasons(tools.history)[0]),
            until=str(quiet.check_at),
        )
        return "watching"
    if not watch.quiet:
        return None
    newer = [s for s in tools.history.steps if s.sequence > watch.agreed_at_step]
    ended = next((s for s in newer if s.status in ENDS_QUIET), None)
    if ended is not None:
        store.end_quiet_watch(tools.merchant_id, case.case_id)
        trace("quiet_watch_ended", why="new_step", status=ended.status, step=ended.sequence)
        return None
    if tools.history.current_step.status in CLOSES_QUIET and newer:
        await tools.dispatch(
            AgentAction(
                thought="quiet watch",
                tool="close_case",
                basis="company_step",
                reason="Delivered during the quiet watch of a low-risk first delay",
                step_sequence=tools.history.current_step.sequence,
            )
        )
        trace("quiet_watch_closed", step=tools.history.current_step.sequence)
        return "closed"
    if watch.check_at is not None and now >= watch.check_at:
        store.end_quiet_watch(tools.merchant_id, case.case_id)
        trace("quiet_watch_ended", why="timeout", hours=QUIET_HOURS)
        return None
    return "watching"


def _delay_reasons(history) -> list:
    return [s.reason for s in history.steps if s.status in DELAY_STATUSES]
