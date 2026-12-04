"""The single WASEL service (SV1, parts P1-P3 of the workspace build plan).

One object builds and owns what a running system needs: the application database, the
front door with message bursts, the order chat per trusted sender, the background order
worker with the result path, and the timers. Simulator mode only: the company is the
synthetic simulator and messages go to the supplied messaging adapter (recorded by default).

Pickup joins when the host supplies a pickup conversation (its model), and the coordination
agent when the host supplies a coordinator (its models). Coordination is connected without
changing its behaviour (owner decision F1): its messages pass through the merchant outbox,
the front door hands it replies, and a driver thread polls company events and deadlines.
The operations view (P7) reads this object and acts through it (`wasel_runtime.operations`).
Its per-person locks hold only within one process, so run one service per database.
SV38: every handled message or burst is timed into `turns.sqlite3` beside the usage records.
"""

import asyncio
import logging
import os
import sqlite3
import threading
import time
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.checking import OrderChecker, OrderReviewer
from wasel_core.concurrency import LEVEL_PERSON, KeyedLocks
from wasel_core.conversation.front_door import FrontDoor, Incoming, Routed, TurnTiming
from wasel_core.conversation.outbox import MerchantOutbox
from wasel_core.conversation.topics import TopicKind, person_key
from wasel_core.coordination.entry import CoordinationFrontEntry
from wasel_core.domain.accounts import AccountContextRequest
from wasel_core.domain.case_storage import OrderCaseKey
from wasel_core.domain.order_review import ReviewKey
from wasel_core.memory.cases import SQLiteCaseStorage
from wasel_core.memory.change_requests import record_change_request
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.memory.database import SQLiteDatabase, enable_wal_mode
from wasel_core.memory.errors import MemoryNotFound
from wasel_core.memory.order_reviews import SQLiteOrderReviews
from wasel_core.memory.pickups import SQLitePickupRequests
from wasel_core.memory.reconciliations import SQLiteReconciliations
from wasel_core.memory.submissions import SQLiteSubmissions
from wasel_core.memory.topics import SQLiteTopicMemory
from wasel_core.pickup.coordinator import PickupCoordinator
from wasel_core.reconciliation import OrderReconciler
from wasel_core.submission import OrderSubmitter
from wasel_runtime import case_actions, controls, grader_keys
from wasel_runtime.change_jobs import ChangeJobs
from wasel_runtime.change_task import ChangeHost, ChangeTask
from wasel_runtime.confirmed_orders import ConfirmedOrders
from wasel_runtime.front_door import FrontDoorRuntime
from wasel_runtime.order_host import OrderHost, UnresolvedGeography
from wasel_runtime.order_task import OrderTask
from wasel_runtime.pickup_task import PickupTask
from wasel_runtime.settings import FilePolicy, RuntimeSettings
from wasel_runtime.simulator.submission import PreparedSimulatorCreation

log = logging.getLogger("wasel.service")

UNKNOWN_SENDER = (
    "Sorry, this number is not registered for this service.\n\n"
    "عذراً، هذا الرقم غير مسجّل في هذه الخدمة."
)
NOTHING_OPEN = "There is nothing open for you right now.\n\nلا يوجد شيء مفتوح لك حالياً."
ACCOUNT_UNAVAILABLE = (
    "Sorry, we cannot open your account right now. Please try again later.\n\n"
    "عذراً، لا يمكننا فتح حسابك الآن. يرجى المحاولة لاحقاً."
)


class NoCoordination:
    """Until the coordination agent joins the service (P6): no cases, nothing owned."""

    def has_open_cases(self, person):
        return False

    def owns_message(self, person, provider_reference):
        return False

    def restart_silence(self, person):
        return 0

    async def receive(self, person, text, *, dedupe_key, reply_to, choice):
        return "no_coordination"


