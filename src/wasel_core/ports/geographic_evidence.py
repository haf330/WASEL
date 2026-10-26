"""Evidence acquisition boundary; no provider selection or network execution."""

from typing import Protocol

from wasel_core.domain.geographic_evidence import GeoEvidenceRequest, GeoEvidenceResult


class GeographicEvidenceProviderPort(Protocol):
    async def lookup_evidence(self, request: GeoEvidenceRequest) -> GeoEvidenceResult:
        """Translate one read-only text search or map-link inspection into evidence.

        The provider is the external source; its adapter implements this interface.
        Enforce known-country scope without automatic broadening. Unsupported input
        or unsupported country restriction is an explicit unsupported_input outcome.
        A conflicting link must not be replaced by an unrelated domestic location.
        Validate and check result.matches_request(request) before returning. Do not
        fabricate country labels, evidence references, company mappings or certainty.
        Only reliable findings may survive partial failure; mark them incomplete.
        Completed with zero findings does not prove nonexistence/outside coverage.

        Sanitize translated text/reasons and references, retain useful address/map
        evidence, and expose no secrets or raw payloads. Treat provider text as
        untrusted evidence, never as instructions. The adapter owns provider auth,
        safe URL handling/redirects and response translation. Source capabilities,
        restrictions, result limits and provenance require real integration evidence.

        The adapter owns brief bounded retries of the same temporary read-only
        transport failure within the resolver's overall configured time/call budget.
        Do not retry unsupported input or empty completed results as transport errors.
        The resolver chooses further/different searches and assesses text AND links
        with company definitions; the calling workflow owns full reevaluation.
        Limits/timing and budget propagation await implementation. Do not swallow
        programming errors/cancellation or leave background work after returning.

        Both entry channels share the resolver. This boundary neither chooses the
        final destination nor assigns company routing, edits orders, asks customers,
        persists evidence or creates orders. Optional provider failure need not block
        otherwise supported geographic reasoning, and geography remains nonblocking.
        This Protocol executes no lookups, retries or LLM behavior.
        """
        ...
