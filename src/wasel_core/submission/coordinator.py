"""Automatic next step after trusted confirmation; never an extra merchant command."""

from uuid import uuid4

from pydantic import ValidationError

from wasel_core.domain.cases import OrderSubmission
from wasel_core.domain.creation import CompanyOrderCreationRequest, CompanyOrderCreationResult
from wasel_core.domain.order_review import ReviewKey
from wasel_core.domain.records import utc_now
from wasel_core.domain.submission import SubmissionExecution, SubmissionOutcome, SubmissionRefused
from wasel_core.memory.database import MemoryFailure
from wasel_core.ports.submission import PreparedCreationPort, SubmissionStore


class OrderSubmitter:
    def __init__(self, store: SubmissionStore, creation: PreparedCreationPort, *, clock=utc_now):
        self.store, self.creation, self.clock = store, creation, clock

    async def submit(self, key: ReviewKey) -> SubmissionOutcome:
        key = ReviewKey.model_validate_json(key.model_dump_json())
        existing = self.store.load(key)
        if existing is not None:
            return SubmissionOutcome(execution=existing)
        review = self.store.load_review(key)
        if review.checks is None:
            raise SubmissionRefused("checks_invalidated")
        if review.checks.blocks_submission:
            raise SubmissionRefused("blocking_checks")
        if not review.confirmation_usable:
            raise SubmissionRefused("confirmation_required")
        request = CompanyOrderCreationRequest(
            order=review.request.order,
            account_context=review.request.account_context,
            confirmation=review.confirmation,
            submission_reference=uuid4(),
            country_context=review.request.country_context,
            geo_resolution=review.checks.geo_resolution,
        )
        # Round-trip prevents a mutable nested object from changing the frozen inputs.
        journal = self.creation.prepare_creation(request, self.clock())
        execution = SubmissionExecution.model_validate_json(
            SubmissionExecution(
                review=review, journal=journal, attempt_id=uuid4(), case_revision=1
            ).model_dump_json()
        )
        if execution.journal.request.fingerprint() != request.fingerprint():
            raise SubmissionRefused("translation_changed_request")
        # No external call if claim raises, including UnknownCommit. Never recover
        # dispatch authority by reading a row after an uncertain commit.
        execution, owned = self.store.claim(execution)
        if not owned:
            return SubmissionOutcome(execution=execution)
        try:
            raw = await self.creation.execute_prepared(execution.journal)
        except BaseException:
            # Cancellation/programming failures remain visible. Best effort only;
            # the already durable unfinished claim protects against resend even
            # when recording this interruption also fails.
            try:
                self.store.interrupt(execution, self.clock())
            except MemoryFailure:
                pass
            raise
        try:
            result = CompanyOrderCreationResult.model_validate(
                raw.model_dump(warnings=False)
                if isinstance(raw, CompanyOrderCreationResult)
                else raw
            )
            if (
                not result.matches_request(execution.journal.request)
                or result.submission.recorded_at < execution.journal.recorded_at
            ):
                raise ValueError("unusable creation report")
        except (ValidationError, ValueError):
            request = execution.journal.request
            result = CompanyOrderCreationResult(
                input_fingerprint=request.fingerprint(),
                submission=OrderSubmission(
                    status="unknown",
                    submission_reference=request.submission_reference,
                    submitted_order=request.order,
                    submitted_geo_resolution=request.geo_resolution,
                    country_context=request.country_context,
                    recorded_at=self.clock(),
                    reason="Unusable or mismatched creation report; lookup required",
                ),
            )
        try:
            saved = self.store.finish(execution, result)
        except MemoryFailure as error:
            return SubmissionOutcome(
                execution=execution,
                persistence="unconfirmed",
                observed_result=result,
                warning=f"Result persistence unconfirmed ({error.code}); "
                "reconciliation required; do not resend",
            )
        return SubmissionOutcome(execution=saved)