class TurnTimings:
    """SV38: one row per handled message or burst, in its own file beside the model-usage
    records (diagnostics, not business records). `real_started_at` is real UTC time, so a
    turn can be matched with its model calls; `started_at` is the service clock (the
    simulator's clock may be moved in tests). A failed write is counted, never raised: timing
    must not stop a turn."""

    def __init__(self, path: Path, *, timeout_seconds: float = 5.0):
        self.path = path
        self.timeout_seconds = timeout_seconds
        self.failures = 0
        self.lock_wait_failures = 0
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, timeout=self.timeout_seconds)
        try:
            with db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS turns(id INTEGER PRIMARY KEY, person TEXT, "
                    "messages INTEGER, outcome TEXT, started_at TEXT, real_started_at TEXT, "
                    "waited_seconds REAL, since_first_seconds REAL, handled_seconds REAL)"
                )
        finally:
            db.close()
        enable_wal_mode(path, timeout_seconds=self.timeout_seconds)

    def __call__(self, turn: TurnTiming) -> None:
        real = datetime.now(UTC) - timedelta(seconds=turn.handled_seconds)
        db = None
        try:
            db = sqlite3.connect(self.path, timeout=self.timeout_seconds)
            with db:
                db.execute(
                    "INSERT INTO turns(person,messages,outcome,started_at,real_started_at,"
                    "waited_seconds,since_first_seconds,handled_seconds) VALUES (?,?,?,?,?,?,?,?)",
                    (
                        turn.person,
                        turn.messages,
                        turn.outcome,
                        turn.started_at.isoformat(),
                        real.isoformat(),
                        turn.waited_seconds,
                        turn.since_first_seconds,
                        turn.handled_seconds,
                    ),
                )
        except sqlite3.Error as error:
            code = getattr(error, "sqlite_errorcode", 0) & 0xFF
            with self._lock:
                self.failures += 1
                if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    self.lock_wait_failures += 1
        finally:
            if db is not None:
                db.close()


