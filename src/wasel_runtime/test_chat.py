"""The test chat (SV6, part P8): a page that drives the running service like a channel would.

Owner decisions H1-H3 (2026-11-17). The service serves it only when started with
`serve --test-chat`, in simulator mode, to this machine only. A message typed on the page
goes through the same path as `POST /channel/events`; what WASEL said is read back from the
local channel. Nothing here builds a second system.

Test controls act on the simulator only: handle waiting messages and background work now,
move the simulator clock (the service's one clock), add an order made on the company
website, and add a company event (a delay step, or a cancellation request the company
rejected). Invented data only.

What the people on the page typed is kept in this process only, for display; it is lost on
restart. WASEL's side is read from the saved channel and survives a restart.
"""

import re
import threading
from datetime import UTC, datetime, timedelta

from wasel_core.domain.logistics import ParcelHolder
from wasel_core.domain.messaging import MessageRecipient
from wasel_runtime.channel import LocalChannel
from wasel_runtime.operations import Operations

# An invented driver holds the parcel; the simulator reaches a person holder at
# `synthetic:<reference>`, so the coordination agent can ask them.
TEST_DRIVER = ParcelHolder(kind="person", reference="driver-7", display_name="Invented Driver")
TEST_DETAILS = {
    "customer_name": "Invented Customer",
    "customer_phone": "03 111222",
    "address": "Invented street 5",
    "order_price": "10",
    "currency": "USD",
}
MAX_HOURS = 240


