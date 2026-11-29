"""One scorecard story on the simulated company, played in one process.

Moved from the workspace play tools into the app (owner decision, 2026-11-21). A session builds
the story's order on its own simulated company and databases in a folder, opens the case, lets
people reply, records company steps and moves the clock to the next deadline. Test data only:
made-up people and orders from the shared cast (`cast.json`); nothing touches a real service's data.
"""

import json
import math
from datetime import datetime, time, timedelta
from decimal import Decimal
from importlib import resources
from pathlib import Path
from uuid import UUID, uuid4

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.coordination.timing import BEIRUT, local_now
from wasel_core.domain.coordination import DeadlineState, InboundMessage, OutboundState
from wasel_core.domain.logistics import ParcelHolder
from wasel_core.domain.messaging import (
    MessageRecipient,
    MessageSendResult,
    MessageStatus,
    TextMessage,
)
from wasel_core.domain.records import utc_now
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.memory.database import SQLiteDatabase
from wasel_runtime.evaluation.people import REPEATABLE
from wasel_runtime.settings import FilePolicy, RuntimeSettings, load_settings
from wasel_runtime.simulator.company import SimulatedCompany
from wasel_runtime.simulator.coordination import STEP_STATUSES
from wasel_runtime.simulator.state import SimulatorState

ACTOR = "fixture-coordination-sender"
MERCHANT = "fixture-merchant"
MERCHANT_CONTACT = "synthetic:merchant"
# The simulated company gives the merchant its chat number for delays; rejections keep the
# synthetic contact. Whichever thread exists is the merchant's.
MERCHANT_CHAT = "fixture-merchant-sender"
# Owner, 2026-11-27: every story plays with one shared, made-up cast of branches, managers,
# staff, drivers, merchants and customers, so the record reads like a normal case.
CAST = json.loads((resources.files("wasel_runtime.evaluation") / "cast.json").read_text("utf-8"))
ORDER_PRICE = {"order_price": "30", "currency": "USD"}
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


