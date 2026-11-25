"""One scorecard story on the simulated company, played in one process.

Moved from the workspace play tools into the app (owner decision, 2026-11-21). A session builds
the story's order on its own simulated company and databases in a folder, opens the case, lets
people reply, records company steps and moves the clock to the next deadline. Test data only:
invented people and orders; nothing touches a real service's data.
"""

import math
from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.coordination.timing import BEIRUT, local_now
from wasel_core.domain.coordination import DeadlineState, InboundMessage
from wasel_core.domain.logistics import ParcelHolder
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.memory.database import SQLiteDatabase
from wasel_runtime.settings import FilePolicy, RuntimeSettings, load_settings
from wasel_runtime.simulator.company import SimulatedCompany
from wasel_runtime.simulator.coordination import STEP_STATUSES
from wasel_runtime.simulator.state import SimulatorState

ACTOR = "fixture-coordination-sender"
MERCHANT = "fixture-merchant"
BRANCH = "fixture-branch"
CONTACTS = {
    "merchant": "synthetic:merchant",
    "driver": "synthetic:driver-7",
    "branch_manager": "synthetic:fixture-branch-manager",
    "branch_staff": "synthetic:branch-staff",
    "other_driver": "synthetic:driver-9",
}
# The simulated company gives the merchant its chat number for delays; rejections keep the
# synthetic contact. Whichever thread exists is the merchant's.
MERCHANT_CHAT = "fixture-merchant-sender"
HOLDERS = {
    "driver": ParcelHolder(kind="person", reference="driver-7", display_name="Invented Driver"),
    "line": ParcelHolder(kind="virtual", reference="warehouse-3", display_name="Warehouse line"),
    "branch": ParcelHolder(kind="branch", reference=BRANCH, display_name="Invented Branch"),
    "other-driver": ParcelHolder(
        kind="person", reference="driver-9", display_name="Invented Second Driver"
    ),
}
BASE_DETAILS = {
    "customer_name": "Invented Customer",
    "customer_phone": "03 000111",
    "address": "Invented street 5, Beirut",
    "order_price": "30",
    "currency": "USD",
}
# The Branch Manager's sheet when a story gives none.
MANAGER_SHEET = {
    "language": "English",
    "facts": "You know nothing about this order beyond what WASEL tells you.",
    "behaviour": "Busy. If asked for facts, say you do not know and ask WASEL to find out.",
}
LABELS = {
    "merchant": "Merchant",
    "driver": "Parcel holder",
    "branch_staff": "Branch staff",
    "branch_manager": "Branch Manager",
    "other_driver": "Another driver",
}
MAX_STEPS_PER_WAIT = 50


def contact(role: str) -> MessageRecipient:
    return MessageRecipient(channel="whatsapp", recipient_reference=CONTACTS[role])


def entry(sheet: dict) -> str:
    """How the story's case opens: a rejected cancellation, a delay or a late/no-action clock."""
    return sheet.get("entry", "rejection")


def unsupported_statuses(sheet: dict) -> list[str]:
    named = [step.get("status") for step in sheet.get("steps", [])]
    named.append((sheet.get("company_observation") or {}).get("status"))
    return sorted({s for s in named if s and s not in STEP_STATUSES})


def simulator_settings(base: Path, folder: Path) -> RuntimeSettings:
    """The simulator settings from `base`, with this story's databases in `folder`."""
    settings = load_settings(base)
    return RuntimeSettings.model_validate(
        settings.model_dump()
        | {
            "application_database": folder / "application.sqlite3",
            "simulator_database": folder / "company.sqlite3",
            "port": 0,
        }
    )


def story_day(now: datetime):
    """The delivery day for story times: the first Thursday at least two days after now, so the
    day before is still in the future and the clock only moves forward."""
    day = now.astimezone(BEIRUT).date() + timedelta(days=2)
    return day + timedelta(days=(3 - day.weekday()) % 7)


def story_moment(day, spec: str) -> datetime:
    """'day HH:MM' relative to the delivery day, in Beirut time."""
    offset, clock = spec.split()
    hours, minutes = (int(part) for part in clock.split(":"))
    return datetime.combine(day + timedelta(days=int(offset)), time(hours, minutes), BEIRUT)


def move_to(company, moment: datetime) -> None:
    seconds = math.ceil((moment - company.state.now()).total_seconds())
    if seconds < 0:
        raise ValueError(f"Story time {moment.isoformat()} is before the simulator's now.")
    company.state.advance(seconds)


