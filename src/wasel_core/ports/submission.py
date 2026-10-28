"""Trusted preparation and atomic ownership for one initial creation call."""

from typing import Protocol

from wasel_core.domain.creation import CompanyOrderCreationRequest, CompanyOrderCreationResult
from wasel_core.domain.memory import SubmissionJournal
from wasel_core.domain.order_review import OrderReview, ReviewKey
from wasel_core.domain.records import Timestamp
from wasel_core.domain.submission import SubmissionExecution


class PreparedCreationPort(Protocol):
    def prepare_creation(
        self, request: CompanyOrderCreationRequest, recorded_at: Timestamp
    ) -> SubmissionJournal:
        """Pure translation; no dispatch, credentials or external side effects."""
        ...

    async def execute_prepared(self, journal: SubmissionJournal) -> CompanyOrderCreationResult:
        """Use exactly saved parameters through CompanyOrderCreationPort once.

        No hidden retry/lookup. Never retranslate with later mappings/defaults.
        Adapters must classify possible dispatch as unknown, not definite failure.
        """
        ...


class SubmissionStore(Protocol):
    def load(self, key: ReviewKey) -> SubmissionExecution | None: ...
    def load_review(self, key: ReviewKey) -> OrderReview: ...
    def claim(self, execution: SubmissionExecution) -> tuple[SubmissionExecution, bool]:
        """Atomically compare current review and save all pre-dispatch records.

        Only a newly confirmed commit returns True. Existing claims return False.
        Uncertain commits raise; reading a claim later never grants dispatch.
        """
        ...

    def finish(
        self, execution: SubmissionExecution, result: CompanyOrderCreationResult
    ) -> SubmissionExecution: ...

    def interrupt(self, execution: SubmissionExecution, at: Timestamp) -> None: ...
