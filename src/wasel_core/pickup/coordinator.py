"""One pickup request: company reads, branch recipient, claimed single notification.

Company records alone decide the orders, address and branch (owner P1/P2). Any
failed read, no awaiting orders or no recipient is saved as held and nothing is
sent. Otherwise `prepare` returns an unsaved draft for the merchant to confirm
(P8); only `send` with that confirmation claims and notifies. A saved reference
is returned unchanged, so a request is never resent. Merchant-facing wording,
timing and promises are deferred (P4).
"""

from uuid import UUID, uuid4

from wasel_core.domain.accounts import AccountContext
from wasel_core.domain.messaging import MessageRecipient, MessageStatus, TextMessage
from wasel_core.domain.pickup import (
    AwaitingPickupOrder,
    MerchantNote,
    MerchantPickupProfile,
    PickupHoldReason,
    PickupNoteKind,
    PickupReadRequest,
    PickupRequest,
    PickupRequestState,
)
from wasel_core.domain.policy import CompanyPolicy
from wasel_core.domain.records import Record, Timestamp, utc_now
from wasel_core.memory.database import MemoryConflict, MemoryNotFound
from wasel_core.ports.messaging import MessagingPort
from wasel_core.ports.pickup import CompanyPickupPort


def pickup_notice(reference, context, profile, orders, *, simulated: bool, notes=()) -> str:
    """Fixed English template for the branch or customer-service recipient.

    Merchant notes are labelled as statements outside company records (P9/P10).
    """
    lines = ["SIMULATED - no real pickup"] if simulated else []
    lines += [
        "WASEL pickup request",
        f"Reference: {reference}",
        f"Merchant: {context.merchant_name} ({context.merchant_id})",
        f"Pickup branch: {profile.pickup_branch_id}",
        f"Pickup address: {profile.pickup_address}",
        f"Orders awaiting pickup in company records ({len(orders)}):",
        *(f"- {order.company_order_number}" for order in orders),
    ]
    # TM4: the ready time and the vehicle the merchant asked for come first.
    for kind, title in ((PickupNoteKind.READY_TIME, "Ready"), (PickupNoteKind.VEHICLE, "Vehicle")):
        said = [note.text for note in notes if note.kind == kind]
        if said:
            lines.append(f"{title} (merchant): {'; '.join(said)}")
    others = [n for n in notes if n.kind not in (PickupNoteKind.READY_TIME, PickupNoteKind.VEHICLE)]
    if others:
        lines.append("Merchant notes (merchant statements, not in company records):")
        lines += [f"- {note.kind.value.replace('_', ' ')}: {note.text}" for note in others]
    return "\n".join(lines)


class PickupDraft(Record):
    """An unsaved, unconfirmed request; lost on restart, and nothing was sent."""

    pickup_reference: UUID
    context: AccountContext
    created_at: Timestamp
    profile: MerchantPickupProfile
    orders: tuple[AwaitingPickupOrder, ...]
    recipient: MessageRecipient


def _read_failure(result, read) -> str | None:
    if not result.matches_request(read):
        return "invalid_company_data: result does not match the request"
    if result.status != "found":
        return f"{result.status}: {result.reason}"
    return None


