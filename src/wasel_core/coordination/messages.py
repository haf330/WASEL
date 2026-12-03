"""Send a case message at most once: claim durably, send, then record the outcome.

A claim saved before an interrupted or uncertain send is never sent again. A repeated
dedupe key returns the saved message without calling the messaging port.
"""

import re
import threading
from contextlib import nullcontext
from uuid import UUID

from wasel_core import tracing
from wasel_core.concurrency import KeyedLocks
from wasel_core.conversation.topics import person_key
from wasel_core.coordination.timing import check_contact_hours
from wasel_core.domain.coordination import InboundMessage, OutboundMessage, OutboundState
from wasel_core.domain.messaging import MessageStatus
from wasel_core.domain.records import utc_now
from wasel_core.memory.coordination import RESEND, SQLiteCoordinationStore
from wasel_core.memory.errors import MemoryConflict
from wasel_core.ports.messaging import MessagingPort

BANNER = "SIMULATED - no real delivery"
# CR8/CR9: neutral issue words for the topic label; never a hint of blame.
ISSUES = {
    "cancellation": ("cancellation request", "طلب إلغاء"),
    "delay": ("delivery delay", "تأخير التوصيل"),
    "clock": ("parcel check", "متابعة الطرد"),
}


# NC12: English and Arabic as two clean blocks while a person's language is unknown.
SEPARATOR = "\n\n— — —\n\n"
LABEL_LINE = re.compile(r"^Order \S+( · .+)?$")


def _without_label(text: str) -> str:
    """The text as written, without the label lines and the blank line that follow (NC7)."""
    lines = text.split("\n")
    at = 1 if lines and lines[0] == BANNER else 0
    if at < len(lines) and LABEL_LINE.match(lines[at]):
        end = lines.index("", at) if "" in lines[at:] else at + 1
        del lines[at : end + 1]
    return "\n".join(lines)


class CaseMessenger:
    def __init__(
        self,
        store: SQLiteCoordinationStore,
        messaging: MessagingPort,
        *,
        clock=utc_now,
        person_locks: KeyedLocks | None = None,
    ):
        self.store, self.messaging, self.clock = store, messaging, clock
        self.person_locks = person_locks
        self._labels_lock = threading.Lock()
        # Label per case, set when a wake has read the order details; kept in memory only.
        self.labels: dict[UUID, tuple[str, str]] = {}

    def set_label(self, case_id: UUID, order: str, customer: str | None, issue: str) -> None:
        """CR9: order number and customer name, then the issue word; no area."""
        english, arabic = ISSUES[issue]
        name = f" · {customer}" if customer and customer != "-" else ""
        # Numbers and names stay as written; only the issue word is translated.
        with self._labels_lock:
            self.labels[case_id] = (order, f"Order {order}{name}", english.capitalize(), arabic)

    def _labelled(self, thread_id: UUID, cases, text: str) -> str:
        """NC7: the case label (order and customer, then the issue) goes on the first message
        to this person about the case, with a blank line after it, or on every message while
        the person has more than one open case, so they always know which order is meant.
        Arabic is added to the issue word until the person has written to us."""
        if len(cases) != 1:
            return text
        with self._labels_lock:
            entry = self.labels.get(cases[0][1])
        messages = self.store.thread_messages(thread_id)
        if entry is None:
            # No details read yet: the order number alone names the case on a first message.
            order = self.store.load_case(*cases[0]).company_order_number
            if any(isinstance(m, OutboundMessage) and order in m.request.text for m in messages):
                return text
            if text.startswith(BANNER + "\n"):
                return f"{BANNER}\nOrder {order}\n\n{text[len(BANNER) + 1 :]}"
            return f"Order {order}\n\n{text}"
        order, heading, english, arabic = entry
        several = len(self.store.open_cases_for_thread(thread_id)) > 1
        before = any(isinstance(m, OutboundMessage) and order in m.request.text for m in messages)
        if before and not several:
            return text
        known = any(isinstance(m, InboundMessage) for m in messages)
        label = f"{heading}\n{english if known else f'{english} · {arabic}'}\n"
        if text.startswith(BANNER + "\n"):
            return f"{BANNER}\n{label}\n{text[len(BANNER) + 1 :]}"
        return f"{label}\n{text}"

    async def send(
        self,
        thread_id: UUID,
        cases: tuple[tuple[str, UUID], ...],
        text: str,
        *,
        dedupe_key: str,
        choices: tuple = (),
        follow_up: str | None = None,
    ) -> OutboundMessage:
        recipient = self.store.load_thread(thread_id).recipient
        # Tracing 2c: one step per case message, ending in its send state.
        with tracing.step(
            "send",
            layer="channel",
            channel=recipient.channel,
            case=",".join(str(case) for _, case in cases),
        ) as span:
            tracing.content(span, "text", text)
            sent = await self._send(
                thread_id, cases, text, recipient, dedupe_key, choices, span, follow_up
            )
            span.set_attribute("wasel.send_state", str(sent.state))
            span.set_attribute("wasel.message", str(sent.message_id))
            if sent.state in (OutboundState.FAILED, OutboundState.UNKNOWN):
                tracing.fail(span, source="send", raw=str(sent.state))
                span.set_attribute("wasel.send_detail", (sent.detail or "")[:300])
            return sent

    async def _send(
        self, thread_id, cases, text, recipient, dedupe_key, choices, span, follow_up=None
    ):
        lock_ctx = (
            self.person_locks.hold(person_key(recipient))
            if self.person_locks is not None
            else nullcontext()
        )
        with lock_ctx:
            labelled = self._labelled(thread_id, cases, text)
            now = self.clock()
            check_contact_hours(now)
            claimed, created = self.store.claim_outbound(
                thread_id,
                cases,
                labelled,
                dedupe_key=dedupe_key,
                at=now,
                choices=choices,
                matches_body=lambda saved: saved == text or _without_label(saved) == text,
                follow_up=follow_up,
            )
            if not created:
                span.add_event("already_claimed", {"state": str(claimed.state)})
                return claimed
            return await self._deliver(claimed)

    async def resend(self, original: OutboundMessage) -> OutboundMessage | None:
        """Staff's one resend of a message that may not have arrived: the saved text and
        choices again, claimed first under its own key like any case message. None when this
        message was already resent; a closed case refuses (MemoryConflict)."""
        recipient = original.request.recipient
        with tracing.step("resend", layer="channel", channel=recipient.channel) as span:
            span.set_attribute("wasel.resend_of", str(original.message_id))
            lock_ctx = (
                self.person_locks.hold(person_key(recipient))
                if self.person_locks is not None
                else nullcontext()
            )
            with lock_ctx:
                cases = tuple(
                    (case.merchant_id, case.case_id)
                    for case in self.store.open_cases_for_thread(original.thread_id)
                    if case.case_id in self.store.message_case_ids(original.message_id)
                )
                if not cases:
                    raise MemoryConflict("cannot message about a closed case")
                claimed, created = self.store.claim_outbound(
                    original.thread_id,
                    cases,
                    original.request.text,
                    dedupe_key=f"{RESEND}{original.message_id}",
                    at=self.clock(),
                    choices=original.request.choices,
                )
                if not created:
                    return None
                sent = await self._deliver(claimed)
            span.set_attribute("wasel.send_state", str(sent.state))
            span.set_attribute("wasel.message", str(sent.message_id))
            if sent.state != OutboundState.SENT:
                tracing.fail(span, source="send", raw=str(sent.state))
            return sent

    async def _deliver(self, claimed: OutboundMessage) -> OutboundMessage:
        """Send a message just claimed and record its outcome once."""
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