class Service:
    def __init__(
        self,
        settings: RuntimeSettings,
        *,
        endpoint,
        company=None,
        messaging=None,
        geography=None,
        pickup_conversation=None,
        coordinator=None,
        clock=None,
        company_connection=None,
    ):
        settings.require_simulator()
        self.settings = settings
        # Release plan R1: the one version identity, shared with traces, test runs and releases.
        from wasel_runtime import version

        self.version = version.fingerprint(settings)
        # Tracing 2d: recording starts with the service, before any work can arrive.
        self.tracing = None
        self.monitoring = None
        if settings.service.tracing:
            from wasel_runtime.tracing import configure, langfuse_exporter, version_stamp

            self.tracing = configure(
                settings.span_store,
                record_content=settings.service.tracing_content,
                stamp=version_stamp(settings),
                export=langfuse_exporter() if settings.service.tracing_langfuse else None,
            )
        if company is None:
            from wasel_runtime.simulator.company import SimulatedCompany

            company = SimulatedCompany(settings)
        self.company, self.endpoint = company, endpoint
        self.grader_keys = None
        self.playground_clocks = None
        self.model_readiness = None
        self._geography = geography
        self.frinzo = None  # FZ1: set by `serve` when messages go through Frinzo
        # One clock for everything. The simulator's clock is real time plus its test offset,
        # so company records and our deadlines agree.
        simulated = getattr(getattr(company, "state", None), "now", None)
        self.clock = clock or simulated or (lambda: datetime.now(UTC))
        self.messaging = messaging or RecordingMessagingAdapter()
        # B2: one application database for topics, orders and jobs; created by `db-init`.
        self.database = SQLiteDatabase(
            settings.application_database, dataset="synthetic", timeout_seconds=5.0, wal=True
        )
        if getattr(getattr(company, "state", None), "path", None) is not None:
            enable_wal_mode(company.state.path, timeout_seconds=5.0)
        self.memory = SQLiteTopicMemory(self.database)
        self.person_locks = KeyedLocks(level=LEVEL_PERSON, name="person")
        options = settings.service
        self.turn_timings = TurnTimings(settings.turn_timings)
        # SV3: `pickup_conversation(coordinator)` returns a new conversation on the host's
        # model. Without it the menu choice gets a fixed "not available" reply.
        self.pickups = PickupCoordinator(
            company,
            SQLitePickupRequests(self.database),
            self.messaging,
            FilePolicy(settings).get_policy(),
            clock=self.intake_clock,
        )
        pickup = PickupTask(
            (lambda: pickup_conversation(self.pickups)) if pickup_conversation else (lambda: None),
            self._account_context,
            self.memory,
        )

        # Order changes step 4: confirmed changes are sent by the background worker.
        # Step 5 (AM8): what WASEL cannot do goes to the operations page's Change requests.
        def to_staff(**request):
            return record_change_request(self.database, **request)

        self.change_jobs = ChangeJobs(
            settings.application_database,
            company,
            staff=to_staff,
            lookup_wait_seconds=options.lookup_wait_seconds,
            clock=self.clock,
        )
        handlers = {
            TopicKind.ORDER: OrderTask(self._order_host, self.memory),
            TopicKind.PICKUP: pickup,
            TopicKind.CHANGE: ChangeTask(
                company,
                self._account_context,
                self.memory,
                host_for=self._change_host,
                jobs=self.change_jobs,
                staff=to_staff,
                sending=self._orders_being_sent,
                order_number=self._created_order_number,
                clock=self.intake_clock,
            ),
        }
        # SV4: `coordinator(store, messaging, company, policy, clock)` returns the case
        # coordinator on the host's models. Its messages go through the merchant outbox.
        self.coordinator = self.entry = self.outbox = None
        self.company_connection = self.connection_health = None
        self._events_due = 0.0
        self._events_lock = threading.Lock()
        if coordinator is not None:
            self.outbox = MerchantOutbox(
                self.messaging,
                self.memory,
                self.clock,
                count_cases=lambda person: self.entry.count_open_cases(person),
                person_locks=self.person_locks,
            )
            # SV53: with a company connection, coordination reads the company through it
            # (accounts still come from `company`); otherwise from the simulator, as before.
            self.company_connection = company_connection or self._connect(company)
            self.coordinator = coordinator(
                SQLiteCoordinationStore(self.database),
                self.outbox,
                self.company_connection or company,
                FilePolicy(settings).get_policy(),
                self.clock,
            )
            if hasattr(self.coordinator, "may_act"):  # release plan R2: the page's switches
                self.coordinator.may_act = lambda merchant: controls.agent_allowed(self, merchant)
            if hasattr(self.coordinator, "case_held"):  # staff actions plan S2: take over
                self.coordinator.case_held = lambda case_id: (
                    case_actions.held(self, case_id) is not None
                )
            agent = getattr(self.coordinator, "agent", None)
            if hasattr(agent, "version"):  # EV17: each wake records the version that ran it
                agent.version = self.version["fingerprint"]
            if hasattr(self.coordinator, "configure_concurrency"):
                self.coordinator.configure_concurrency(
                    person_locks=self.person_locks,
                    max_workers=options.max_coordination_workers,
                )
            self.entry = CoordinationFrontEntry(self.coordinator, submit_wakes=self._submit_replies)
            if self.company_connection is not None:
                from wasel_runtime.company_api.health import ConnectionHealth

                self.connection_health = ConnectionHealth(
                    self.database,
                    self.messaging,
                    settings.operations_recipients,
                    alert_after_minutes=self._connection_settings().alert_after_minutes,
                )
        self.door = FrontDoor(
            self.memory,
            self.messaging,
            handlers,
            self.entry or NoCoordination(),
            self.clock,
            outbox=self.outbox,
            bursts=options.bursts,
            admit=self._admit,
            takeover=options.takeover,
            retries=options.retries,  # K3: failed turns are tried again by themselves
            record_turn=self.turn_timings,
            person_locks=self.person_locks,
        )
        pickup.newer = self.door.newer
        self.runtime = FrontDoorRuntime(self.door, max_turn_workers=options.max_turn_workers)
        self.change_jobs.results = self.runtime
        self.jobs = ConfirmedOrders(
            settings.application_database,
            OrderReviewer(
                SQLiteOrderReviews(self.database),
                RecordingMessagingAdapter(clock=self.intake_clock),
                clock=self.intake_clock,
            ),
            SwitchedChecker(
                OrderChecker(UnresolvedGeography(), company),
                OrderChecker(geography, company) if geography is not None else None,
                self.geography_on,
            ),
            OrderSubmitter(
                SQLiteSubmissions(self.database),
                PreparedSimulatorCreation(company),
                clock=self.intake_clock,
            ),
            results=self.runtime,
            reconcile=self._reconcile,
            lookup_wait_seconds=options.lookup_wait_seconds,
            # SV8: a real resolver checks against its own company reference snapshot.
            geography_context=self._geography_context(geography),
            clock=self.clock,
            wal=True,
        )
        self.worker_error: Exception | None = None
        self.insights_error: Exception | None = None
        self.coordination_error: Exception | None = None
        self._reply_wake_error: Exception | None = None
        self._error_lock = threading.Lock()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._coordination: threading.Thread | None = None

    # TM3 (owner, 2026-11-18): real geography costs money per order, so it has an on/off
    # switch on the operations page, off by default. The latest recorded switch action
    # decides; it is read when each confirmed order is checked, so a change applies to
    # orders checked after it. Off: orders go on without area or route (staff route them).

    @property
    def geography_configured(self) -> bool:
        return self._geography is not None

    def geography_on(self) -> bool:
        if self._geography is None:
            return False
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT action FROM operations_actions WHERE action IN "
                "('geography_on','geography_off') AND result='done' ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
        return row is not None and row["action"] == "geography_on"

    def _geography_context(self, geography):
        snapshot_for = getattr(getattr(geography, "reference", None), "snapshot_for", None)
        if snapshot_for is None:
            return None
        return lambda order: snapshot_for(order) if self.geography_on() else None

    # Accounts: the sender's channel reference is looked up with the company every time.

    async def _account(self, person):
        return await self.company.resolve_account_context(
            AccountContextRequest(
                actor_reference=person.recipient_reference, source_channel=person.channel
            )
        )

    async def _account_context(self, person):
        return (await self._account(person)).context

    async def _admit(self, person):
        result = await self._account(person)
        if result.context is not None:
            if self.grader_keys and not self.grader_keys.allow_merchant(result.context.merchant_id):
                return UNKNOWN_SENDER
            return None
        if self.entry is not None and self.coordinator.store.find_thread(person) is not None:
            # F2: someone coordination has written to (a driver, branch staff, a manager).
            return None if self.entry.has_open_cases(person) else NOTHING_OPEN
        unknown = result.status in ("unrecognized_sender", "access_denied")
        return UNKNOWN_SENDER if unknown else ACCOUNT_UNAVAILABLE

    async def _order_host(self, topic):
        result = await self._account(topic.person)
        if result.context is None:
            raise ValueError("The sender's account is not available.")
        return OrderHost(
            result.context,
            topic.person,
            endpoint=self.endpoint,
            database=self.database,
            company=self.company,
            enqueue=self._enqueue_order,
            review=self.settings.service.semantic_review,
            clock=self.intake_clock,
        )

    def configure_grader_keys(self, keys, readiness) -> None:
        self.grader_keys, self.model_readiness = keys, readiness
        from wasel_runtime.playground import shops

        clocks = self.company.state
        self.playground_clocks = clocks
        keys.clock_scope = clocks.shop_clock
        self.door.queue_clock = lambda: datetime.now(UTC)
        self.runtime.draft_clocks = clocks
        self.runtime.draft_shops = {shop.owner: shop.merchant_id for shop in shops(self)}
        self.jobs.clock_scope = clocks.shop_clock
        self.change_jobs.clock_scope = clocks.shop_clock
        self.door.turn_scope = keys.turn
        self.door.turn_partition = grader_keys.event_scope
        if self.coordinator is not None:
            self.coordinator.allow_reply_case = keys.allow_case
            self.coordinator.reply_scoped = keys.scoped
            self.coordinator.model_scope = keys.case_scope
            self.coordinator.clock_scope = clocks.shop_clock
            self.coordinator.latest_clock = clocks.latest_clock

    def shop_clock(self, merchant: str | None):
        return (
            self.playground_clocks.shop_clock(merchant) if self.playground_clocks else nullcontext()
        )

    def intake_clock(self):
        if self.playground_clocks is not None and self.playground_clocks.current_shop:
            return self.clock()
        return datetime.now(UTC)

    def _enqueue_order(self, key, language="en"):
        if self.grader_keys is not None:
            self.grader_keys.bind_draft(key.merchant_id, str(key.draft_id))
        self.jobs.enqueue(key, language)

    def _change_host(self, account, person, *, current, holder):
        """Order changes step 3: the order chat on a copy of the current order."""
        return ChangeHost(
            account,
            person,
            current=current,
            holder=holder,
            endpoint=self.endpoint,
            database=self.database,
            company=self.company,
            review=self.settings.service.semantic_review,
            clock=self.intake_clock,
        )

    def _orders_being_sent(self, account, person) -> list[dict]:
        """AM18: her confirmed new orders without a known company result, from WASEL's own
        saved summary. Only the current merchant's reviews are read."""
        reviews, found = SQLiteOrderReviews(self.database), []
        for reference in self.memory.orders_being_sent(person):
            key = ReviewKey(merchant_id=account.merchant_id, draft_id=UUID(reference))
            try:
                order = reviews.load(key).request.order
            except MemoryNotFound:
                continue  # another merchant's order, after an account change
            price = format(order.order_price, "f")
            found.append(
                {
                    "reference": reference,
                    "name": order.customer_name,
                    "address": order.original_address,
                    "price": " ".join(p for p in (order.currency, price) if p),
                }
            )
        return found

    async def _created_order_number(self, account, reference: str) -> str | None:
        """AM18: the company number saved on the case file of a created order (by the send
        or the later lookup), within the current merchant only."""
        found = await SQLiteCaseStorage(self.database).load_case(
            OrderCaseKey(draft_id=UUID(reference), merchant_id=account.merchant_id)
        )
        return found.stored.case.company_order_number if found.status == "found" else None

    async def _reconcile(self, key):
        """The single saved lookup after an unknown creation result (OL1, C1)."""
        review = SQLiteOrderReviews(self.database).load(key)
        return await OrderReconciler(
            SQLiteReconciliations(self.database),
            self.company,
            self.company,
            clock=self.intake_clock,
        ).reconcile(
            key,
            AccountContextRequest(
                actor_reference=review.recipient.recipient_reference,
                source_channel=review.recipient.channel,
                merchant_id=key.merchant_id,
            ),
        )

    def receive(self, event: Incoming) -> Routed:
        return self.runtime.receive(event)

    def work_once(self) -> None:
        """One pass of the background order worker, then confirmed order changes."""
        asyncio.run(self.jobs.run_pending())
        asyncio.run(self.change_jobs.run_pending())

    def _connection_settings(self):
        from wasel_runtime.settings import CompanyConnectionSettings

        return self.settings.service.company_connection or CompanyConnectionSettings(
            base_url="http://injected.invalid"
        )

    def _connect(self, accounts):
        """SV53: the configured contract connection, or None for the simulator."""
        options = self.settings.service.company_connection
        if options is None:
            return None
        token = os.environ.get(options.token_variable)
        if not token:
            raise ValueError(f"missing_credentials: {options.token_variable} required")
        from wasel_runtime.company_api.client import ContractCompany

        return ContractCompany(options.base_url, token, accounts, clock=self.clock)

    def coordinate_once(self) -> None:
        """One pass of coordination's own work: new company events for each watched
        merchant, then due deadlines across distinct cases without holding a global turn
        lock. With a company connection (SV53) updates are read from the saved position
        every `events_seconds` (CC4) and the outcome feeds the outage alert (CC5)."""
        if self.coordinator is None:
            return
        merchants = self.settings.service.coordination_merchants

        async def work():
            wakes: list = []
            polls = []
            with self._events_lock:
                due = self.company_connection is not None and time.monotonic() >= self._events_due
            for merchant in merchants:
                with self.shop_clock(merchant):
                    if self.company_connection is None:
                        await self.coordinator.poll_rejections(
                            merchant, run_wakes=False, wake_sink=wakes
                        )
                        await self.coordinator.poll_delays(
                            merchant, run_wakes=False, wake_sink=wakes
                        )
                    elif due:
                        polls.append(
                            await self.coordinator.poll_events(
                                merchant,
                                catch_up_hours=self._connection_settings().catch_up_hours,
                                run_wakes=False,
                                wake_sink=wakes,
                            )
                        )
                    await self.coordinator.check_clocks(merchant, run_wakes=False, wake_sink=wakes)
            if due:
                with self._events_lock:
                    self._events_due = time.monotonic() + self._connection_settings().events_seconds
                if polls:
                    from wasel_runtime.company_api.health import working

                    failing = next((p for p in polls if not working(p)), polls[0])
                    await self.connection_health.record(failing, self.clock())
            if wakes:
                await self.coordinator.run_wakes(tuple(wakes))
            await self.coordinator.run_due()

        asyncio.run(work())
        with self._error_lock:
            if (
                self._reply_wake_error is not None
                and self.coordination_error is self._reply_wake_error
            ):
                self._reply_wake_error = None
                self.coordination_error = None

    def _coordinate(self) -> None:
        # Like the other timers: a failure is kept and this thread stops.
        while not self._stop.wait(self.settings.service.coordination_seconds):
            try:
                self.coordinate_once()
            except Exception as error:
                with self._error_lock:
                    self.coordination_error = error
                log.exception("coordination driver stopped (%s)", type(error).__name__)
                return

    def _submit_replies(self, wakes: tuple) -> bool:
        """A running service dispatches saved reply wakes without waiting in the turn pool."""
        coordination = self._coordination
        if coordination is None or not coordination.is_alive():
            return False  # A manually stepped service waits for the wake outside the turn pool.
        for future in self.coordinator.submit_wakes(wakes):
            future.add_done_callback(self._reply_wake_done)
        return True

    def _reply_wake_done(self, future) -> None:
        try:
            future.result()
        except Exception as error:
            with self._error_lock:
                self._reply_wake_error = error
                self.coordination_error = error
            log.exception("coordination reply wake failed (%s)", type(error).__name__)
        else:
            with self._error_lock:
                if (
                    self._reply_wake_error is not None
                    and self.coordination_error is self._reply_wake_error
                ):
                    self._reply_wake_error = None
                    self.coordination_error = None

    def start(self) -> None:
        """Start the draft and burst timers, the background order worker and, when a
        coordinator is present, its driver."""
        if self.coordinator is not None and not (
            self._coordination and self._coordination.is_alive()
        ):
            self._stop.clear()
            with self._error_lock:
                self._reply_wake_error = None
                self.coordination_error = None
            self._coordination = threading.Thread(
                target=self._coordinate, daemon=True, name="wasel-coordination"
            )
            self._coordination.start()
        self.runtime.start_timer()
        if self.monitoring is None:  # monitoring plan: numbers to Grafana when its keys are set
            from wasel_runtime import monitoring

            self.monitoring = monitoring.for_service(self)
        if self._worker is None or not self._worker.is_alive():
            self._stop.clear()
            self.worker_error = None
            self._worker = threading.Thread(
                target=self._work, daemon=True, name="wasel-order-worker"
            )
            self._worker.start()
        log.info("service threads started (coordination=%s)", self.coordinator is not None)

    def _work(self) -> None:
        # A job's own failure stops that job (phase "blocked"); only a storage failure
        # reaches here. It is kept and the worker stops, like the timers.
        while not self._stop.wait(self.settings.service.worker_seconds):
            try:
                self.work_once()
            except Exception as error:
                self.worker_error = error
                log.exception("order worker stopped (%s)", type(error).__name__)
                return
            self.weekly_once()

    def weekly_once(self) -> str | None:
        """Make last week's weakness report once Monday 08:00 Beirut has passed (owner,
        2026-11-22). A failure is kept and logged; it never stops the order worker."""
        from wasel_runtime import insights

        try:
            made = insights.make_due_report(self)
        except Exception as error:
            self.insights_error = error
            log.exception("weekly report not made (%s)", type(error).__name__)
            return None
        self.insights_error = None
        return made

    def stop(self) -> None:
        self._stop.set()
        for thread in (self._worker, self._coordination):
            if thread is not None:
                thread.join()
        self._worker = None
        self._coordination = None
        self.runtime.close()
        if self.coordinator is not None and hasattr(self.coordinator, "close"):
            self.coordinator.close()
        if self.monitoring is not None:
            self.monitoring.stop()
            self.monitoring = None
        if self.tracing is not None:
            self.tracing.flush()
        log.info("service threads stopped")

    def lock_wait_failures(self) -> int:
        budget = getattr(self.endpoint, "budget", None)
        budget_ledger = getattr(budget, "ledger", None)
        coord_allowance = getattr(getattr(self.coordinator, "agent", None), "allowance", None)
        sim_state = getattr(self.company, "state", None)
        return sum(
            getattr(source, "lock_wait_failures", 0)
            for source in (
                self.database,
                self.jobs,
                sim_state,
                budget,
                budget_ledger,
                coord_allowance,
                self.turn_timings,
            )
            if source is not None
        )

    def unsent_coordination(self) -> list:
        """Coordination messages that may not have arrived and wait for staff. A claim whose
        person lock is held may be going out right now, so it is left out until it is free;
        a claim with its lock free is one whose send was cut off."""
        if self.coordinator is None:
            return []
        waiting = []
        for item in self.coordinator.store.unsent_outbound():
            if item.message.state == "claimed":
                person = person_key(item.message.request.recipient)
                with self.person_locks.try_hold(person) as free:
                    if not free:
                        continue
            waiting.append(item)
        return waiting

    def health(self) -> dict:
        options = self.settings.service
        with self._error_lock:
            coordination_error = self.coordination_error
        return {
            "openrouter": self.model_readiness.status() if self.model_readiness else None,
            "worker_running": bool(self._worker and self._worker.is_alive()),
            "worker_error": type(self.worker_error).__name__ if self.worker_error else None,
            "draft_timer_running": self.runtime.draft_timer_running,
            "burst_timer_running": self.runtime.burst_timer_running,
            "timer_error": type(self.runtime.timer_error).__name__
            if self.runtime.timer_error
            else None,
            "coordination_running": bool(self._coordination and self._coordination.is_alive()),
            "coordination_error": type(coordination_error).__name__ if coordination_error else None,
            "burst_errors": self.door.burst_error_count(),
            "turn_timing_failures": self.turn_timings.failures,
            "active_turn_workers": self.runtime.active_turn_workers,
            "max_turn_workers": options.max_turn_workers,
            "pending_burst_people": len(self.memory.pending_people()),
            "active_coordination_workers": (
                self.coordinator.active_workers if self.coordinator is not None else 0
            ),
            "max_coordination_workers": (
                options.max_coordination_workers if self.coordinator is not None else 0
            ),
            "pending_coordination_wakes": (
                self.coordinator.store.pending_wake_count() if self.coordinator is not None else 0
            ),
            "lock_wait_failures": self.lock_wait_failures(),
            "company_connection": self.connection_health.state()
            if self.connection_health
            else None,
            "held_by_staff": len(self.memory.staff_holds()),
            # Counted only: staff resolve each one on the operations page.
            "unsent_coordination_messages": len(self.unsent_coordination()),
            "jobs": {
                phase: sum(job["phase"] == phase for job in self.jobs.jobs())
                for phase in sorted({job["phase"] for job in self.jobs.jobs()})
            },
            # Tracing 2g: steps that could not be recorded (a failed write or a full queue).
            # Work goes on regardless, so this never makes the service unhealthy by itself.
            "tracing": {
                "on": self.tracing is not None,
                "recording_failures": self.tracing.recording_failures if self.tracing else 0,
                "langfuse": bool(self.tracing and self.tracing.sender),
                "langfuse_failures": self.tracing.export_failures if self.tracing else 0,
            },
            # Monitoring plan: numbers sent to Grafana; never makes the service unhealthy.
            "monitoring": {
                "grafana": self.monitoring is not None,
                "alerts_on": controls.alerts_on(self),
                "send_failures": self.monitoring.send_failures if self.monitoring else 0,
            },
        }


class SwitchedChecker:
    """TM3: the real geography checker while the switch is on, otherwise the unrouted one."""

    def __init__(self, unrouted, routed, is_on):
        self.unrouted, self.routed, self.is_on = unrouted, routed, is_on

    async def check_order(self, request):
        checker = self.routed if self.routed is not None and self.is_on() else self.unrouted
        return await checker.check_order(request)
