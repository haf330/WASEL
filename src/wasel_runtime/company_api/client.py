"""A company connection over WASEL's proposed contract (SV50; C1–C5 in the workspace's
Talabetak coordination package). Read-only. No Talabetak interface is verified: when their
real access route is known, only this translation layer should change, not the agent.

Every read ends in one of the agreed results: found, no information, access denied,
temporarily unavailable or invalid company data. Short failures are retried a bounded number
of times, waiting as long as the company asks (up to a ceiling). Nothing is guessed: a value
the company does not give stays missing, and a record that cannot be translated fails the
whole read instead of being skipped.
"""

import asyncio
import threading
from collections.abc import Callable
from datetime import datetime

import httpx
from pydantic import ValidationError

from wasel_core import tracing
from wasel_core.domain.company_events import (
    LATEST,
    CompanyEvent,
    CompanyEventKind,
    CompanyEventsPage,
    CompanyEventsRequest,
)
from wasel_core.domain.coordination import CancellationRejection
from wasel_core.domain.coordination_reads import (
    ActiveCoordinationOrder,
    ActiveCoordinationOrdersRequest,
    ActiveCoordinationOrdersResult,
)
from wasel_core.domain.logistics import (
    CompanyOrderDetails,
    CompanyOrderDetailsResult,
    CompanyOrderHistory,
    CompanyOrderHistoryResult,
    CompanyOrderReadRequest,
    HolderContact,
    LogisticsReadStatus,
    OrderDetails,
    OrderStep,
    ParcelHolder,
)
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.domain.records import utc_now

KINDS = {kind.value: kind for kind in CompanyEventKind if kind != CompanyEventKind.OTHER}
RETRYABLE = {429, 500, 502, 503, 504}
MAX_PAGES = 50  # per paged read; a longer list is reported as temporarily unavailable


class ReadFailed(Exception):
    def __init__(self, status: LogisticsReadStatus, reason: str, *, expired: bool = False):
        super().__init__(reason)
        self.status, self.reason, self.expired = status, reason, expired


def _when(value) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


