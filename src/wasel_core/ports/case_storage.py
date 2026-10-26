"""Complete-case storage boundary only; no adapter, history or workflow."""

from typing import Protocol

from wasel_core.domain.case_storage import (
    OrderCaseKey,
    OrderCaseLoadResult,
    OrderCaseReplacement,
    OrderCaseWriteResult,
)
from wasel_core.domain.cases import OrderCaseFile


class OrderCaseStoragePort(Protocol):
    """Store latest complete snapshots within this deployment.

    Future adapters revalidate input and decoded stored records, preserve exact
    values and return only matching results. Trusted callers establish merchant
    authority; a key is not authentication. Scope every read/replacement by both
    merchant and draft UUID. A foreign merchant's record is not-found and must
    never be returned or overwritten. Create must not reuse an existing draft
    UUID, including under another merchant; already_exists discloses no record.

    Revisions start at one; atomically compare the expected revision and replace
    the whole case with revision plus one. A conflict leaves storage unchanged.
    Do not use timestamps or confirmation fingerprints as storage revisions.
    Do not silently merge, repair, upsert, renumber identities or mutate inputs.
    Validation/serialization preserves missing or uncertain nonblocking geography
    and company-created website cases without invented WASEL submission history.

    Report unavailable storage only when no write committed; if commitment is
    uncertain return unknown, without an automatic retry or claim of failure.
    Invalid stored data is distinct from not-found; never silently drop it.
    Return safe explanations without raw rows, payloads, secrets or other cases.
    Propagate cancellation/programming errors rather than disguising them.

    Workflows own authorization, business transitions, saving and handling write
    uncertainty. This contract supplies no deletion/retention policy, historical
    access, conversation/audit store, company call or recovery/request journal.
    The case alone lacks the full creation request, translated company parameters
    and dispatch evidence needed for safe restart recovery. No company/LLM call,
    database, retry, durable adapter or workflow executes through this Protocol.
    """

    async def create_case(self, case: OrderCaseFile) -> OrderCaseWriteResult:
        """Create only when the draft UUID is absent; success returns revision one.

        Return saved, already_exists, temporarily_unavailable,
        invalid_stored_data or unknown. Check result.matches_create(case).
        """
        ...

    async def load_case(self, key: OrderCaseKey) -> OrderCaseLoadResult:
        """Return latest scoped case, not_found, unavailable or invalid stored data.

        Check result.matches_key(key) before consuming it. No historical read.
        """
        ...

    async def replace_case(self, request: OrderCaseReplacement) -> OrderCaseWriteResult:
        """Atomically replace a scoped case only at the expected storage revision.

        Return saved, not_found, revision_conflict, temporarily_unavailable,
        invalid_stored_data or unknown. Check result.matches_replacement(request).
        """
        ...
