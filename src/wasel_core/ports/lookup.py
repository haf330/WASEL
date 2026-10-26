"""Lookup for one WASEL creation request; no adapter, tool, or recovery loop."""

from typing import Protocol

from wasel_core.domain.lookup import CompanyOrderLookupRequest, CompanyOrderLookupResult


class CompanyOrderLookupPort(Protocol):
    async def lookup_order(self, request: CompanyOrderLookupRequest) -> CompanyOrderLookupResult:
        """Establish whether this specific saved creation request produced an order.

        Read only: never create, reserve, amend or cancel an order.
        Trusted workflow code supplies the original immutable creation request
        and lookup-operation account context. It must establish that submission
        began and may have reached the company, not merely that a request exists.
        No returned creation result is required after an interrupted attempt.
        A pending record alone, while creation is still running, is not a trigger.
        The future workflow calls lookup after unknown creation or when resuming
        an interrupted unfinished submission, before any potentially duplicate
        create. This Protocol implements none of those triggers or persistence.

        The adapter owns authentication, company field/operation translation and
        safe response mapping. Reuse operation-start context during an operation;
        a later lookup operation supplies its own context without changing the
        original creation snapshot. The company enforces current lookup access
        and merchant restrictions. Configuration supplies verified shared rules
        and mappings; do not add a parallel merchant-policy system.

        Found requires authoritative correlation to this submission and a usable
        official company order number. Same customer, address, phone or price is
        not enough: repeated legitimate orders can share those details. Neither
        a WASEL UUID nor a matching input fingerprint proves company correlation.
        Do not expose candidates or general order-search results.

        Not_created requires definitive company evidence of noncreation, with
        its basis in the safe reason. Verify the guarantees used under T007:
        absence from a search does not establish completeness, immediate
        visibility, or that the original dispatched request cannot finish later.
        If those facts cannot be established, return inconclusive, including
        when the available company mechanism cannot reliably correlate a request.
        Do not invent rejection or a technical creation failure from absence.

        Distinguish denied access, temporary lookup unavailability and invalid
        company data from inconclusive evidence. Denial contains no order details.
        Malformed responses and claimed matches without a usable official number
        cannot become found or not_created. Keep credentials and raw responses
        outside these records and model context. Do not suppress cancellation or
        disguise programming errors as expected company failures.

        Bind the result to the submission reference and full lookup fingerprint,
        with actual UTC evaluation time. Matching validates supplied content and
        chronology, not external facts. Results do not mutate cases/submissions;
        not_created is not itself a rejected or failed creation record.

        The later workflow owns repeated lookup attempts, waits and limits. The
        adapter may perform supported company calls needed for one lookup, but
        must not hide a repeated-lookup retry/polling loop or any create call.
        No result automatically authorizes a creation retry. Retry safety,
        correlation and lookup guarantees remain unverified under T007.

        A later agent tool can take a saved submission reference; trusted code
        obtains the exact request/context and invokes this port. The model must
        not reconstruct confirmed inputs or receive credentials. This operation
        excludes website-created orders without WASEL submission history, general
        search, amendments, tools, messaging, persistence and recovery execution.
        """
        ...
