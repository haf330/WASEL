"""Shared geographic operation interface, separate from evidence providers."""

from typing import Protocol

from wasel_core.domain.geo import GeoResolution
from wasel_core.domain.geographic_resolution import GeoResolutionRequest


class GeographicResolutionPort(Protocol):
    async def resolve_geography(self, request: GeoResolutionRequest) -> GeoResolution:
        """Evaluate one destination and company assignment without changing the order.

        Both WhatsApp and company website entry use this operation. Reason over
        original/current clarified address, country context, available geographic
        evidence and relevant company definitions together. A caller-established
        clarified address is current wording; retain original text and supplied
        links. Do not silently replace a destination, invent company mappings,
        use nearest-branch assumptions, or treat exact name lookup as the whole
        matching strategy. Country defaults are caller/deployment-owned. Unknown
        context permits a supported derived country; conflicting supplied context
        remains unresolved for caller-owned correction.

        The future LLM judges whether evidence suffices, further evidence is
        needed, or destination clarification is necessary. It may request evidence
        through a replaceable dependency; this is not that provider's interface.
        Landmark claims deciding between destinations need supporting information
        beyond model recollection. Missing/unusable map links alone do not prevent
        resolution when remaining evidence is clear. Preserve links without
        claiming unread evidence was checked. Optional lookup failure need not
        invalidate independently sufficient evidence. Pass only necessary address,
        country and company information to models/providers, not the whole order
        or unrelated customer/financial data or credentials.

        Validate a returned GeoResolution and request.accepts_result(result).
        Bind the existing fingerprint to the original request country context,
        including None, not the inferred result country. Supply actual UTC
        evaluation time, the supplied mapping version and real evidence references.
        Check fixed identifiers/combinations in code; geographic truth and source
        authority are not established by matching. Do not reuse after changed
        mapping/applicability/evidence merely because the address still matches.

        Resolved needs supported locality, branch and route with no outstanding
        uncertainty. Preserve supported partial information otherwise. Genuinely
        missing company assignments use unresolved/missing_mapping; an absent
        match in a partial snapshot cannot establish outside_coverage. Complete
        coverage claims still need authoritative exclusion evidence. Technical
        failure uses failed/provider_unavailable or lookup_error, including
        unusable model output after bounded handling. Do not disguise programming
        errors or cancellation as expected geographic failures.

        Apply configured time/call limits; do not continue background work after
        returning. The caller controls repeat evaluations. Provider adapters own
        brief bounded transport retries inside this budget;
        the resolver owns evidence strategy. Numeric limits, budget propagation
        and model/provider choice remain future execution design.
        Intake owns clarification questions and address edits; no conversation,
        confirmation, persistence, company creation or notification runs here.
        Missing/unresolved/failed geography remains nonblocking. This Protocol
        executes no reasoning or dependency calls. Real LLM tests are required
        when the reasoning implementation is built, not for these records alone.
        """
        ...
