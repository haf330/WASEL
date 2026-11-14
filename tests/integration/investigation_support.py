"""Offline harness for the case investigator: a simulated order, scripted models, and the people's
replies.

Synthetic scenarios only (`tests/fixtures/coordination_scenarios.json`). Steps and the merchant's
rejection are placed at each scenario's story times in local Beirut time, so recorded times fit the
sheets.
"""

import asyncio
import json
import math
from datetime import datetime, time, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.domain.logistics import ParcelHolder
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.memory.database import SQLiteDatabase
from wasel_runtime.settings import FilePolicy, RuntimeSettings, load_settings
from wasel_runtime.simulator.company import SimulatedCompany
from wasel_runtime.simulator.state import SimulatorState

APP = Path(__file__).resolve().parents[2]
SCENARIOS = APP / "tests/fixtures/coordination_scenarios.json"
ACTOR = "fixture-coordination-sender"
MERCHANT = "fixture-merchant"
BRANCH = "fixture-branch"
LOCAL = ZoneInfo("Asia/Beirut")
CONTACTS = {
    "merchant": "synthetic:merchant",
    "driver": "synthetic:driver-7",
    "branch_manager": "synthetic:fixture-branch-manager",
}
HOLDERS = {
    "driver": ParcelHolder(kind="person", reference="driver-7", display_name="Invented Driver"),
    "line": ParcelHolder(kind="virtual", reference="warehouse-3", display_name="Warehouse line"),
}
BASE_DETAILS = {
    "customer_name": "Invented Customer",
    "customer_phone": "03 000111",
    "address": "Invented street 5, Beirut",
    "order_price": "30",
}
PEOPLE = {"merchant": "merchant", "holder": "driver", "manager": "branch_manager"}
LABELS = {"merchant": "Merchant", "driver": "Parcel holder", "branch_manager": "Branch Manager"}


def load_cases() -> list[dict]:
    cases = json.loads(SCENARIOS.read_text(encoding="utf-8"))
    assert cases["synthetic"] is True
    return cases["cases"]


def find_case(case_id: str) -> dict:
    return next(case for case in load_cases() if case["id"] == case_id)


def person(role: str) -> MessageRecipient:
    return MessageRecipient(channel="whatsapp", recipient_reference=CONTACTS[role])


def settings_in(folder: Path) -> RuntimeSettings:
    base = load_settings(APP / "examples/simulator.toml")
    return RuntimeSettings.model_validate(
        base.model_dump()
        | {
            "application_database": folder / "application.sqlite3",
            "simulator_database": folder / "company.sqlite3",
            "port": 0,
        }
    )


def story_day(now: datetime):
    """The first Thursday at least two days ahead, so the day before is still in the future."""
    day = now.astimezone(LOCAL).date() + timedelta(days=2)
    return day + timedelta(days=(3 - day.weekday()) % 7)


def story_moment(day, spec: str) -> datetime:
    offset, clock = spec.split()
    hours, minutes = (int(part) for part in clock.split(":"))
    return datetime.combine(day + timedelta(days=int(offset)), time(hours, minutes), LOCAL)


def _move_to(company, moment: datetime) -> None:
    seconds = math.ceil((moment - company.state.now()).total_seconds())
    if seconds < 0:
        raise ValueError(f"Story time {moment.isoformat()} is before the simulator's now.")
    company.state.advance(seconds)


def add_order(company, case, branch: str = BRANCH) -> str:
    number = company.state.add_portal_order(MERCHANT)
    day = story_day(company.state.now())
    for spec, step in zip(case["times"]["steps"], case["steps"], strict=True):
        _move_to(company, story_moment(day, spec))
        company.coordination.add_step(
            number,
            step["status"],
            holder=HOLDERS[step["holder"]],
            detail=step.get("detail"),
            reason=step.get("reason"),
            branch_id=branch,
        )
    company.coordination.set_delivery_branch(number, branch)
    company.coordination.set_order_details(
        number, BASE_DETAILS | case["current"], BASE_DETAILS | case["submitted"]
    )
    _move_to(company, story_moment(day, case["times"]["now"]))
    company.coordination.reject_cancellation(number, case["rejection"], CONTACTS["merchant"])
    return number


class CasePlay:
    """One scenario's order and a coordinator from `factory`; the test types the replies."""

    def __init__(self, case: dict, folder: Path, factory, branch: str = BRANCH) -> None:
        folder.mkdir(parents=True)
        settings = settings_in(folder)
        SimulatorState.initialize(settings.simulator_database)
        self.company = SimulatedCompany(settings)
        self.number = add_order(self.company, case, branch)
        SQLiteDatabase.initialize(settings.application_database, dataset="synthetic")
        self.policy = FilePolicy(settings).get_policy()
        self.store = SQLiteCoordinationStore(
            SQLiteDatabase(settings.application_database, dataset="synthetic")
        )
        self.messaging = RecordingMessagingAdapter()
        self.factory, self.case, self.case_id, self.case_ids = factory, case, None, []
        self.merchant = MERCHANT

    def _coordinator(self):
        return self.factory(
            self.store, self.messaging, self.company, self.policy, self.company.state.now
        )

    async def open_case(self) -> None:
        opened = await self._coordinator().poll_rejections(MERCHANT)
        self.case_ids = [case.case_id for case in opened]
        self.case_id = self.case_ids[0]

    def add_second(self, case: dict) -> str:
        """Another rejected order for the same merchant and driver, opened at the next poll."""
        return add_order(self.company, case)

    async def reply(self, who: str, text: str) -> str:
        result = await self._coordinator().receive(
            person(PEOPLE[who]), text, dedupe_key=str(uuid4())
        )
        return "" if result.status not in ("unknown_person", "no_open_case") else result.status

    def wait_due(self, hours: float) -> int:
        self.company.state.advance(math.ceil(hours * 3600))
        return asyncio.run(self._coordinator().run_due())

    def transcript(self) -> list[dict]:
        entries = []
        for role in PEOPLE.values():
            thread = self.store.find_thread(person(role))
            if thread is None:
                continue
            for message in self.store.thread_messages(thread.thread_id):
                if hasattr(message, "received_at"):
                    at, who, text = message.received_at, f"{LABELS[role]} said", message.text
                else:
                    at, who, text = message.claimed_at, f"To {LABELS[role]}", message.request.text
                entries.append({"at": at.isoformat(), "who": who, "text": text})
        return sorted(entries, key=lambda entry: entry["at"])

    def status(self) -> str:
        if self.case_id is None:
            return "Case: not opened"
        case = self.store.load_case(MERCHANT, self.case_id)
        if not case.is_open:
            return f"Case: closed ({case.closure_reason})"
        if case.flagged_at:
            return f"Case: open, flagged for a person ({case.flag_reason})"
        return "Case: open"

    def _trace(self):
        events = self.store.case_trace(MERCHANT, self.case_id) if self.case_id else []
        return sorted(events, key=lambda event: event.recorded_at)
