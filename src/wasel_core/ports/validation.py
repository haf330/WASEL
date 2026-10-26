"""Only the company order-validation operation, without an adapter."""

from typing import Protocol

from wasel_core.domain.validation import (
    CompanyOrderValidationRequest,
    CompanyOrderValidationResult,
)


class CompanyOrderValidationPort(Protocol):
    async def validate_order(
        self, request: CompanyOrderValidationRequest
    ) -> CompanyOrderValidationResult:
        """Check supplied details for the selected merchant without creating an order.

        Called by trusted workflow code, using the operation-start account
        context; identifiers alone do not prove identity or current permission.
        The company owns merchant restrictions and enforces current authority.
        Adapters own authentication, field translation, and safe result mapping;
        deployment configuration supplies verified shared rules. Do not build a
        parallel merchant-policy system or silently modify the supplied order.

        WhatsApp requires company checks alongside WASEL checks. Website entry
        already has company checks and uses WASEL's own checks/geography rather
        than repeating this operation. That channel flow is not executed here.

        Use supported validation-only operations or verified shared local rules.
        Never create/reserve an order to test it. Do not claim completed coverage
        if required checks, including company-owned merchant checks, could not
        run. Report all reliably detected problems, map known affected fields,
        and keep unknown/order-wide locations empty. Keep findings from checks
        that completed when others could not run. Distinguish invalid details
        from denied access, temporary failure, and invalid company responses.

        Missing/uncertain geography alone is nonblocking. Use supplied matching
        geography where supported; do not invent required routing or company
        capabilities. A verified company requirement conflicting with this
        intended flow must be resolved through integration investigation.

        Adapters own brief bounded retries of verified safe temporary validation
        failures, not invalid input or denied access. Limits/timing remain open.
        Local checks need no network retries. Do not suppress cancellation or
        disguise programming exceptions as expected company failures.

        Bind the report to request.order.draft_id and request.fingerprint(), with
        the actual evaluation time. A nonblocking matching report does not prove
        current rule freshness, authenticate anyone, or guarantee creation.
        No confirmation, creation, messaging, persistence, or retry execution is
        implemented by this Protocol. Warning display is future workflow work.
        """
        ...
