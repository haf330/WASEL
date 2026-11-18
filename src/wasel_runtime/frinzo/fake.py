"""A pretend Frinzo that follows WASEL's proposed message contract (M1/M2, W1). Invented data.

For tests and demos only: it is our guess at Frinzo's interface, not Frinzo's (FZ1). It can
misbehave on purpose so the connection is proven before any real access exists: refuse,
fail before sending, send but lose the answer, and fail lookups. It also builds signed
webhook events the way WASEL expects them (FZ3).
"""

import hashlib
import hmac
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import uuid4

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass
class Faults:
    """What goes wrong next; each list is consumed one request at a time."""

    # HTTP codes for the next sends, before anything is sent; 0 drops the connection.
    send: list[int] = field(default_factory=list)
    # The next sends go out, but their answers are lost (a timeout after sending).
    lose_answer: int = 0
    # HTTP codes for the next lookups; 0 drops the connection.
    lookup: list[int] = field(default_factory=list)


class PretendFrinzo:
    def __init__(self, *, token="test-frinzo-token", secret="test-frinzo-secret", clock=None):
        self.token, self.secret = token, secret
        self.clock = clock or (lambda: datetime.now(UTC))
        self.faults = Faults()
        self.sent: dict[str, dict] = {}  # client_reference -> record
        self.requests: list[str] = []

    def app(self) -> FastAPI:
        app = FastAPI()

        def refused(code, message, status):
            return JSONResponse(
                {"error": {"code": code, "message": message, "retryable": status >= 500}},
                status_code=status,
            )

        @app.middleware("http")
        async def checks(request: Request, call_next):
            self.requests.append(f"{request.method} {request.url.path}")
            if request.headers.get("authorization") != f"Bearer {self.token}":
                return refused("unauthorized", "Missing or wrong credential.", 401)
            return await call_next(request)

        @app.post("/v1/messages")
        async def send(request: Request):
            if self.faults.send:
                status = self.faults.send.pop(0)
                return refused("temporarily_unavailable", "Pretend failure.", status)
            body = await request.json()
            if request.headers.get("idempotency-key") != body.get("client_reference"):
                return refused("invalid_input", "Idempotency-Key must match.", 422)
            if not body.get("text") or not body.get("recipient_reference"):
                return refused("invalid_input", "Text and recipient are required.", 422)
            reference = body["client_reference"]
            known = self.sent.get(reference)
            if known is not None:
                if known["request"] != body:
                    return refused("conflict", "This reference was used for another send.", 409)
                return JSONResponse(self._result(known), status_code=202)
            record = {
                "request": body,
                "provider_message_id": f"frinzo-out-{uuid4()}",
                "status": "accepted",
                "recorded_at": _iso(self.clock()),
                "reason": None,
            }
            self.sent[reference] = record
            return JSONResponse(self._result(record), status_code=202)

        @app.get("/v1/messages/by-client-reference/{reference}")
        def lookup(reference: str):
            if self.faults.lookup:
                status = self.faults.lookup.pop(0)
                return refused("temporarily_unavailable", "Pretend lookup failure.", status)
            record = self.sent.get(reference)
            if record is None:
                return refused("not_found", "No send with this reference.", 404)
            return self._result(record)

        return app

    def _result(self, record) -> dict:
        return {
            "client_reference": record["request"]["client_reference"],
            "provider_message_id": record["provider_message_id"],
            "status": record["status"],
            "recorded_at": record["recorded_at"],
            "reason": record["reason"],
        }

    # Webhook events, signed as WASEL expects (FZ3).

    def signed(self, event: dict, *, secret=None) -> tuple[bytes, dict]:
        body = json.dumps(event).encode()
        digest = hmac.new((secret or self.secret).encode(), body, hashlib.sha256).hexdigest()
        return body, {"X-Frinzo-Signature": f"sha256={digest}", "Content-Type": "application/json"}

    def event(self, kind: str, data: dict, *, occurred_at=None, event_id=None) -> dict:
        return {
            "schema_version": "1",
            "event_id": event_id or f"frinzo-event-{uuid4()}",
            "type": kind,
            "occurred_at": _iso(occurred_at or self.clock()),
            "business_number_id": "TEST_BUSINESS_NUMBER",
            "conversation_id": "frinzo-conversation-test",
            "data": data,
        }

    def incoming(self, sender, text="", *, choice=None, reply_to=None, kind=None, **options):
        data = {
            "message_id": f"frinzo-in-{uuid4()}",
            "sender_reference": sender,
            "kind": kind or ("choice" if choice else "text"),
            "text": text,
            "reply_to_message_id": reply_to,
            "choice_id": choice,
        }
        return self.event("message.received", data, **options)

    def staff_sent(self, recipient, text, *, message_id=None, **options):
        data = {
            "message_id": message_id or f"frinzo-staff-{uuid4()}",
            "recipient_reference": recipient,
            "staff_id": "STAFF-TEST-1",
            "origin": "frinzo_inbox",
            "text": text,
        }
        return self.event("message.staff_sent", data, **options)

    def status(self, client_reference, status, reason=None, **options):
        record = self.sent.get(client_reference)
        data = {
            "client_reference": client_reference,
            "provider_message_id": record["provider_message_id"] if record else None,
            "status": status,
            "reason": reason,
        }
        if record is not None:
            record["status"], record["reason"] = status, reason
        return self.event("message.status_changed", data, **options)

    def assignment(self, person, assigned_to_kind, version=1, **options):
        data = {
            "person_reference": person,
            "assignment_version": version,
            "assigned_to_kind": assigned_to_kind,
            "assigned_to_reference": "STAFF-TEST-1" if assigned_to_kind == "staff" else None,
            "changed_by": "STAFF-TEST-1",
        }
        return self.event("conversation.assignment_changed", data, **options)


class PretendFrinzoTransport(httpx.ASGITransport):
    """Calls the pretend Frinzo in process. A 0 fault drops the connection; `lose_answer`
    lets the send happen and then times out, so WASEL cannot know it went out."""

    def __init__(self, frinzo: PretendFrinzo):
        super().__init__(app=frinzo.app())
        self.frinzo = frinzo

    async def handle_async_request(self, request):
        faults = self.frinzo.faults
        is_send = request.method == "POST" and request.url.path == "/v1/messages"
        queue = faults.send if is_send else faults.lookup
        if queue and queue[0] == 0:
            queue.pop(0)
            raise httpx.ConnectError("pretend connection dropped", request=request)
        response = await super().handle_async_request(request)
        if is_send and faults.lose_answer:
            faults.lose_answer -= 1
            raise httpx.ReadTimeout("pretend answer lost after sending", request=request)
        return response
