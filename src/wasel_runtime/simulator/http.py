"""Thin loopback JSON transport. Contains no fake company business rules."""

import asyncio
import json
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from pydantic import ValidationError

from wasel_core.domain.accounts import AccountContextRequest
from wasel_core.domain.coordination import CancellationRejectionsRequest
from wasel_core.domain.coordination_reads import (
    ActiveCoordinationOrdersRequest,
    DelayEventsRequest,
)
from wasel_core.domain.creation import CompanyOrderCreationRequest
from wasel_core.domain.logistics import CompanyOrderReadRequest
from wasel_core.domain.lookup import CompanyOrderLookupRequest
from wasel_core.domain.order_change import (
    CompanyOrderChangeLookupRequest,
    CompanyOrderChangeRequest,
    OpenOrdersRequest,
)
from wasel_core.domain.pickup import PickupReadRequest
from wasel_core.domain.validation import CompanyOrderValidationRequest
from wasel_core.memory.errors import MemoryFailure
from wasel_runtime.simulator.company import SimulatedCompany

ROUTES = {
    "/v1/accounts/resolve": (AccountContextRequest, "resolve_account_context"),
    "/v1/orders/validate": (CompanyOrderValidationRequest, "validate_order"),
    "/v1/orders/create": (CompanyOrderCreationRequest, "create_order"),
    "/v1/orders/lookup": (CompanyOrderLookupRequest, "lookup_order"),
    "/v1/orders/open": (OpenOrdersRequest, "list_open_orders"),
    "/v1/orders/change": (CompanyOrderChangeRequest, "change_order"),
    "/v1/orders/change-lookup": (CompanyOrderChangeLookupRequest, "lookup_change"),
    "/v1/pickup/profile": (PickupReadRequest, "read_pickup_profile"),
    "/v1/pickup/orders": (PickupReadRequest, "list_orders_awaiting_pickup"),
    "/v1/orders/history": (CompanyOrderReadRequest, "read_order_history"),
    "/v1/orders/details": (CompanyOrderReadRequest, "read_order_details"),
    "/v1/coordination/delays": (DelayEventsRequest, "list_delay_events"),
    "/v1/coordination/active-orders": (
        ActiveCoordinationOrdersRequest,
        "list_active_coordination_orders",
    ),
    "/v1/coordination/rejections": (
        CancellationRejectionsRequest,
        "list_cancellation_rejections",
    ),
}
MAX_BODY_BYTES = 1024 * 1024


def make_server(settings):
    company = SimulatedCompany(settings)  # Snapshot fixture/configuration data once at startup.

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass  # Never log payloads, customer data or request URLs.

        def respond(self, status, payload):
            body = json.dumps({"simulated": True, **payload}, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            if self.path == "/health":
                self.respond(200, {"data": {"ready": True, "mode": "simulator"}})
            else:
                self.respond(404, {"error": {"code": "not_found", "message": "No simulator route"}})

        def do_POST(self):
            route = ROUTES.get(self.path)
            if route is None:
                self.respond(404, {"error": {"code": "not_found", "message": "No simulator route"}})
                return
            try:
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("JSON content type required")
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_BODY_BYTES:
                    raise ValueError("invalid body length")
                self.connection.settimeout(settings.timeout_seconds)
                request = route[0].model_validate_json(self.rfile.read(length))
                selected = company.for_scenario(self.headers.get("X-Wasel-Scenario"))
                result = asyncio.run(getattr(selected, route[1])(request))
                if (route[1] == "create_order" and selected.scenario.creation == "lost_reply") or (
                    route[1] == "change_order" and selected.scenario.change == "lost_reply"
                ):
                    # The fake company committed first. Really drop the transport acknowledgment.
                    self.close_connection = True
                    try:
                        self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    self.connection.close()
                    return
                self.respond(200, {"data": result.model_dump(mode="json")})
            except (ValidationError, ValueError, TimeoutError):
                self.respond(
                    400,
                    {
                        "error": {
                            "code": "invalid_input",
                            "message": "Invalid synthetic request or scenario",
                        }
                    },
                )
            except MemoryFailure:
                self.respond(
                    503,
                    {
                        "error": {
                            "code": "state_unavailable",
                            "message": "Synthetic state unavailable",
                        }
                    },
                )

    class IPv6Server(ThreadingHTTPServer):
        address_family = socket.AF_INET6

    server_type = IPv6Server if settings.host == "::1" else ThreadingHTTPServer
    return server_type((settings.host, settings.port), Handler)
