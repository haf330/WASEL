"""One complete WhatsApp review. No parsing, creation, automatic resends or recovery."""

from uuid import uuid4

from pydantic import ValidationError

from wasel_core.checking.orders import OrderChecker
from wasel_core.domain.cases import OrderConfirmation
from wasel_core.domain.messaging import MessageSendResult, MessageStatus, TextMessage
from wasel_core.domain.order_checking import OrderCheckRequest, OrderCheckResult
from wasel_core.domain.order_review import OrderReview, ReviewKey, SummaryReply
from wasel_core.domain.order_summary import order_summary
from wasel_core.domain.records import utc_now
from wasel_core.ports.messaging import MessagingPort
from wasel_core.ports.order_review import OrderReviewStore


class ReviewRefused(ValueError):
    """Expected workflow gate; code is safe, stable and excludes order contents."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class OrderReviewer:
    def __init__(self, store: OrderReviewStore, messaging: MessagingPort, *, clock=utc_now):
        self.store = store
        self.messaging = messaging
        self.clock = clock

    def start(self, request, checks, recipient, conversation_id) -> OrderReview:
        """Only initial import accepts an existing matching report; insert cannot overwrite."""
        request = OrderCheckRequest.model_validate_json(request.model_dump_json())
        checks = OrderCheckResult.model_validate_json(checks.model_dump_json())
        if checks.matches_current_inputs(request):
            # The checked request may hold company areas the resolver found.
            request = checks.request
        return self.store.create(
            OrderReview(
                request=request,
                checks=checks,
                recipient=recipient,
                conversation_id=conversation_id,
            )
        )

    def _save(self, current, **updates):
        replacement = OrderReview.model_validate(
            current.model_dump() | updates | {"revision": current.revision + 1}
        )
        return self.store.replace(replacement, expected_revision=current.revision)

    def _checked(self, review):
        if review.checks is None:
            raise ReviewRefused("checks_invalidated")
        if review.checks.blocks_submission:
            raise ReviewRefused("blocking_checks")

    def invalidate_checks(self, key: ReviewKey, reason: str) -> OrderReview:
        """Persist first. Business approval remains recorded but cannot be used."""
        return self._save(self.store.load(key), checks=None, invalidation_reason=reason)

    async def recheck(
        self, key: ReviewKey, checker: OrderChecker, *, request: OrderCheckRequest | None = None
    ) -> OrderReview:
        """Persist invalidity before I/O; concurrent corrections cannot be overwritten."""
        current = self.store.load(key)
        request = OrderCheckRequest.model_validate_json(
            (request or current.request).model_dump_json()
        )
        if (
            request.order.draft_id != key.draft_id
            or request.order.merchant_id != key.merchant_id
            or request.account_context.actor_id != current.request.account_context.actor_id
            or request.order.entry_mode != current.request.order.entry_mode
        ):
            raise ReviewRefused("review_identity_changed")
        business_changed = OrderConfirmation.fingerprint_for(
            request.order
        ) != OrderConfirmation.fingerprint_for(current.request.order)
        reset = (
            dict(
                summary=None,
                summary_prepared_at=None,
                send_result=None,
                reply=None,
                confirmation=None,
            )
            if business_changed
            else {}
        )
        pending = self._save(
            current,
            request=request,
            checks=None,
            invalidation_reason="Rechecking current complete inputs",
            **reset,
        )
        checks = await checker.check_order(request)
        checks = OrderCheckResult.model_validate_json(checks.model_dump_json())
        return self._save(pending, request=checks.request, checks=checks, invalidation_reason=None)

    def attach_background_checks(self, key, checks, *, expected_revision):
        """Attach post-confirmation geography without changing the approved order.

        Only company mapping context and matching check results may change. An
        observed revision conflict never overwrites another writer's correction.
        """
        current = self.store.load(key)
        checks = OrderCheckResult.model_validate_json(checks.model_dump_json())
        if current.revision != expected_revision:
            raise ReviewRefused("review_changed")
        if not current.confirmation_usable:
            raise ReviewRefused("confirmation_required")
        if (
            checks.request.order != current.request.order
            or checks.request.account_context != current.request.account_context
            or checks.request.country_context != current.request.country_context
        ):
            raise ReviewRefused("confirmed_inputs_changed")
        if checks.blocks_submission:
            raise ReviewRefused("blocking_checks")
        return self._save(current, request=checks.request, checks=checks, invalidation_reason=None)

    async def send_summary(self, key: ReviewKey, *, language: str = "en") -> OrderReview:
        """`language` (SV17): the merchant's language for the summary's fixed text."""
        current = self.store.load(key)
        self._checked(current)
        if current.summary is not None and not (
            current.send_result is not None
            and current.send_result.status == MessageStatus.FAILED
            and current.confirmation is None
        ):
            raise ReviewRefused("summary_already_prepared")
        # Save association before dispatch. A crash/unknown result never causes an automatic resend.
        pending = self._save(
            current,
            summary=TextMessage(
                message_reference=uuid4(),
                recipient=current.recipient,
                conversation_id=current.conversation_id,
                text=order_summary(current.request, language),
            ),
            summary_prepared_at=self.clock(),
            send_result=None,
        )
        raw = await self.messaging.send_text(pending.summary)
        try:
            result = MessageSendResult.model_validate(
                raw.model_dump(warnings=False) if isinstance(raw, MessageSendResult) else raw
            )
            if (
                not result.matches_request(pending.summary)
                or result.recorded_at < pending.summary_prepared_at
            ):
                raise ValueError("unusable send report")
        except (ValidationError, ValueError):
            result = MessageSendResult(
                message_reference=pending.summary.message_reference,
                input_fingerprint=pending.summary.fingerprint(),
                status="unknown",
                recorded_at=self.clock(),
                reason="Unusable or mismatched summary send report",
            )
        return self._save(pending, send_result=result)

    def apply_reply(self, key: ReviewKey, reply: SummaryReply) -> OrderReview:
        current = self.store.load(key)
        reply = SummaryReply.model_validate_json(reply.model_dump_json())
        if not current.accepts_reply(reply):
            raise ReviewRefused("reply_not_correlated")
        if reply.decision == "correction_requested":
            return self._save(
                current,
                checks=None,
                invalidation_reason="Correction requested; supply complete corrected inputs",
                summary=None,
                summary_prepared_at=None,
                send_result=None,
                reply=None,
                confirmation=None,
            )
        self._checked(current)
        if current.send_result is not None and current.send_result.status == MessageStatus.FAILED:
            raise ReviewRefused("summary_send_failed")
        if current.reply is not None:
            if current.reply == reply:
                return current
            raise ReviewRefused("already_confirmed")
        confirmation = OrderConfirmation(
            confirmed_by=reply.actor_id,
            confirmed_at=reply.occurred_at,
            order_fingerprint=OrderConfirmation.fingerprint_for(current.request.order),
            evidence_reference=reply.evidence_reference,
        )
        return self._save(current, reply=reply, confirmation=confirmation)

    def confirmation_evidence(self, key: ReviewKey) -> OrderConfirmation:
        """Later automatic submission must use this gate and enforce company authority."""
        current = self.store.load(key)
        self._checked(current)
        if not current.confirmation_usable:
            raise ReviewRefused("confirmation_required")
        return current.confirmation
