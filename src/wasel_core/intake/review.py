"""Connect transient intake to existing checking/review, without creation authority."""

from uuid import UUID

from pydantic import TypeAdapter

from wasel_core.checking import OrderChecker, OrderReviewer, ReviewRefused
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.domain.order_review import SummaryReply
from wasel_core.domain.records import Timestamp, utc_now
from wasel_core.intake.state import Intake, Proposal


class SingleOrderConversation:
    """One serialized conversation. The channel must establish context and sender.

    The host owns synchronization, message IDs and model execution. It must call
    begin_turn before interpretation, then apply with that returned state token.
    No transcript/incomplete-input persistence or external company creation exists.
    """

    def __init__(
        self,
        intake: Intake,
        checker: OrderChecker,
        reviewer: OrderReviewer,
        recipient: MessageRecipient,
        conversation_id: UUID,
    ):
        if recipient.channel != "whatsapp":
            raise ValueError("single-order conversation review is WhatsApp-only")
        self.intake = intake
        self.checker = checker
        self.reviewer = reviewer
        self.recipient = recipient
        self.conversation_id = conversation_id
        self.key = None
        self.turn = 0
        self.active_message = None
        self.message_received_at = None
        self.review_notice = None
        self.correction_pending = False

    def review(self):
        return self.reviewer.store.load(self.key) if self.key else None

    def begin_turn(self, message_id: str, text: str, *, occurred_at=None):
        if self.intake.cancelled:
            raise ValueError("Conversation is cancelled")
        if not text.strip() or any(m["id"] == message_id for m in self.intake.transcript):
            raise ValueError("A new nonempty merchant message is required")
        received_at = TypeAdapter(Timestamp).validate_python(
            occurred_at if occurred_at is not None else utc_now()
        )
        self.turn += 1
        self.active_message = message_id
        self.message_received_at = received_at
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
        review = self.review()
        usable = bool(
            review
            and review.confirmation_usable
            and not self.correction_pending
            and state["status"] == "ready_for_checking"
        )
        state["review"] = {
            "status": "confirmed"
            if usable
            else "processing"
            if self.intake.interpretation_pending
            else "blocked"
            if review and review.checks and review.checks.blocks_submission
            else "send_failed"
            if review and review.send_result and review.send_result.status == "failed"
            else "awaiting_approval"
            if review
            and review.summary
            and review.checks
            and state["status"] == "ready_for_checking"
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
            "company_creation_attempted": False,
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
        if turn != self.turn or not self.intake.interpretation_pending:
            raise ValueError("Stale or already applied interpretation")
        try:
            return await self._apply(proposal, turn=turn)
        except BaseException:
            self.fail_turn()
            raise

    async def _apply(self, proposal: Proposal, *, turn: int):
        if turn != self.turn or not self.intake.interpretation_pending:
            raise ValueError("Stale or already applied interpretation")
        before = self.review()
        previous_revision = self.intake.revision
        # This call validates all source references before accepting any mutations.
        outcome = self.intake.apply(proposal)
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
        if self.intake.snapshot()["status"] == "ready_for_checking" and not self.correction_pending:
            request = self.intake.check_request
            current = self.review()
            if current is None:
                checks = await self.checker.check_order(request)
                current = self.reviewer.start(request, checks, self.recipient, self.conversation_id)
                self.key = current.key
            elif current.checks is None or not current.checks.matches_request(request):
                current = await self.reviewer.recheck(self.key, self.checker, request=request)
            if not current.checks.blocks_submission and current.summary is None:
                current = await self.reviewer.send_summary(self.key)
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
        state = self.snapshot()
        outcome["state"] = {k: v for k, v in state.items() if k not in ("trace", "transcript")}
        return outcome

    def confirmation_evidence(self):
        if (
            self.intake.snapshot()["status"] != "ready_for_checking"
            or self.correction_pending
            or not self.key
        ):
            raise ReviewRefused("intake_not_ready")
        return self.reviewer.confirmation_evidence(self.key)