class StoryCast:
    """The people and places of one story: the sheet's `cast` over the shared defaults.

    `branch` is where the parcel is held, `delivery_branch` the branch that delivers it (the
    same unless the story moves the parcel between branches)."""

    def __init__(self, sheet: dict) -> None:
        picked = CAST["defaults"] | (sheet.get("cast") or {})
        unknown = [
            f"{key}={value}"
            for key, value, pool in (
                ("branch", picked["branch"], "branches"),
                ("delivery_branch", picked["delivery_branch"], "branches"),
                ("driver", picked["driver"], "drivers"),
                ("other_driver", picked["other_driver"], "drivers"),
                ("customer", picked["customer"], "customers"),
                ("merchant", picked["merchant"], "merchants"),
            )
            if value not in CAST[pool]
        ]
        extra = sorted(set(picked) - set(CAST["defaults"]))
        if unknown or extra:
            raise ValueError("Unknown cast in the sheet: " + ", ".join(unknown + extra))
        self.picked = picked
        self.branch = CAST["branches"][picked["branch"]]
        self.delivery = CAST["branches"][picked["delivery_branch"]]
        self.driver = CAST["drivers"][picked["driver"]]
        self.other_driver = CAST["drivers"][picked["other_driver"]]
        self.customer = CAST["customers"][picked["customer"]]
        self.merchant = CAST["merchants"][picked["merchant"]]

    def holders(self) -> dict[str, ParcelHolder]:
        """A step's `holder` names one of these."""
        if self.branch is self.delivery:
            line = f"{self.branch['name']} sorting line"
        else:
            line = f"{self.branch['name']} to {self.delivery['name']} transfer line"
        return {
            "driver": self._driver(self.driver),
            "other-driver": self._driver(self.other_driver),
            "branch": self._branch(self.branch),
            "delivery-branch": self._branch(self.delivery),
            "line": ParcelHolder(
                kind="virtual",
                reference=f"line-{self.branch['id']}-{self.delivery['id']}",
                display_name=line,
            ),
            # Order export study, 2026-11-28: office staff enter Request Cancel and Canceled
            # under a system account the record calls "Virtual Driver", never the driver's.
            # Simulated: the reference and wording are ours.
            "system": ParcelHolder(
                kind="virtual",
                reference=f"virtual-driver-{self.branch['id']}",
                display_name="Virtual Driver (office account)",
            ),
        }

    def branch_of(self, holder: str) -> str:
        """The branch a step is recorded at: the delivery branch's own steps, else the holding
        branch."""
        return (self.delivery if holder == "delivery-branch" else self.branch)["id"]

    def details(self) -> dict:
        return {
            "customer_name": self.customer["name"],
            "customer_phone": self.customer["phone"],
            "address": self.customer["address"],
        } | ORDER_PRICE

    def contacts(self) -> dict[str, str]:
        return {
            "merchant": MERCHANT_CONTACT,
            "driver": f"synthetic:{self.driver['reference']}",
            "other_driver": f"synthetic:{self.other_driver['reference']}",
            "branch_manager": self.delivery["manager"]["reference"],
            "branch_staff": self.branch["staff"]["reference"],
        }

    def who(self, role: str) -> str:
        """Who a played person is, for the people model."""
        return {
            "driver": f"{self.driver['name']}, a driver at the {self.driver_branch(self.driver)}",
            "other_driver": (
                f"{self.other_driver['name']}, a driver at the "
                f"{self.driver_branch(self.other_driver)}"
            ),
            "branch_staff": f"{self.branch['staff']['name']}, staff at the {self.branch['name']}",
            "branch_manager": (
                f"{self.delivery['manager']['name']}, manager of the {self.delivery['name']}"
            ),
            "merchant": f"{self.merchant['name']}, {self.merchant['about']}",
        }[role]

    @staticmethod
    def driver_branch(driver: dict) -> str:
        return CAST["branches"][driver["branch"]]["name"]

    @staticmethod
    def _driver(driver: dict) -> ParcelHolder:
        return ParcelHolder(
            kind="person", reference=driver["reference"], display_name=driver["name"]
        )

    @staticmethod
    def _branch(branch: dict) -> ParcelHolder:
        return ParcelHolder(kind="branch", reference=branch["id"], display_name=branch["name"])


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
    dumped = settings.model_dump()
    return RuntimeSettings.model_validate(
        dumped
        | cast_branch_settings(dumped)
        | {
            "application_database": folder / "application.sqlite3",
            "simulator_database": folder / "company.sqlite3",
            "port": 0,
        }
    )


def cast_branch_settings(dumped: dict) -> dict:
    """Every cast branch's manager and staff contact, and the base settings' first coordination
    limits (else the 72-hour default) for each; the base's own branches are kept."""
    limits = (dumped["coordination_limits"] or [None])[0]

    def recipient(person):
        return {"channel": "whatsapp", "recipient_reference": person["reference"]}

    branches = CAST["branches"].values()
    added = {
        "branch_managers": [
            {"branch_id": b["id"], "recipient": recipient(b["manager"])} for b in branches
        ],
        "branch_staff": [
            {"branch_id": b["id"], "recipient": recipient(b["staff"])} for b in branches
        ],
        "coordination_limits": (
            [limits | {"branch_id": b["id"]} for b in branches] if limits else []
        ),
    }
    ours = {b["id"] for b in branches}
    return {
        key: [item for item in dumped[key] if item["branch_id"] not in ours] + items
        for key, items in added.items()
    }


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
    cast = StoryCast(sheet)
    holders = cast.holders()
    for step, when in zip(sheet["steps"], times["steps"], strict=True):
        move_to(company, story_moment(day, when))
        company.coordination.add_step(
            number,
            step["status"],
            holder=holders[step["holder"]],
            reason=step.get("reason"),
            detail=step.get("detail"),
            branch_id=cast.branch_of(step["holder"]),
        )
    company.coordination.set_delivery_branch(number, cast.delivery["id"])
    base = cast.details()
    company.coordination.set_order_details(
        number,
        base | sheet["current"],
        # A null `submitted`: the company keeps no first-submitted copy (saved-order experiment).
        None if sheet["submitted"] is None else base | sheet["submitted"],
    )
    move_to(company, story_moment(day, times["now"]))
    # Owner, 2026-11-27 (system-failure stories): times when the order record cannot be read.
    company.coordination.set_outages(
        (story_moment(day, window["from"]), story_moment(day, window["to"]))
        for window in sheet.get("outages", ())
    )
    if entry(sheet) == "rejection":
        company.coordination.reject_cancellation(number, sheet["rejection"], MERCHANT_CONTACT)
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


