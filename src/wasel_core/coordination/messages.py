"""Send a case message at most once: claim durably, send, then record the outcome.

A claim saved before an interrupted or uncertain send is never sent again. A repeated
dedupe key returns the saved message without calling the messaging port.
"""

from uuid import UUID

from wasel_core.domain.coordination import OutboundMessage, OutboundState
from wasel_core.domain.messaging import MessageStatus
from wasel_core.domain.records import utc_now
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.ports.messaging import MessagingPort


class CaseMessenger:
    def __init__(self, store: SQLiteCoordinationStore, messaging: MessagingPort, *, clock=utc_now):
        self.store, self.messaging, self.clock = store, messaging, clock

    async def send(
        self,
        thread_id: UUID,
        cases: tuple[tuple[str, UUID], ...],
        text: str,
        *,
        dedupe_key: str,
        choices: tuple = (),
    ) -> OutboundMessage:
        claimed, created = self.store.claim_outbound(
            thread_id, cases, text, dedupe_key=dedupe_key, at=self.clock(), choices=choices
        )
        if not created:
            return claimed
        try:
            result = await self.messaging.send_text(claimed.request)
        except Exception as error:
            return self.store.record_send_outcome(
                claimed.model_copy(
                    update={
                        "state": OutboundState.UNKNOWN,
                        "detail": f"Send raised {type(error).__name__}; delivery unconfirmed",
                    }
                )
            )
        if not result.matches_request(claimed.request):
            return self.store.record_send_outcome(
                claimed.model_copy(
                    update={
                        "state": OutboundState.UNKNOWN,
                        "detail": "Send result does not match the message",
                    }
                )
            )
        state = {
            MessageStatus.ACCEPTED: OutboundState.SENT,
            MessageStatus.DELIVERED: OutboundState.SENT,
            MessageStatus.FAILED: OutboundState.FAILED,
            MessageStatus.UNKNOWN: OutboundState.UNKNOWN,
        }[result.status]
        return self.store.record_send_outcome(
            OutboundMessage.model_validate(
                claimed.model_dump() | {"state": state, "send_result": result.model_dump()}
            )
        )