class TestChat:
    __test__ = False  # not a pytest class

    def __init__(self, service, channel):
        company = service.company
        if not hasattr(company, "state") or not hasattr(company, "coordination"):
            raise ValueError("The test chat needs the simulated company.")
        self.service, self.channel, self.company = service, channel, company
        # Owner, 2026-11-30: chats on the shop time that +1 hour and +1 day move, like the
        # company and the agent's cases, so a chat never says a day earlier than the shop.
        self.shop_time = isinstance(channel, LocalChannel)
        if self.shop_time:
            channel.clock = service.clock
        self.operations = Operations(service)
        self._typed: list[dict] = []
        self._typed_ids: set[tuple[str | None, str, str]] = set()
        self._lock = threading.Lock()

    def senders(self) -> list[dict]:
        """Invented people the simulator knows: account senders and merchant contacts."""
        accounts, _ = self.company.catalogs
        known = [
            {"sender": account.actor_reference, "role": f"account ({account.entry_mode})"}
            for account in accounts.accounts
        ]
        for merchant in accounts.merchants:
            contact = merchant.coordination_contact
            if contact is not None:
                known.append(
                    {
                        "sender": contact.recipient_reference,
                        "role": f"coordination contact of {merchant.merchant_id}",
                    }
                )
        return known

    def typed(self, sender: str, text: str, message_id: str | None = None, *, shop=None) -> bool:
        """Show what a person wrote. A repeated `message_id` is shown once, as the service
        handles it once (a retried request or a second click). False: already shown."""
        with self._lock:
            if message_id is not None:
                if (shop, sender, message_id) in self._typed_ids:
                    return False
                self._typed_ids.add((shop, sender, message_id))
            # The saved channel's clock, like WASEL's sent messages, so the two stay in order
            # and Start fresh hides both (with `serve`, this is the shop time).
            at = getattr(self.channel, "clock", lambda: datetime.now(UTC))()
            self._typed.append({"sender": sender, "text": text, "at": at, "shop": shop})
            return True

    def conversation(self, sender: str, *, shop=None, case_messages=None) -> list[dict]:
        sent = self.channel.sent(recipient=f"whatsapp:{sender}", limit=500)
        entries = [
            {
                "who": "wasel",
                "text": message["text"],
                "choices": message["choices"],
                "reference": message["reference"],
                "message_reference": message.get("message_reference"),
                "at": message["sent_at"],
            }
            for message in sent
            if case_messages is None or message.get("message_reference") in case_messages
        ]
        with self._lock:
            entries += [
                {"who": "person", "text": item["text"], "at": item["at"].isoformat()}
                for item in self._typed
                if item["sender"] == sender and (shop is None or item["shop"] == shop)
            ]
        # On a tie the person's message comes first: WASEL only writes after a message arrives,
        # and Python 3.12's clock on Windows can give a message and an instant reply (such as
        # "not registered") the same time (Moustafa, 2026-12-03: a flaky playground test).
        return sorted(entries, key=lambda entry: (entry["at"], entry["who"] != "person"))

    def state(
        self, sender: str, shop=None, since: str | None = None, sim_since: str | None = None
    ) -> dict:
        """With a playground `shop` (GA3): only its people and orders, and only what happened
        since `since` (when this grader's session was given the shop)."""
        from wasel_runtime import playground

        scoped = self.service.playground_clocks is not None
        found = self._state(sender, shop and shop.merchant_id, sim_since if scoped else None)
        if shop is None:
            return found
        # Chat messages carry the shop time, so they are compared with the lease's shop time.
        mark = sim_since if self.shop_time and sim_since else since
        start = datetime.fromisoformat(mark) if mark else None

        def recent(entries):
            return [e for e in entries if start is None or datetime.fromisoformat(e["at"]) >= start]

        shop_id = shop.merchant_id if scoped else None
        cases = playground.case_messages(self, shop)

        def conversation(person):
            if not person:
                return []
            return recent(
                self.conversation(
                    person,
                    shop=shop_id,
                    case_messages=cases if scoped and person != shop.owner else None,
                )
            )

        found["messages"] = conversation(sender)
        cast = playground.people(self, shop, sim_since)
        found["senders"] = [{"sender": s, "role": role} for role, s in cast if s]
        found["threads"] = [
            {
                "role": role,
                "sender": person,
                "name": shop.names.get(person) if person else None,
                "messages": conversation(person),
            }
            for role, person in cast
        ]
        # Which of the agent's messages belong to which case, so the page can tell a case's
        # messages from the order chat's (owner, 2026-11-30).
        expectations = playground.reply_expectations(self, shop)
        for thread in found["threads"]:
            for message in thread["messages"]:
                if message["who"] == "wasel":
                    reference = message.get("message_reference")
                    message["case"] = cases.get(reference)
                    message["expects"] = expectations.get(reference)
        found["agent"] = playground.agent_status(self, shop, cast)
        found["live"] = playground.live_state(self, shop, sim_since or since)
        found["branch"] = shop.branch_name
        with self.service.shop_clock(None):
            found["company"] = playground.company_today(self)

        found["events"] = playground.events(self, shop, sim_since)
        statuses = playground.latest_statuses(self, [o["number"] for o in found["company_orders"]])
        for order in found["company_orders"]:
            order["short"] = playground.short(order["number"])
            order["status"] = statuses.get(order["number"])
        found["people"] = [
            {
                "role": t["role"],
                "sender": t["sender"],
                "from_wasel": sum(1 for e in t["messages"] if e["who"] == "wasel"),
            }
            for t in found["threads"]
        ]
        return found

    def _state(self, sender: str, merchant: str | None = None, since: str | None = None) -> dict:
        service = self.service
        person = MessageRecipient(channel="whatsapp", recipient_reference=sender)
        memory = service.memory
        active = memory.active(person)
        staff = memory.staff_until(person)
        health = service.health()
        with self.company.state.transaction() as con:
            orders = [
                {"number": row["number"], "merchant": row["merchant"]}
                for row in con.execute(
                    "SELECT number, merchant FROM orders "
                    "WHERE (? IS NULL OR merchant=?) AND (? IS NULL OR visible_at>=?) "
                    "ORDER BY rowid",
                    (merchant, merchant, since, since),
                )
            ]
        return {
            "sender": sender,
            "messages": self.conversation(sender),
            "panel": {
                "current_topic": active.kind if active else None,
                "saved_drafts": len(memory.saved_drafts(person)),
                "waiting_messages": len(memory.pending(person)),
                "held_coordination": len(memory.held(person)),
                "held_by_staff_until": staff.isoformat() if staff else None,
                "open_coordination_cases": service.entry.count_open_cases(person)
                if service.entry is not None
                else None,
                "simulator_time": service.clock().isoformat(),
                "jobs": health["jobs"],
                "errors": {
                    key: health[key]
                    for key in ("worker_error", "timer_error", "coordination_error")
                    if health[key]
                },
                "burst_errors": health["burst_errors"],
            },
            "spending": self.operations.spending(),
            "senders": self.senders(),
            "company_orders": orders,
            "coordination_running": service.coordinator is not None,
        }

    # Test controls (simulator only).

    def control(self, action: str, values: dict, *, partition=None) -> str:
        if action == "run_now":
            return self._run_now(partition=partition)
        if action == "advance":
            hours = float(values.get("hours", 0))
            if not 0 < hours <= MAX_HOURS:
                raise ValueError(f"Move the clock by more than 0 and at most {MAX_HOURS} hours.")
            self.company.state.advance(int(timedelta(hours=hours).total_seconds()))
            # The count is order-chat timers only, so it is not shown: it said "0" while the
            # agent's case checks ran (owner, 2026-11-30).
            self.service.runtime.run_due()
            return f"Shop time moved {hours:g} h. " + self._run_now()
        if action == "website_order":
            merchant = self._merchant(values)
            number = self.company.state.add_portal_order(merchant)
            return f"Website order {number} added for {merchant}."
        if action == "delay":
            number = self._order(values)
            reason = str(values.get("reason") or "Invented delay")[:300]
            self._prepare(number)
            self.company.coordination.add_step(
                number,
                "Delayed",
                holder=self._driver(values),
                branch_id=self._branch(number),
                reason=reason,
            )
            return f"Order {number} marked Delayed (held by an invented driver). " + self._after(
                values
            )
        if action == "cancel_rejected":
            number = self._order(values)
            reply = str(values.get("reply") or "Invented reason for rejecting the cancel")[:300]
            merchant = self._merchant_of(number)
            contact = self._contact(merchant) or str(values.get("sender") or "")
            if not contact:
                raise ValueError("No contact is known for this merchant.")
            coordination = self.company.coordination
            self._prepare(number)
            coordination.add_step(
                number,
                "Request Cancel",
                holder=self._driver(values),
                branch_id=self._branch(number),
            )
            coordination.reject_cancellation(number, reply, contact)
            return f"Cancel request on {number} rejected by the company. " + self._after(values)
        raise ValueError("Unknown test control.")

    @staticmethod
    def _driver(values) -> ParcelHolder:
        """The invented driver holding the parcel; a load test gives each case its own (SV64)."""
        reference = str(values.get("driver") or "").strip()[:60]
        if not reference:
            return TEST_DRIVER
        if not re.fullmatch(r"[A-Za-z0-9_-]+", reference):
            raise ValueError("A driver name uses letters, digits, '-' or '_' only.")
        return ParcelHolder(kind="person", reference=reference, display_name="Invented Driver")

    def _branch(self, number) -> str | None:
        accounts, _ = self.company.catalogs
        merchant = self._merchant_of(number)
        return next(
            (
                m.pickup.pickup_branch_id
                for m in accounts.merchants
                if m.merchant_id == merchant and m.pickup
            ),
            None,
        )

    def _prepare(self, number) -> None:
        """Give an order a delivery branch and invented details once, like a company record."""
        with self.company.state.transaction() as con:
            row = con.execute(
                "SELECT delivery_branch, source, (SELECT 1 FROM order_details d "
                "WHERE d.number=o.number) AS detailed FROM orders o WHERE number=?",
                (number,),
            ).fetchone()
        coordination = self.company.coordination
        if row["delivery_branch"] is None and self._branch(number):
            coordination.set_delivery_branch(number, self._branch(number))
        if not row["detailed"] and row["source"] == "portal":
            # Website orders only; an order WASEL created keeps what the merchant submitted.
            coordination.set_order_details(number, TEST_DETAILS)

    def _after(self, values) -> str:
        """SV64: `run_now: false` only records the company event, so the service's own loop picks
        it up on its schedule (a load test must not handle cases inside the control request)."""
        if values.get("run_now") is False:
            return "Left for the service's own schedule."
        return self._run_now()

    def _run_now(self, *, partition=None) -> str:
        service = self.service
        clocks = service.playground_clocks
        handled = service.runtime.run_bursts(
            force=partition is not None or clocks is None or clocks.current_shop is None,
            partition=partition,
        )
        service.work_once()
        service.coordinate_once()
        waiting = "1 waiting message" if handled == 1 else f"{handled} waiting messages"
        if service.coordinator is None:  # QA, 2026-12-01: do not claim case work that cannot run
            return f"The agent took {waiting}. The coordination agent is off, so no case work ran."
        return f"The agent took {waiting} and did its due work."

    def _merchant(self, values) -> str:
        accounts, _ = self.company.catalogs
        merchant = str(values.get("merchant") or "")
        if merchant not in {m.merchant_id for m in accounts.merchants}:
            raise ValueError("Choose a merchant from the simulator.")
        return merchant

    def _order(self, values) -> str:
        number = str(values.get("number") or "")
        with self.company.state.transaction() as con:
            if con.execute("SELECT 1 FROM orders WHERE number=?", (number,)).fetchone() is None:
                raise ValueError("Choose an order from the simulator.")
        return number

    def _merchant_of(self, number) -> str:
        with self.company.state.transaction() as con:
            return con.execute("SELECT merchant FROM orders WHERE number=?", (number,)).fetchone()[
                "merchant"
            ]

    def _contact(self, merchant_id) -> str | None:
        accounts, _ = self.company.catalogs
        for merchant in accounts.merchants:
            if merchant.merchant_id == merchant_id and merchant.coordination_contact:
                return merchant.coordination_contact.recipient_reference
        return None
