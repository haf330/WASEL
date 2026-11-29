"""The reworked case agent in today's coordinator (loop rework, 2026-11-29).

`CaseCoordinator` takes any `CaseAgent` ("a replacement loop plugs in here"); the coordinator
keeps opening cases from triggers, routing replies, firing timers and serializing work. Only
the agent changes. Used for story plays first; the service still runs the investigator.

One difference: the coordinator wakes a case on a `timeline_check` only while the old agent's
watch is set. The case agent's own times (`wake_me`, `watch_promise`) are timeline checks with
a "wake:" or "promise:" note, so `CaseAgentCoordinator` wakes the case on those itself. A
pending future `wake` deadline cannot be used instead: a reply's wake would reuse it and wait.
"""

from wasel_core.coordination.agent import CaseCoordinator, WakeOutcome
from wasel_core.coordination.case_agent.instructions import instructions_version
from wasel_core.coordination.case_agent.wake import CaseWake
from wasel_core.domain.coordination import DeadlineKind
from wasel_core.domain.logistics import CompanyOrderReadRequest

OWN_TIMES = ("wake:", "promise:")
OUTCOMES = {
    "waiting": "waiting",
    "no_action": "waiting",
    "closed": "closed",
    "staff": "flagged",
    "step_cap": "stalled",
    "failed": "failed",
}


class CaseAgentLoop:
    """`CaseAgent` port: one wake of the case agent on the coordinator's wake."""

    supports_delay_triggers = True
    saved_orders = None
    saved_order_at_start = False
    version: str | None = None

    def __init__(self, store, messenger, company, policy, model, *, clock, reader=None):
        self.reader = reader
        self.store, self.messenger, self.company = store, messenger, company
        self.policy, self.model, self.clock = policy, model, clock
        self.prompt_version = instructions_version()

    async def run(self, wake) -> WakeOutcome:
        case, context = wake.case, wake.account_context

        async def history(_case=None):
            request = CompanyOrderReadRequest(
                company_order_number=case.company_order_number, account_context=context
            )
            result = await self.company.read_order_history(request)
            return result.history if result.history is not None else wake.history

        async def details(_case=None):
            request = CompanyOrderReadRequest(
                company_order_number=case.company_order_number, account_context=context
            )
            return (await self.company.read_order_details(request)).details

        result = await CaseWake(
            store=self.store,
            messenger=self.messenger,
            model=self.model,
            policy=self.policy,
            read_history=history,
            clock=self.clock,
            read_details=details,
            reader=self.reader,
        ).run(case, wake.reason)
        status = OUTCOMES[result.outcome]
        if status != "failed" and self.store.load_case(case.merchant_id, case.case_id).is_open:
            latest = await history()
            self.store.note_seen_step(case.merchant_id, case.case_id, latest.current_step.sequence)
        return WakeOutcome(status, result.outcome)


class CaseAgentCoordinator(CaseCoordinator):
    """Today's coordinator, waking the case agent at the times it set itself."""

    async def _handle_deadline_traced(self, deadline, case) -> bool:
        own = deadline.kind == DeadlineKind.TIMELINE_CHECK and (deadline.note or "").startswith(
            OWN_TIMES
        )
        if not own:
            return await super()._handle_deadline_traced(deadline, case)
        if not self._can_wake(case):
            return False
        if not self.store.fire_deadline(case.merchant_id, deadline.deadline_id, at=self.clock()):
            return False
        self._trace(case, "deadline_fired", deadline=deadline.kind, note=deadline.note)
        reason = deadline.note.split(":", 1)[0] + "_time_reached"
        await self._wake(case, reason, self._wake_marker(case, reason))
        return True