def prepare(sheet: dict, folder: Path, base_settings: Path):
    """Create the story's databases and order. No model calls."""
    unsupported = unsupported_statuses(sheet)
    if unsupported:
        raise ValueError(
            "The sheet names company statuses the simulator does not support: "
            + ", ".join(unsupported)
        )
    folder.mkdir(parents=True, exist_ok=True)
    settings = simulator_settings(base_settings, folder)
    SimulatorState.initialize(settings.simulator_database)
    company = SimulatedCompany(settings)
    number = company.state.add_portal_order(MERCHANT)
    times = sheet["times"]
    # Leave room for the earliest recorded day; never move time backwards.
    earliest = min(int(spec.split()[0]) for spec in times["steps"])
    day = story_day(company.state.now() + timedelta(days=max(0, -earliest)))
    for step, when in zip(sheet["steps"], times["steps"], strict=True):
        move_to(company, story_moment(day, when))
        company.coordination.add_step(
            number,
            step["status"],
            holder=HOLDERS[step["holder"]],
            reason=step.get("reason"),
            detail=step.get("detail"),
            branch_id=BRANCH,
        )
    company.coordination.set_delivery_branch(number, BRANCH)
    company.coordination.set_order_details(
        number,
        BASE_DETAILS | sheet["current"],
        # A null `submitted`: the company keeps no first-submitted copy (saved-order experiment).
        None if sheet["submitted"] is None else BASE_DETAILS | sheet["submitted"],
    )
    move_to(company, story_moment(day, times["now"]))
    if entry(sheet) == "rejection":
        company.coordination.reject_cancellation(number, sheet["rejection"], CONTACTS["merchant"])
    SQLiteDatabase.initialize(settings.application_database, dataset="synthetic")
    return settings, company, number


class SheetSavedOrders:
    """Experiment (2026-11-25): WASEL's saved order as the sheet's `saved_order` gives it, for
    the story's one order. Read only; a sheet without one reads as no saved order."""

    def __init__(self, sheet: dict, number: str) -> None:
        self.values, self.number = sheet.get("saved_order"), number

    def saved_order(self, merchant_id: str, company_order_number: str) -> dict | None:
        if merchant_id != MERCHANT or company_order_number != self.number:
            return None
        return dict(self.values) if self.values else None


