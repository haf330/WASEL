"""Connect transient intake to checking/review and optional durable submission."""

from copy import deepcopy
from uuid import UUID, uuid4

from pydantic import TypeAdapter

from wasel_core.checking import OrderChecker, OrderReviewer, ReviewRefused
from wasel_core.domain.address_assessment import AddressAssessmentResult
from wasel_core.domain.messaging import MessageRecipient, MessageSendResult, TextMessage
from wasel_core.domain.order_history import HistorySummary
from wasel_core.domain.order_review import ReviewKey, SummaryReply
from wasel_core.domain.records import Timestamp
from wasel_core.intake.history import confirmed_history, remember_summary
from wasel_core.intake.replies import submission_reply
from wasel_core.intake.semantic import (
    DEFERRED_WITH_GEOGRAPHY,
    ReviewUnavailable,
    audit_request,
    holds,
)
from wasel_core.intake.state import Intake, Proposal


class SingleOrderConversation:
    """One serialized conversation. The channel must establish context and sender.

    The host owns synchronization, message IDs and model execution. It must call
    begin_turn before interpretation, then apply with that returned state token.
    Draft save/load retains active input and summary history. Confirmed history saves
    before optional handoff to the existing durable submission coordinator.
    """

    def __init__(
        self,
        intake: Intake,
        checker: OrderChecker,
        reviewer: OrderReviewer,
        recipient: MessageRecipient,
        conversation_id: UUID,
        *,
        semantic_reviewer=None,
        repair=None,
        address_assessor=None,
        submitter=None,
        confirmed_handler=None,
        history_store=None,
    ):
        if recipient.channel != "whatsapp":
            raise ValueError("single-order conversation review is WhatsApp-only")
        self.history_store = history_store
        self.summary_history = []
        self.history_complete = True
        self.confirmed_handler = confirmed_handler
        self.confirmed_saved = False
        self.submitter = submitter
        self.submission_started = False
        self.submission_outcome = None
        self.outcome_reports = {}
        self.intake = intake
        self.checker = checker
        self.reviewer = reviewer
        self.recipient = recipient
        self.conversation_id = conversation_id
        self.semantic_reviewer = semantic_reviewer
        self.repair = repair
        self.address_assessor = address_assessor
        self.address_assessment = None
        self.semantic_pending = False
        self.semantic_hold = False
        self.semantic_findings = set()
        self.semantic_audits = []
        self.summary_was_presented = False
        self.key = None
        self.turn = 0
        self.active_message = None
        self.message_received_at = None
        self.review_notice = None
        self.correction_pending = False

    def review(self):
        return self.reviewer.store.load(self.key) if self.key else None

    def save(self) -> dict:
        """CR-4b: the conversation between turns, to resume a draft. A review summary survives
        only when the reviewer's store is durable; otherwise the order is checked again."""
        if self.submission_started or self.confirmed_saved:
            raise ValueError("A confirmed or submitted order is not a draft.")
        return {
            "format": "wasel-order-conversation-v1",
            "summary_history": [s.model_dump(mode="json") for s in self.summary_history],
            "history_complete": self.history_complete,
            "intake": self.intake.save(),
            "semantic_hold": self.semantic_hold,
            "semantic_findings": sorted(self.semantic_findings),
            "semantic_audits": deepcopy(self.semantic_audits),
            "summary_was_presented": self.summary_was_presented,
            "turn": self.turn,
            "review_notice": self.review_notice,
            "correction_pending": self.correction_pending,
            "address_assessment": self.address_assessment.model_dump(mode="json")
            if self.address_assessment
            else None,
            "key": self.key.model_dump(mode="json") if self.key else None,
        }

    def load(self, saved: dict) -> None:
        if saved.get("format") != "wasel-order-conversation-v1":
            raise ValueError("Unknown saved conversation format.")
        self.summary_history = [
            HistorySummary.model_validate(s) for s in saved.get("summary_history", [])
        ]
        self.history_complete = saved.get("history_complete", False)
        self.intake.load(saved["intake"])
        self.semantic_hold = saved["semantic_hold"]
        self.semantic_findings = set(saved["semantic_findings"])
        self.semantic_audits = deepcopy(saved["semantic_audits"])
        self.summary_was_presented = saved["summary_was_presented"]
        self.turn = saved["turn"]
        self.review_notice = saved["review_notice"]
        self.correction_pending = saved["correction_pending"]
        self.address_assessment = (
            AddressAssessmentResult.model_validate(saved["address_assessment"])
            if saved["address_assessment"]
            else None
        )
        self.key = ReviewKey.model_validate(saved["key"]) if saved["key"] else None

    def begin_turn(self, message_id: str, text: str, *, occurred_at=None, earlier=()):
        """`earlier` (MB1): (message_id, text) pairs sent just before this message in the
        same burst. Each stays its own source message; all are read as one turn."""
        if self.submission_started or self.confirmed_saved:
            raise ReviewRefused("submission_started")
        if self.intake.cancelled:
            raise ValueError("Conversation is cancelled")
        burst = (*earlier, (message_id, text))
        known = {m["id"] for m in self.intake.transcript}
        if any(not value.strip() or identity in known for identity, value in burst) or len(
            {identity for identity, _ in burst}
        ) != len(burst):
            raise ValueError("A new nonempty merchant message is required")
        received_at = TypeAdapter(Timestamp).validate_python(
            occurred_at if occurred_at is not None else self.intake.clock()
        )
        self.turn += 1
        self.intake.begin_place_turn()
        request = self.intake.address_input()
        assessment = self.address_assessment
        self.intake.address_question_message_id = message_id
        self.intake.address_question_options = (
            assessment.options
            if request
            and assessment
            and assessment.matches_request(request)
            and assessment.status in ("needs_detail", "ambiguous")
            else ()
        )
        self.active_message = message_id
        self.message_received_at = received_at
        self.intake.current_messages = tuple(identity for identity, _ in burst)
        for identity, value in earlier:
            self.intake.transcript.append(
                {
                    "id": identity,
                    "role": "merchant",
                    "text": value,
                    "occurred_at": received_at.isoformat(),
                }
            )
        self.intake.transcript.append(
            {
                "id": message_id,
                "role": "merchant",
                "text": text,
                "occurred_at": received_at.isoformat(),
            }
        )
        self.intake.interpretation_pending = True
        self.intake.last_error = None
        self.review_notice = None
        return self.turn

    def snapshot(self):
        state = self.intake.snapshot()
        address_input = self.intake.address_input()
        current_assessment = (
            self.address_assessment
            if address_input
            and self.address_assessment
            and self.address_assessment.matches_request(address_input)
            else None
        )
        state["address_assessment"] = (
            current_assessment.model_dump(mode="json") if current_assessment else None
        )
        review = self.review()
        usable = bool(
            review
            and review.confirmation_usable
            and not self.correction_pending
            and not self.semantic_pending
            and not self.semantic_hold
            and state["status"] == "ready_for_checking"
        )
        state["semantic_review"] = {
            "outstanding_fields": sorted(self.semantic_findings),
            "status": "processing"
            if self.semantic_pending
            else "needs_clarification"
            if self.semantic_hold
            else self.semantic_audits[-1]["status"]
            if self.semantic_audits
            else "not_run",
            "attempts": deepcopy(self.semantic_audits),
        }
        if self.semantic_hold and not self.intake.cancelled:
            state["status"] = "needs_details"
            state["issues"]["semantic_review"] = "Resolve the outstanding source interpretation."
        state["review"] = {
            "status": "confirmed"
            if usable
            else "processing"
            if self.intake.interpretation_pending or self.semantic_pending
            else "blocked"
            if review and review.checks and review.checks.blocks_submission
            else "send_failed"
            if review and review.send_result and review.send_result.status == "failed"
            else "awaiting_approval"
            if review
            and review.summary
            and review.checks
            and state["status"] == "ready_for_checking"
            and not self.semantic_hold
            else "collecting",
            "summary": review.summary.model_dump(mode="json")
            if review and review.summary
            else None,
            "send_status": (review.send_result.status if review.send_result else "unknown")
            if review and review.summary
            else None,
            "checks": review.checks.model_dump(mode="json") if review and review.checks else None,
            "confirmation": review.confirmation.model_dump(mode="json") if usable else None,
            "notice": self.review_notice,
            "correction_pending": self.correction_pending,
            "company_creation_attempted": None if self.submission_started else False,
            "submission_status": self.submission_outcome.status
            if self.submission_outcome
            else "unfinished"
            if self.submission_started
            else "not_started",
        }
        return state

    def _reply(self, review, decision):
        return SummaryReply(
            message_reference=review.summary.message_reference,
            message_fingerprint=review.summary.fingerprint(),
            recipient=self.recipient,
            conversation_id=self.conversation_id,
            actor_id=self.intake.account.actor_id,
            occurred_at=self.message_received_at,
            evidence_reference=f"merchant-message:{self.active_message}",
            decision=decision,
        )

    def _invalidate(self):
        review = self.review()
        if review and review.summary:
            self.reviewer.apply_reply(review.key, self._reply(review, "correction_requested"))
        elif review and review.checks is not None:
            self.reviewer.invalidate_checks(review.key, "Intake changed or interpretation failed")

    def fail_turn(self):
        # Keep the partial input and block all use of earlier confirmation.
        self.intake.interpretation_pending = True
        review = self.review()
        if review and review.checks is not None:
            # Preserve a prepared/unknown send and historical approval. A failed
            # interpretation is not a business correction or permission to resend.
            self.reviewer.invalidate_checks(review.key, "Interpretation or execution failed")

    async def apply(self, proposal: Proposal, *, turn: int):
        if self.submission_started or self.confirmed_saved:
            raise ReviewRefused("submission_started")
        if turn != self.turn or not self.intake.interpretation_pending:
            raise ValueError("Stale or already applied interpretation")
        try:
            remember_summary(self)
            outcome = await self._apply(proposal, turn=turn)
            remember_summary(self)
            if self.snapshot()["review"]["status"] == "confirmed":
                if self.history_store is not None:
                    self.history_store.save(confirmed_history(self))
                elif self.submitter is not None or self.confirmed_handler is not None:
                    raise ValueError("Durable history is required before confirmation handoff")
        except BaseException:
            self.fail_turn()
            raise
        if (
            self.confirmed_handler is not None
            and self.snapshot()["review"]["status"] == "confirmed"
        ):
            self.confirmation_evidence()
            self.confirmed_handler(self.key, proposal.response_language)
            self.confirmed_saved = True
        # Sending failures must not invalidate or repeat an already claimed submission.
        if (
            self.confirmed_handler is None
            and self.submitter is not None
            and self.snapshot()["review"]["status"] == "confirmed"
        ):
            self.confirmation_evidence()
            self.submission_started = True
            self.submission_outcome = await self.submitter.submit(self.key)
            await self.report(self.submission_outcome, language=proposal.response_language)
            outcome["state"]["review"] = self.snapshot()["review"]
        return outcome

    async def report(self, outcome, *, language="en"):
        """Send one observation once per process; never retry or grant creation authority.

        The host owns durable channel receipt/deduplication across restarts.
        """
        if self.key is None or outcome.execution.key != self.key:
            raise ReviewRefused("outcome_review_mismatch")
        text = submission_reply(outcome, language=language)
        fingerprint = outcome.fingerprint()
        if fingerprint in self.outcome_reports:
            return self.outcome_reports[fingerprint]
        message = TextMessage(
            message_reference=uuid4(),
            recipient=self.recipient,
            conversation_id=self.conversation_id,
            text=text,
        )
        # Record the attempt before I/O; unknown/failed sends do not automatically resend.
        self.outcome_reports[fingerprint] = None
        result = MessageSendResult.model_validate(await self.reviewer.messaging.send_text(message))
        if not result.matches_request(message):
            raise ValueError("Outcome message result does not match request")
        self.outcome_reports[fingerprint] = result
        return result

    async def _apply(self, proposal: Proposal, *, turn: int):
        if turn != self.turn or not self.intake.interpretation_pending:
            raise ValueError("Stale or already applied interpretation")
        before = self.review()
        audit_count_before = len(self.semantic_audits)
        self.summary_was_presented = self.summary_was_presented or bool(before and before.summary)
        previous_revision = self.intake.revision
        previous_details = deepcopy(self.intake.details)
        was_semantic_hold = self.semantic_hold
        # Shared interpretation references are atomic; invalid fields retain holds.
        outcome = self.intake.apply(proposal)
        if not self.intake.defer_geography:
            await self._assess_address(turn)
        changed = self.intake.revision != previous_revision
        correction = proposal.review_decision == "correction"
        if changed or correction:
            self._invalidate()
        if correction and not changed:
            self.correction_pending = True
            self.review_notice = (
                "Ask what needs correction or whether to retain the earlier details."
            )
        elif changed or proposal.intent == "finished":
            self.correction_pending = False
        # With geography deferred the review is optional: it runs only when the host
        # supplies a reviewer (SV1, A2). Otherwise it is required, as before.
        needs_audit = (
            (not self.intake.defer_geography or self.semantic_reviewer is not None)
            and not self.intake.cancelled
            and (self.intake.complete or self.summary_was_presented or was_semantic_hold)
        )
        if needs_audit and self.semantic_reviewer is None:
            raise ValueError("Semantic reviewer is not configured")
        if self.semantic_reviewer and needs_audit:
            self.semantic_pending = True
            try:
                for attempt in range(2):
                    request = audit_request(
                        self.intake,
                        proposal,
                        self.review(),
                        self.semantic_audits,
                        address_assessment=self.snapshot().get("address_assessment"),
                        outstanding=self.semantic_findings,
                        deferred=DEFERRED_WITH_GEOGRAPHY if self.intake.defer_geography else (),
                    )
                    try:
                        report = await self.semantic_reviewer(request)
                        if (
                            turn != self.turn
                            or audit_request(
                                self.intake,
                                proposal,
                                self.review(),
                                self.semantic_audits,
                                address_assessment=self.snapshot().get("address_assessment"),
                                outstanding=self.semantic_findings,
                                deferred=DEFERRED_WITH_GEOGRAPHY
                                if self.intake.defer_geography
                                else (),
                            )["input_fingerprint"]
                            != request["input_fingerprint"]
                        ):
                            raise ValueError("Semantic input changed during review")
                        report.check(request)
                    except ReviewUnavailable:
                        if turn != self.turn:
                            raise ValueError("Semantic input changed during review") from None
                        self.semantic_audits.append(
                            {
                                "status": "unavailable",
                                "input_fingerprint": request["input_fingerprint"],
                            }
                        )
                        # Never erase a finding because a subsequent call failed.
                        self.semantic_hold = was_semantic_hold or self.semantic_hold
                        break
                    # A fresh pass alone cannot silently erase an earlier finding.
                    resolved = set(outcome.get("repair", outcome)["accepted"])
                    resolved.update(item.field for item in proposal.resolutions)
                    if proposal.intent != "no_change":
                        resolved.add("intent")
                    if proposal.address_quality != "unknown":
                        resolved.add("address_quality")
                    if proposal.review_decision != "none":
                        resolved.add("review_decision")
                    self.semantic_findings.difference_update(resolved)
                    # SV15: a judgment this profile leaves to later work (the address, when
                    # geography is deferred) is recorded in the report but never holds the order;
                    # OC5: nor does the bare absence of optional address detail.
                    deferred = DEFERRED_WITH_GEOGRAPHY if self.intake.defer_geography else ()
                    self.semantic_findings.update(
                        item.field for item in report.findings if holds(item, deferred)
                    )
                    self.semantic_hold = bool(self.semantic_findings)
                    self.semantic_audits.append(
                        {
                            "status": "findings" if self.semantic_hold else "passed",
                            "report": report.model_dump(mode="json"),
                            "input_fingerprint": request["input_fingerprint"],
                        }
                    )
                    if not self.semantic_hold:
                        break
                    self._invalidate()
                    self.review_notice = (
                        "Resolve the source-supported issues or ask for clarification."
                    )
                    if attempt or self.repair is None:
                        break
                    repair_request = audit_request(
                        self.intake,
                        proposal,
                        self.review(),
                        self.semantic_audits,
                        address_assessment=self.snapshot().get("address_assessment"),
                    )
                    repaired_proposal = await self.repair(request, report)
                    if (
                        turn != self.turn
                        or audit_request(
                            self.intake,
                            proposal,
                            self.review(),
                            self.semantic_audits,
                            address_assessment=self.snapshot().get("address_assessment"),
                        )["input_fingerprint"]
                        != repair_request["input_fingerprint"]
                    ):
                        raise ValueError("Semantic input changed during repair")
                    proposal = repaired_proposal
                    repaired = self.intake.apply(proposal)
                    outcome["repair"] = repaired
                    changed = changed or self.intake.revision != previous_revision
                    correction = correction or proposal.review_decision == "correction"
                    if changed or correction:
                        self._invalidate()
                    if self.intake.cancelled:
                        break
            finally:
                self.semantic_pending = False
        if (
            self.intake.snapshot()["status"] == "ready_for_checking"
            and not self.correction_pending
            and not self.semantic_hold
        ):
            request = self.intake.check_request
            current = self.review()
            if current is None:
                checks = await self.checker.check_order(request)
                current = self.reviewer.start(request, checks, self.recipient, self.conversation_id)
                self.key = current.key
            elif current.checks is None or not current.checks.matches_current_inputs(request):
                current = await self.reviewer.recheck(self.key, self.checker, request=request)
            if not current.checks.blocks_submission and current.summary is None:
                current = await self.reviewer.send_summary(
                    self.key, language=proposal.response_language
                )
                self.summary_was_presented = bool(current.summary)
            if proposal.review_decision == "approve":
                # A completion turn cannot approve the summary generated by that turn.
                # Mixed edits/approval cannot approve either the old or new summary.
                if (
                    not changed
                    and not outcome["rejected"]
                    and not correction
                    and before
                    and before.summary
                    and current.summary
                    and current.checks
                    and not current.checks.blocks_submission
                    and proposal.review_reference == str(before.summary.message_reference)
                    and current.summary.fingerprint() == before.summary.fingerprint()
                ):
                    if current.confirmation is None:
                        self.reviewer.apply_reply(self.key, self._reply(current, "confirm"))
                    self.reviewer.confirmation_evidence(self.key)
                else:
                    self.review_notice = "Review the current full summary, then confirm it."
        elif proposal.review_decision == "approve":
            self.review_notice = "Resolve the outstanding details before approval."
        if proposal.review_decision == "unclear":
            self.review_notice = "Ask whether the merchant approves the current summary."
        if len(self.semantic_audits) > audit_count_before:
            current = self.review()
            self.semantic_audits[-1]["summary_reference"] = (
                str(current.summary.message_reference) if current and current.summary else None
            )
            self.semantic_audits[-1]["summary_fingerprint"] = (
                current.summary.fingerprint() if current and current.summary else None
            )
            self.semantic_audits[-1]["check_request_fingerprint"] = (
                self.intake.check_request.fingerprint() if self.intake.check_request else None
            )
        state = self.snapshot()
        outcome["state"] = {k: v for k, v in state.items() if k not in ("trace", "transcript")}
        outcome["saved_changes"] = {
            field: self.intake.details.get(field)
            for field in set(previous_details) | set(self.intake.details)
            if previous_details.get(field) != self.intake.details.get(field)
        }
        return outcome

    async def _assess_address(self, turn):
        if self.address_assessor is None or self.intake.cancelled:
            return
        request = self.intake.address_input()
        if request is None:
            self.address_assessment = None
            return
        if self.intake.address_quality == "no_more_detail":
            return
        if (
            self.address_assessment
            and self.address_assessment.matches_request(request)
            and self.address_assessment.status != "unavailable"
        ):
            self._apply_address_quality(self.address_assessment)
            return
        self.address_assessment = None
        result = await self.address_assessor.assess_address(request)
        if (
            turn != self.turn
            or self.intake.address_input() != request
            or not result.matches_request(request)
        ):
            raise ValueError("Address assessment does not match current collection input")
        self.address_assessment = result
        self._apply_address_quality(result)

    def _apply_address_quality(self, result):
        quality = (
            "adequate"
            if result.status == "sufficient"
            else "needs_detail"
            if result.status in ("needs_detail", "ambiguous")
            else self.intake.address_quality
        )
        if quality != self.intake.address_quality:
            self.intake.address_quality = quality
            self.intake.revision += 1
            self.intake.updated = self.intake.clock()

    def confirmation_evidence(self):
        if (
            self.intake.snapshot()["status"] != "ready_for_checking"
            or self.correction_pending
            or self.semantic_pending
            or self.semantic_hold
            or not self.key
        ):
            raise ReviewRefused("intake_not_ready")
        return self.reviewer.confirmation_evidence(self.key)