def _failed(message) -> bool:
    return not isinstance(message, InboundMessage) and message.state == OutboundState.FAILED


class StoryMessaging(RecordingMessagingAdapter):
    """Records every message; one sent to a contact in `failing` comes back failed, as when a
    WhatsApp message cannot be delivered (owner, 2026-11-27, system-failure stories)."""

    def __init__(self, failing: set[str]) -> None:
        super().__init__()
        self.failing = failing

    async def send_text(self, request: TextMessage) -> MessageSendResult:
        if request.recipient.recipient_reference not in self.failing:
            return await super().send_text(request)
        with self._lock:
            self.messages.append(request)
        return MessageSendResult(
            message_reference=request.message_reference,
            input_fingerprint=request.fingerprint(),
            status=MessageStatus.FAILED,
            recorded_at=utc_now(),
            reason="The message could not be delivered.",
        )


def _said(message, now: datetime, *, timed: bool) -> dict:
    """One message as a played person reads it. For a sheet in parts each carries its local time
    and how long ago it was, worked out by code."""
    inbound = isinstance(message, InboundMessage)
    entry = {"you_said": message.text} if inbound else {"wasel_said": message.request.text}
    if timed:
        at = message.received_at if inbound else message.claimed_at
        entry = {"at": local_now(at), "ago": _ago(now - at)} | entry
    return entry


REPLY_AFTER = "reply_after_minutes"  # same key as `evaluation.variants.REPLY_AFTER`
QUIET_FROM, QUIET_UNTIL = time(22, 0), time(8, 0)  # a late reply never lands at night


def reply_due(messages, minutes: int) -> datetime:
    """When a person who replies `minutes` after WASEL writes answers this thread: counted from
    WASEL's first message since their last reply, moved to 08:00 if it falls in the night."""
    since = 0
    for n, message in enumerate(messages):
        if isinstance(message, InboundMessage):
            since = n + 1
    due = messages[since].claimed_at + timedelta(minutes=minutes)
    local = due.astimezone(BEIRUT)
    if local.time() >= QUIET_FROM or local.time() < QUIET_UNTIL:
        day = local.date() if local.time() < QUIET_UNTIL else local.date() + timedelta(days=1)
        due = datetime.combine(day, QUIET_UNTIL, tzinfo=BEIRUT).astimezone(due.tzinfo)
    return due


