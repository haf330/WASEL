"""WASEL's messages through Frinzo (owner decisions FZ1–FZ8, 2026-11-18).

Built against WASEL's proposed format (M1/M2/W1 in the Talabetak package), not Frinzo's real
one, which is not known yet (FZ1). Only this module knows the format.

Sending (M1/M2). Each message is one logical send with WASEL's own reference (its message
reference), also sent as the `Idempotency-Key`. A clear answer is final: accepted, or failed
with Frinzo's reason. When the answer is lost or only says "try later", WASEL cannot know
whether the message went out, so it asks Frinzo by that reference (FZ2). Found: that result.
Not found: one more send with the same reference. Anything else: "unknown", never resent,
and listed on the operations page. Every send and its last known result is saved.

Receiving (W1). Each event must carry a signature made with the shared secret over the exact
body (FZ3). It is saved before it is answered, then handled from the saved copy, so a
restart finishes what was received. Repeated events are ignored by their id.
- `message.received`: text and button choices go to the service like any channel message.
  Older than 24 hours: not answered, left for staff, listed (CC8/FZ5). Handled more than an
  hour late: the next message to that person is preceded by a short apology (FZ5). Other
  kinds (photos, voice) are left for staff and listed.
- `message.staff_sent`: a staff member wrote to that person, so WASEL pauses for them (SN2,
  FZ4). An echo of WASEL's own send is ignored.
- `conversation.assignment_changed`: recorded only, until the working rule is agreed (FZ4).
- `message.status_changed`: the result is saved on that send; failures are listed (FZ6).
"""

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

import httpx

from wasel_core import tracing
from wasel_core.bidi import numbers_in_order
from wasel_core.concurrency import KeyedLocks
from wasel_core.domain.messaging import MessageSendResult, MessageStatus, TextMessage
from wasel_core.domain.records import utc_now
from wasel_runtime.channel import MENU_CHOICES, LocalChannel, valid_signature

log = logging.getLogger("wasel.frinzo")

APOLOGY = "Sorry for the late reply.\n\nنعتذر عن التأخر في الرد."
STATUSES = {s.value for s in MessageStatus}
DEFINITE_REFUSALS = {400, 401, 403, 404, 409, 422}
# The company menu's two options, as WASEL's proposed format names them (not yet Frinzo's).


class Uncertain(Exception):
    """The send may or may not have gone out."""


def _parse_time(value) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


