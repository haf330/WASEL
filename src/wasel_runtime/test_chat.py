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

import threading
from datetime import timedelta

from wasel_core.domain.logistics import ParcelHolder
from wasel_core.domain.messaging import MessageRecipient
from wasel_runtime.operations import Operations

TEST_HOLDER = ParcelHolder(kind="virtual", reference="test-chat-line", display_name="Test line")
MAX_HOURS = 240


class TestChat:
    __test__ = False  # not a pytest class

    def __init__(self, service, channel):
        company = service.company
        if not hasattr(company, "state") or not hasattr(company, "coordination"):
            raise ValueError("The test chat needs the simulated company.")
        self.service, self.channel, self.company = service, channel, company
        self.operations = Operations(service)
        self._typed: list[dict] = []
        self._lock = threading.Lock()

    # What the page shows.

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

    def typed(self, sender: str, text: str) -> None:
        with self._lock:
            self._typed.append({"sender": sender, "text": text, "at": self.service.clock()})

    def conversation(self, sender: str) -> list[dict]:
        sent = self.channel.sent(recipient=f"whatsapp:{sender}", limit=500)
        entries = [
            {
                "who": "wasel",
                "text": message["text"],
                "choices": message["choices"],
                "reference": message["reference"],
                "at": message["sent_at"],
            }
            for message in sent
        ]
        with self._lock:
            entries += [
                {"who": "person", "text": item["text"], "at": item["at"].isoformat()}
                for item in self._typed
                if item["sender"] == sender
            ]
        return sorted(entries, key=lambda entry: entry["at"])

    def state(self, sender: str) -> dict:
        service = self.service
        person = MessageRecipient(channel="whatsapp", recipient_reference=sender)
        memory = service.memory
        active = memory.active(person)
        staff = memory.staff_until(person)
        health = service.health()
        with self.company.state.transaction() as con:
            orders = [
                {"number": row["number"], "merchant": row["merchant"]}
                for row in con.execute("SELECT number, merchant FROM orders ORDER BY rowid")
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

    def control(self, action: str, values: dict) -> str:
        if action == "run_now":
            return self._run_now()
        if action == "advance":
            hours = float(values.get("hours", 0))
            if not 0 < hours <= MAX_HOURS:
                raise ValueError(f"Move the clock by more than 0 and at most {MAX_HOURS} hours.")
            self.company.state.advance(int(timedelta(hours=hours).total_seconds()))
            due = self.service.runtime.run_due()
            return f"Clock moved {hours:g} h; {due} timed actions. " + self._run_now()
        if action == "website_order":
            merchant = self._merchant(values)
            number = self.company.state.add_portal_order(merchant)
            return f"Website order {number} added for {merchant}."
        if action == "delay":
            number = self._order(values)
            reason = str(values.get("reason") or "Invented delay")[:300]
            self.company.coordination.add_step(number, "Delayed", holder=TEST_HOLDER, reason=reason)
            return f"Order {number} marked Delayed. " + self._run_now()
        if action == "cancel_rejected":
            number = self._order(values)
            reply = str(values.get("reply") or "Invented reason for rejecting the cancel")[:300]
            merchant = self._merchant_of(number)
            contact = self._contact(merchant) or str(values.get("sender") or "")
            if not contact:
                raise ValueError("No contact is known for this merchant.")
            coordination = self.company.coordination
            coordination.add_step(number, "Request Cancel", holder=TEST_HOLDER)
            coordination.reject_cancellation(number, reply, contact)
            return f"Cancel request on {number} rejected by the company. " + self._run_now()
        raise ValueError("Unknown test control.")

    def _run_now(self) -> str:
        service = self.service
        handled = service.runtime.run_bursts(force=True)
        service.work_once()
        service.coordinate_once()
        return f"Handled {handled} waiting bursts and ran background work."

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
