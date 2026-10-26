"""Only company order creation; no adapter, retry loop, lookup, or agent tool."""

from typing import Protocol

from wasel_core.domain.creation import CompanyOrderCreationRequest, CompanyOrderCreationResult


class CompanyOrderCreationPort(Protocol):
    async def create_order(
        self, request: CompanyOrderCreationRequest
    ) -> CompanyOrderCreationResult:
        """Ask this deployment's company to create one confirmed order.

        Trusted workflow code enforces required completed checks, presents the
        full summary and establishes authorized confirmation before calling.
        Reuse operation-start account context; the company action must enforce
        current authorization and company-owned merchant restrictions. Staff
        use their own credentials; only the owning merchant confirms merchant
        entry. Matching records alone do not establish any of those facts.

        The adapter owns authentication, field/operation translation, safe
        response mapping and preservation of exact translated company inputs.
        Never silently change the confirmed content or regenerate parameters
        from updated mappings/defaults on retry. Credentials and raw responses
        stay outside these records and model context. Shared verified rules and
        mappings come from deployment configuration, not core company defaults.

        Return a matching result with actual UTC outcome-recording time. Accepted
        requires confirmed creation and the official company number. Rejected
        requires definitive refusal without creation: invalid_input carries
        structured blocking issues, access_denied carries no order findings.
        If a definitive refusal cannot be classified reliably, retain its safe
        reason without inventing a rejection kind or input errors.

        Failed means a technical failure definitely prevented creation. Unknown
        means creation cannot be established: a timeout after possible dispatch,
        an ambiguous/malformed response, or claimed success without a usable
        official number cannot prove no creation. Never map every network error
        or invalid company response to failed. Do not suppress cancellation or
        disguise programming errors as expected company outcomes. Future workflow
        recovery must also account for interruption after possible dispatch.

        The later workflow owns creation retries, reference reuse and limits.
        Do not hide repeat create calls or reconciliation inside this operation.
        Unknown outcomes require separate company lookup before any potentially
        duplicate create. Lookup/correlation, idempotency guarantees and safe
        retry support remain unverified; a UUID alone supplies none of them.

        Missing/unresolved/failed geography is nonblocking by WASEL design;
        actual company compatibility remains unverified. Company website creation
        stays company-owned after WASEL checks; do not duplicate it through here.
        This Protocol executes no authentication, API call, confirmation, retry,
        lookup, persistence, messaging, or workflow and defines no later tools.
        """
        ...
