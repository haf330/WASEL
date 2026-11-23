"""Conforming local HTTP adapter. Creates/lookups never hide retries or reconciliation."""

import asyncio
import json
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from pydantic import ValidationError

from wasel_core.domain.accounts import AccountContextRequest, AccountContextResult
from wasel_core.domain.cases import OrderSubmission
from wasel_core.domain.coordination import (
    CancellationRejectionsRequest,
    CancellationRejectionsResult,
)
from wasel_core.domain.coordination_reads import (
    ActiveCoordinationOrdersRequest,
    ActiveCoordinationOrdersResult,
    DelayEventsRequest,
    DelayEventsResult,
)
from wasel_core.domain.creation import CompanyOrderCreationRequest, CompanyOrderCreationResult
from wasel_core.domain.logistics import (
    CompanyOrderDetailsResult,
    CompanyOrderHistoryResult,
    CompanyOrderReadRequest,
)
from wasel_core.domain.lookup import CompanyOrderLookupRequest, CompanyOrderLookupResult
from wasel_core.domain.order_change import (
    CompanyOrderChangeLookupRequest,
    CompanyOrderChangeLookupResult,
    CompanyOrderChangeRequest,
    CompanyOrderChangeResult,
    OpenOrdersRequest,
    OpenOrdersResult,
)
from wasel_core.domain.pickup import (
    AwaitingPickupOrdersResult,
    MerchantPickupProfileResult,
    PickupReadRequest,
)
from wasel_core.domain.records import utc_now
from wasel_core.domain.validation import CompanyOrderValidationRequest, CompanyOrderValidationResult


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class InvalidSimulatorResponse(ValueError):
    pass


