"""Plain-text seam. The caller owns uncertain resends; no scheduled/group sends."""

from typing import Protocol

from wasel_core.domain.messaging import MessageSendResult, TextMessage


class MessagingPort(Protocol):
    async def send_text(self, request: TextMessage) -> MessageSendResult:
        """Report one logical send; acceptance is not delivery. Never hide uncertain resends."""
        ...
