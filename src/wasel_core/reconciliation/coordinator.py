"""One logical lookup after durable ownership; never create or replay."""

from pydantic import ValidationError

from wasel_core.domain.accounts import AccountContext, AccountContextRequest, AccountContextResult
from wasel_core.domain.lookup import CompanyOrderLookupResult
from wasel_core.domain.order_review import ReviewKey
from wasel_core.domain.reconciliation import (
    ReconciliationOutcome,
    ReconciliationRefused,
    SavedFoundApplicationOutcome,
)
from wasel_core.domain.records import utc_now
from wasel_core.memory.database import MemoryFailure
from wasel_core.ports.accounts import AccountContextPort
from wasel_core.ports.lookup import CompanyOrderLookupPort
from wasel_core.ports.reconciliation import ReconciliationStore


class OrderReconciler:
    def __init__(
        self,
        store: ReconciliationStore,
        accounts: AccountContextPort,
        lookup: CompanyOrderLookupPort,
        *,
        clock=utc_now,
    ):
        self.store, self.accounts, self.lookup, self.clock = store, accounts, lookup, clock

    async def reconcile(
        self, key: ReviewKey, account: AccountContextRequest
    ) -> ReconciliationOutcome:
        key = ReviewKey.model_validate_json(key.model_dump_json())
        account = AccountContextRequest.model_validate_json(account.model_dump_json())
        if account.merchant_id != key.merchant_id:
            raise ValueError("lookup requires the exact selected merchant")
        execution, owned = self.store.claim(key, account, self.clock())
        if not owned:
            return self._outcome(execution)
        try:
            raw = await self.accounts.resolve_account_context(account)
            at = self.clock()
            try:
                context = AccountContextResult.model_validate(
                    raw.model_dump(warnings=False) if isinstance(raw, AccountContextResult) else raw
                )
                if context.status == "merchant_selection_required" or (
                    context.context is not None
                    and (
                        context.context.merchant_id != key.merchant_id
                        or not execution.claimed_at <= context.context.checked_at <= at
                    )
                ):
                    raise ValueError("unusable operation context")
            except (ValidationError, ValueError):
                context = AccountContextResult(
                    status="invalid_company_data", reason="Unusable lookup-operation account report"
                )
            try:
                execution = self.store.record_account(execution, context, at)
            except MemoryFailure as error:
                return ReconciliationOutcome(
                    execution=execution,
                    persistence="unconfirmed",
                    observed_account_result=context,
                    warning=f"Account/lookup preparation persistence unconfirmed ({error.code}); "
                    "no lookup dispatched; separate recovery required",
                )
            if execution.lookup_request is None:
                return self._outcome(execution)
            raw = await self.lookup.lookup_order(execution.lookup_request)
            received_at = self.clock()
            try:
                result = CompanyOrderLookupResult.model_validate(
                    raw.model_dump(warnings=False)
                    if isinstance(raw, CompanyOrderLookupResult)
                    else raw
                )
                if (
                    not result.matches_request(execution.lookup_request)
                    or result.evaluated_at < execution.lookup_prepared_at
                    or result.evaluated_at > received_at
                ):
                    raise ValueError("unusable lookup binding or chronology")
            except (ValidationError, ValueError):
                result = CompanyOrderLookupResult(
                    submission_reference=execution.lookup_request.creation_request.submission_reference,
                    input_fingerprint=execution.lookup_request.fingerprint(),
                    evaluated_at=max(received_at, execution.lookup_prepared_at),
                    status="invalid_company_data",
                    reason="Unusable or mismatched lookup report",
                )
            try:
                execution = self.store.finish(execution, result)
            except MemoryFailure as error:
                return ReconciliationOutcome(
                    execution=execution,
                    persistence="unconfirmed",
                    observed_result=result,
                    warning=f"Lookup result/case persistence unconfirmed ({error.code}); "
                    "retain observed evidence; no creation or lookup replay; "
                    "separate recovery required",
                )
            return self._outcome(execution)
        except BaseException:
            # Includes cancellation and programming errors, without disguising
            # either as expected company failure or granting another lookup.
            try:
                self.store.interrupt(execution, self.clock())
            except MemoryFailure:
                pass
            raise

    @staticmethod
    def _outcome(execution):
        return ReconciliationOutcome(
            execution=execution,
            warning=(
                "Lookup evidence saved; case revision conflict; separate recovery required"
                if execution.case_application == "revision_conflict"
                and execution.saved_found_application is None
                else None
            ),
        )


async def apply_saved_found(
    store: ReconciliationStore, key: ReviewKey, context: AccountContext, *, clock=utc_now
) -> SavedFoundApplicationOutcome:
    """Explicit local application using this operation's already established authority.

    Trusted integration supplies context by existing account conventions; creating
    a record does not authenticate anyone. No company dependency is called here.
    """
    key = ReviewKey.model_validate_json(key.model_dump_json())
    context = AccountContext.model_validate_json(context.model_dump_json())
    if context.merchant_id != key.merchant_id or context.checked_at > clock():
        raise ValueError("application requires established exact-merchant account context")
    execution = store.load(key)
    if execution is None:
        raise ReconciliationRefused("reconciliation_not_found")
    if execution.result is None or execution.result.status != "found":
        raise ReconciliationRefused("saved_found_required")
    try:
        current = store.load_case(key)
        return store.apply_found(execution, current.revision, context, clock())
    except MemoryFailure as error:
        return SavedFoundApplicationOutcome(
            execution=execution,
            status="unconfirmed",
            persistence="unconfirmed",
            warning=f"Saved found case/provenance persistence unconfirmed ({error.code}); "
            "retain saved official number; inspect durable state on explicit later call; "
            "no creation or lookup authorized",
        )
