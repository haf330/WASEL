"""The coordinator, the events that wake a case agent, and the wake bookkeeping all agents share.

Between events nothing runs (M13). `CaseCoordinator` turns a rejection, a reply or a due deadline
into at most one wake; each wake re-reads the company order, then the case agent (the case
investigator in `investigation/`) works until it waits, closes or fails. Nothing is held in memory
between wakes: the case's saved records are its context, so a wake after a restart behaves like any
other.
"""

import asyncio
import json
import re
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from wasel_core import tracing
from wasel_core.concurrency import LEVEL_CASE, LEVEL_PERSON, LEVEL_POLL, KeyedLocks
from wasel_core.conversation.topics import person_key
from wasel_core.coordination.clocks import clock_triggers
from wasel_core.coordination.contacts import holder_route
from wasel_core.coordination.investigation.triage import case_rank
from wasel_core.coordination.messages import BANNER, CaseMessenger
from wasel_core.coordination.routing import OrderAnchors, ReplyRouter
from wasel_core.coordination.timing import (
    ScheduledContactDeferred,
    check_contact_hours,
    is_scheduled_contact,
    scheduled_contact,
    working_time,
)
from wasel_core.coordination.tools import (
    CaseTools,
    schedule_silence,
    send_proposal,
    tell_manager_follow_through,
)
from wasel_core.coordination.watching import is_cancellation, is_watching
from wasel_core.domain.accounts import AccountContext, AccountContextRequest
from wasel_core.domain.company_events import (
    LATEST,
    OLDEST_KEPT,
    CompanyEvent,
    CompanyEventKind,
    CompanyEventsRequest,
    FeedPoll,
)
from wasel_core.domain.coordination import (
    REPLY_FROM,
    SILENCE_KINDS,
    WAITING_KINDS,
    CancellationRejection,
    CancellationRejectionsRequest,
    CaseDeadline,
    CaseTrigger,
    CommitmentState,
    CoordinationCase,
    CoordinationRole,
    CoordinationTrigger,
    DeadlineKind,
    DeadlineState,
    DecisionCommitment,
    InboundMessage,
    OutboundMessage,
    OutboundState,
    ProposalState,
    WakeReason,
    reply_from,
)
from wasel_core.domain.coordination_reads import (
    ActiveCoordinationOrdersRequest,
    DelayEvent,
    DelayEventsRequest,
)
from wasel_core.domain.logistics import (
    CompanyOrderHistory,
    CompanyOrderReadRequest,
    LogisticsReadStatus,
)
from wasel_core.domain.messaging import MessageChoice, MessageRecipient
from wasel_core.domain.order_references import (
    answers_with_order,
    names_order,
    names_order_outside,
    order_label,
)
from wasel_core.domain.policy import CompanyPolicy
from wasel_core.domain.records import utc_now
from wasel_core.geography.execution import (
    DependencyFailure,
    EvaluationContext,
    GeographicLimits,
    LimitReached,
    UsageAllowance,
)
from wasel_core.memory.coordination import SQLiteCoordinationStore, resend_of
from wasel_core.ports.messaging import MessagingPort

MAX_PERSON_TEXT = 2000
# M117 reply attribution: a waiting case is one asked within this window; a tap list holds
# at most nine orders plus "Something else"; labels name only a neutral issue.
WAITING_WINDOW = timedelta(hours=24)
# Two orders' messages to one person this close together: a reply could answer either.
CLOSE_QUESTIONS = timedelta(minutes=2)
MAX_ORDER_CHOICES = 9
OTHER_CHOICE = "other"
# Case flags a message staff later resend or mark as sent can settle (G7).
SEND_FLAGS = ("send_outcome_unresolved", "proposal_not_sent")
SCHEDULED_WAKE_REASONS = {
    WakeReason.NO_ANSWER,
    WakeReason.AGREED_STEP_DUE,
    WakeReason.DECIDED_STEP_DUE,
    "wake_time_reached",
    "promise_time_reached",
}
ISSUE_LABEL = {
    CaseTrigger.REJECTED_CANCELLATION: "Cancellation",
    CaseTrigger.DELAY: "Delay",
    CaseTrigger.LATE_LIMIT: "Delay",
    CaseTrigger.NO_ACTION_LIMIT: "Delay",
}
# Consecutive failed wakes before a person is asked to look, rather than retrying forever.
MAX_WAKE_ATTEMPTS = 3
# M218 (owner, 2026-11-27): while the company record cannot be read, the case is flagged for
# people to see and WASEL assumes nothing; it keeps trying, more slowly, until the record is back.
COMPANY_DOWN = "company_unreachable"
COMPANY_DOWN_MAX_RETRY_MINUTES = 60
# Wakes that always look at the case, even while it quietly watches an agreed step.
LOOK_AFRESH = (
    WakeReason.AGREED_STEP_DUE,
    WakeReason.REPLY,
    WakeReason.HANDED_BACK,
    WakeReason.DECISION_RECORDED_BY_STAFF,
    WakeReason.CHECK_NOW,
)
# Staff wakes that check a newer company step first (staff actions steps 1 and 2).
STAFF_WAKES = (
    WakeReason.HANDED_BACK,
    WakeReason.DECISION_RECORDED_BY_STAFF,
    WakeReason.CHECK_NOW,
)


@dataclass(frozen=True)
class Wake:
    case: CoordinationCase
    reason: str
    # Stable across a resumed wake, so a message it already sent is not sent again.
    reference: str
    account_context: AccountContext
    history: CompanyOrderHistory


@dataclass(frozen=True)
class WakeOutcome:
    # waiting, closed or flagged end the wake; stalled ran out of steps; failed may retry.
    status: str
    detail: str | None = None
    seen_watermark: tuple[int, int, int] | None = None


class CaseAgent(Protocol):
    async def run(self, wake: Wake) -> WakeOutcome:
        """Work on one case until it waits, closes or fails. A replacement loop plugs in here."""
        ...


class CaseAgentBase:
    """Runs one wake and records it; a subclass supplies `_loop`."""

    prompt_version = "coordination-agent"
    supports_delay_triggers = False
    # EV17 (owner, 2026-11-25): the service sets its version fingerprint here, and every wake
    # records it, so a case can be counted under the agent version that worked on it.
    version: str | None = None
    # Experiment (2026-11-25): a reader of WASEL's saved orders; None (the default) keeps
    # coordination reading only the company record.
    saved_orders = None
    saved_order_at_start = False

    def __init__(
        self,
        store: SQLiteCoordinationStore,
        messenger: CaseMessenger,
        company,
        policy: CompanyPolicy,
        *,
        limits: GeographicLimits | None = None,
        allowance: UsageAllowance | None = None,
        diagnostics: Callable[[dict], None] | None = None,
        clock=utc_now,
    ) -> None:
        self.store, self.messenger, self.company = store, messenger, company
        self.policy, self.clock = policy, clock
        self.limits = limits or GeographicLimits()
        self.allowance, self.diagnostics = allowance, diagnostics

    def _trace(self, case, kind, **data) -> None:
        self.store.trace(case, kind, self.clock(), **data)

    async def run(self, wake: Wake) -> WakeOutcome:
        case = wake.case
        tools = CaseTools(
            store=self.store,
            messenger=self.messenger,
            company=self.company,
            policy=self.policy,
            wake=wake,
            clock=self.clock,
            trace=lambda kind, **data: self._trace(case, kind, **data),
        )
        tools.saved_orders = self.saved_orders
        tools.saved_order_at_start = self.saved_order_at_start
        context = EvaluationContext(self.limits, self.allowance)
        stamp = {"version": self.version} if self.version else {}
        self._trace(case, "wake_started", reason=wake.reason, reference=wake.reference, **stamp)
        outcome = WakeOutcome("failed", "evaluation_timeout")
        try:
            async with asyncio.timeout(context.remaining()):
                outcome = await self._loop(case, tools, context)
        except LimitReached as error:
            if error.code == "evaluation_timeout":
                outcome = WakeOutcome("failed", error.code)
            else:
                outcome = WakeOutcome("stalled", error.code)
        except DependencyFailure as error:
            outcome = WakeOutcome("failed", error.code)
        except TimeoutError:
            pass
        self._finish(wake, tools, context, outcome)
        return outcome

    async def _loop(self, case, tools: CaseTools, context) -> WakeOutcome:
        raise NotImplementedError

    def _finish(self, wake, tools, context, outcome) -> None:
        models = [event for event in context.events if event.get("kind") == "model"]
        costs = [e["reported_cost_usd"] for e in models if e.get("reported_cost_usd") is not None]
        if outcome.status != "failed":
            # A failed wake retries and must still see these steps as new.
            self.store.note_seen_step(
                wake.case.merchant_id, wake.case.case_id, tools.history.current_step.sequence
            )
        self._trace(
            wake.case,
            "wake_finished",
            status=outcome.status,
            detail=outcome.detail,
            prompt_version=self.prompt_version,
            model_attempts=context.model_attempts,
            model_retries=context.model_retries,
            output_corrections=context.corrections,
            reported_cost_usd=str(sum((Decimal(c) for c in costs), Decimal(0))),
            cost_known_for_all_calls=len(costs) == len(models),
            elapsed_seconds=time.monotonic() - context.started,
        )
        if self.diagnostics is None:
            return
        try:
            self.diagnostics(
                {
                    "operation": "coordination_wake",
                    "evaluation_reference": context.reference,
                    "case_id": str(wake.case.case_id),
                    "prompt_version": self.prompt_version,
                    "reason": wake.reason,
                    "status": outcome.status,
                    "detail": outcome.detail,
                    "model_attempts": context.model_attempts,
                    "model_retries": context.model_retries,
                    "output_corrections": context.corrections,
                    "events": context.events,
                }
            )
        except OSError:
            # A diagnostic write failure must not change the case.
            pass


