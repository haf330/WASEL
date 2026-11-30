"""Local channel (SV2): accepts every outgoing message and saves it, so a client such as
the test chat can read what WASEL said. Nothing leaves this machine. It stands where a real
channel adapter (for example WhatsApp) will stand; no real channel behaviour is assumed.
"""

import hashlib
import hmac
from datetime import UTC, datetime
from uuid import uuid4

from wasel_core.bidi import numbers_in_order
from wasel_core.conversation.topics import person_key
from wasel_core.domain.messaging import MessageSendResult, MessageStatus, TextMessage
from wasel_core.domain.records import utc_now
from wasel_core.memory.database import SQLiteDatabase

# The menu buttons every channel offers, by choice id.
MENU_CHOICES = {
    "wasel-menu:order": "order",
    "wasel-menu:pickup": "pickup",
    "wasel-menu:change": "change",
}


def valid_signature(secret: str, body: bytes, header: str | None) -> bool:
    """An `X-...-Signature-256: sha256=<hex>` header over the raw body; no secret, no pass."""
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


def accepted(request: TextMessage, provider_reference: str, at=None) -> MessageSendResult:
    return MessageSendResult(
        message_reference=request.message_reference,
        input_fingerprint=request.fingerprint(),
        status=MessageStatus.ACCEPTED,
        recorded_at=at or utc_now(),
        provider_reference=provider_reference,
    )


class LocalChannel:
    def __init__(self, database: SQLiteDatabase, clock=None) -> None:
        self.database = database
        self.clock = clock or (lambda: datetime.now(UTC))

    async def send_text(self, request: TextMessage) -> MessageSendResult:
        reference = f"local:{uuid4()}"
        # Owner, 2026-11-25: the text as a phone would show it, numbers in reading order on
        # Arabic lines; the result still describes the request as WASEL made it.
        shown = request.model_copy(update={"text": numbers_in_order(request.text)})
        self.save_sent(reference, shown)
        return accepted(request, reference, self.clock())

    def save_sent(self, provider_reference: str, request: TextMessage) -> None:
        """Keep what WASEL said, so the test chat and operations can read it back."""
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO channel_sent (provider_reference,recipient,request,sent_at) "
                "VALUES (?,?,?,?)",
                (
                    provider_reference,
                    person_key(request.recipient),
                    request.model_dump_json(),
                    self.clock().isoformat(),
                ),
            )

    def sent(self, *, after: int = 0, recipient: str | None = None, limit: int = 200):
        """Saved messages after `after`, oldest first, for one recipient or everyone."""
        query = "SELECT * FROM channel_sent WHERE sequence>?"
        values: list = [after]
        if recipient is not None:
            query += " AND recipient=?"
            values.append(recipient)
        with self.database.transaction() as con:
            rows = con.execute(query + " ORDER BY sequence LIMIT ?", (*values, limit)).fetchall()
        messages = []
        for row in rows:
            request = TextMessage.model_validate_json(row["request"])
            messages.append(
                {
                    "sequence": row["sequence"],
                    "reference": row["provider_reference"],
                    "recipient": row["recipient"],
                    "text": request.text,
                    "choices": [
                        {"id": choice.choice_id, "title": choice.title}
                        for choice in request.choices
                    ],
                    "sent_at": row["sent_at"],
                    "message_reference": str(request.message_reference),
                }
            )
        return messages