class SimulatorHTTPClient:
    def __init__(
        self, base_url, *, scenario=None, timeout_seconds=5.0, read_retry_limit=0, clock=utc_now
    ):
        parsed = urlsplit(base_url)
        if (
            parsed.scheme != "http"
            or parsed.hostname not in ("127.0.0.1", "::1")
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path not in ("", "/")
        ):
            raise ValueError("simulator client requires a literal loopback HTTP origin")
        if (
            timeout_seconds <= 0
            or type(read_retry_limit) is not int
            or not 0 <= read_retry_limit <= 10
        ):
            raise ValueError("invalid local transport limits")
        self.base_url = base_url.rstrip("/")
        self.scenario = scenario
        self.timeout_seconds = timeout_seconds
        self.read_retry_limit = read_retry_limit
        self.clock = clock

    def _call(self, path, request, record_type):
        headers = {"Content-Type": "application/json"}
        if self.scenario is not None:
            headers["X-Wasel-Scenario"] = self.scenario
        http_request = Request(
            self.base_url + path, data=request.model_dump_json().encode(), headers=headers
        )
        opener = build_opener(ProxyHandler({}), _NoRedirect())
        try:
            with opener.open(http_request, timeout=self.timeout_seconds) as response:
                body = response.read(1024 * 1024 + 1)
                if len(body) > 1024 * 1024:
                    raise InvalidSimulatorResponse("oversized response")
                envelope = json.loads(body)
                if envelope.get("simulated") is not True:
                    raise InvalidSimulatorResponse("response is not explicitly simulated")
                result = record_type.model_validate(envelope["data"])
                if hasattr(result, "matches_request") and not result.matches_request(request):
                    raise InvalidSimulatorResponse("result does not match request")
                if isinstance(result, AccountContextResult) and result.context is not None:
                    if (
                        request.merchant_id is not None
                        and result.context.merchant_id != request.merchant_id
                    ):
                        raise InvalidSimulatorResponse("account selected a different merchant")
                return result
        except (
            KeyError,
            TypeError,
            AttributeError,
            ValidationError,
            json.JSONDecodeError,
        ) as error:
            raise InvalidSimulatorResponse("unusable simulator response") from error
        except HTTPError as error:
            if 500 <= error.code < 600:
                raise URLError("synthetic service unavailable") from error
            raise InvalidSimulatorResponse(
                "simulator returned no trustworthy operation result"
            ) from error

    async def resolve_account_context(self, request):
        request = AccountContextRequest.model_validate_json(request.model_dump_json())
        for attempt in range(self.read_retry_limit + 1):
            try:
                result = await asyncio.to_thread(
                    self._call, "/v1/accounts/resolve", request, AccountContextResult
                )
            except InvalidSimulatorResponse:
                return AccountContextResult(
                    status="invalid_company_data", reason="Unusable synthetic account response"
                )
            except (URLError, OSError, HTTPException):
                result = AccountContextResult(
                    status="temporarily_unavailable",
                    reason="Synthetic account transport unavailable",
                )
            if result.status != "temporarily_unavailable" or attempt == self.read_retry_limit:
                return result

    async def validate_order(self, request):
        request = CompanyOrderValidationRequest.model_validate_json(request.model_dump_json())
        for attempt in range(self.read_retry_limit + 1):
            fields = dict(
                draft_id=request.order.draft_id,
                input_fingerprint=request.fingerprint(),
                evaluated_at=self.clock(),
            )
            try:
                result = await asyncio.to_thread(
                    self._call, "/v1/orders/validate", request, CompanyOrderValidationResult
                )
            except InvalidSimulatorResponse:
                return CompanyOrderValidationResult(
                    **fields,
                    status="invalid_company_data",
                    reason="Unusable synthetic validation response",
                )
            except (URLError, OSError, HTTPException):
                result = CompanyOrderValidationResult(
                    **fields,
                    status="temporarily_unavailable",
                    reason="Synthetic validation transport unavailable",
                )
            if result.status != "temporarily_unavailable" or attempt == self.read_retry_limit:
                return result

    async def create_order(self, request):
        request = CompanyOrderCreationRequest.model_validate_json(request.model_dump_json())
        try:
            return await asyncio.to_thread(
                self._call, "/v1/orders/create", request, CompanyOrderCreationResult
            )
        except (InvalidSimulatorResponse, URLError, OSError, HTTPException):
            return CompanyOrderCreationResult(
                input_fingerprint=request.fingerprint(),
                submission=OrderSubmission(
                    status="unknown",
                    submission_reference=request.submission_reference,
                    submitted_order=request.order,
                    submitted_geo_resolution=request.geo_resolution,
                    country_context=request.country_context,
                    recorded_at=self.clock(),
                    reason="Synthetic creation transport did not establish the outcome",
                ),
            )

    async def lookup_order(self, request):
        request = CompanyOrderLookupRequest.model_validate_json(request.model_dump_json())
        fields = dict(
            submission_reference=request.creation_request.submission_reference,
            input_fingerprint=request.fingerprint(),
            evaluated_at=self.clock(),
        )
        try:
            return await asyncio.to_thread(
                self._call, "/v1/orders/lookup", request, CompanyOrderLookupResult
            )
        except InvalidSimulatorResponse:
            return CompanyOrderLookupResult(
                **fields, status="invalid_company_data", reason="Unusable synthetic lookup response"
            )
        except (URLError, OSError, HTTPException):
            return CompanyOrderLookupResult(
                **fields,
                status="temporarily_unavailable",
                reason="Synthetic lookup transport unavailable",
            )

    async def _read(self, path, request, record_type, label, identity):
        for attempt in range(self.read_retry_limit + 1):
            fields = dict(
                **identity,
                input_fingerprint=request.fingerprint(),
                evaluated_at=self.clock(),
            )
            try:
                result = await asyncio.to_thread(self._call, path, request, record_type)
            except InvalidSimulatorResponse:
                return record_type(
                    **fields,
                    status="invalid_company_data",
                    reason=f"Unusable synthetic {label} response",
                )
            except (URLError, OSError, HTTPException):
                result = record_type(
                    **fields,
                    status="temporarily_unavailable",
                    reason=f"Synthetic {label} transport unavailable",
                )
            if result.status != "temporarily_unavailable" or attempt == self.read_retry_limit:
                return result

    async def _pickup_read(self, path, request, record_type, label):
        request = PickupReadRequest.model_validate_json(request.model_dump_json())
        identity = {"merchant_id": request.account_context.merchant_id}
        return await self._read(path, request, record_type, label, identity)

    async def read_pickup_profile(self, request):
        return await self._pickup_read(
            "/v1/pickup/profile", request, MerchantPickupProfileResult, "pickup profile"
        )

    async def list_orders_awaiting_pickup(self, request):
        return await self._pickup_read(
            "/v1/pickup/orders", request, AwaitingPickupOrdersResult, "pickup orders"
        )

    async def read_order_history(self, request):
        request = CompanyOrderReadRequest.model_validate_json(request.model_dump_json())
        return await self._read(
            "/v1/orders/history",
            request,
            CompanyOrderHistoryResult,
            "order history",
            {"company_order_number": request.company_order_number},
        )

    async def read_order_details(self, request):
        request = CompanyOrderReadRequest.model_validate_json(request.model_dump_json())
        return await self._read(
            "/v1/orders/details",
            request,
            CompanyOrderDetailsResult,
            "order details",
            {"company_order_number": request.company_order_number},
        )

    async def list_cancellation_rejections(self, request):
        request = CancellationRejectionsRequest.model_validate_json(request.model_dump_json())
        return await self._read(
            "/v1/coordination/rejections",
            request,
            CancellationRejectionsResult,
            "cancellation rejections",
            {"merchant_id": request.account_context.merchant_id},
        )

    async def list_delay_events(self, request):
        request = DelayEventsRequest.model_validate_json(request.model_dump_json())
        return await self._read(
            "/v1/coordination/delays",
            request,
            DelayEventsResult,
            "delay events",
            {"merchant_id": request.account_context.merchant_id},
        )

    async def list_active_coordination_orders(self, request):
        request = ActiveCoordinationOrdersRequest.model_validate_json(request.model_dump_json())
        return await self._read(
            "/v1/coordination/active-orders",
            request,
            ActiveCoordinationOrdersResult,
            "active coordination orders",
            {"merchant_id": request.account_context.merchant_id},
        )

    async def list_open_orders(self, request):
        request = OpenOrdersRequest.model_validate_json(request.model_dump_json())
        identity = {"merchant_id": request.account_context.merchant_id}
        return await self._read(
            "/v1/orders/open", request, OpenOrdersResult, "open orders", identity
        )

    async def change_order(self, request):
        """One send; an unclear transport outcome is unknown and must be looked up (AM7)."""
        request = CompanyOrderChangeRequest.model_validate_json(request.model_dump_json())
        try:
            return await asyncio.to_thread(
                self._call, "/v1/orders/change", request, CompanyOrderChangeResult
            )
        except (InvalidSimulatorResponse, URLError, OSError, HTTPException):
            return CompanyOrderChangeResult(
                change_reference=request.change_reference,
                company_order_number=request.company_order_number,
                input_fingerprint=request.fingerprint(),
                status="unknown",
                recorded_at=self.clock(),
                reason="Synthetic change transport did not establish the outcome",
            )

    async def lookup_change(self, request):
        request = CompanyOrderChangeLookupRequest.model_validate_json(request.model_dump_json())
        fields = dict(
            change_reference=request.change_request.change_reference,
            input_fingerprint=request.fingerprint(),
            evaluated_at=self.clock(),
        )
        try:
            return await asyncio.to_thread(
                self._call, "/v1/orders/change-lookup", request, CompanyOrderChangeLookupResult
            )
        except InvalidSimulatorResponse:
            return CompanyOrderChangeLookupResult(
                **fields,
                status="invalid_company_data",
                reason="Unusable synthetic change lookup response",
            )
        except (URLError, OSError, HTTPException):
            return CompanyOrderChangeLookupResult(
                **fields,
                status="temporarily_unavailable",
                reason="Synthetic change lookup transport unavailable",
            )