class PickupCoordinator:
    def __init__(
        self,
        company: CompanyPickupPort,
        store,
        messaging: MessagingPort,
        policy: CompanyPolicy,
        *,
        clock=utc_now,
    ):
        self.company, self.store, self.messaging = company, store, messaging
        self.policy, self.clock = policy, clock

    def _save(self, request: PickupRequest) -> PickupRequest:
        try:
            return self.store.create(request)
        except MemoryConflict:
            # A concurrent call saved this reference first; never send twice.
            return self.store.load(request.merchant_id, request.pickup_reference)

    async def request_pickup(
        self,
        context: AccountContext,
        pickup_reference: UUID,
        *,
        confirmation: str,
        notes: tuple[MerchantNote, ...] = (),
    ) -> PickupRequest:
        """Prepare and send at once, for a confirmation already obtained."""
        prepared = await self.prepare(context, pickup_reference)
        if isinstance(prepared, PickupRequest):
            return prepared
        return await self.send(prepared, confirmation=confirmation, notes=notes)

    async def prepare(
        self, context: AccountContext, pickup_reference: UUID
    ) -> PickupRequest | PickupDraft:
        """Return a saved request, a newly held one, or a draft awaiting confirmation."""
        try:
            return self.store.load(context.merchant_id, pickup_reference)
        except MemoryNotFound:
            pass
        base = dict(
            pickup_reference=pickup_reference,
            merchant_id=context.merchant_id,
            requested_by=context.actor_id,
            created_at=self.clock(),
        )

        def held(reason, detail, **found):
            return self._save(
                PickupRequest(
                    **base,
                    state=PickupRequestState.HELD,
                    hold_reason=reason,
                    detail=detail,
                    **found,
                )
            )

        read = PickupReadRequest(account_context=context)
        profile = await self.company.read_pickup_profile(read)
        if failure := _read_failure(profile, read):
            return held(PickupHoldReason.PROFILE_UNAVAILABLE, failure)
        found = {"profile": profile.profile}
        awaiting = await self.company.list_orders_awaiting_pickup(read)
        if failure := _read_failure(awaiting, read):
            return held(PickupHoldReason.ORDERS_UNAVAILABLE, failure, **found)
        if not awaiting.orders:
            return held(
                PickupHoldReason.NO_AWAITING_ORDERS,
                "Company records show no orders awaiting pickup",
                **found,
            )
        found["orders"] = awaiting.orders
        recipient = self.policy.pickup_recipient_for(profile.profile.pickup_branch_id)
        if recipient is None:
            return held(
                PickupHoldReason.NO_RECIPIENT,
                "No pickup recipient configured for this branch and no fallback",
                **found,
            )

        return PickupDraft(
            pickup_reference=pickup_reference,
            context=context,
            created_at=base["created_at"],
            profile=profile.profile,
            orders=awaiting.orders,
            recipient=recipient,
        )

    async def send(
        self,
        draft: PickupDraft,
        *,
        confirmation: str,
        notes: tuple[MerchantNote, ...] = (),
    ) -> PickupRequest:
        """Claim the confirmed draft, then send its one notification."""
        try:
            return self.store.load(draft.context.merchant_id, draft.pickup_reference)
        except MemoryNotFound:
            pass
        context, pickup_reference = draft.context, draft.pickup_reference
        recipient = draft.recipient
        message = TextMessage(
            message_reference=uuid4(),
            recipient=recipient,
            text=pickup_notice(
                pickup_reference,
                context,
                draft.profile,
                draft.orders,
                simulated=self.policy.simulated,
                notes=notes,
            ),
        )
        claimed = self._save(
            PickupRequest(
                pickup_reference=pickup_reference,
                merchant_id=context.merchant_id,
                requested_by=context.actor_id,
                created_at=draft.created_at,
                profile=draft.profile,
                orders=draft.orders,
                state=PickupRequestState.CLAIMED,
                recipient=recipient,
                confirmation=confirmation,
                notes=notes,
                message=message,
            )
        )
        if claimed.message != message:
            return claimed  # Another caller claimed this reference.

        # Claimed before I/O: a crash, failure or unknown outcome is never resent.
        try:
            result = await self.messaging.send_text(message)
        except Exception as error:
            return self.store.record_outcome(
                claimed.model_copy(
                    update={
                        "state": PickupRequestState.UNKNOWN,
                        "detail": f"Send raised {type(error).__name__}; delivery unconfirmed",
                    }
                )
            )
        if not result.matches_request(message):
            return self.store.record_outcome(
                claimed.model_copy(
                    update={
                        "state": PickupRequestState.UNKNOWN,
                        "detail": "Send result does not match the notification",
                    }
                )
            )
        state = {
            MessageStatus.ACCEPTED: PickupRequestState.SENT,
            MessageStatus.DELIVERED: PickupRequestState.SENT,
            MessageStatus.FAILED: PickupRequestState.FAILED,
            MessageStatus.UNKNOWN: PickupRequestState.UNKNOWN,
        }[result.status]
        return self.store.record_outcome(
            PickupRequest.model_validate(
                claimed.model_dump() | {"state": state, "send_result": result.model_dump()}
            )
        )
