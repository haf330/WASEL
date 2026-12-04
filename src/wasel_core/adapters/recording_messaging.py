"""In-memory synthetic-only messaging adapter; never contacts real recipients."""

import threading
from uuid import uuid4

from wasel_core.domain.messaging import MessageSendResult, MessageStatus, TextMessage
from wasel_core.domain.records import utc_now


class RecordingMessagingAdapter:
    def __init__(self, *, clock=utc_now) -> None:
        self.clock = clock
        self.messages: list[TextMessage] = []
        self._lock = threading.Lock()

    async def send_text(self, request: TextMessage) -> MessageSendResult:
        with self._lock:
            self.messages.append(request)
        return MessageSendResult(
            message_reference=request.message_reference,
            input_fingerprint=request.fingerprint(),
            status=MessageStatus.ACCEPTED,
            recorded_at=self.clock(),
            provider_reference=f"recording:{uuid4()}",
        )