class ContractCompany:
    """Reads company records for coordination through the proposed contract.

    `accounts` answers `resolve_account_context` (accounts are a separate port). `transport`
    lets tests use the pretend company without a network."""

    def __init__(
        self,
        base_url: str,
        token: str,
        accounts,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = 15,
        retries: int = 2,
        longest_wait_seconds: float = 30,
        directory_seconds: float = 300,
        clock: Callable[[], datetime] = utc_now,
        pause=asyncio.sleep,
    ) -> None:
        self.base_url, self.token, self.accounts = base_url.rstrip("/"), token, accounts
        self.transport, self.timeout_seconds = transport, timeout_seconds
        self.retries, self.longest_wait_seconds = retries, longest_wait_seconds
        self.directory_seconds, self.clock, self.pause = directory_seconds, clock, pause
        self._directory_lock = threading.Lock()
        self._directory: dict[str, dict[str, MessageRecipient]] = {}
        self._directory_at: dict[str, datetime] = {}

    async def resolve_account_context(self, request):
        return await self.accounts.resolve_account_context(request)

    async def _get(self, path: str, params: dict) -> dict:
        """One read, retried on short failures. Raises ReadFailed with the agreed result."""
        # Tracing 2c: one step per read, one child step per try; ids, not tokens, are recorded.
        with tracing.step(
            "company_read",
            layer="company_api",
            **{"url.path": path, "wasel.order": params.get("company_order_number")},
        ) as read:
            try:
                body = await self._get_tries(path, params, read)
            except ReadFailed as failure:
                read.set_attribute("wasel.read_status", str(failure.status))
                read.set_attribute("wasel.read_reason", failure.reason)
                raise
            return body

    async def _get_tries(self, path: str, params: dict, read) -> dict:
        for attempt in range(self.retries + 1):
            last = attempt == self.retries
            wait = None
            with tracing.step("company_try", layer="company_api") as one:
                tracing.attempt(one, attempt + 1, of=self.retries + 1)
                try:
                    async with httpx.AsyncClient(
                        base_url=self.base_url,
                        transport=self.transport,
                        timeout=self.timeout_seconds,
                        trust_env=False,
                        follow_redirects=False,
                    ) as client:
                        response = await client.get(
                            path,
                            params=params,
                            headers={"Authorization": "Bearer " + self.token},
                        )
                except (httpx.TimeoutException, httpx.TransportError) as error:
                    if last:
                        raise ReadFailed(
                            LogisticsReadStatus.TEMPORARILY_UNAVAILABLE, "connection_failed"
                        ) from None
                    tracing.fail(one, error, source="exception", raw="ReadFailed")
                    wait = min(2**attempt, self.longest_wait_seconds)
                else:
                    code = response.status_code
                    one.set_attribute("http.response.status_code", code)
                    if code == 200:
                        try:
                            body = response.json()
                        except ValueError:
                            raise ReadFailed(
                                LogisticsReadStatus.INVALID_COMPANY_DATA, "not_json"
                            ) from None
                        if not isinstance(body, dict):
                            raise ReadFailed(
                                LogisticsReadStatus.INVALID_COMPANY_DATA, "not_an_object"
                            )
                        return body
                    error = self._error(response)
                    if not (code in RETRYABLE and not last):
                        raise self._failure(code, error)
                    tracing.fail(one, source="exception", raw="ReadFailed")
                    found = error.get("retry_after_seconds")
                    found = found if isinstance(found, int | float) and found >= 0 else 2**attempt
                    wait = min(found, self.longest_wait_seconds)
            read.add_event("retry_wait", {"seconds": float(wait), "after_try": attempt + 1})
            await self.pause(wait)
        raise AssertionError("unreachable")

    @staticmethod
    def _error(response) -> dict:
        try:
            error = response.json().get("error", {})
        except (ValueError, AttributeError):
            return {}
        return error if isinstance(error, dict) else {}

    @staticmethod
    def _failure(code: int, error: dict) -> ReadFailed:
        reason = str(error.get("code") or f"http_{code}")[:80]
        if code in (401, 403):
            return ReadFailed(LogisticsReadStatus.ACCESS_DENIED, reason)
        if code == 404:
            return ReadFailed(LogisticsReadStatus.NO_INFORMATION, reason)
        if code == 410:
            return ReadFailed(LogisticsReadStatus.NO_INFORMATION, "cursor_expired", expired=True)
        if code in RETRYABLE:
            return ReadFailed(LogisticsReadStatus.TEMPORARILY_UNAVAILABLE, reason)
        return ReadFailed(LogisticsReadStatus.INVALID_COMPANY_DATA, reason)

    async def _pages(self, path: str, params: dict, field: str) -> tuple[dict, list]:
        """All pages of one snapshot. A snapshot that changes while paging is read again once."""
        for _ in range(2):
            items, first, cursor, snapshot = [], None, "START", None
            for _ in range(MAX_PAGES):
                body = await self._get(path, params | {"cursor": cursor})
                first = first or body
                if snapshot is not None and body.get("snapshot_id") != snapshot:
                    break  # the company's data changed between pages
                snapshot = body.get("snapshot_id")
                page = body.get(field)
                if not isinstance(page, list):
                    raise ReadFailed(LogisticsReadStatus.INVALID_COMPANY_DATA, f"no_{field}")
                items += page
                cursor = body.get("next_cursor")
                if cursor is None:
                    if body.get("complete") is False:
                        raise ReadFailed(
                            LogisticsReadStatus.TEMPORARILY_UNAVAILABLE, "incomplete_snapshot"
                        )
                    return first, items
            else:
                raise ReadFailed(LogisticsReadStatus.TEMPORARILY_UNAVAILABLE, "too_many_pages")
        raise ReadFailed(LogisticsReadStatus.TEMPORARILY_UNAVAILABLE, "snapshot_kept_changing")

    # C4: contacts, cached for a few minutes.

    async def _contacts(self, merchant_id: str) -> dict[str, MessageRecipient]:
        with self._directory_lock:
            at = self._directory_at.get(merchant_id)
            if at is not None and (self.clock() - at).total_seconds() < self.directory_seconds:
                return dict(self._directory[merchant_id])
        _, contacts = await self._pages(
            "/v1/coordination/directory", {"merchant_id": merchant_id, "limit": 100}, "contacts"
        )
        found = {}
        for contact in contacts:
            if contact.get("active") is False or not contact.get("recipient_reference"):
                continue
            found[contact["contact_id"]] = MessageRecipient(
                channel=contact.get("channel", "whatsapp"),
                recipient_reference=contact["recipient_reference"],
            )
        with self._directory_lock:
            self._directory[merchant_id], self._directory_at[merchant_id] = found, self.clock()
        return dict(found)

    # C2 / C3: one order.

    async def read_order_history(self, request: CompanyOrderReadRequest):
        merchant, number = request.account_context.merchant_id, request.company_order_number
        try:
            first, steps = await self._pages(
                f"/v1/coordination/orders/{number}/history",
                {"merchant_id": merchant, "limit": 100},
                "steps",
            )
            contacts = await self._contacts(merchant)
            counts = (first.get("delay_count"), first.get("request_cancel_count"))
            if any(count is None for count in counts):
                # The domain needs these counts; an unknown count is never turned into zero.
                raise ReadFailed(LogisticsReadStatus.INVALID_COMPANY_DATA, "counts_unknown")
            history = CompanyOrderHistory(
                company_order_number=number,
                merchant_id=first.get("merchant_id"),
                delivery_branch_id=first.get("delivery_branch_id"),
                holder_contacts=tuple(
                    HolderContact(
                        reference=item["holder_reference"], recipient=contacts[item["contact_id"]]
                    )
                    for item in first.get("holder_contacts") or ()
                    if item.get("contact_id") in contacts
                ),
                merchant_contact=contacts.get(first.get("merchant_contact_id")),
                steps=tuple(self._step(step) for step in steps),
                delay_count=counts[0],
                request_cancel_count=counts[1],
                observed_at=_when(first.get("observed_at")) or self.clock(),
                source_reference=f"contract:history:{first.get('snapshot_id')}",
            )
            if history.merchant_id != merchant:
                raise ReadFailed(LogisticsReadStatus.NO_INFORMATION, "not_this_merchant")
        except ReadFailed as failed:
            return self._order_result(CompanyOrderHistoryResult, request, failed)
        except (ValidationError, KeyError, TypeError, ValueError) as error:
            failed = ReadFailed(LogisticsReadStatus.INVALID_COMPANY_DATA, type(error).__name__)
            return self._order_result(CompanyOrderHistoryResult, request, failed)
        return CompanyOrderHistoryResult(
            company_order_number=number,
            input_fingerprint=request.fingerprint(),
            evaluated_at=self.clock(),
            status=LogisticsReadStatus.FOUND,
            history=history,
        )

    @staticmethod
    def _step(step: dict) -> OrderStep:
        holder = step.get("holder") or {"kind": "unknown"}
        return OrderStep(
            sequence=step["sequence"],
            status=step["status"],
            detail=step.get("detail"),
            holder=ParcelHolder(
                kind=holder.get("kind", "unknown"),
                reference=holder.get("reference"),
                display_name=holder.get("display_name"),
            ),
            assigner=step.get("assigner"),
            occurred_at=_when(step["occurred_at"]),
            reason=step.get("reason"),
            branch_id=step.get("branch_id"),
        )

    async def read_order_details(self, request: CompanyOrderReadRequest):
        merchant, number = request.account_context.merchant_id, request.company_order_number
        try:
            body = await self._get(
                f"/v1/coordination/orders/{number}/details", {"merchant_id": merchant}
            )
            original = body.get("originally_submitted")
            details = CompanyOrderDetails(
                company_order_number=number,
                merchant_id=body.get("merchant_id"),
                current=OrderDetails.model_validate(body["current"]),
                originally_submitted=OrderDetails.model_validate(original) if original else None,
                observed_at=_when(body.get("observed_at")) or self.clock(),
                source_reference=f"contract:details:{body.get('record_version')}",
            )
            if details.merchant_id != merchant:
                raise ReadFailed(LogisticsReadStatus.NO_INFORMATION, "not_this_merchant")
        except ReadFailed as failed:
            return self._order_result(CompanyOrderDetailsResult, request, failed)
        except (ValidationError, KeyError, TypeError, ValueError) as error:
            failed = ReadFailed(LogisticsReadStatus.INVALID_COMPANY_DATA, type(error).__name__)
            return self._order_result(CompanyOrderDetailsResult, request, failed)
        return CompanyOrderDetailsResult(
            company_order_number=number,
            input_fingerprint=request.fingerprint(),
            evaluated_at=self.clock(),
            status=LogisticsReadStatus.FOUND,
            details=details,
        )

    def _order_result(self, kind, request, failed: ReadFailed):
        return kind(
            company_order_number=request.company_order_number,
            input_fingerprint=request.fingerprint(),
            evaluated_at=self.clock(),
            status=failed.status,
            reason=failed.reason,
        )

    # C1: active orders.

    async def list_active_coordination_orders(self, request: ActiveCoordinationOrdersRequest):
        merchant = request.account_context.merchant_id
        result = dict(
            merchant_id=merchant, input_fingerprint=request.fingerprint(), evaluated_at=None
        )
        try:
            first, items = await self._pages(
                "/v1/coordination/orders", {"merchant_id": merchant, "limit": 100}, "items"
            )
            orders = tuple(self._active(item, first) for item in items)
        except ReadFailed as failed:
            return ActiveCoordinationOrdersResult(
                **result | {"evaluated_at": self.clock()},
                status=failed.status,
                reason=failed.reason,
            )
        except (ValidationError, KeyError, TypeError, ValueError) as error:
            return ActiveCoordinationOrdersResult(
                **result | {"evaluated_at": self.clock()},
                status=LogisticsReadStatus.INVALID_COMPANY_DATA,
                reason=type(error).__name__,
            )
        return ActiveCoordinationOrdersResult(
            **result | {"evaluated_at": self.clock()},
            status=LogisticsReadStatus.FOUND,
            orders=orders,
        )

    @staticmethod
    def _active(item: dict, page: dict) -> ActiveCoordinationOrder:
        sequence, status, at = (
            item.get("current_step_sequence"),
            item.get("current_status"),
            _when(item.get("last_step_at")),
        )
        step = None
        if sequence is not None and status is not None and at is not None:
            # The list gives no holder for the current step: it stays unknown, not guessed.
            step = OrderStep(
                sequence=sequence,
                status=status,
                holder=ParcelHolder(kind="unknown"),
                occurred_at=at,
                branch_id=item.get("current_branch_id"),
            )
        return ActiveCoordinationOrder(
            company_order_number=item["company_order_number"],
            merchant_id=item["merchant_id"],
            first_registered_at=_when(item.get("first_registered_at")),
            delivery_branch_id=item.get("delivery_branch_id"),
            current_step=step,
            source_reference=f"contract:active:{page.get('snapshot_id')}",
        )

    # C5: company updates from a saved position.

    async def read_company_events(self, request: CompanyEventsRequest) -> CompanyEventsPage:
        merchant = request.account_context.merchant_id
        base = dict(merchant_id=merchant, input_fingerprint=request.fingerprint())
        try:
            body = await self._get(
                "/v1/coordination/events",
                {
                    "merchant_id": merchant,
                    "after": request.cursor,
                    "limit": request.limit,
                },
            )
            raw = body.get("events")
            if not isinstance(raw, list) or not body.get("next_cursor"):
                raise ReadFailed(LogisticsReadStatus.INVALID_COMPANY_DATA, "bad_events_page")
            if request.cursor == LATEST and raw:
                # The current position comes without updates; anything else is not understood.
                raise ReadFailed(LogisticsReadStatus.INVALID_COMPANY_DATA, "latest_with_events")
            contacts = None
            events = []
            for item in raw:
                if item.get("type") == CompanyEventKind.CANCELLATION_REJECTED and contacts is None:
                    contacts = await self._contacts(merchant)
                events.append(self._event(item, contacts))
            # A page that repeats an update inside itself is the company's mistake; keep one.
            unique = tuple({event.event_id: event for event in events}.values())
            return CompanyEventsPage(
                **base,
                evaluated_at=self.clock(),
                status=LogisticsReadStatus.FOUND,
                events=unique,
                next_cursor=body["next_cursor"],
                has_more=bool(body.get("has_more")),
            )
        except ReadFailed as failed:
            return CompanyEventsPage(
                **base,
                evaluated_at=self.clock(),
                status=failed.status,
                reason=failed.reason,
                cursor_expired=failed.expired,
            )
        except (ValidationError, KeyError, TypeError, ValueError) as error:
            return CompanyEventsPage(
                **base,
                evaluated_at=self.clock(),
                status=LogisticsReadStatus.INVALID_COMPANY_DATA,
                reason=f"untranslatable_event:{type(error).__name__}",
            )

    @staticmethod
    def _event(item: dict, contacts) -> CompanyEvent:
        kind = KINDS.get(item["type"], CompanyEventKind.OTHER)
        data = item.get("data") or {}
        common = dict(
            event_id=item["event_id"],
            kind=kind,
            original_type=item["type"],
            sequence=item["sequence"],
            company_order_number=item["company_order_number"],
            merchant_id=item["merchant_id"],
            occurred_at=_when(item["occurred_at"]),
            source_reference=item.get("source_reference") or f"contract:event:{item['event_id']}",
            step_sequence=data.get("step_sequence"),
        )
        if kind == CompanyEventKind.CANCELLATION_REJECTED:
            # A rejection whose merchant contact is unknown cannot be followed up: the read fails.
            common["rejection"] = CancellationRejection(
                event_reference=item["event_id"],
                sequence=item["sequence"],
                company_order_number=item["company_order_number"],
                merchant_id=item["merchant_id"],
                step_sequence=data["step_sequence"],
                merchant_reply=data["merchant_reply"],
                merchant_contact=contacts[data["merchant_contact_id"]],
                occurred_at=common["occurred_at"],
                source_reference=common["source_reference"],
            )
        return CompanyEvent(**common)
