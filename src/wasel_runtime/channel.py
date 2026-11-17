"""Local channel (SV2): accepts every outgoing message and saves it, so a client such as
the test chat can read what WASEL said. Nothing leaves this machine. It stands where a real
channel adapter (for example WhatsApp) will stand; no real channel behaviour is assumed.
"""

from datetime import UTC, datetime
from uuid import uuid4

from wasel_core.domain.messaging import MessageSendResult, MessageStatus, TextMessage
from wasel_core.domain.records import utc_now
from wasel_core.memory.database import SQLiteDatabase


class LocalChannel:
    def __init__(self, database: SQLiteDatabase, clock=None) -> None:
        self.database = database
        self.clock = clock or (lambda: datetime.now(UTC))

    async def send_text(self, request: TextMessage) -> MessageSendResult:
        reference = f"local:{uuid4()}"
        recipient = f"{request.recipient.channel.value}:{request.recipient.recipient_reference}"
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO channel_sent (provider_reference,recipient,request,sent_at) "
                "VALUES (?,?,?,?)",
                (reference, recipient, request.model_dump_json(), self.clock().isoformat()),
            )
        return MessageSendResult(
            message_reference=request.message_reference,
            input_fingerprint=request.fingerprint(),
            status=MessageStatus.ACCEPTED,
            recorded_at=utc_now(),
            provider_reference=reference,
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
                }
            )
        return messages
