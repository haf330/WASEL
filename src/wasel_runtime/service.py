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
The turn lock is per process, so run one service per database.
"""

import asyncio
import threading
from datetime import UTC, datetime

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.checking import OrderChecker, OrderReviewer
from wasel_core.conversation.front_door import FrontDoor, Incoming, Routed
from wasel_core.conversation.outbox import MerchantOutbox
from wasel_core.conversation.topics import TopicKind
from wasel_core.coordination.entry import CoordinationFrontEntry
from wasel_core.domain.accounts import AccountContextRequest
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.order_reviews import SQLiteOrderReviews
from wasel_core.memory.pickups import SQLitePickupRequests
from wasel_core.memory.reconciliations import SQLiteReconciliations
from wasel_core.memory.submissions import SQLiteSubmissions
from wasel_core.memory.topics import SQLiteTopicMemory
from wasel_core.pickup.coordinator import PickupCoordinator
from wasel_core.reconciliation import OrderReconciler
from wasel_core.submission import OrderSubmitter
from wasel_runtime.confirmed_orders import ConfirmedOrders
from wasel_runtime.front_door import FrontDoorRuntime
from wasel_runtime.order_host import OrderHost, UnresolvedGeography
from wasel_runtime.order_task import OrderTask
from wasel_runtime.pickup_task import PickupTask
from wasel_runtime.settings import FilePolicy, RuntimeSettings
from wasel_runtime.simulator.submission import PreparedSimulatorCreation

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
    ):
        settings.require_simulator()
        self.settings = settings
        if company is None:
            from wasel_runtime.simulator.company import SimulatedCompany

            company = SimulatedCompany(settings)
        self.company, self.endpoint = company, endpoint
        # One clock for everything. The simulator's clock is real time plus its test offset,
        # so company records and our deadlines agree.
        simulated = getattr(getattr(company, "state", None), "now", None)
        self.clock = clock or simulated or (lambda: datetime.now(UTC))
        self.messaging = messaging or RecordingMessagingAdapter()
        # B2: one application database for topics, orders and jobs; created by `db-init`.
        self.database = SQLiteDatabase(settings.application_database, dataset="synthetic")
        self.memory = SQLiteTopicMemory(self.database)
        options = settings.service
        # SV3: `pickup_conversation(coordinator)` returns a new conversation on the host's
        # model. Without it the menu choice gets a fixed "not available" reply.
        self.pickups = PickupCoordinator(
            company,
            SQLitePickupRequests(self.database),
            self.messaging,
            FilePolicy(settings).get_policy(),
        )
        pickup = PickupTask(
            (lambda: pickup_conversation(self.pickups)) if pickup_conversation else (lambda: None),
            self._account_context,
            self.memory,
        )
        handlers = {
            TopicKind.ORDER: OrderTask(self._order_host, self.memory),
            TopicKind.PICKUP: pickup,
        }
        # SV4: `coordinator(store, messaging, company, policy, clock)` returns the case
        # coordinator on the host's models. Its messages go through the merchant outbox.
        self.coordinator = self.entry = self.outbox = None
        if coordinator is not None:
            self.outbox = MerchantOutbox(
                self.messaging,
                self.memory,
                self.clock,
                count_cases=lambda person: self.entry.count_open_cases(person),
            )
            self.coordinator = coordinator(
                SQLiteCoordinationStore(self.database),
                self.outbox,
                company,
                FilePolicy(settings).get_policy(),
                self.clock,
            )
            self.entry = CoordinationFrontEntry(self.coordinator)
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
        )
        pickup.newer = self.door.newer
        self.runtime = FrontDoorRuntime(self.door)
        self.jobs = ConfirmedOrders(
            settings.application_database,
            OrderReviewer(SQLiteOrderReviews(self.database), RecordingMessagingAdapter()),
            OrderChecker(geography or UnresolvedGeography(), company),
            OrderSubmitter(SQLiteSubmissions(self.database), PreparedSimulatorCreation(company)),
            results=self.runtime,
            reconcile=self._reconcile,
            lookup_wait_seconds=options.lookup_wait_seconds,
            # SV8: a real resolver checks against its own company reference snapshot.
            geography_context=getattr(getattr(geography, "reference", None), "snapshot_for", None),
            clock=self.clock,
        )
        self.worker_error: Exception | None = None
        self.coordination_error: Exception | None = None
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._coordination: threading.Thread | None = None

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
            enqueue=self.jobs.enqueue,
            review=self.settings.service.semantic_review,
        )

    async def _reconcile(self, key):
        """The single saved lookup after an unknown creation result (OL1, C1)."""
        review = SQLiteOrderReviews(self.database).load(key)
        return await OrderReconciler(
            SQLiteReconciliations(self.database), self.company, self.company
        ).reconcile(
            key,
            AccountContextRequest(
                actor_reference=review.recipient.recipient_reference,
                source_channel=review.recipient.channel,
                merchant_id=key.merchant_id,
            ),
        )

    # Entry points.

    def receive(self, event: Incoming) -> Routed:
        return self.runtime.receive(event)

    def work_once(self) -> None:
        """One pass of the background order worker."""
        asyncio.run(self.jobs.run_pending())

    def coordinate_once(self) -> None:
        """One pass of coordination's own work: new company events for each watched
        merchant, then due deadlines. Serialized with merchant turns."""
        if self.coordinator is None:
            return

        async def work():
            for merchant in self.settings.service.coordination_merchants:
                await self.coordinator.poll_rejections(merchant)
                await self.coordinator.poll_delays(merchant)
                await self.coordinator.check_clocks(merchant)
            await self.coordinator.run_due()

        with self.runtime.lock:
            asyncio.run(work())

    def _coordinate(self) -> None:
        # Like the other timers: a failure is kept and this thread stops.
        while not self._stop.wait(self.settings.service.coordination_seconds):
            try:
                self.coordinate_once()
            except Exception as error:
                self.coordination_error = error
                return

    def start(self) -> None:
        """Start the draft and burst timers, the background order worker and, when a
        coordinator is present, its driver."""
        self.runtime.start_timer()
        if self.coordinator is not None and not (
            self._coordination and self._coordination.is_alive()
        ):
            self._stop.clear()
            self.coordination_error = None
            self._coordination = threading.Thread(
                target=self._coordinate, daemon=True, name="wasel-coordination"
            )
            self._coordination.start()
        if self._worker is None or not self._worker.is_alive():
            self._stop.clear()
            self.worker_error = None
            self._worker = threading.Thread(
                target=self._work, daemon=True, name="wasel-order-worker"
            )
            self._worker.start()

    def _work(self) -> None:
        # A job's own failure stops that job (phase "blocked"); only a storage failure
        # reaches here. It is kept and the worker stops, like the timers.
        while not self._stop.wait(self.settings.service.worker_seconds):
            try:
                self.work_once()
            except Exception as error:
                self.worker_error = error
                return

    def stop(self) -> None:
        self._stop.set()
        for thread in (self._worker, self._coordination):
            if thread is not None:
                thread.join()
        self.runtime.close()

    def health(self) -> dict:
        return {
            "worker_running": bool(self._worker and self._worker.is_alive()),
            "worker_error": type(self.worker_error).__name__ if self.worker_error else None,
            "timer_error": type(self.runtime.timer_error).__name__
            if self.runtime.timer_error
            else None,
            "coordination_running": bool(self._coordination and self._coordination.is_alive()),
            "coordination_error": type(self.coordination_error).__name__
            if self.coordination_error
            else None,
            "burst_errors": len(self.door.burst_errors),
            "held_by_staff": len(self.memory.staff_holds()),
            "jobs": {
                phase: sum(job["phase"] == phase for job in self.jobs.jobs())
                for phase in sorted({job["phase"] for job in self.jobs.jobs()})
            },
        }
