"""Trusted atomic ownership for one bounded lookup; no takeover or replay."""

from typing import Protocol

from wasel_core.domain.accounts import AccountContext, AccountContextRequest, AccountContextResult
from wasel_core.domain.case_storage import StoredOrderCase
from wasel_core.domain.lookup import CompanyOrderLookupResult
from wasel_core.domain.order_review import ReviewKey
from wasel_core.domain.reconciliation import ReconciliationExecution, SavedFoundApplicationOutcome
from wasel_core.domain.records import Timestamp


class ReconciliationStore(Protocol):
    def load(self, key: ReviewKey) -> ReconciliationExecution | None: ...

    def claim(
        self, key: ReviewKey, account: AccountContextRequest, at: Timestamp
    ) -> tuple[ReconciliationExecution, bool]:
        """Validate saved execution/evidence and claim atomically.

        Only a newly confirmed claim returns True. Existing claims never grant
        execution authority. Unknown commitment raises without dependency calls.
        """
        ...

    def record_account(
        self, execution: ReconciliationExecution, result: AccountContextResult, at: Timestamp
    ) -> ReconciliationExecution:
        """Save account outcome and, if ready, exact lookup request before I/O."""
        ...

    def finish(
        self, execution: ReconciliationExecution, result: CompanyOrderLookupResult
    ) -> ReconciliationExecution:
        """Save evidence/audit and conditionally apply case in one transaction.

        A case conflict preserves lookup evidence without overwriting the case.
        Original creation execution, journal and attempt history stay unchanged.
        """
        ...

    def interrupt(self, execution: ReconciliationExecution, at: Timestamp) -> None: ...

    def load_case(self, key: ReviewKey) -> StoredOrderCase: ...

    def apply_found(
        self,
        execution: ReconciliationExecution,
        expected_revision: int,
        context: AccountContext,
        at: Timestamp,
    ) -> SavedFoundApplicationOutcome:
        """Reinspect durable source/current case; atomically compare and apply with receipt/audit.

        A matching accepted case is a read-only success. A changed revision is an
        honest conflict. No creation or lookup claim/state is reopened or erased.
        """
        ...
