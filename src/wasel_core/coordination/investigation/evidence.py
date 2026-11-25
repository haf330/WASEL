"""Evidence identity and confirmation snapshots for the case investigator."""

import hashlib
import json

from wasel_core.coordination.watching import cancellation_opening, is_cancellation
from wasel_core.domain.coordination import InboundMessage, OutboundState


def version(values):
    return hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()[:16]


class EvidenceMixin:
    async def _load_confirm_values(self, tools):
        details = await tools._details()
        tools.open_detail_values = (
            details.model_dump(mode="json", exclude={"observed_at"}) if details else None
        )
        if details:
            current = details.current
            tools.confirm_values = {
                field: getattr(current, field) if getattr(current, field) is not None else "-"
                for field in ("customer_name", "customer_phone", "address", "order_price")
            }
            # Owner, 2026-11-25: the amount goes out with its currency, as one value.
            if current.currency and current.order_price is not None:
                tools.confirm_values["order_price"] = f"{current.order_price} {current.currency}"

    def _message_numbers(self, tools):
        events = self._events(tools, "open_message_identity")
        numbers = {e.data["message_id"]: e.data["number"] for e in events}
        for message in tools._messages():
            key = str(message.message_id)
            if key not in numbers:
                number = max(numbers.values(), default=0) + 1
                numbers[key] = number
                self._trace(tools.case, "open_message_identity", message_id=key, number=number)
        return numbers

    def _evidence_messages(self, tools, messages):
        numbers = self._message_numbers(tools)
        result = [
            {
                **view,
                "number": numbers[str(message.message_id)],
                "message_id": str(message.message_id),
                "thread_id": str(message.thread_id),
            }
            for view, message in zip(messages, tools._messages(), strict=True)
        ]
        if is_cancellation(tools.store, tools.case):
            opening = cancellation_opening(tools)
            result.insert(
                0,
                {
                    "number": 0,
                    "message_id": opening.statement.source_reference,
                    "from": "merchant",
                    "text": opening.statement.text,
                    "at": self._local(opening.statement.recorded_at),
                    "source": "cancellation_rejection",
                },
            )
        return result

    def _senders(self, tools):
        numbers = self._message_numbers(tools)
        people = tools._participants()
        steps = self._thread_steps(tools)
        result = (
            {0: {"from": "merchant", "source": "cancellation_rejection"}}
            if is_cancellation(tools.store, tools.case)
            else {}
        )
        for message in tools._messages():
            role = people[message.thread_id].role.value
            result[numbers[str(message.message_id)]] = {
                "from" if isinstance(message, InboundMessage) else "to": role,
                "message_id": str(message.message_id),
                "thread_id": str(message.thread_id),
                "who": tools.store.load_thread(message.thread_id).recipient.recipient_reference,
                "holder_step": steps.get(str(message.thread_id)),
            }
        return result

    def _notes_view(self, tools):
        # M157: a points-design decision writes no notes.
        events = [e for e in self._events(tools, "open_step") if e.data["step"].get("notes")]
        if not events:
            return []
        event = events[-1]
        senders = self._senders(tools)
        identities = self._events(tools, "open_message_identity")
        trace = tools.store.case_trace(tools.merchant_id, tools.case.case_id)
        legacy = bool(identities and trace.index(event) < trace.index(identities[0]))
        return [
            {
                **note,
                "interpretation": "model, not independently verified",
                "refs": [
                    {
                        "message": ref,
                        **(
                            {"unbound_legacy_reference": True}
                            if legacy and ref
                            else senders.get(ref, {})
                        ),
                    }
                    for ref in note["refs"]
                ],
            }
            for note in event.data["step"]["notes"]
        ]

    async def _send_text(self, tools, role, thread, text, key, kind, *, confirmation=False):
        before = tools.after_send_records
        if confirmation:
            values = dict(tools.confirm_values)
            # G7: the same record, made when staff confirm the send (message id added then).
            record = {
                "kind": "open_confirmation_sent",
                "data": {
                    "role": role.value,
                    "thread_id": str(thread.thread_id),
                    "values": values,
                    "version": version(values),
                },
            }
            tools.after_send_records = (*before, record)
        try:
            sent = await super()._send_text(
                tools, role, thread, text, key, kind, confirmation=confirmation
            )
        finally:
            tools.after_send_records = before
        tools.open_last_send = sent
        if confirmation and sent.state == OutboundState.SENT:
            values = dict(tools.confirm_values)
            self._trace(
                tools.case,
                "open_confirmation_sent",
                role=role.value,
                thread_id=str(thread.thread_id),
                message_id=str(sent.message_id),
                values=values,
                version=version(values),
            )
        return sent

    async def _read_confirmations(self, tools):
        sent = {e.data["thread_id"]: e for e in self._events(tools, "open_confirmation_sent")}
        read = {e.data["message_id"] for e in self._events(tools, "open_confirmation_read")}
        for message in tools._messages():
            if not isinstance(message, InboundMessage) or str(message.message_id) in read:
                continue
            snapshot = sent.get(str(message.thread_id))
            if snapshot is None or message.received_at < snapshot.recorded_at:
                continue
            result = await self._call(
                tools,
                "read_confirmation",
                {"details_sent": snapshot.data["values"], "reply": message.text},
            )
            self._trace(
                tools.case,
                "open_confirmation_read",
                thread_id=str(message.thread_id),
                message_id=str(message.message_id),
                version=snapshot.data["version"],
                read=result.model_dump(mode="json"),
            )

    def _confirmations_view(self, tools):
        result = []
        reads = self._events(tools, "open_confirmation_read")
        snapshots = {e.data["thread_id"]: e for e in self._events(tools, "open_confirmation_sent")}
        for thread, snapshot in snapshots.items():
            matching = [
                e
                for e in reads
                if e.data["thread_id"] == thread
                and e.data["version"] == snapshot.data["version"]
                and e.data["read"]["status"] != "not_addressed"
            ]
            reading = (
                matching[-1].data["read"]
                if matching
                else {"status": "no reply yet", "corrections": []}
            )
            current = snapshot.data["version"] == version(tools.confirm_values)
            result.append(
                {
                    "role": snapshot.data["role"],
                    "thread_id": thread,
                    "details_sent": snapshot.data["values"],
                    "version": snapshot.data["version"],
                    "status": reading["status"] if current else "record_changed_since_sent",
                    "status_for_sent_details": reading["status"],
                    "corrections": reading["corrections"],
                    "source_message_id": matching[-1].data["message_id"] if matching else None,
                }
                # M99: only present when someone said they cannot confirm a detail, so
                # earlier case files keep their exact shape.
                | ({"unconfirmed": reading["unconfirmed"]} if reading.get("unconfirmed") else {})
            )
        # Old cases without snapshots must not silently borrow current details.
        result += [
            {
                "role": e.data["role"],
                "thread_id": e.data["thread_id"],
                "status": "sent_snapshot_unavailable",
            }
            for e in self._events(tools, "confirmation_sent")
            if e.data["thread_id"] not in snapshots
        ]
        return result

    def _unconfirmed(self, tools, thread):
        if thread is None:
            return False
        rows = [
            r for r in self._confirmations_view(tools) if r["thread_id"] == str(thread.thread_id)
        ]
        return bool(rows and rows[-1]["status"] == "no reply yet")