class FrinzoChannel(LocalChannel):
    def __init__(self, database, settings, *, token, secret, clock=None, transport=None):
        super().__init__(database, clock)
        if not token or not secret:
            raise ValueError("missing_credentials: the Frinzo token and webhook secret are needed")
        self.settings, self.token, self.secret = settings, token, secret
        self.transport = transport  # tests pass the pretend Frinzo
        self._claim_lock = threading.Lock()
        self._inflight_events: set[str] = set()
        self._send_locks = KeyedLocks(level=None, name="frinzo-send")

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.settings.base_url.rstrip("/"),
            timeout=self.settings.timeout_seconds,
            transport=self.transport,
            headers={"Authorization": f"Bearer {self.token}"},
        )

    async def send_text(self, request: TextMessage) -> MessageSendResult:
        person = request.recipient.recipient_reference
        with self._send_locks.hold(person):
            if self._owes_apology(person):
                apology = TextMessage(
                    message_reference=uuid5(NAMESPACE_URL, f"apology:{request.message_reference}"),
                    recipient=request.recipient,
                    text=APOLOGY,
                )
                await self._deliver(apology)
                self._clear_apology(person)
            return await self._deliver(request)

    async def _deliver(self, request: TextMessage) -> MessageSendResult:
        # Tracing 2c: the Frinzo call, its check after an unclear answer, and its result.
        with tracing.step(
            "frinzo_send", layer="channel", message=str(request.message_reference)
        ) as span:
            result = await self._deliver_once(request, span)
            span.set_attribute("wasel.send_status", str(result.status))
            if result.status in (MessageStatus.FAILED, MessageStatus.UNKNOWN):
                tracing.fail(
                    span,
                    source="send",
                    raw="failed" if result.status == MessageStatus.FAILED else "unknown",
                )
                span.set_attribute("wasel.send_detail", (result.reason or "")[:300])
            return result

    async def _deliver_once(self, request: TextMessage, span) -> MessageSendResult:
        reference = str(request.message_reference)
        body = {
            "client_reference": reference,
            "business_number_id": self.settings.business_number_id,
            "recipient_reference": request.recipient.recipient_reference,
            # Owner, 2026-11-25: numbers stay in reading order on Arabic lines.
            "text": numbers_in_order(request.text),
            "choices": [
                {"choice_id": c.choice_id, "title": c.title, "description": c.description}
                for c in request.choices
            ],
        }
        try:
            status, provider_id, reason = await self._send_once_or_check(reference, body)
        except Exception as error:  # never let a channel fault look like a clean send
            status, provider_id, reason = "unknown", None, f"{type(error).__name__}: {error}"
        self._record_send(reference, request, status, provider_id, reason)
        if status in ("accepted", "delivered") and provider_id:
            self.save_sent(provider_id, request)
            return MessageSendResult(
                message_reference=request.message_reference,
                input_fingerprint=request.fingerprint(),
                status=MessageStatus(status),
                recorded_at=utc_now(),
                provider_reference=provider_id,
            )
        if status in ("accepted", "delivered"):  # Frinzo gave no id: treat as not confirmed
            status, reason = "unknown", "accepted without a Frinzo message id"
        log.warning("Frinzo send %s is %s: %s", reference, status, reason)
        return MessageSendResult(
            message_reference=request.message_reference,
            input_fingerprint=request.fingerprint(),
            status=MessageStatus(status if status in STATUSES else "unknown"),
            recorded_at=utc_now(),
            reason=(reason or status)[:300],
        )

    async def _send_once_or_check(self, reference, body):
        """FZ2: send; after a lost or "try later" answer, look it up; resend once only when
        Frinzo says it has no send with this reference."""
        async with self._client() as client:
            for attempt in (1, 2):
                try:
                    return await self._post(client, reference, body)
                except Uncertain as why:
                    found = await self._lookup(client, reference)
                    tracing.current().add_event(
                        "unclear_answer_checked",
                        {"try": attempt, "reason": str(why)[:200], "found": str(found)[:40]},
                    )
                    if found == "not_found" and attempt == 1:
                        continue
                    if found == "not_found":
                        return "unknown", None, f"not sent after one retry ({why})"
                    if found is None:
                        return "unknown", None, f"could not confirm the send ({why})"
                    return found
        return "unknown", None, "could not confirm the send"

    async def _post(self, client, reference, body):
        try:
            response = await client.post(
                "/v1/messages", json=body, headers={"Idempotency-Key": reference}
            )
        except httpx.HTTPError as error:
            raise Uncertain(f"{type(error).__name__}") from None
        if response.status_code in (200, 202):
            return self._result(response)
        reason = self._error(response)
        if response.status_code in DEFINITE_REFUSALS:
            return "failed", None, reason
        raise Uncertain(reason)

    async def _lookup(self, client, reference):
        """The send's result, "not_found", or None when Frinzo cannot tell us."""
        try:
            response = await client.get(f"/v1/messages/by-client-reference/{reference}")
        except httpx.HTTPError:
            return None
        if response.status_code == 404:
            return "not_found"
        if response.status_code != 200:
            return None
        try:
            return self._result(response)
        except (ValueError, KeyError):
            return None

    @staticmethod
    def _result(response):
        data = response.json()
        status = data.get("status")
        if status not in STATUSES:
            return "unknown", data.get("provider_message_id"), f"unexpected status {status!r}"
        return status, data.get("provider_message_id"), data.get("reason")

    @staticmethod
    def _error(response) -> str:
        try:
            error = response.json().get("error", {})
            return f"HTTP {response.status_code} {error.get('code')}: {error.get('message')}"
        except (ValueError, AttributeError):
            return f"HTTP {response.status_code}"

    def _record_send(self, reference, request, status, provider_id, reason) -> None:
        recipient = request.recipient.recipient_reference
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO frinzo_sends (client_reference,recipient,provider_message_id,status,"
                "reason,updated_at) VALUES (?,?,?,?,?,?) ON CONFLICT(client_reference) DO UPDATE "
                "SET provider_message_id=excluded.provider_message_id, status=excluded.status, "
                "reason=excluded.reason, updated_at=excluded.updated_at",
                (reference, recipient, provider_id, status, reason, self.clock().isoformat()),
            )

    # Apologies (FZ5).

    def _owes_apology(self, person) -> bool:
        with self.database.transaction() as con:
            row = con.execute("SELECT 1 FROM frinzo_apologies WHERE person=?", (person,))
            return row.fetchone() is not None

    def _clear_apology(self, person) -> None:
        with self.database.transaction(write=True) as con:
            con.execute("DELETE FROM frinzo_apologies WHERE person=?", (person,))

    def receive(self, body: bytes, signature: str | None) -> dict:
        """Check and save one webhook event. Raises PermissionError or ValueError."""
        if not valid_signature(self.secret, body, signature):
            raise PermissionError("bad signature")
        event = json.loads(body)
        if not isinstance(event, dict):
            raise ValueError("an event is a JSON object")
        event_id, kind = event.get("event_id"), event.get("type")
        data = event.get("data")
        if not isinstance(event_id, str) or not event_id or len(event_id) > 200:
            raise ValueError("event_id is required")
        if not isinstance(kind, str) or not isinstance(data, dict):
            raise ValueError("type and data are required")
        person = data.get("sender_reference") or data.get("recipient_reference")
        person = person or data.get("person_reference")
        with self.database.transaction(write=True) as con:
            inserted = con.execute(
                "INSERT OR IGNORE INTO frinzo_events (event_id,type,person,occurred_at,"
                "received_at,payload) VALUES (?,?,?,?,?,?)",
                (
                    event_id,
                    kind,
                    str(person)[:200] if person else None,
                    event.get("occurred_at"),
                    self.clock().isoformat(),
                    body.decode(),
                ),
            ).rowcount
        return {"event_id": event_id, "status": "received" if inserted else "duplicate"}

    def handle_saved(self, service) -> int:
        """Handle every saved event not yet handled, oldest first per person."""
        from wasel_runtime.http import ChannelEvent, deliver

        with self._claim_lock:
            with self.database.transaction() as con:
                rows = con.execute(
                    "SELECT event_id, person, payload FROM frinzo_events WHERE handled_at IS NULL "
                    "ORDER BY received_at, rowid"
                ).fetchall()
            groups: dict[str, list] = {}
            claimed_ids: list[str] = []
            for row in rows:
                event_id = row["event_id"]
                if event_id in self._inflight_events:
                    continue
                self._inflight_events.add(event_id)
                claimed_ids.append(event_id)
                group_key = row["person"] or f"event:{event_id}"
                groups.setdefault(group_key, []).append(row)
        if not claimed_ids:
            return 0

        def run_group(group_rows: list) -> int:
            count = 0
            for row in group_rows:
                event = json.loads(row["payload"])
                try:
                    outcome = self._handle(service, event, ChannelEvent, deliver)
                except Exception as error:
                    log.exception("Frinzo event %s not handled", row["event_id"])
                    outcome = f"error: {type(error).__name__}"
                with self.database.transaction(write=True) as con:
                    con.execute(
                        "UPDATE frinzo_events SET outcome=?, handled_at=? WHERE event_id=?",
                        (outcome[:300], self.clock().isoformat(), row["event_id"]),
                    )
                count += 1
            return count

        try:
            batches = list(groups.values())
            if len(batches) == 1:
                return run_group(batches[0])
            turn_workers = getattr(service.settings.service, "max_turn_workers", 8)
            limit = max(1, min(len(batches), turn_workers))
            with ThreadPoolExecutor(max_workers=limit, thread_name_prefix="wasel-frinzo") as pool:
                futures = [pool.submit(run_group, batch) for batch in batches]
                return sum(future.result() for future in as_completed(futures))
        finally:
            with self._claim_lock:
                self._inflight_events.difference_update(claimed_ids)

    def _handle(self, service, event, ChannelEvent, deliver) -> str:
        kind, data = event["type"], event["data"]
        if kind == "message.received":
            return self._incoming(service, event, data, ChannelEvent, deliver)
        if kind == "message.staff_sent":
            if self._is_own(data.get("message_id"), data.get("client_reference")):
                return "own_message"
            person = data.get("recipient_reference")
            text = (data.get("text") or "").strip() or "[staff message]"
            message_id = data.get("message_id") or event["event_id"]
            channel_event = ChannelEvent(
                sender=person, message_id=message_id, kind="staff_message", text=text[:6000]
            )
            return "paused: " + deliver(service, channel_event).route
        if kind == "conversation.assignment_changed":
            return "recorded"  # FZ4: no effect until the working rule is agreed
        if kind == "message.status_changed":
            return self._status(data)
        return "ignored: unknown type"

    def _incoming(self, service, event, data, ChannelEvent, deliver) -> str:
        person = data.get("sender_reference")
        if not person:
            return "ignored: no sender"
        sent_at = _parse_time(event.get("occurred_at"))
        age = self.clock() - sent_at if sent_at else timedelta(0)
        if age > timedelta(hours=self.settings.answer_hours):
            return "too_old: left for staff"  # CC8 / FZ5
        message_kind = data.get("kind")
        text = (data.get("text") or "").strip()
        choice = data.get("choice_id")
        if message_kind == "choice" and choice in MENU_CHOICES:
            # Assumption until Frinzo's menu is known: the company menu arrives as a choice.
            fields = {"kind": "menu", "menu": MENU_CHOICES[choice]}
        elif message_kind == "choice" and choice:
            fields = {"kind": "tap", "choice": str(choice)[:200]}
        elif message_kind == "text" and text:
            fields = {"kind": "text", "text": text[:6000]}
        else:
            return "unsupported: left for staff"
        if age > timedelta(minutes=self.settings.apology_minutes):
            with self.database.transaction(write=True) as con:
                con.execute(
                    "INSERT OR IGNORE INTO frinzo_apologies (person,since) VALUES (?,?)",
                    (person, self.clock().isoformat()),
                )
        reply_to = data.get("reply_to_message_id")
        channel_event = ChannelEvent(
            sender=str(person)[:200],
            message_id=str(data.get("message_id") or event["event_id"])[:200],
            reply_to=str(reply_to)[:200] if reply_to else None,
            **fields,
        )
        return "delivered: " + deliver(service, channel_event).route

    def _is_own(self, provider_id, client_reference) -> bool:
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT 1 FROM frinzo_sends WHERE provider_message_id=? OR client_reference=?",
                (provider_id, client_reference),
            ).fetchone()
        return row is not None

    def _status(self, data) -> str:
        status = data.get("status")
        if status not in STATUSES:
            return "ignored: unknown status"
        with self.database.transaction(write=True) as con:
            changed = con.execute(
                "UPDATE frinzo_sends SET status=?, reason=?, updated_at=?, "
                "provider_message_id=COALESCE(provider_message_id, ?) "
                "WHERE client_reference=? OR provider_message_id=?",
                (
                    status,
                    data.get("reason"),
                    self.clock().isoformat(),
                    data.get("provider_message_id"),
                    data.get("client_reference"),
                    data.get("provider_message_id"),
                ),
            ).rowcount
        return f"status {status}" if changed else "ignored: unknown send"

    # Operations page (FZ2, FZ5, FZ6).

    def problems(self, limit: int = 50) -> dict:
        with self.database.transaction() as con:
            sends = con.execute(
                "SELECT client_reference, recipient, status, reason, updated_at FROM frinzo_sends "
                "WHERE status IN ('unknown','failed') ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            left = con.execute(
                "SELECT event_id, person, occurred_at, outcome FROM frinzo_events WHERE "
                "outcome LIKE 'too_old%' OR outcome LIKE 'unsupported%' OR outcome LIKE 'error%' "
                "ORDER BY received_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return {
            "sends": [dict(row) for row in sends],
            "left_for_staff": [dict(row) for row in left],
        }
