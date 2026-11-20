"""Test doubles shared by the order checking, review, submission and reconciliation tests."""

from uuid import uuid4

from wasel_core.domain import GeoResolution, SummaryReply
from wasel_core.domain.records import utc_now


class SuppliedSyntheticGeography:
    """Replay one supplied report; deliberately performs no address reasoning."""

    def __init__(self, report: GeoResolution):
        self.report = report

    async def resolve_geography(self, request):
        return self.report


def synthetic_reply(review):
    """Invent an explicit approval event; no language interpretation or delivery evidence."""
    return SummaryReply(
        message_reference=review.summary.message_reference,
        message_fingerprint=review.summary.fingerprint(),
        recipient=review.recipient,
        conversation_id=review.conversation_id,
        actor_id=review.request.account_context.actor_id,
        occurred_at=utc_now(),
        evidence_reference=f"synthetic:approval:{uuid4()}",
        decision="confirm",
    )