class StorySession:
    """One story's simulated company, case store and message threads.

    `factory(store, messaging, company, policy, clock)` builds the coordinator: the live agent in
    a paid run, scripted models in tests."""

    def __init__(self, sheet: dict, folder: Path, factory, base_settings: Path):
        settings, self.company, self.number = prepare(sheet, folder, base_settings)
        self.sheet, self.folder, self.factory = sheet, folder, factory
        self.policy = FilePolicy(settings).get_policy()
        self.store = SQLiteCoordinationStore(
            SQLiteDatabase(settings.application_database, dataset="synthetic")
        )
        self.messaging = RecordingMessagingAdapter()
        self.merchant = MERCHANT
        self.started = self.company.state.now()
        self.case_ids: list[UUID] = []
        self.handled: set[str] = set()
        self.replies: list[dict] = []
        self.people_cost = Decimal(0)
        self.people_replies = 0

    @property
    def case_id(self) -> UUID | None:
        return self.case_ids[0] if self.case_ids else None

    def coordinator(self):
        return self.factory(
            self.store, self.messaging, self.company, self.policy, self.company.state.now
        )

    def contact_for(self, role: str) -> MessageRecipient:
        if role == "merchant":
            chat = MessageRecipient(channel="whatsapp", recipient_reference=MERCHANT_CHAT)
            for candidate in (contact(role), chat):
                if self.store.find_thread(candidate) is not None:
                    return candidate
        return contact(role)

    # What moves the case

    async def open_case(self) -> None:
        coordinator = self.coordinator()
        method = {
            "rejection": coordinator.poll_rejections,
            "delay": coordinator.poll_delays,
            "clock": coordinator.check_clocks,
        }[entry(self.sheet)]
        opened = await method(self.merchant)
        self.case_ids = list(dict.fromkeys(case.case_id for case in opened))
        if not self.case_ids:
            raise ValueError("The story produced no due opening trigger.")

    def company_step(self, status, holder, *, reason=None, detail=None) -> None:
        """Record a simulated company step. It wakes nobody by itself."""
        self.company.coordination.add_step(
            self.number,
            status,
            holder=HOLDERS[holder],
            reason=reason,
            detail=detail,
            branch_id=BRANCH,
        )

    async def poll(self) -> None:
        """A simulated event and clock sweep; fresh triggers may wake the agent."""
        coordinator = self.coordinator()
        for method in (
            coordinator.poll_rejections,
            coordinator.poll_delays,
            coordinator.check_clocks,
        ):
            await method(self.merchant)
        found = [c.case_id for c in self.store.cases_for_order(self.merchant, self.number)]
        self.case_ids = list(dict.fromkeys([*self.case_ids, *found]))

    async def reply(self, role: str, text: str) -> str:
        result = await self.coordinator().receive(
            self.contact_for(role), text, dedupe_key=str(uuid4())
        )
        return result.status

    # What happened

    def threads(self):
        for role in LABELS:
            thread = self.store.find_thread(self.contact_for(role))
            if thread is not None:
                yield role, self.store.thread_messages(thread.thread_id)

    def transcript(self) -> list[dict]:
        entries = []
        for role, messages in self.threads():
            for message in messages:
                if isinstance(message, InboundMessage):
                    at, who, text = message.received_at, f"{LABELS[role]} said", message.text
                else:
                    at, who, text = message.claimed_at, f"To {LABELS[role]}", message.request.text
                entries.append({"at": at.isoformat(), "who": who, "text": text})
        return sorted(entries, key=lambda e: e["at"])

    def trace(self):
        events = [
            event
            for case_id in self.case_ids
            for event in self.store.case_trace(self.merchant, case_id)
        ]
        return sorted(events, key=lambda event: event.recorded_at)

    def cost(self) -> Decimal:
        return sum(
            (
                Decimal(event.data["reported_cost_usd"])
                for event in self.trace()
                if event.kind == "wake_finished"
            ),
            Decimal(0),
        )

    def closed(self) -> bool:
        return bool(self.case_id and self.store.load_case(self.merchant, self.case_id).closed_at)

    # Model-played people

    def sheets(self) -> dict:
        """Each person's private sheet, by role."""
        people = dict(self.sheet["people"])
        # Owner, 2026-11-24: the story's optional customer part is known to the driver only as
        # what the customer says when the driver calls; the customer is never a contact.
        if self.sheet.get("customer") and "driver" in people:
            people["driver"] = people["driver"] | {"customer": self.sheet["customer"]}
        return {"branch_manager": MANAGER_SHEET} | people

    def waiting_for(self):
        """(role, messages) for each person whose latest thread message is WASEL's and not yet
        answered by the played people, oldest first."""
        waiting = []
        for role, messages in self.threads():
            if not messages or isinstance(messages[-1], InboundMessage):
                continue
            if str(messages[-1].message_id) in self.handled:
                continue
            waiting.append((messages[-1].claimed_at, role, messages))
        return [(role, messages) for _, role, messages in sorted(waiting, key=lambda w: w[0])]

    async def auto(self, people, until=None) -> list[str]:
        """The played people answer each person who owes WASEL a reply, from their sheet only,
        until nobody does. `until`, if given, is checked before each reply: once true, nobody
        else answers (a story's stopping point, such as the first report)."""
        said = []
        for _ in range(people.max_replies):
            if until is not None and until():
                break
            waiting = self.waiting_for()
            if not waiting or not people.can_reply():
                break
            role, messages = waiting[0]
            sheet = self.sheets().get(role)
            last = str(messages[-1].message_id)
            self.handled.add(last)
            if sheet is None or sheet.get("silent"):
                continue
            conversation = [
                {"you_said": m.text}
                if isinstance(m, InboundMessage)
                else {"wasel_said": m.request.text}
                for m in messages
            ]
            text = await people.answer(
                LABELS[role],
                sheet,
                conversation,
                local_now(self.company.state.now()),
                known_on=local_now(self.started),
            )
            self.people_replies = people.replies
            self.people_cost += people.cost
            people.cost = Decimal(0)
            if text is None:
                said.append(f"[{LABELS[role]} did not reply]")
                continue
            self.replies.append({"role": role, "text": text})
            said.append(f"[{LABELS[role]} said]\n{text}")
            await self.reply(role, text)
        return said

    # The clock

    def pending(self):
        deadlines = [
            deadline
            for case_id in self.case_ids
            for deadline in self.store.case_deadlines(self.merchant, case_id)
        ]
        return sorted(
            (d for d in deadlines if d.state == DeadlineState.PENDING), key=lambda d: d.due_at
        )

    def advance_to(self, moment: datetime) -> None:
        seconds = math.ceil((moment - self.company.state.now()).total_seconds())
        if seconds > 0:
            self.company.state.advance(seconds)

    def _outbound_count(self) -> int:
        return sum(
            not isinstance(message, InboundMessage)
            for _, messages in self.threads()
            for message in messages
        )

    async def wait(self, hours: float) -> None:
        """Nobody replies. Deadlines fire one at a time; it stops early if the agent sends
        something, so a person can answer that message."""
        target = self.company.state.now() + timedelta(hours=hours)
        before = self._outbound_count()
        coordinator = self.coordinator()
        for _ in range(MAX_STEPS_PER_WAIT):
            if self.closed():
                return
            pending = self.pending()
            if not pending or pending[0].due_at > target:
                self.advance_to(target)
                return
            due = pending[0]
            self.advance_to(due.due_at)
            handled = await coordinator.run_due()
            if self._outbound_count() > before:
                return
            if not handled and due.deadline_id in {d.deadline_id for d in self.pending()}:
                return
