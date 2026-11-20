"""The merchant outbox (CR-2): coordination messages wait while a merchant is busy in an order or
pickup (owner CR4), with one notice offering "Answer now" or "After this order".

It stands in front of the channel. A held message is reported to coordination as accepted with
a `held:` reference: handed to this outbox, not yet delivered. The real send happens at release,
as one numbered message. People with no active task (drivers, staff, managers, free merchants)
are never held.
"""

from collections.abc import Callable
from datetime import datetime
from uuid import NAMESPACE_URL, uuid4, uuid5

from wasel_core import tracing
from wasel_core.concurrency import LEVEL_PERSON, KeyedLocks
from wasel_core.conversation.topics import person_key
from wasel_core.domain.messaging import (
    MessageChoice,
    MessageRecipient,
    MessageSendResult,
    MessageStatus,
    TextMessage,
)
from wasel_core.memory.topics import SQLiteTopicMemory
from wasel_core.ports.messaging import MessagingPort

ANSWER_NOW = "topic:answer_now"
AFTER_THIS = "topic:after_this"
LATER = ("You can answer now or after you finish.", "يمكنك الإجابة الآن أو بعد الانتهاء.")


def _count(n: int) -> tuple[str, str]:
    if n <= 1:
        return "An order needs your answer.", "طلب يحتاج إلى إجابتك."
    return f"{n} orders need your answer.", f"{n} طلبات تحتاج إلى إجابتك."


class MerchantOutbox:
    def __init__(
        self,
        inner: MessagingPort,
        memory: SQLiteTopicMemory,
        clock: Callable[[], datetime],
        count_cases: Callable[[MessageRecipient], int] = lambda person: 1,
        *,
        person_locks: KeyedLocks | None = None,
    ) -> None:
        self.inner, self.memory, self.clock = inner, memory, clock
        self.count_cases = count_cases
        self.person_locks = person_locks or KeyedLocks(level=LEVEL_PERSON, name="person")

    def is_holding(self, person: MessageRecipient) -> bool:
        """Busy in an order or pickup, or held by staff (SN2, N6): coordination's messages
        and silence clocks wait (CR3)."""
        return self.memory.active(person) is not None or self.memory.staff_holding(
            person, self.clock()
        )

    async def send_text(self, request: TextMessage) -> MessageSendResult:
        person = request.recipient
        with self.person_locks.hold(person_key(person)):
            if not self.is_holding(person):
                return await self.inner.send_text(request)
            now = self.clock()
            # Tracing 2c: a coordination message held while the person is busy or with staff.
            tracing.current().add_event(
                "message_held", {"staff": self.memory.staff_holding(person, now)}
            )
            reference = f"held:{uuid4()}"
            self.memory.hold(reference, request, now)
            # While staff hold the conversation the agent says nothing, not even the notice.
            if self.memory.notice(person) is None and not self.memory.staff_holding(person, now):
                await self._notice(person)
            return MessageSendResult(
                message_reference=request.message_reference,
                input_fingerprint=request.fingerprint(),
                status=MessageStatus.ACCEPTED,
                recorded_at=now,
                provider_reference=reference,
            )

    async def _notice(self, person: MessageRecipient) -> None:
        english, arabic = _count(self.count_cases(person))
        language = self.memory.language(person)
        en, ar = f"{english} {LATER[0]}", f"{arabic} {LATER[1]}"
        text = en if language == "en" else ar if language == "ar" else f"{en}\n\n{ar}"
        choices = (
            MessageChoice(choice_id=ANSWER_NOW, title="Answer now"),
            MessageChoice(choice_id=AFTER_THIS, title="After this order"),
        )
        await self.inner.send_text(
            TextMessage(message_reference=uuid4(), recipient=person, text=text, choices=choices)
        )
        self.memory.set_notice(person, "sent")

    async def release(self, person: MessageRecipient) -> tuple[str, ...]:
        """Send what waited as one numbered message (separately if any had taps). Returns the
        released references; empty when nothing waited."""
        with self.person_locks.hold(person_key(person)):
            held = self.memory.held(person)
            self.memory.set_notice(person, None)
            if not held:
                return ()
            now = self.clock()
            if len(held) == 1 or any(request.choices for _, request in held):
                for reference, request in held:
                    result = await self.inner.send_text(request)
                    self.memory.mark_released((reference,), _released(result, reference), now)
                return tuple(reference for reference, _ in held)
            texts = [request.text for _, request in held]
            firsts = {text.split("\n", 1)[0] for text in texts}
            header = None
            if len(firsts) == 1 and all("\n" in text for text in texts):
                # A shared first line (such as the simulation banner) is said once.
                header = firsts.pop()
                texts = [text.split("\n", 1)[1] for text in texts]
            body = "\n\n".join(f"({n}) {text}" for n, text in enumerate(texts, start=1))
            combined = TextMessage(
                message_reference=uuid5(
                    NAMESPACE_URL, "release:" + ":".join(reference for reference, _ in held)
                ),
                recipient=person,
                text=f"{header}\n{body}" if header else body,
            )
            result = await self.inner.send_text(combined)
            references = tuple(reference for reference, _ in held)
            self.memory.mark_released(references, _released(result, references[0]), now)
            return references


def _released(result: MessageSendResult, fallback: str) -> str:
    """The channel's id for the released message, so a reply to it can be followed."""
    return result.provider_reference or f"unsent:{fallback}"
