"""Prepare the exact synthetic creation schema, then use its existing creation port."""

from wasel_core.domain.creation import CompanyOrderCreationRequest
from wasel_core.domain.memory import SubmissionJournal
from wasel_core.ports.creation import CompanyOrderCreationPort


class PreparedSimulatorCreation:
    """Synthetic identity translation only; no credentials, retries or lookup.

    SimulatorHTTPClient sends this model_dump_json verbatim as the HTTP body.
    SimulatedCompany consumes the same schema in-process. This adapter is not a
    real company mapping and supplies no company duplicate-prevention guarantee.
    """

    reference = "synthetic-creation-json:v1"

    def __init__(self, company: CompanyOrderCreationPort):
        self.company = company

    def prepare_creation(self, request, recorded_at):
        request = CompanyOrderCreationRequest.model_validate_json(request.model_dump_json())
        return SubmissionJournal(
            request=request,
            adapter_reference=self.reference,
            translated_parameters_json=request.model_dump_json(),
            recorded_at=recorded_at,
        )

    async def execute_prepared(self, journal):
        journal = SubmissionJournal.model_validate_json(journal.model_dump_json())
        if (
            journal.adapter_reference != self.reference
            or journal.translated_parameters_json != journal.request.model_dump_json()
        ):
            raise ValueError("unsupported or changed synthetic parameters")
        # Execute from saved parameters, never from a later review or defaults.
        request = CompanyOrderCreationRequest.model_validate_json(
            journal.translated_parameters_json
        )
        return await self.company.create_order(request)
