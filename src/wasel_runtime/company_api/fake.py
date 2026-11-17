"""A pretend Talabetak that follows WASEL's proposed contract (SV50, C1–C5). Invented data.

For tests and demos only: it is our guess at a company interface, not Talabetak's. It can
misbehave on purpose so the connection's plumbing is proven before any real access exists:
small pages, repeated events, failures with a retry delay, a dropped connection, data that
changes while being paged, and positions that are too old.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

START = "START"


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass
class Faults:
    """What goes wrong next. Each list is consumed one request at a time."""

    # HTTP codes for the next requests (any path), e.g. [503, 429]; 0 drops the connection.
    fail: list[int] = field(default_factory=list)
    retry_after_seconds: int = 1
    # Repeat the previous page's last event at the start of the next page.
    repeat_last_event: bool = False
    # Positions before this event sequence are no longer kept (410).
    oldest_kept_sequence: int = 0
    # Change a list's snapshot while it is being paged, this many times.
    change_snapshot: int = 0


class PretendTalabetak:
    def __init__(self, *, token: str = "test-token", page_size: int = 100, clock=None):
        self.token, self.page_size = token, page_size
        self.clock = clock or (lambda: datetime.now(UTC))
        self.faults = Faults()
        self.orders: dict[str, dict] = {}
        self.contacts: list[dict] = []
        self.events: list[dict] = []
        self.requests: list[str] = []
        self._snapshot = 1
        self._last_sent: dict | None = None

    # Invented data.

    def add_contact(self, contact_id, person_id, role, recipient, merchant_id, *, active=True):
        self.contacts.append(
            {
                "contact_id": contact_id,
                "person_id": person_id,
                "role": role,
                "display_name": person_id,
                "channel": "whatsapp",
                "recipient_reference": recipient,
                "active": active,
                "merchant_id": merchant_id,
            }
        )

    def add_order(self, number, merchant_id, *, details, delivery_branch_id=None, **links):
        self.orders[number] = {
            "merchant_id": merchant_id,
            "delivery_branch_id": delivery_branch_id,
            "details": details,
            "steps": [],
            "merchant_contact_id": links.get("merchant_contact_id"),
            "holder_contacts": links.get("holder_contacts", []),
            "registered_at": self.clock(),
        }

    def add_step(self, number, status, *, holder, reason=None, branch_id=None, event=None):
        order = self.orders[number]
        step = {
            "sequence": len(order["steps"]) + 1,
            "status": status,
            "detail": None,
            "holder": holder,
            "assigner": None,
            "occurred_at": _iso(self.clock()),
            "reason": reason,
            "branch_id": branch_id,
        }
        order["steps"].append(step)
        if event is not None:
            self.add_event(event, number, {"step_sequence": step["sequence"]})
        return step["sequence"]

    def add_event(self, kind, number, data):
        sequence = len(self.events) + 1
        self.events.append(
            {
                "schema_version": "1",
                "event_id": f"company-event-{sequence}",
                "sequence": sequence,
                "type": kind,
                "occurred_at": _iso(self.clock()),
                "company_order_number": number,
                "merchant_id": self.orders[number]["merchant_id"],
                "record_version": f"v{len(self.orders[number]['steps'])}",
                "source_reference": f"pretend:{kind}:{sequence}",
                "data": data,
            }
        )
        return sequence

    # The web interface.

    def app(self) -> FastAPI:
        app = FastAPI()

        @app.middleware("http")
        async def checks(request: Request, call_next):
            self.requests.append(request.url.path)
            if self.faults.fail and self.faults.fail[0] != 0:
                return self._error(self.faults.fail.pop(0), "temporarily_unavailable")
            if request.headers.get("authorization") != f"Bearer {self.token}":
                return self._error(401, "invalid_access")
            return await call_next(request)

        @app.get("/v1/coordination/orders")
        def active(merchant_id: str, cursor: str = START, limit: int = 100):
            items = [
                self._active(number, order)
                for number, order in self.orders.items()
                if order["merchant_id"] == merchant_id and order["steps"]
            ]
            return self._paged(items, "items", cursor, limit)

        @app.get("/v1/coordination/orders/{number}/history")
        def history(number: str, merchant_id: str, cursor: str = START, limit: int = 100):
            order = self.orders.get(number)
            if order is None or order["merchant_id"] != merchant_id or not order["steps"]:
                return self._error(404, "no_accessible_order")
            body = self._paged(order["steps"], "steps", cursor, limit)
            return body | {
                "company_order_number": number,
                "merchant_id": merchant_id,
                "delivery_branch_id": order["delivery_branch_id"],
                "merchant_contact_id": order["merchant_contact_id"],
                "holder_contacts": order["holder_contacts"],
                "delay_count": sum(s["status"] == "Delayed" for s in order["steps"]),
                "request_cancel_count": sum(
                    s["status"] == "Request Cancel" for s in order["steps"]
                ),
            }

        @app.get("/v1/coordination/orders/{number}/details")
        def details(number: str, merchant_id: str):
            order = self.orders.get(number)
            if order is None or order["merchant_id"] != merchant_id:
                return self._error(404, "no_accessible_order")
            return {
                "company_order_number": number,
                "merchant_id": merchant_id,
                "record_version": f"v{len(order['steps'])}",
                "observed_at": _iso(self.clock()),
                "current": order["details"],
                "originally_submitted": None,
            }

        @app.get("/v1/coordination/directory")
        def directory(merchant_id: str, cursor: str = START, limit: int = 100):
            mine = [c for c in self.contacts if c["merchant_id"] == merchant_id]
            return self._paged(mine, "contacts", cursor, limit) | {"branches": []}

        @app.get("/v1/coordination/events")
        def events(merchant_id: str, after: str = START, limit: int = 100):
            mine = [e for e in self.events if e["merchant_id"] == merchant_id]
            if after == "LATEST":  # the current position, without updates (CC6)
                last = mine[-1]["sequence"] if mine else 0
                return {
                    "merchant_id": merchant_id,
                    "events": [],
                    "next_cursor": f"cursor-{last}",
                    "has_more": False,
                }
            position = 0 if after == START else int(after.removeprefix("cursor-"))
            if after != START and position + 1 < self.faults.oldest_kept_sequence:
                return self._error(410, "cursor_expired")
            kept = [
                e
                for e in self.events
                if e["merchant_id"] == merchant_id
                and e["sequence"] > max(position, self.faults.oldest_kept_sequence - 1)
            ]
            fresh = kept[: min(limit, self.page_size)]
            page = fresh
            if self.faults.repeat_last_event and self._last_sent and fresh:
                page = [self._last_sent, *fresh]
            if fresh:
                self._last_sent = fresh[-1]
            last = fresh[-1]["sequence"] if fresh else position
            return {
                "merchant_id": merchant_id,
                "events": page,
                "next_cursor": f"cursor-{last}",
                "has_more": len(kept) > len(fresh),
            }

        return app

    def _active(self, number, order):
        step = order["steps"][-1]
        return {
            "company_order_number": number,
            "merchant_id": order["merchant_id"],
            "record_version": f"v{len(order['steps'])}",
            "first_registered_at": order["steps"][0]["occurred_at"],
            "delivery_branch_id": order["delivery_branch_id"],
            "current_branch_id": step["branch_id"],
            "current_step_sequence": step["sequence"],
            "current_status": step["status"],
            "last_step_at": step["occurred_at"],
        }

    def _paged(self, items, field_name, cursor, limit):
        start = 0 if cursor == START else int(cursor.removeprefix("page-"))
        size = min(limit, self.page_size)
        chunk = items[start : start + size]
        if self.faults.change_snapshot and start > 0:
            self.faults.change_snapshot -= 1
            self._snapshot += 1
        end = start + len(chunk)
        return {
            "snapshot_id": f"snapshot-{self._snapshot}",
            "observed_at": _iso(self.clock()),
            field_name: chunk,
            "next_cursor": f"page-{end}" if end < len(items) else None,
            "complete": True,
        }

    def _error(self, code, name):
        return JSONResponse(
            {
                "error": {
                    "code": name,
                    "message": "Pretend company error.",
                    "retryable": code in (429, 503),
                    "retry_after_seconds": self.faults.retry_after_seconds,
                    "request_id": f"pretend-{len(self.requests)}",
                }
            },
            status_code=code,
        )


class PretendTransport(httpx.ASGITransport):
    """Calls the pretend company in process; a 0 in `faults.fail` drops the connection."""

    def __init__(self, company: PretendTalabetak):
        super().__init__(app=company.app())
        self.company = company

    async def handle_async_request(self, request):
        if self.company.faults.fail and self.company.faults.fail[0] == 0:
            self.company.faults.fail.pop(0)
            raise httpx.ConnectError("pretend connection dropped", request=request)
        return await super().handle_async_request(request)
