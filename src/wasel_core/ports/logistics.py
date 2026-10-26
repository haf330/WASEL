"""Independent reads; real adapters must check current company access at each action."""

from typing import Protocol

from wasel_core.domain.logistics import (
    CompanyOrderReadRequest,
    CompanyOrderStatusResult,
    CompanyParcelCustodyResult,
)


class LogisticsSystemPort(Protocol):
    async def read_order_status(self, request: CompanyOrderReadRequest) -> CompanyOrderStatusResult:
        """Read lifecycle only; retain original status and never guess an unknown mapping."""
        ...

    async def read_parcel_custody(
        self, request: CompanyOrderReadRequest
    ) -> CompanyParcelCustodyResult:
        """Read independent custody evidence; no information is distinct from failure."""
        ...