@dataclass(frozen=True)
class ReceiveResult:
    # attached, duplicate, unknown_person, no_open_case or which_order.
    status: str
    case_ids: tuple[UUID, ...] = ()


class CaseCoordinator:
    """Turns events into wakes per case, serializing per-person attribution/sends while
    allowing unrelated cases to run in a bounded worker pool (M16, M139)."""

    def __init__(
        self,
        store: SQLiteCoordinationStore,
        messaging: MessagingPort,
        company,
        policy: CompanyPolicy,
        agent_factory: Callable[[CaseMessenger], CaseAgent],
        *,
        actor_reference: str,
        router: ReplyRouter | None = None,
        clock=utc_now,
        person_locks: KeyedLocks | None = None,
        max_workers: int = 4,
    ) -> None:
        if max_workers < 1:
            raise ValueError("max_workers must be at least 1")
        self.store, self.company, self.policy = store, company, policy
        self.actor_reference, self.clock = actor_reference, clock
        self.person_locks = person_locks or KeyedLocks(level=LEVEL_PERSON, name="person")
        self.case_locks = KeyedLocks(level=LEVEL_CASE, name="case")
        self.poll_locks = KeyedLocks(level=LEVEL_POLL, name="poll")
        self.messenger = CaseMessenger(
            store, messaging, clock=clock, person_locks=self.person_locks
        )
        # CR-2: a merchant outbox in front of the channel says who is busy in an order.
        self.holding = getattr(messaging, "is_holding", None)
        self.agent = agent_factory(self.messenger)
        self.router = router
        self.allow_reply_case = None
        self.reply_scoped = lambda: False
        self.model_scope = None
        self.clock_scope = lambda _merchant: nullcontext()
        self.latest_clock = lambda: self.clock()
        self.max_workers = max_workers
        self._wake_pool = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="wasel-coord"
        )
        self._active_lock = threading.Lock()
        self._active_case_counts: dict[str, int] = {}
        # Release plan R2 (owner, 2026-11-22): the host's switches. While it answers False for a
        # merchant, the agent takes no step on its cases; their wakes and deadlines stay pending
        # and run once it answers True again.
        self.may_act: Callable[[str], bool] = lambda merchant: True
        # Staff actions plan S2 (owner, 2026-11-22): a case staff took over. While it answers
        # True, the agent takes no step on that case only; its replies are saved and its wakes
        # and checks stay pending until staff hand it back.
        self.case_held: Callable[[UUID], bool] = lambda case_id: False

    def configure_concurrency(
        self, *, person_locks: KeyedLocks | None = None, max_workers: int | None = None
    ) -> None:
        """Bind shared person locks and worker-pool ceiling from the host service."""
        if person_locks is not None:
            self.person_locks = person_locks
            self.messenger.person_locks = person_locks
        if max_workers is not None and max_workers != self.max_workers:
            if max_workers < 1:
                raise ValueError("max_workers must be at least 1")
            self._wake_pool.shutdown(wait=True)
            self.max_workers = max_workers
            self._wake_pool = ThreadPoolExecutor(
                max_workers=max_workers, thread_name_prefix="wasel-coord"
            )

    @property
    def active_workers(self) -> int:
        with self._active_lock:
            return len(self._active_case_counts)

    def _enter_case(self, case_id: UUID) -> None:
        key = str(case_id)
        with self._active_lock:
            self._active_case_counts[key] = self._active_case_counts.get(key, 0) + 1

    def _exit_case(self, case_id: UUID) -> None:
        key = str(case_id)
        with self._active_lock:
            remaining = self._active_case_counts.get(key, 0) - 1
            if remaining <= 0:
                self._active_case_counts.pop(key, None)
            else:
                self._active_case_counts[key] = remaining

    def close(self) -> None:
        self._wake_pool.shutdown(wait=True)

    async def poll_rejections(
        self,
        merchant_id: str,
        *,
        run_wakes: bool = True,
        wake_sink: list | None = None,
    ) -> tuple[CoordinationCase, ...]:
        """Open a case for each new rejection. A repeated event opens nothing."""
        wakes: list = []
        opened_keys: list[tuple[str, UUID]] = []
        with self.poll_locks.hold(merchant_id):
            context = await self._context(merchant_id)
            if context is None:
                return ()
            request = CancellationRejectionsRequest(account_context=context)
            result = await self.company.list_cancellation_rejections(request)
            if result.status != LogisticsReadStatus.FOUND or not result.matches_request(request):
                return ()
            for event in result.events:
                case = await self._open_rejection(event, defer_wake=wakes)
                if case is not None:
                    opened_keys.append((case.merchant_id, case.case_id))
        if wake_sink is not None and wakes:
            wake_sink.extend(wakes)
        if run_wakes and wakes:
            await self.run_wakes(tuple(wakes))
        return tuple(self.store.load_case(m, cid) for m, cid in opened_keys)

    async def _open_rejection(
        self, event: CancellationRejection, *, defer_wake: list | None = None
    ) -> CoordinationCase | None:
        trigger = CoordinationTrigger(
            merchant_id=event.merchant_id,
            company_order_number=event.company_order_number,
            trigger=CaseTrigger.REJECTED_CANCELLATION,
            trigger_reference=event.event_reference,
            step_sequence=event.step_sequence,
            occurred_at=event.occurred_at,
            recorded_at=self.clock(),
            data=event.model_dump(mode="json"),
        )
        return await self._accept_trigger(trigger, rejection=event, defer_wake=defer_wake)

    async def _accept_trigger(self, trigger, *, rejection=None, defer_wake: list | None = None):
        case, fresh, marker = self.store.accept_trigger(trigger, rejection=rejection)
        if not fresh:
            return None
        if self._can_wake(case):
            if defer_wake is not None:
                defer_wake.append((case, marker.note, marker))
                return case
            await self._wake(case, marker.note, marker)
        return self.store.load_case(case.merchant_id, case.case_id)

    async def poll_delays(
        self,
        merchant_id: str,
        *,
        run_wakes: bool = True,
        wake_sink: list | None = None,
    ) -> tuple[CoordinationCase, ...]:
        """Attach each new Delayed event immediately; repeated events create no new work."""
        wakes: list = []
        changed_keys: list[tuple[str, UUID]] = []
        with self.poll_locks.hold(merchant_id):
            context = await self._context(merchant_id)
            if context is None:
                return ()
            # The durable event identities are the consumption record, including after closure.
            request = DelayEventsRequest(account_context=context)
            result = await self.company.list_delay_events(request)
            if result.status != LogisticsReadStatus.FOUND or not result.matches_request(request):
                return ()
            for event in result.events:
                case = await self._accept_delay(event, defer_wake=wakes)
                if case is not None:
                    changed_keys.append((case.merchant_id, case.case_id))
        if wake_sink is not None and wakes:
            wake_sink.extend(wakes)
        if run_wakes and wakes:
            await self.run_wakes(tuple(wakes))
        return tuple(self.store.load_case(m, cid) for m, cid in changed_keys)

    async def _accept_delay(
        self, event: DelayEvent, *, defer_wake: list | None = None
    ) -> CoordinationCase | None:
        return await self._accept_trigger(
            CoordinationTrigger(
                merchant_id=event.merchant_id,
                company_order_number=event.company_order_number,
                trigger=CaseTrigger.DELAY,
                trigger_reference=event.event_reference,
                step_sequence=event.step.sequence,
                occurred_at=event.step.occurred_at,
                recorded_at=self.clock(),
                data=event.model_dump(mode="json"),
            ),
            defer_wake=defer_wake,
        )

    # SV50 (CC1–CC3): company updates read page by page from a saved position.

    async def poll_events(
        self,
        merchant_id: str,
        *,
        limit: int = 100,
        max_pages: int = 20,
        catch_up_hours: float = 24,
        run_wakes: bool = True,
        wake_sink: list | None = None,
    ) -> FeedPoll:
        """Read new company updates from the saved position and handle each once.

        The position moves only after a whole page is handled, so a stop mid-page reads that
        page again and repeats are ignored (CC2). A failed read or a failed lookup leaves the
        position where it was. With no saved position yet (the first connection), reading
        starts from the company's current position: earlier updates never open cases (CC6).
        An expired position records a gap and reads what the company still keeps (CC3). A
        missed delay or rejection older than `catch_up_hours` opens no case (CC7). Both the
        first connection and a gap re-read the active orders."""
        with self.poll_locks.hold(merchant_id):
            poll, sweep = await self._read_events(
                merchant_id,
                limit,
                max_pages,
                catch_up_hours,
                run_wakes=run_wakes,
                wake_sink=wake_sink,
            )
        if sweep:
            await self.check_clocks(merchant_id, run_wakes=run_wakes, wake_sink=wake_sink)
        return poll

    async def _start_from_now(self, context, merchant_id):
        """CC6: save the company's current position. Returns the failed page, if any."""
        request = CompanyEventsRequest(account_context=context, cursor=LATEST)
        page = await self.company.read_company_events(request)
        if not page.matches_request(request) or page.status != LogisticsReadStatus.FOUND:
            return page
        self.store.save_feed_cursor(merchant_id, page.next_cursor, at=self.clock())
        return None

    async def _read_events(
        self,
        merchant_id,
        limit,
        max_pages,
        catch_up_hours,
        *,
        run_wakes: bool = True,
        wake_sink: list | None = None,
    ):
        totals = {"pages": 0, "events": 0, "handled": 0, "repeated": 0, "too_old": 0}

        def summary(status, reason=None, **extra):
            return FeedPoll(
                merchant_id=merchant_id, status=status, reason=reason, **totals, **extra
            )

        context = await self._context(merchant_id)
        if context is None:
            return summary(LogisticsReadStatus.ACCESS_DENIED, "account_unavailable"), False
        cursor = self.store.feed_cursor(merchant_id)
        if cursor is None:
            failed = await self._start_from_now(context, merchant_id)
            if failed is not None:
                return summary(failed.status, failed.reason or "page_mismatch"), False
            # The first connection: the active orders show what is late or stuck right now.
            return summary(LogisticsReadStatus.FOUND, started_from_now=True), True
        oldest = self.clock() - timedelta(hours=catch_up_hours)
        expired = False
        for _ in range(max_pages):
            request = CompanyEventsRequest(account_context=context, cursor=cursor, limit=limit)
            page = await self.company.read_company_events(request)
            if not page.matches_request(request):
                return summary(LogisticsReadStatus.INVALID_COMPANY_DATA, "page_mismatch"), False
            if page.cursor_expired and not expired:
                # CC3/CC7: WASEL was reading before and missed updates. Read what the company
                # still keeps; only the last `catch_up_hours` can open cases.
                self.store.record_feed_gap(merchant_id, "cursor_expired", at=self.clock())
                expired, cursor = True, OLDEST_KEPT
                self.store.save_feed_cursor(merchant_id, cursor, at=self.clock())
                continue
            if page.status != LogisticsReadStatus.FOUND:
                return summary(page.status, page.reason), False
            totals["pages"] += 1
            totals["events"] += len(page.events)
            too_old = 0
            page_wakes: list = []
            for event in page.events:
                outcome = await self._handle_event(context, event, oldest, defer_wake=page_wakes)
                if outcome is None:  # a lookup it needs failed: read this page again later
                    if wake_sink is not None and page_wakes:
                        wake_sink.extend(page_wakes)
                    if run_wakes and page_wakes:
                        await self.run_wakes(tuple(page_wakes))
                    return summary(
                        LogisticsReadStatus.TEMPORARILY_UNAVAILABLE, "lookup_failed"
                    ), False
                too_old += outcome == "too_old"
                totals["repeated" if outcome == "repeated" else "handled"] += 1
            if wake_sink is not None and page_wakes:
                wake_sink.extend(page_wakes)
            if run_wakes and page_wakes:
                await self.run_wakes(tuple(page_wakes))
            if too_old and not totals["too_old"]:  # one warning per reading pass
                self.store.record_feed_gap(merchant_id, "updates_too_old", at=self.clock())
            totals["too_old"] += too_old
            self.store.save_feed_cursor(merchant_id, page.next_cursor, at=self.clock())
            cursor = page.next_cursor
            if not page.has_more:
                return summary(LogisticsReadStatus.FOUND, expired=expired), expired
        return summary(LogisticsReadStatus.FOUND, None, more_waiting=True, expired=expired), expired

    async def _handle_event(
        self, context, event: CompanyEvent, oldest, *, defer_wake: list | None = None
    ) -> str | None:
        """Handle one update once. Returns what happened, or None when a needed read failed."""
        merchant = event.merchant_id
        if self.store.feed_event_seen(merchant, event.event_id):
            return "repeated"
        outcome = "ignored"
        starts_a_case = event.kind in (
            CompanyEventKind.CANCELLATION_REJECTED,
            CompanyEventKind.ORDER_DELAYED,
        )
        if starts_a_case and event.occurred_at < oldest:
            # CC7: missed for too long to start a case now; the active-order sweep still
            # finds the order if it is late or stuck.
            outcome = "too_old"
        elif event.kind == CompanyEventKind.CANCELLATION_REJECTED:
            outcome = (
                "opened"
                if await self._open_rejection(event.rejection, defer_wake=defer_wake)
                else "known"
            )
        elif event.kind == CompanyEventKind.ORDER_DELAYED:
            request = CompanyOrderReadRequest(
                company_order_number=event.company_order_number, account_context=context
            )
            result = await self.company.read_order_history(request)
            if result.status != LogisticsReadStatus.FOUND or not result.matches_request(request):
                return None
            step = next(
                (s for s in result.history.steps if s.sequence == event.step_sequence), None
            )
            if step is None or step.status != "Delayed":
                outcome = "not_a_delay_step"  # recorded; the company record disagrees
            else:
                delay = DelayEvent(
                    event_reference=event.event_id,
                    sequence=event.sequence,
                    company_order_number=event.company_order_number,
                    merchant_id=merchant,
                    step=step,
                    source_reference=event.source_reference,
                )
                outcome = (
                    "opened" if await self._accept_delay(delay, defer_wake=defer_wake) else "known"
                )
        elif event.kind == CompanyEventKind.ORDER_CHANGED:
            woke = await self.wake_for_order_change(
                merchant, event.company_order_number, defer_wake=defer_wake
            )
            outcome = "woke_case" if woke else "no_open_case"
        self.store.record_feed_event(
            merchant,
            event.event_id,
            event.original_type,
            event.company_order_number,
            outcome,
            at=self.clock(),
        )
        return outcome

    async def wake_for_order_change(
        self, merchant_id: str, company_order_number: str, *, defer_wake: list | None = None
    ) -> bool:
        """The company says an order changed (a new step, for example): wake each open case on
        it to look afresh, so WASEL acts on something new it did not expect instead of waiting
        for its next planned check (owner, 2026-11-28). Returns whether any case woke."""
        woke = False
        for case in self.store.cases_for_order(merchant_id, company_order_number):
            if case.is_open and self._can_wake(case):
                marker = self._wake_marker(case, WakeReason.ORDER_CHANGED)
                if self._scheduled_wake(marker):
                    # A new company event takes over from a deferred timer.
                    marker = self._wake_marker(case, WakeReason.ORDER_CHANGED, replace_pending=True)
                if defer_wake is not None:
                    defer_wake.append((case, WakeReason.ORDER_CHANGED, marker))
                else:
                    await self._wake(case, WakeReason.ORDER_CHANGED, marker)
                woke = True
        return woke

    async def check_clocks(
        self,
        merchant_id: str,
        *,
        run_wakes: bool = True,
        wake_sink: list | None = None,
    ) -> tuple[CoordinationCase, ...]:
        """Scheduled caller's sweep; evaluate per-branch late and inactivity crossings."""
        wakes: list = []
        changed_keys: list[tuple[str, UUID]] = []
        with self.poll_locks.hold(merchant_id):
            context = await self._context(merchant_id)
            if context is None:
                return ()
            request = ActiveCoordinationOrdersRequest(account_context=context)
            result = await self.company.list_active_coordination_orders(request)
            if result.status != LogisticsReadStatus.FOUND or not result.matches_request(request):
                return ()
            for order in result.orders:
                triggers, skipped = clock_triggers(order, self.policy, self.clock())
                for reason in skipped:
                    self.store.note_clock_skip(merchant_id, order.company_order_number, reason)
                for trigger in triggers:
                    case = await self._accept_trigger(trigger, defer_wake=wakes)
                    if case is not None:
                        changed_keys.append((case.merchant_id, case.case_id))
        if wake_sink is not None and wakes:
            wake_sink.extend(wakes)
        if run_wakes and wakes:
            await self.run_wakes(tuple(wakes))
        return tuple(self.store.load_case(m, cid) for m, cid in changed_keys)

    def _handling_case(self, case: CoordinationCase) -> CoordinationCase:
        """M80: a rejection permanently selects cancellation handling, regardless of arrival order.

        Keep the saved case's opening and all trigger records intact. Only the agent/router
        snapshot's handling trigger changes; delay evidence remains ordinary timeline steps.
        """
        if any(
            record.trigger == CaseTrigger.REJECTED_CANCELLATION
            for record in self.store.case_triggers(case.merchant_id, case.case_id)
        ):
            return case.model_copy(update={"trigger": CaseTrigger.REJECTED_CANCELLATION})
        return case

    def _can_wake(self, case) -> bool:
        """D2a rollout: mixed cases run as cancellations; pure delay work still waits for D4."""
        if not self.may_act(case.merchant_id) or self.case_held(case.case_id):
            return False
        return (
            getattr(self.agent, "supports_delay_triggers", False)
            or self._handling_case(case).trigger == CaseTrigger.REJECTED_CANCELLATION
        )

    async def receive(
        self,
        recipient: MessageRecipient,
        text: str,
        *,
        dedupe_key: str,
        reply_to: str | None = None,
        choice: str | None = None,
        released_references: tuple[str, ...] = (),
    ) -> ReceiveResult:
        """Save a person's message and wake the case it belongs to.

        `reply_to` is the channel's id of our message this one answers, and `choice` the id
        of a tapped option, when the channel supplies them (M117).
        """
        result, wakes = await self.receive_attributed(
            recipient,
            text,
            dedupe_key=dedupe_key,
            reply_to=reply_to,
            choice=choice,
            released_references=released_references,
        )
        if wakes:
            await self.run_wakes(wakes)
        return result

    async def receive_attributed(
        self,
        recipient: MessageRecipient,
        text: str,
        *,
        dedupe_key: str,
        reply_to: str | None = None,
        choice: str | None = None,
        released_references: tuple[str, ...] = (),
    ) -> tuple[ReceiveResult, tuple]:
        """Attribute a person's reply under `person_locks` and return `(result, pending_wakes)`
        so callers holding `person_lock` can release it before waking cases."""
        with self.person_locks.hold(person_key(recipient)):
            thread = self.store.find_thread(recipient)
            if thread is None:
                # Not someone this agent has contacted; nothing is saved or answered.
                return ReceiveResult("unknown_person"), ()
            now = self.clock()
            message, created = self.store.record_inbound(
                thread.thread_id,
                text[:MAX_PERSON_TEXT],
                dedupe_key=dedupe_key,
                at=now,
                reply_to=reply_to,
                choice=choice,
            )
            if not created:
                return ReceiveResult("duplicate"), ()
            open_cases = self.store.open_cases_for_thread(thread.thread_id)
            if self.allow_reply_case is not None:
                open_cases = tuple(case for case in open_cases if self.allow_reply_case(case))
            if not open_cases:
                # A late reply stays on the thread and wakes nothing.
                return ReceiveResult("no_open_case"), ()
            open_cases = tuple(self._handling_case(case) for case in open_cases)
            holds = self._eligible_reply_holds(thread, open_cases)
            pending = holds[0] if holds else None
            if message.choice is None:
                # A short answer ("13") settles the newest saved reply whose question listed
                # that order: a person answers the latest question they see (owner, 2026-12-04:
                # an older question without #000013 made WASEL ask again and again).
                for hold in reversed(holds):
                    named = [
                        c
                        for c in open_cases
                        if c.case_id in hold[1]
                        and self._simple_clarification(message.text, c.company_order_number)
                    ]
                    if len(named) == 1:
                        pending = hold
                        break
            anchors = await self._router_anchors(thread, open_cases, released_references)
            signalled = (
                None
                if message.choice is None
                and (
                    released_references
                    or anchors.ambiguous(message.text, open_cases)
                    or any(
                        anchors.names(message.text, c, open_cases)
                        and not names_order(
                            message.text, c.company_order_number, simulated=anchors.simulated
                        )
                        for c in open_cases
                    )
                )
                else await self._route_by_signal(thread, message, open_cases, pending, now)
            )
            if signalled is not None:
                return signalled
            routed = None
            routing_attempted = False
            if pending is not None:
                held, candidate_ids = pending
                candidates = tuple(c for c in open_cases if c.case_id in candidate_ids)
                # M38: a clarification naming exactly one of the asked-about cases settles the
                # saved reply. Several candidates are the usual case: that is why we asked.
                named = tuple(
                    c
                    for c in candidates
                    if self._simple_clarification(message.text, c.company_order_number)
                    or anchors.names(message.text, c, open_cases)
                )
                if (
                    len(named) == 1
                    and not anchors.ambiguous(message.text, open_cases)
                    and not any(
                        anchors.names(message.text, c, open_cases)
                        for c in open_cases
                        if c.case_id != named[0].case_id
                    )
                    and not any(
                        anchors.names(held.text, c, open_cases)
                        for c in open_cases
                        if c.case_id != named[0].case_id
                    )
                    and not self._names_other_order(held.text, named[0].company_order_number)
                    and not self._names_other_order(message.text, named[0].company_order_number)
                ):
                    case = named[0]
                    self.store.resolve_hold(
                        held.message_id,
                        message.message_id,
                        ((case.merchant_id, case.case_id, held.text, message.text),),
                        at=now,
                        anchored_case_ids=(
                            (case.case_id,) if anchors.names(message.text, case, open_cases) else ()
                        ),
                    )
                    wakes = self._prepare_wake_replies((case,), thread.thread_id, now)
                    return ReceiveResult("attached", (case.case_id,)), wakes
                if self.router is not None and len(open_cases) > 1:
                    routed = await self.router.route(
                        message.text,
                        open_cases,
                        held_text=held.text,
                        conversations=self._router_conversations(thread, open_cases),
                        anchors=anchors,
                    )
                    routing_attempted = True
                    if (
                        routed is not None
                        and all(item.source == "held" for item in routed)
                        and all(item.case.case_id in candidate_ids for item in routed)
                    ):
                        self.store.resolve_hold(
                            held.message_id,
                            message.message_id,
                            tuple(
                                (
                                    item.case.merchant_id,
                                    item.case.case_id,
                                    item.exact_words,
                                    message.text,
                                )
                                for item in routed
                            ),
                            at=now,
                            anchored_case_ids=tuple(
                                item.case.case_id
                                for item in routed
                                if anchors.names(message.text, item.case, open_cases)
                            ),
                        )
                        chosen = tuple(item.case for item in routed)
                        wakes = self._prepare_wake_replies(chosen, thread.thread_id, now)
                        return ReceiveResult("attached", tuple(c.case_id for c in chosen)), wakes
            if (
                len(open_cases) == 1
                and (
                    not released_references
                    or anchors.names(message.text, open_cases[0], open_cases)
                )
                and not anchors.ambiguous(message.text, open_cases)
                and not self._names_other_order(message.text, open_cases[0].company_order_number)
            ):
                case = open_cases[0]
                self.store.attach_inbound(case.merchant_id, case.case_id, message.message_id)
                wakes = self._prepare_wake_replies((case,), thread.thread_id, now)
                return ReceiveResult("attached", (case.case_id,)), wakes
            if not routing_attempted and len(open_cases) > 1 and self.router is not None:
                routed = await self.router.route(
                    message.text,
                    open_cases,
                    conversations=self._router_conversations(thread, open_cases),
                    anchors=anchors,
                )
            if routed is not None and any(item.source != "current" for item in routed):
                routed = None
            if routed is None:
                self.store.hold_inbound(message.message_id, tuple(c.case_id for c in open_cases))
                await self._ask_which_order(thread, message, open_cases)
                return ReceiveResult("which_order"), ()
            self.store.attach_inbound_many(
                message.message_id,
                tuple(
                    (item.case.merchant_id, item.case.case_id, item.exact_words) for item in routed
                ),
            )
            chosen = tuple(item.case for item in routed)
            wakes = self._prepare_wake_replies(chosen, thread.thread_id, now)
            return ReceiveResult("attached", tuple(case.case_id for case in chosen)), wakes

    async def _route_by_signal(self, thread, message, open_cases, pending, now):
        """Code-only attribution before any model (M117): a tap, a reply to one of our
        messages, or the one case waiting for this person's answer. None means go on."""
        if message.choice is not None and pending is not None:
            held, candidate_ids = self._tapped_hold(thread, message, open_cases)
            if message.choice == OTHER_CHOICE:
                await self._ask_which_order(thread, message, open_cases, offer_choices=False)
                return ReceiveResult("which_order"), ()
            for case in open_cases:
                if str(case.case_id) == message.choice and case.case_id in candidate_ids:
                    self.store.resolve_hold(
                        held.message_id,
                        message.message_id,
                        ((case.merchant_id, case.case_id, held.text, message.text),),
                        at=now,
                    )
                    wakes = self._prepare_wake_replies((case,), thread.thread_id, now)
                    return ReceiveResult("attached", (case.case_id,)), wakes
        if message.reply_to is not None:
            ours = [
                m
                for m in self.store.thread_messages(thread.thread_id)
                if isinstance(m, OutboundMessage)
                and m.send_result is not None
                and m.send_result.provider_reference == message.reply_to
            ]
            if ours:
                linked = self.store.message_case_ids(ours[-1].message_id)
                targets = [c for c in open_cases if c.case_id in linked]
                if not targets:
                    # It answers a message whose cases are all closed: keep it on the
                    # thread rather than giving it to another case.
                    return ReceiveResult("no_open_case"), ()
                if len(targets) == 1 and not self._names_other_order(
                    message.text, targets[0].company_order_number
                ):
                    return self._attach_one(targets[0], thread, message, now)
        if len(open_cases) > 1:
            waiting = self._waiting_cases(thread, open_cases, now)
            if len(waiting) == 1 and not self._names_other_order(
                message.text, waiting[0].company_order_number
            ):
                return self._attach_one(waiting[0], thread, message, now)
            last = self._last_asked(thread, open_cases, now)
            if (
                last is not None
                and not any(
                    answers_with_order(message.text, c.company_order_number) for c in open_cases
                )
                and not self._names_other_order(message.text, last.company_order_number)
            ):
                return self._attach_one(last, thread, message, now)
        return None

    def _last_asked(self, thread, open_cases, now):
        """The order WASEL last wrote to this person about (owner, 2026-12-04: asking "which
        order?" at each message makes no sense; people answer the latest message). None when
        that message served several orders, is over a day old, or another order's message
        came just before it, so the reply could answer either. Not for the Branch Manager:
        a "yes" approves a plan, so with several reports open it still asks.

        Only messages that may have reached the person count: a failed send was never
        received, so it is skipped. If the latest one's delivery is unconfirmed, the reply
        may answer it or the one before, so None (Moustafa, 2026-12-04)."""
        open_ids = {case.case_id for case in open_cases}
        sent = [
            m
            for m in self.store.thread_messages(thread.thread_id)
            if isinstance(m, OutboundMessage)
            and not m.dedupe_key.startswith("which:")
            and m.state != OutboundState.FAILED
        ]
        if not sent or now - sent[-1].claimed_at > WAITING_WINDOW:
            return None
        if sent[-1].state != OutboundState.SENT:
            return None
        cases = self.store.message_case_ids(sent[-1].message_id)
        if len(cases) != 1 or not cases <= open_ids:
            return None
        (case_id,) = cases
        case = next(case for case in open_cases if case.case_id == case_id)
        roles = {
            p.role
            for p in self.store.participants(case.merchant_id, case.case_id)
            if p.thread_id == thread.thread_id
        }
        if CoordinationRole.BRANCH_MANAGER in roles:
            return None
        for earlier in reversed(sent[:-1]):
            if sent[-1].claimed_at - earlier.claimed_at > CLOSE_QUESTIONS:
                break
            if self.store.message_case_ids(earlier.message_id) - {case_id}:
                return None
        return case

    def _eligible_reply_holds(self, thread, open_cases):
        holds = self.store.pending_holds(thread.thread_id)
        if not self.reply_scoped():
            return holds
        eligible = {case.case_id for case in open_cases}
        return tuple(hold for hold in holds if set(hold[1]) <= eligible)

    def _tapped_hold(self, thread, message, open_cases):
        """The saved reply a tap answers: the one whose "which order?" question the tap points
        at, else the newest. Each saved reply got its own question, and a person answers the
        latest one they see; the oldest could pair a tap with words it was never about."""
        holds = self._eligible_reply_holds(thread, open_cases)
        if message.reply_to is not None:
            for ours in self.store.thread_messages(thread.thread_id):
                if (
                    isinstance(ours, OutboundMessage)
                    and ours.send_result is not None
                    and ours.send_result.provider_reference == message.reply_to
                    and ours.dedupe_key.startswith("which:")
                ):
                    asked = ours.dedupe_key.split(":")[1]
                    for hold in holds:
                        if str(hold[0].message_id) == asked:
                            return hold
        return holds[-1]

    def _attach_one(self, case, thread, message, now):
        self.store.attach_inbound(case.merchant_id, case.case_id, message.message_id)
        wakes = self._prepare_wake_replies((case,), thread.thread_id, now)
        return ReceiveResult("attached", (case.case_id,)), wakes

    async def _router_anchors(self, thread, cases, released_references):
        names, numbered = {}, {}
        contexts = {}
        for case in cases:
            if case.merchant_id not in contexts:
                contexts[case.merchant_id] = await self._context(case.merchant_id)
            context = contexts[case.merchant_id]
            if context is not None:
                request = CompanyOrderReadRequest(
                    company_order_number=case.company_order_number, account_context=context
                )
                result = await self.company.read_order_details(request)
                if result.status == LogisticsReadStatus.FOUND and result.matches_request(request):
                    names[case.case_id] = result.details.current.customer_name
        messages = self.store.thread_messages(thread.thread_id)
        for index, reference in enumerate(released_references, 1):
            linked = set()
            for message in messages:
                if (
                    isinstance(message, OutboundMessage)
                    and message.send_result is not None
                    and message.send_result.provider_reference == reference
                ):
                    linked.update(self.store.message_case_ids(message.message_id))
            # Preserve the original position, even if that case has since closed.
            numbered[index] = tuple(c.case_id for c in cases if c.case_id in linked)
        return OrderAnchors(names, numbered, simulated=self.policy.simulated)

    def _router_conversations(self, thread, open_cases, limit=6):
        """Each case's own exchange with this person only, oldest first (M117)."""
        conversations = {}
        for case in open_cases:
            lines = []
            for m in self.store.case_messages(case.merchant_id, case.case_id):
                if m.thread_id != thread.thread_id:
                    continue
                if isinstance(m, InboundMessage):
                    lines.append({"they_said": m.text})
                elif isinstance(m, OutboundMessage) and not m.dedupe_key.startswith("which:"):
                    lines.append({"we_said": m.request.text})
            conversations[case.case_id] = lines[-limit:]
        return conversations

    def _waiting_cases(self, thread, open_cases, now):
        """Cases waiting for this person's answer to a message sent within the last 24 hours.

        A case held by staff still counts as waiting (even after a first reply cancelled its
        deadlines), so a second plain reply is not filed under another open case.
        """
        found = []
        for case in open_cases:
            held = self.case_held(case.case_id)
            pending = any(
                d.thread_id == thread.thread_id
                and d.state == DeadlineState.PENDING
                and d.kind in WAITING_KINDS
                for d in self.store.case_deadlines(case.merchant_id, case.case_id)
            )
            if not pending and not held:
                continue
            moments = [
                m.claimed_at if isinstance(m, OutboundMessage) else m.received_at
                for m in self.store.case_messages(case.merchant_id, case.case_id)
                if m.thread_id == thread.thread_id
                and (
                    # A "which order?" question serves every open case: it does not make
                    # each of them wait on this person (owner, 2026-12-04).
                    (isinstance(m, OutboundMessage) and not m.dedupe_key.startswith("which:"))
                    or (held and isinstance(m, InboundMessage))
                )
            ]
            if moments and now - max(moments) <= WAITING_WINDOW:
                found.append(case)
        return found

    def _prepare_wake_replies(self, cases, thread_id, now) -> tuple:
        wakes = []
        for case in cases:
            self.store.cancel_deadlines(case.merchant_id, case.case_id, at=now, thread_id=thread_id)
            role = {
                p.thread_id: p.role for p in self.store.participants(case.merchant_id, case.case_id)
            }[thread_id]
            if role == CoordinationRole.BRANCH_MANAGER:
                # Only the manager's attention clears a flag, not someone else writing in.
                self.store.clear_flag(case.merchant_id, case.case_id)
            reason = reply_from(role)
            # Replace the marker so a wake already in flight cannot resolve this reply's work.
            marker = self._wake_marker(case, reason, replace_pending=True)
            wakes.append((case, reason, marker))
        return tuple(wakes)

    async def _run_case_wakes(self, items: list[tuple]) -> None:
        final_marker = items[-1][2]
        merchant = items[0][0].merchant_id
        for idx, (case, reason, marker) in enumerate(items):
            if reason.startswith(REPLY_FROM):
                # A newer reply may already have replaced this marker.
                await self._wake(case, reason, marker)
                continue
            if idx == 0:
                current_marker = marker
                if (
                    not self.store.deadline_is_pending(merchant, current_marker.deadline_id)
                    and len(items) > 1
                    and self.store.deadline_is_pending(merchant, final_marker.deadline_id)
                ):
                    current_marker = final_marker
                await self._wake(case, reason, current_marker)
            else:
                current = self.store.load_case(merchant, case.case_id)
                if not current.is_open:
                    continue
                if self.store.deadline_is_pending(merchant, final_marker.deadline_id):
                    # Prior wake failed and rescheduled the retry deadline; wait for it.
                    if not self.store.deadline_is_due(
                        merchant, final_marker.deadline_id, at=self.clock()
                    ):
                        continue
                    current_marker = final_marker
                else:
                    current_marker = self._wake_marker(current, reason)
                await self._wake(current, reason, current_marker)

    def submit_wakes(self, wakes: tuple) -> Iterator[Future[None]]:
        """Submit each case batch to the same pool used for due deadlines."""
        grouped: dict[UUID, list[tuple]] = {}
        for item in wakes:
            grouped.setdefault(item[0].case_id, []).append(item)
        # Delay triage (owner, 2026-11-28): high-risk cases take the workers first.
        ranked = sorted(grouped.values(), key=lambda batch: case_rank(self.store, batch[0][0]))
        for batch in ranked:
            # Tracing 2d: a reply wake stays in the trace of the message that caused it.
            yield self._wake_pool.submit(tracing.carry(asyncio.run), self._run_case_wakes(batch))

    async def run_wakes(self, wakes: tuple) -> None:
        await asyncio.gather(*(asyncio.wrap_future(future) for future in self.submit_wakes(wakes)))

    @staticmethod
    def _simple_clarification(text: str, number: str) -> bool:
        if answers_with_order(text, number):
            return True
        return (
            re.fullmatch(
                rf"\s*(?:(?:I meant|for|order|the order|طلب|الطلب)\s*[:#-]?\s*)?"
                rf"{re.escape(number)}\s*[.!؟?]?\s*",
                text,
                re.IGNORECASE,
            )
            is not None
        )

    def _names_other_order(self, text: str, number: str) -> bool:
        # Known case numbers can appear bare, including company formats that do not
        # carry an "Order" prefix. A contradictory reference defeats M17's shortcut.
        if answers_with_order(text, number):
            return False  # "order 000011" names this order, not an unknown one
        if any(
            names_order(text, other, simulated=self.policy.simulated)
            for other in self.store.order_numbers_except(number)
        ):
            return True
        return names_order_outside(text, {number}, simulated=self.policy.simulated)

    async def _ask_which_order(self, thread, message, open_cases, offer_choices=True) -> None:
        """Ask which order the saved reply meant, without assigning it. With nine or fewer
        cases, also offer one tap per order (M117); the text stands alone for channels
        without taps. Labels name only the order and a neutral issue; each tap shows its
        order's number (owner, 2026-12-04: "Order 8" hid which order it was)."""
        numbers = ", ".join(dict.fromkeys(c.company_order_number for c in open_cases))
        text = (
            f"For your previous reply, which order did you mean? {numbers}. "
            "Please answer with the order number.\n\n"
            f"لردك السابق، أي طلب تقصد؟ {numbers}. اذكر رقم الطلب."
        )
        if self.policy.simulated:
            text = f"{BANNER}\n{text}"
        choices = ()
        if offer_choices and len(open_cases) <= MAX_ORDER_CHOICES:
            choices = tuple(
                MessageChoice(
                    choice_id=str(case.case_id),
                    title=order_label(case.company_order_number)[:24],
                    description=f"{case.company_order_number} · {ISSUE_LABEL[case.trigger]}"[:72],
                )
                for case in open_cases
            ) + (MessageChoice(choice_id=OTHER_CHOICE, title="Something else"),)
        await self.messenger.send(
            thread.thread_id,
            tuple((case.merchant_id, case.case_id) for case in open_cases),
            text,
            dedupe_key=f"which:{message.message_id}:{'taps' if choices else 'text'}",
            choices=choices,
        )

    async def run_due(self) -> int:
        """Handle every due deadline once across distinct cases in a bounded worker pool.

        Cases already active in another worker are skipped without blocking (`try_hold`) and
        remain due in SQLite for the next sweep."""
        for case in self.store.open_delay_watches():
            if not self.may_act(case.merchant_id):
                continue  # switched off (or frozen): no new check until it may act again
            with self.clock_scope(case.merchant_id):
                if is_watching(self.store, case):
                    self._schedule_timeline_check(case)
        grouped: dict[UUID, list[tuple[CaseDeadline, CoordinationCase]]] = {}
        for deadline, case in self.store.due_work(self.latest_clock()):
            with self.clock_scope(case.merchant_id):
                if deadline.due_at <= self.clock():
                    grouped.setdefault(case.case_id, []).append((deadline, case))
        if not grouped:
            return 0
        loop = asyncio.get_running_loop()
        ranked = sorted(grouped.items(), key=lambda kv: case_rank(self.store, kv[1][0][1]))
        counts = await asyncio.gather(
            *(
                loop.run_in_executor(
                    self._wake_pool,
                    tracing.carry(asyncio.run),
                    self._run_case_deadlines(cid, items),
                )
                for cid, items in ranked
            )
        )
        return sum(counts)

    async def _run_case_deadlines(
        self, case_id: UUID, items: list[tuple[CaseDeadline, CoordinationCase]]
    ) -> int:
        if items and not self.may_act(items[0][1].merchant_id):
            return 0  # switched off: the deadlines stay due until the agent is on again
        merchant = items[0][1].merchant_id if items else None
        with self.clock_scope(merchant), self.case_locks.try_hold(str(case_id)) as owned:
            if not owned:
                return 0
            self._enter_case(case_id)
            handled = 0
            try:
                for deadline, case in items:
                    current = self.store.load_case(case.merchant_id, case_id)
                    if not current.is_open:
                        continue
                    if await self._handle_deadline(deadline, current):
                        handled += 1
                return handled
            finally:
                self._exit_case(case_id)

    async def _handle_deadline(self, deadline: CaseDeadline, case: CoordinationCase) -> bool:
        # Tracing 2d: a due deadline is its own trace, linked to the step that scheduled it.
        with tracing.step(
            f"deadline:{deadline.kind}",
            layer="agent",
            link=deadline.trace_link,
            case=str(case.case_id),
            order=case.company_order_number,
            deadline=str(deadline.deadline_id),
            attempt=deadline.attempt,
            note=deadline.note,
        ) as span:
            timed = deadline.kind != DeadlineKind.WAKE or self._scheduled_wake(deadline)
            timings = self.policy.coordination_timings if timed else None
            with scheduled_contact(timings):
                try:
                    check_contact_hours(self.clock())
                    handled = await self._handle_deadline_traced(deadline, case)
                except ScheduledContactDeferred as deferred:
                    self._defer_follow_up(case, deadline, deferred, retry_fired=True)
                    handled = False
            span.set_attribute("wasel.handled", bool(handled))
            return handled

    @staticmethod
    def _scheduled_wake(marker: CaseDeadline) -> bool:
        return marker.scheduled_follow_up or marker.note in SCHEDULED_WAKE_REASONS

    def _defer_follow_up(self, case, deadline, deferred, *, retry_fired=False) -> None:
        if self.store.defer_deadline(
            case.merchant_id,
            deadline.deadline_id,
            until=deferred.opening,
            at=deferred.now,
            retry_fired=retry_fired,
        ):
            self._trace(
                case, "follow_up_deferred", deadline=deadline.kind, due=deferred.opening.isoformat()
            )

    async def _handle_deadline_traced(self, deadline: CaseDeadline, case: CoordinationCase) -> bool:
        merchant, now = case.merchant_id, self.clock()
        silence_recipient = (
            self.store.load_thread(deadline.thread_id).recipient
            if deadline.thread_id is not None and deadline.kind in SILENCE_KINDS
            else None
        )
        if silence_recipient is not None and self.holding is not None:
            with self.person_locks.hold(person_key(silence_recipient)):
                if self.holding(silence_recipient):
                    # CR3: the person has not seen our question yet; clock starts at release.
                    return False
        if not self._can_wake(case):
            return False
        if deadline.kind == DeadlineKind.WAKE:
            await self._wake(case, deadline.note or "resumed", deadline)
            return True
        # Re-read first. If the read fails the deadline stays due, and nothing goes out.
        history = await self._require_deadline_history(deadline, case, now)
        if history is None:
            return False
        check_contact_hours(self.clock())
        if silence_recipient is not None:
            with self.person_locks.hold(person_key(silence_recipient)):
                if self.holding is not None and self.holding(silence_recipient):
                    return False
                if not self.store.deadline_is_due(merchant, deadline.deadline_id, at=now):
                    return False
                if not self.store.fire_deadline(merchant, deadline.deadline_id, at=now):
                    return False
        elif not self.store.fire_deadline(merchant, deadline.deadline_id, at=now):
            return False
        self._trace(case, "deadline_fired", deadline=deadline.kind)
        changed = history.current_step.sequence > case.last_seen_step
        if deadline.kind == DeadlineKind.MANAGER_FLAG:
            self.store.flag_case(merchant, case.case_id, reason="manager_silent", at=now)
        if deadline.kind == DeadlineKind.PROPOSE_WITHOUT_ANSWER and not is_cancellation(
            self.store, case
        ):
            self.store.require_delay_report(merchant, case.case_id, "cannot_or_silent")
        if deadline.kind == DeadlineKind.DECISION_NOT_SEEN:
            # Judge any newer step first, so the notice never contradicts a step already there.
            if changed:
                await self._wake(
                    case,
                    WakeReason.ORDER_CHANGED,
                    self._wake_marker(case, WakeReason.ORDER_CHANGED),
                )
            current = self.store.load_case(merchant, case.case_id)
            if current.is_open and self._proposal_pending(current):
                # R190: a newer report already waits for the manager; the old check is moot.
                self._trace(current, "decision_check_superseded")
                return True
            if current.is_open:
                # M142: not a fixed notice; the agent follows up with the people, then reports.
                self._trace(current, "decision_follow_up")
                await self._wake(
                    current,
                    WakeReason.DECIDED_STEP_DUE,
                    self._wake_marker(current, WakeReason.DECIDED_STEP_DUE),
                )
            return True
        if changed:
            await self._wake(
                case, WakeReason.ORDER_CHANGED, self._wake_marker(case, WakeReason.ORDER_CHANGED)
            )
        elif deadline.kind == DeadlineKind.REMINDER:
            await self._remind(case, deadline)
        elif deadline.kind == DeadlineKind.PROPOSE_WITHOUT_ANSWER:
            if not self._proposal_pending(case):
                await self._wake(
                    case, WakeReason.NO_ANSWER, self._wake_marker(case, WakeReason.NO_ANSWER)
                )
        elif deadline.kind == DeadlineKind.TIMELINE_CHECK:
            if is_watching(self.store, case) and not self._followed_up(case):
                # SV37 (owner, 2026-11-17): the agreed step's check time passed with no company
                # update. Wake the agent once per agreement to follow up with the people.
                self._trace(case, "agreed_step_followup")
                await self._wake(
                    case,
                    WakeReason.AGREED_STEP_DUE,
                    self._wake_marker(case, WakeReason.AGREED_STEP_DUE),
                )
            else:
                self._schedule_timeline_check(case)
        elif deadline.kind == DeadlineKind.FOLLOW_THROUGH_SILENT:
            await self._follow_through_silent(case, deadline, history)
        return True

    async def _follow_through_silent(self, case, deadline, history) -> None:
        """No answer on whether they will apply it: tell the manager. No model call (M33)."""
        for record in self.store.case_commitments(case.merchant_id, case.case_id):
            if record.thread_id == deadline.thread_id and record.state == CommitmentState.AWAITING:
                speaker = self.store.load_thread(record.thread_id).recipient.recipient_reference
                await tell_manager_follow_through(
                    store=self.store,
                    messenger=self.messenger,
                    policy=self.policy,
                    case=case,
                    history=history,
                    record=record,
                    speaker=speaker,
                    said="has not answered whether they will apply it",
                    flag_reason="follow_through_silent",
                    key="silent",
                    clock=self.clock,
                )
                self.store.settle_commitment(
                    case.merchant_id, record, state=CommitmentState.NO_ANSWER
                )

    async def _remind(self, case, deadline) -> None:
        """One fixed reminder repeating the question, with no model call (M27)."""
        awaiting_answer = any(
            record.thread_id == deadline.thread_id and record.state == CommitmentState.AWAITING
            for record in self.store.case_commitments(case.merchant_id, case.case_id)
        )
        skipped = ("reminder:", "which:", "followthrough:")
        if not awaiting_answer:
            skipped += ("decision:",)
        # G7: a message staff resent or marked as sent counts as the one it stands for.
        confirmed = self.store.staff_confirmed(deadline.thread_id)
        asked = [
            message
            for message in self.store.case_messages(case.merchant_id, case.case_id)
            if isinstance(message, OutboundMessage)
            and message.thread_id == deadline.thread_id
            and (message.state == OutboundState.SENT or message.message_id in confirmed)
            and not confirmed.get(message.message_id, message.dedupe_key).startswith(skipped)
        ]
        if not asked:
            return
        number = case.company_order_number
        heading = f"Reminder about order {number} / تذكير بخصوص الطلب {number}"
        text = f"{heading}\n\n{asked[-1].request.text}"
        await self.messenger.send(
            deadline.thread_id,
            ((case.merchant_id, case.case_id),),
            text,
            dedupe_key=f"reminder:{deadline.deadline_id}",
        )

    def _proposal_pending(self, case) -> bool:
        return any(
            proposal.state == ProposalState.PENDING
            for proposal in self.store.case_proposals(case.merchant_id, case.case_id)
        )

    def restart_silence(self, person: MessageRecipient) -> int:
        """CR3: after held messages go out, the person's reminder and silence start now."""
        thread = self.store.find_thread(person)
        if thread is None:
            return 0
        timings = self.policy.coordination_timings
        hours = {
            DeadlineKind.REMINDER: timings.reminder_hours,
            DeadlineKind.PROPOSE_WITHOUT_ANSWER: timings.silence_hours,
            DeadlineKind.FOLLOW_THROUGH_SILENT: timings.silence_hours,
        }
        return self.store.restart_thread_deadlines(
            thread.thread_id,
            hours,
            at=self.clock(),
            adjust=lambda due: working_time(due, timings),
        )

    def _followed_up(self, case) -> bool:
        """Whether the current agreement was already followed up once (SV37).

        A quiet watch's one extension (delay triage) counts as a new check time, so its end
        still wakes the case instead of being rescheduled forever."""
        trace = self.store.case_trace(case.merchant_id, case.case_id)
        starts = ("delay_agreed", "quiet_watch_extended")
        agreed = max((i for i, e in enumerate(trace) if e.kind in starts), default=-1)
        return any(e.kind == "agreed_step_followup" for e in trace[agreed + 1 :])

    def _schedule_timeline_check(self, case) -> None:
        """After approval, look at the company timeline now and then; no model unless it moved."""
        proposals = self.store.case_proposals(case.merchant_id, case.case_id)
        if not is_watching(self.store, case) and (
            not proposals
            or proposals[-1].state
            not in (
                ProposalState.APPROVED,
                ProposalState.CHANGED,
            )
        ):
            return
        now = self.clock()
        timings = self.policy.coordination_timings
        watch = self.store.load_case(case.merchant_id, case.case_id).delay_watch
        if watch is not None and watch.check_at is not None and not self._followed_up(case):
            # M142: the first check comes soon after the latest time the agreement allows.
            due = max(watch.check_at, now)
        else:
            due = working_time(now + timedelta(hours=timings.timeline_check_hours), timings)
        self.store.schedule_deadline(
            case.merchant_id,
            CaseDeadline(
                case_id=case.case_id,
                kind=DeadlineKind.TIMELINE_CHECK,
                due_at=due,
                created_at=now,
            ),
        )

    def _wake_marker(
        self,
        case,
        reason,
        *,
        delay_minutes=0,
        attempt=0,
        replace_pending=False,
        scheduled_follow_up=None,
    ) -> CaseDeadline:
        now = self.clock()
        if scheduled_follow_up is None:
            scheduled_follow_up = is_scheduled_contact()
        marker, _ = self.store.schedule_deadline(
            case.merchant_id,
            CaseDeadline(
                case_id=case.case_id,
                kind=DeadlineKind.WAKE,
                due_at=now + timedelta(minutes=delay_minutes),
                created_at=now,
                note=reason,
                attempt=attempt,
                scheduled_follow_up=scheduled_follow_up,
            ),
            replace_pending=replace_pending,
        )
        return marker

    async def _wake(self, case, reason, marker: CaseDeadline) -> None:
        if not self._can_wake(case):
            return
        credentials = self.model_scope(case) if self.model_scope is not None else nullcontext()
        with self.clock_scope(case.merchant_id), credentials:
            await self._wake_in_scope(case, reason, marker)

    async def _wake_in_scope(self, case, reason, marker: CaseDeadline) -> None:
        # Tracing 2d: the agent's turn on a case; inside a deadline or message it is a child.
        with tracing.step(
            "case_wake",
            layer="agent",
            link=marker.trace_link,
            case=str(case.case_id),
            order=case.company_order_number,
            reason=reason,
        ):
            await self._wake_traced(case, reason, marker)

    async def _wake_traced(self, case, reason, marker: CaseDeadline) -> None:
        merchant = case.merchant_id
        with self.case_locks.hold(str(case.case_id)):
            self._enter_case(case.case_id)
            try:
                current_marker = marker
                current_reason = reason
                while True:
                    if not self.store.deadline_is_pending(merchant, current_marker.deadline_id):
                        return
                    if (current_marker.note or "").startswith(REPLY_FROM):
                        current_reason = current_marker.note
                    case = self._handling_case(self.store.load_case(merchant, case.case_id))
                    if not case.is_open:
                        self.store.cancel_deadline(
                            merchant, current_marker.deadline_id, at=self.clock()
                        )
                        return
                    before_watermark = self.store.case_watermark(merchant, case.case_id)
                    context = await self._context(merchant)
                    history = await self._history(case, context) if context else None
                    if history is None:
                        self._wait_for_company(case, current_marker)
                        return
                    if case.flag_reason == COMPANY_DOWN:
                        # M218: the record can be read again; carry on from what it now shows.
                        self.store.clear_flag(merchant, case.case_id)
                        self._trace(case, "company_back")
                    case = self._handling_case(self.store.load_case(merchant, case.case_id))
                    if (
                        current_reason in STAFF_WAKES
                        and history.current_step.sequence > case.last_seen_step
                    ):
                        # Staff actions step 1: check a new company step (such as Delivered) first,
                        # so a step that arrived during the hold or before a staff decision is not
                        # missed.
                        current_reason = WakeReason.ORDER_CHANGED
                    # The reply is already attached when the wake takes its watermark.
                    if (
                        current_reason not in LOOK_AFRESH
                        and not current_reason.startswith(REPLY_FROM)
                        and is_watching(self.store, case)
                        and history.current_step.sequence <= case.last_seen_step
                        and self.store.case_watermark(merchant, case.case_id) == before_watermark
                    ):
                        self.store.cancel_deadline(
                            merchant, current_marker.deadline_id, at=self.clock()
                        )
                        self._schedule_timeline_check(case)
                        return
                    wake = Wake(
                        case=case,
                        reason=current_reason,
                        reference=str(current_marker.deadline_id),
                        account_context=context,
                        history=history,
                    )
                    route = holder_route(history, self.policy)
                    if route.contact is None:
                        self.store.flag_case(
                            merchant,
                            case.case_id,
                            reason="no_reachable_holder",
                            at=self.clock(),
                        )
                        self._trace(case, "holder_unreachable", step_sequence=route.step_sequence)
                    elif history.current_step.holder.kind in ("branch", "virtual"):
                        thread = self.store.thread_for(route.contact, at=self.clock())
                        self.store.add_participant(
                            merchant,
                            case.case_id,
                            thread.thread_id,
                            route.role,
                            at=self.clock(),
                        )
                    timed = self._scheduled_wake(current_marker)
                    timings = self.policy.coordination_timings if timed else None
                    with scheduled_contact(timings):
                        check_contact_hours(self.clock())
                        await self._resume_unsent_proposal(wake)
                        outcome = await self.agent.run(wake)
                    current = self.store.load_case(merchant, case.case_id)
                    after_watermark = self.store.case_watermark(merchant, case.case_id)
                    if outcome.status == "failed":
                        if outcome.detail == "company_read_failed":
                            self._wait_for_company(case, current_marker)
                            return
                        if current.is_open and after_watermark != before_watermark:
                            self.store.cancel_deadline(
                                merchant, current_marker.deadline_id, at=self.clock()
                            )
                            current_reason = self._next_wake_reason(
                                before_watermark, after_watermark
                            )
                            current_marker = self._wake_marker(
                                current, current_reason, scheduled_follow_up=False
                            )
                            case = current
                            continue
                        self._retry(case, current_marker, outcome.detail or "failed")
                        return
                    # A closed case already cancelled it; a retry not yet due was overtaken.
                    self.store.cancel_deadline(
                        merchant, current_marker.deadline_id, at=self.clock()
                    )
                    effective_before = (
                        (
                            max(before_watermark[0], outcome.seen_watermark[0]),
                            before_watermark[1],
                            max(before_watermark[2], outcome.seen_watermark[2]),
                        )
                        if outcome.seen_watermark is not None
                        else before_watermark
                    )
                    if current.is_open and after_watermark != effective_before:
                        current_reason = self._next_wake_reason(effective_before, after_watermark)
                        current_marker = self._wake_marker(
                            current, current_reason, scheduled_follow_up=False
                        )
                        case = current
                        continue
                    if current.is_open and effective_before != before_watermark:
                        now = self.clock()
                        for pending in self.store.case_deadlines(merchant, case.case_id):
                            if (
                                pending.state != DeadlineState.PENDING
                                or pending.kind != DeadlineKind.WAKE
                            ):
                                continue
                            note = pending.note or ""
                            if (
                                effective_before[0] > before_watermark[0]
                                and note.startswith(REPLY_FROM)
                            ) or (
                                effective_before[2] > before_watermark[2]
                                and note == WakeReason.ORDER_CHANGED
                            ):
                                self.store.cancel_deadline(merchant, pending.deadline_id, at=now)
                    if outcome.status == "stalled":
                        self.store.flag_case(
                            merchant, case.case_id, reason="agent_stalled", at=self.clock()
                        )
                    if current.is_open:
                        self._schedule_timeline_check(current)
                    return
            except ScheduledContactDeferred as deferred:
                self._defer_follow_up(case, current_marker, deferred)
            finally:
                self._exit_case(case.case_id)

    @staticmethod
    def _next_wake_reason(before: tuple[int, int, int], after: tuple[int, int, int]) -> str:
        if after[0] > before[0]:
            return WakeReason.REPLY
        if after[2] > before[2]:
            return WakeReason.ORDER_CHANGED
        return WakeReason.TRIGGER_RECEIVED

    def _retry(self, case, marker, code) -> None:
        """Keep the work: try later, and after repeated failures ask a person to look."""
        merchant, now = case.merchant_id, self.clock()
        self._trace(case, "wake_failed", code=code, attempt=marker.attempt + 1)
        self.store.cancel_deadline(merchant, marker.deadline_id, at=now)
        if marker.attempt + 1 >= MAX_WAKE_ATTEMPTS:
            self.store.flag_case(merchant, case.case_id, reason="wake_failed", at=now)
            return
        self._wake_marker(
            case,
            marker.note or "retry",
            delay_minutes=self.policy.coordination_timings.retry_minutes,
            attempt=marker.attempt + 1,
            scheduled_follow_up=self._scheduled_wake(marker),
        )

    def _wait_for_company(self, case, marker) -> None:
        """M218: the company record cannot be read. Flag it for people and assume nothing: no
        messages, report or close. Keep trying, more slowly each time (up to an hour), until the
        record can be read again; a read failure never ends in giving up."""
        merchant, now = case.merchant_id, self.clock()
        self._trace(case, "wake_failed", code="company_read_failed", attempt=marker.attempt + 1)
        self.store.cancel_deadline(merchant, marker.deadline_id, at=now)
        self.store.flag_case(merchant, case.case_id, reason=COMPANY_DOWN, at=now)
        retry = self.policy.coordination_timings.retry_minutes
        self._wake_marker(
            case,
            marker.note or "retry",
            delay_minutes=min(retry * (marker.attempt + 1), COMPANY_DOWN_MAX_RETRY_MINUTES),
            attempt=marker.attempt + 1,
            scheduled_follow_up=self._scheduled_wake(marker),
        )

    async def _resume_unsent_proposal(self, wake: Wake) -> None:
        """A proposal saved just before a crash was never sent. Send it; never resend a claim."""
        case = wake.case
        proposals = self.store.case_proposals(case.merchant_id, case.case_id)
        if not proposals or proposals[-1].state != ProposalState.PENDING:
            return
        proposal = proposals[-1]
        branch = wake.history.delivery_branch_id or wake.history.current_step.branch_id
        contact = self.policy.branch_manager_for(branch)
        thread = self.store.find_thread(contact) if contact else None
        key = f"proposal:{proposal.proposal_id}"
        if contact is None or (thread and self.store.outbound_by_key(thread.thread_id, key)):
            return
        tools = CaseTools(
            store=self.store,
            messenger=self.messenger,
            company=self.company,
            policy=self.policy,
            wake=wake,
            clock=self.clock,
            trace=lambda kind, **data: self._trace(case, kind, **data),
        )
        tools.saved_orders = getattr(self.agent, "saved_orders", None)
        tools.saved_order_at_start = getattr(self.agent, "saved_order_at_start", False)
        await send_proposal(tools, proposal, contact)

    async def _require_deadline_history(
        self, deadline: CaseDeadline, case: CoordinationCase, now
    ) -> CompanyOrderHistory | None:
        """M218: verify the company record is readable before firing a due deadline."""
        context = await self._context(case.merchant_id)
        history = await self._history(case, context) if context else None
        if history is None:
            self.store.flag_case(case.merchant_id, case.case_id, reason=COMPANY_DOWN, at=now)
            extra = {"note": deadline.note} if deadline.note else {}
            self._trace(case, "deadline_blocked", deadline=deadline.kind, **extra)
            later = now + timedelta(minutes=self.policy.coordination_timings.retry_minutes)
            self.store.move_deadline(case.merchant_id, deadline.deadline_id, due_at=later, at=now)
            return None
        if case.flag_reason == COMPANY_DOWN:
            self.store.clear_flag(case.merchant_id, case.case_id)
            self._trace(case, "company_back")
        return history

    async def _context(self, merchant_id: str) -> AccountContext | None:
        result = await self.company.resolve_account_context(
            AccountContextRequest(
                actor_reference=self.actor_reference,
                source_channel="whatsapp",
                merchant_id=merchant_id,
            )
        )
        return result.context if result.status == "ready" else None

    async def resend_message(self, message: OutboundMessage) -> OutboundMessage | None:
        """Staff's one resend (G4). Once it arrives the case carries on as if the first send
        had worked (G7). None when the message was already resent."""
        sent = await self.messenger.resend(message)
        if sent is not None and sent.state == OutboundState.SENT:
            self.carry_on(message, sent, how="resent")
        return sent

    def mark_message_sent(self, message: OutboundMessage, *, actor: str) -> None:
        """Staff say the person has the message (G4); nothing is sent, the case carries on."""
        self.store.mark_outbound_sent(message.message_id, actor=actor, at=self.clock())
        self.carry_on(message, message, how="marked_sent", actor=actor)

    def carry_on(self, message, arrived, *, how: str, actor: str | None = None) -> None:
        """G7 (owner, 2026-11-21): start, from now and with no model call, what the first send
        would have started, as saved with its claim: the reminder and silence deadlines, a
        decision's follow-up record, and the agent's own records. The send is then no longer
        an issue, and the case's send flag clears once nothing of the case waits for staff.
        `message` may be the staff resend itself; its original's plan is used. Once each."""
        original_id = resend_of(message)
        original = self.store.load_outbound(original_id) if original_id else message
        plan = json.loads(original.follow_up) if original.follow_up else {}
        linked = self.store.message_case_ids(original.message_id)
        for case in self.store.open_cases_for_thread(original.thread_id):
            if case.case_id in linked:
                with self.case_locks.hold(str(case.case_id)):
                    self._carry_on(case, original, arrived, plan, how, actor)

    def _carry_on(self, case, original, arrived, plan, how, actor) -> None:
        merchant, now = case.merchant_id, self.clock()
        trace = self.store.case_trace(merchant, case.case_id)
        if any(
            e.kind == "send_confirmed_by_staff"
            and e.data.get("message_id") == str(original.message_id)
            for e in trace
        ):
            return
        role = CoordinationRole(plan["role"]) if plan.get("role") else None
        started = []
        if plan.get("commitment") and role is not None:
            self.store.save_commitment(
                merchant,
                DecisionCommitment(
                    proposal_id=UUID(plan["commitment"]),
                    case_id=case.case_id,
                    thread_id=original.thread_id,
                    role=role,
                    decision_message_id=arrived.message_id,
                    asked_at=now,
                ),
            )
            started.append("decision_follow_up")
        asked = sum(e.kind == "open_asked" for e in trace)
        for record in plan.get("records", ()):
            data = {"thread_id": str(original.thread_id), **record["data"]}
            if record["kind"] == "open_asked":
                asked += 1
                data = {"id": f"Q{asked}", **data}
            elif record["kind"] == "open_confirmation_sent":
                data["message_id"] = str(arrived.message_id)
            self._trace(case, record["kind"], **data)
            started.append(record["kind"])
        if plan.get("silence") and role is not None:
            schedule_silence(
                self.store,
                self.policy,
                merchant,
                case.case_id,
                role,
                original.thread_id,
                now,
                restart=True,
            )
            started.append("reminder")
        self._trace(
            case,
            "send_confirmed_by_staff",
            message_id=str(original.message_id),
            arrived=str(arrived.message_id),
            how=how,
            actor=actor,
            started=started,
        )
        flag = self.store.load_case(merchant, case.case_id).flag_reason
        if flag in SEND_FLAGS and not any(
            case.case_id in {c.case_id for c in item.cases} for item in self.store.unsent_outbound()
        ):
            self.store.clear_flag(merchant, case.case_id)

    async def company_history(self, case) -> CompanyOrderHistory | None:
        """The order's company record now, as a wake reads it; None when it cannot be read."""
        context = await self._context(case.merchant_id)
        return await self._history(case, context) if context else None

    async def _history(self, case, context) -> CompanyOrderHistory | None:
        request = CompanyOrderReadRequest(
            company_order_number=case.company_order_number, account_context=context
        )
        result = await self.company.read_order_history(request)
        if result.status != LogisticsReadStatus.FOUND or not result.matches_request(request):
            return None
        return result.history

    def _trace(self, case, kind, **data) -> None:
        self.store.trace(case, kind, self.clock(), **data)
