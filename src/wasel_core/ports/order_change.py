"""Changing an order already sent to the company. Only the simulator implements it (T003)."""

from typing import Protocol

from wasel_core.domain.order_change import (
    CompanyOrderChangeLookupRequest,
    CompanyOrderChangeLookupResult,
    CompanyOrderChangeRequest,
    CompanyOrderChangeResult,
    OpenOrdersRequest,
    OpenOrdersResult,
)


class CompanyOrderChangePort(Protocol):
    """No real Talabetak operation for any of these is known; every rule is assumed.

    Adapters own authentication and translation, keep credentials and raw responses
    out of these records, and distinguish denied access, temporary unavailability and
    invalid company data. Another merchant's order reveals nothing.
    """

    async def list_open_orders(self, request: OpenOrdersRequest) -> OpenOrdersResult:
        """Return the merchant's unfinished orders with the company's status words.

        The company decides which statuses are finished; WASEL infers none.
        """
        ...

    async def change_order(self, request: CompanyOrderChangeRequest) -> CompanyOrderChangeResult:
        """Apply one confirmed change at most once under its reference.

        The company refuses a change once the order is past New Order (not_allowed,
        with its status). Unknown means the change may have been applied: look it up
        before any retry, never send a second time blindly (AM7).
        """
        ...

    async def lookup_change(
        self, request: CompanyOrderChangeLookupRequest
    ) -> CompanyOrderChangeLookupResult:
        """Say whether this exact change was applied. Read only; it never sends one."""
        ...
