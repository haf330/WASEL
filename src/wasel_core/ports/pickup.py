"""Company pickup reads; only the simulator implements them (T008 open)."""

from typing import Protocol

from wasel_core.domain.pickup import (
    AwaitingPickupOrdersResult,
    MerchantPickupProfileResult,
    PickupReadRequest,
)


class CompanyPickupPort(Protocol):
    """Read-only company records for one merchant's pickup.

    No real Talabetak operation for either read is known. Adapters return the
    company's own view: WASEL cases must never fill an empty or failed read.
    Distinguish denied access, temporary unavailability and invalid company
    data. Keep credentials and raw responses outside these records.
    """

    async def read_pickup_profile(self, request: PickupReadRequest) -> MerchantPickupProfileResult:
        """Return the merchant's company pickup address and pickup branch."""
        ...

    async def list_orders_awaiting_pickup(
        self, request: PickupReadRequest
    ) -> AwaitingPickupOrdersResult:
        """Return the merchant's orders the company reports as awaiting pickup.

        Includes orders entered outside WASEL. The company decides which of
        its statuses mean awaiting pickup; WASEL infers no status meaning.
        """
        ...
