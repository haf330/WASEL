"""Company reads for Stage 4 coordination; only the simulator implements them (T009 open)."""

from typing import Protocol

from wasel_core.domain.company_events import CompanyEventsPage, CompanyEventsRequest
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
from wasel_core.domain.logistics import (
    CompanyOrderDetailsResult,
    CompanyOrderHistoryResult,
    CompanyOrderReadRequest,
)


class CompanyCoordinationPort(Protocol):
    """Read-only company records for delivery coordination.

    No real Talabetak operation for these reads is known, and whether events are
    pushed or must be polled is open. Adapters keep the company's own words and
    distinguish denied access, temporary unavailability and invalid company data.
    """

    async def read_order_history(
        self, request: CompanyOrderReadRequest
    ) -> CompanyOrderHistoryResult:
        """Return the order's steps; another merchant's order reads as no information."""
        ...

    async def read_order_details(
        self, request: CompanyOrderReadRequest
    ) -> CompanyOrderDetailsResult:
        """Return the order's current and first-submitted values, including customer contact.

        These go to the agent and never directly to a person (M47). Another merchant's order
        reads as no information.
        """
        ...

    async def list_cancellation_rejections(
        self, request: CancellationRejectionsRequest
    ) -> CancellationRejectionsResult:
        """Return the merchant's rejection events after the request's sequence, oldest first."""
        ...

    async def list_delay_events(self, request: DelayEventsRequest) -> DelayEventsResult:
        """Return merchant-scoped Delayed steps after a cursor, oldest first."""
        ...

    async def list_active_coordination_orders(
        self, request: ActiveCoordinationOrdersRequest
    ) -> ActiveCoordinationOrdersResult:
        """Return active orders with available registration, branch and last-step inputs.

        No company definition of active or registration is verified; simulator choices
        are documented separately. Missing inputs must not be inferred from creation.
        """
        ...


class CompanyEventFeedPort(Protocol):
    """SV50: company updates from a saved position, page by page (CC2, CC3). A connection
    that offers this is read with `CaseCoordinator.poll_events` instead of the separate
    rejection and delay lists. No Talabetak feed is verified; the shape is our proposal (C5)."""

    async def read_company_events(self, request: CompanyEventsRequest) -> CompanyEventsPage: ...