def _ago(gap: timedelta) -> str:
    minutes = max(int(gap.total_seconds() // 60), 0)
    if minutes < 1:
        return "just now"
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    parts = (
        [f"{days}d"] * bool(days) + [f"{hours}h"] * bool(hours) + [f"{minutes}m"] * bool(minutes)
    )
    return " ".join(parts) + " ago"


class StorySession:
    """One story's simulated company, case store and message threads.

    `factory(store, messaging, company, policy, clock)` builds the coordinator: the live agent in
    a paid run, scripted models in tests."""

    def __init__(self, sheet: dict, folder: Path, factory, base_settings: Path):
        settings, self.company, self.number = prepare(sheet, folder, base_settings)
        self.sheet, self.folder, self.factory = sheet, folder, factory
        self.cast = StoryCast(sheet)
        self.policy = FilePolicy(settings).get_policy()
        self.store = SQLiteCoordinationStore(
            SQLiteDatabase(settings.application_database, dataset="synthetic")
        )
        self.messaging = StoryMessaging(
            {self.cast.contacts()[role] for role in sheet.get("send_failures", ())}
        )
        self.merchant = MERCHANT
        self.started = self.company.state.now()
        self.case_ids: list[UUID] = []
        self.handled: set[str] = set()
        self.written: set[tuple[str, int]] = set()  # (role, index) of `writes` already sent
        self.replies: list[dict] = []
        self.people_cost = Decimal(0)
        self.people_replies = 0
        # What each played person has done in this play: the `when_asked` items of a sheet in
        # parts, each as it read when it was used.
        self.done: dict[str, list[dict]] = {}

    @property
    def case_id(self) -> UUID | None:
        return self.case_ids[0] if self.case_ids else None

    def coordinator(self):
        return self.factory(
            self.store, self.messaging, self.company, self.policy, self.company.state.now
        )

    def contact_for(self, role: str) -> MessageRecipient:
        own = MessageRecipient(channel="whatsapp", recipient_reference=self.cast.contacts()[role])
        if role == "merchant":
            chat = MessageRecipient(channel="whatsapp", recipient_reference=MERCHANT_CHAT)
            for candidate in (own, chat):
                if self.store.find_thread(candidate) is not None:
                    return candidate
        return own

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

    async def order_changed(self) -> None:
        """Tell WASEL the order changed, as a company update would (owner, 2026-11-28)."""
        await self.coordinator().wake_for_order_change(self.merchant, self.number)

    def company_step(self, status, holder, *, reason=None, detail=None) -> None:
        """Record a simulated company step. It wakes nobody by itself; a story's scripted step
        is followed by `order_changed`."""
        self.company.coordination.add_step(
            self.number,
            status,
            holder=self.cast.holders()[holder],
            reason=reason,
            detail=detail,
            branch_id=self.cast.branch_of(holder),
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

    def threads(self, *, delivered_only=False):
        """Each person's thread. `delivered_only` leaves out messages that failed to send, which
        the person never received."""
        for role in LABELS:
            thread = self.store.find_thread(self.contact_for(role))
            if thread is not None:
                messages = self.store.thread_messages(thread.thread_id)
                if delivered_only:
                    messages = tuple(m for m in messages if not _failed(m))
                yield role, messages

    def transcript(self) -> list[dict]:
        entries = []
        for role, messages in self.threads():
            for message in messages:
                if isinstance(message, InboundMessage):
                    at, who, text = message.received_at, f"{LABELS[role]} said", message.text
                else:
                    at, who, text = message.claimed_at, f"To {LABELS[role]}", message.request.text
                entry = {"at": at.isoformat(), "who": who, "text": text}
                if _failed(message):
                    entry["not_delivered"] = True
                entries.append(entry)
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
        if "driver" in people and "knows" in people["driver"]:
            people["driver"] = people["driver"] | {"plays_driver": True}
        return {"branch_manager": MANAGER_SHEET} | people

    def sheet_now(self, sheet: dict, now: datetime) -> dict:
        """A sheet in parts as the person holds it at `now`: only the `later` events whose time
        has come, each with its local time. Code works out time, so the played person never
        reads a future event or guesses whether it has happened (loop rework, 2026-11-28)."""
        if "knows" not in sheet:
            return sheet
        held = sheet | {"later": self._happened(sheet.get("later", ()), now)}
        customer = sheet.get("customer")
        if isinstance(customer, dict):
            # The customer's side of a driver's call, in parts too: what they know now plus the
            # later events whose time has come, so a call never tells the future.
            lines = list(customer.get("knows", ())) + [
                f"{event['at']}: {event['what']}"
                for event in self._happened(customer.get("later", ()), now)
            ]
            held["customer"] = " ".join(lines)
        return held

    def _happened(self, events, now: datetime) -> list[dict]:
        """The events whose story time has come by `now`, each with its local time."""
        day = self.started.astimezone(BEIRUT).date()
        happened = []
        for event in events:
            moment = story_moment(day, event["at"])
            if moment <= now:
                happened.append({"at": local_now(moment), "what": event["what"]})
        return happened

    def _writes(self):
        """(moment, role, index, item) for every message a person sends on their own
        (`writes`, owner 2026-11-29), not yet sent, to someone already in a chat with WASEL."""
        day = self.started.astimezone(BEIRUT).date()
        threads = dict(self.threads(delivered_only=True))
        found = []
        for role, sheet in self.sheets().items():
            for index, item in enumerate(sheet.get("writes", ())):
                if (role, index) in self.written or not threads.get(role):
                    continue
                found.append((story_moment(day, item["at"]), role, index, item))
        return sorted(found, key=lambda w: w[0])

    def writes_due(self):
        if self.closed():
            return []
        now = self.company.state.now()
        return [w for w in self._writes() if w[0] <= now]

    def next_write_at(self) -> datetime | None:
        """When a person next writes on their own, if they will (and the case is still open)."""
        if self.closed():
            return None
        now = self.company.state.now()
        return next((w[0] for w in self._writes() if w[0] > now), None)

    def waiting_for(self, *, due_only=False):
        """(role, messages) for each person whose latest thread message is WASEL's and not yet
        answered by the played people, oldest first. `due_only` leaves out a slow person whose
        reply is not due yet (`reply_after_minutes`, owner 2026-11-29)."""
        if due_only:
            now = self.company.state.now()
            return [
                (role, messages)
                for role, messages in self.waiting_for()
                if (due := self._reply_due(role, messages)) is None or due <= now
            ]
        waiting = []
        for role, messages in self.threads(delivered_only=True):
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
            own = self.writes_due()
            waiting = self.waiting_for(due_only=True)
            if not (own or waiting) or not people.can_reply():
                break
            if own:  # a person writes on their own before anyone answers
                _, role, index, item = own[0]
                self.written.add((role, index))
                messages = dict(self.threads(delivered_only=True))[role]
            else:
                role, messages = waiting[0]
                self.handled.add(str(messages[-1].message_id))
            sheet = self.sheets().get(role)
            if sheet is None or sheet.get("silent"):
                continue
            now = self.company.state.now()
            layered = "knows" in sheet
            conversation = [_said(m, now, timed=layered) for m in messages]
            if own:
                conversation.append({"you_write_now": item["what"]})
            extra = {"done": tuple(self.done.get(role, ()))} if layered else {}
            text = await people.answer(
                LABELS[role],
                self.sheet_now(sheet, now) | {"who": self.cast.who(role)},
                conversation,
                local_now(now),
                known_on=local_now(self.started),
                **extra,
            )
            if layered:
                kept = self.done.setdefault(role, [])
                for item in getattr(people, "last_used", ()):
                    if item["id"] in REPEATABLE or all(k["id"] != item["id"] for k in kept):
                        kept.append(item)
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

    def _reply_due(self, role, messages) -> datetime | None:
        minutes = (self.sheets().get(role) or {}).get(REPLY_AFTER)
        return reply_due(messages, minutes) if minutes else None

    def next_reply_at(self) -> datetime | None:
        """When the next slow person's reply is due, if one is still to come."""
        now = self.company.state.now()
        due = [
            at
            for role, messages in self.waiting_for()
            if (at := self._reply_due(role, messages)) is not None and at > now
        ]
        return min(due, default=None)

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
            reply = min(
                (at for at in (self.next_reply_at(), self.next_write_at()) if at is not None),
                default=None,
            )
            if reply is not None and reply <= target and (not pending or reply < pending[0].due_at):
                self.advance_to(reply)  # a slow person answers, or someone writes, now
                return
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
