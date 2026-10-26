"""In-memory synthetic-only messaging adapter; never contacts real recipients."""

from uuid import uuid4

from wasel_core.domain.messaging import MessageSendResult, MessageStatus, TextMessage
from wasel_core.domain.records import utc_now


class RecordingMessagingAdapter:
    def __init__(self) -> None:
        self.messages: list[TextMessage] = []

    async def send_text(self, request: TextMessage) -> MessageSendResult:
        self.messages.append(request)
        return MessageSendResult(
            message_reference=request.message_reference,
            input_fingerprint=request.fingerprint(),
            status=MessageStatus.ACCEPTED,
            recorded_at=utc_now(),
            provider_reference=f"recording:{uuid4()}",
        )
