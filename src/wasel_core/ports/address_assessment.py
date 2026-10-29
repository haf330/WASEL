"""Collection-time address assessment, without order/checking authority."""

from typing import Protocol

from wasel_core.domain.address_assessment import AddressAssessmentRequest, AddressAssessmentResult


class AddressAssessmentPort(Protocol):
    async def assess_address(
        self, request: AddressAssessmentRequest
    ) -> AddressAssessmentResult: ...
