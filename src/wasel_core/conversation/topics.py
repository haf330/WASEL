"""Topics a person can be in, and what a task returns (CR1, CR8). Owner-approved design in the
workspace `conversation_routing_discussion.md`; no company channel capability is assumed."""

from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field

from wasel_core.domain.enums import SourceChannel
from wasel_core.domain.messaging import MessageChoice, MessageRecipient
from wasel_core.domain.records import Record


class TopicKind(StrEnum):
    """A merchant's own tasks, started from the company menu (P7)."""

    ORDER = "order"
    PICKUP = "pickup"
    CHANGE = "change"  # changing an order already sent (AM1-AM10)


class TopicState(StrEnum):
    ACTIVE = "active"
    SAVED = "saved"
    CLOSED = "closed"


class Topic(Record):
    topic_id: UUID = Field(default_factory=uuid4)
    person: MessageRecipient
    kind: TopicKind
    state: TopicState = TopicState.ACTIVE
    started_at: datetime
    updated_at: datetime


class DraftTimings(Record):
    """CR7 defaults: our choices (CR6), settings the company may change. Not legal advice;
    check against data-protection law and the company's privacy rules before real use."""

    idle_hours: int = Field(default=24, strict=True, gt=0)
    keep_days: int = Field(default=7, strict=True, gt=0)
    remind_day: int = Field(default=6, strict=True, gt=0)


class BurstTimings(Record):
    """MB1 (owner, 2026-11-16): messages sent in a row are handled together. Settings."""

    wait_seconds: float = Field(default=4, gt=0)  # after the last message (B1; 4 s since SV40)
    longest_seconds: float = Field(default=30, gt=0)  # from the first held message (B2)


class TakeoverTimings(Record):
    """SN2 (owner, 2026-11-17): staff may write from the agent's number. A setting."""

    quiet_hours: float = Field(default=2, gt=0)  # hand back after this long without staff (N7)


class RetryTimings(Record):
    """K3 (owner, 2026-11-17): a failed turn is tried again by itself after these waits; the
    person is never asked to send it again. A setting."""

    delays_seconds: tuple[float, ...] = (10, 30, 120)
    slow_after: int = Field(default=2, strict=True, gt=0)  # failures before the "slow" note


class TurnFailed(Exception):
    """A task could not handle the person's messages and saved nothing. `reason` is
    technical text for records and logs only; it is never sent to the person."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class HeldMessage(Record):
    """One message waiting to be handled with the others of its burst (B4)."""

    sequence: int
    dedupe_key: str
    text: str
    reply_to: str | None = None
    received_at: datetime


class NewerMessage(Exception):
    """B6: the person wrote again before an action that cannot be undone. Nothing was done
    or saved; the messages are read together on the next pass."""


class TaskReply(Record):
    """What a task wants said back. The front door adds the topic label and sends it."""

    texts: tuple[str, ...] = ()
    finished: bool = False
    # B5: records (an order summary, a result) and replies the task already checked.
    always: bool = False
    # B6: the turn stopped before acting because a newer message waits; nothing was saved.
    superseded: bool = False
    # Set once the task knows which language the person writes in (labels follow it, CR8).
    language: Literal["en", "ar"] | None = None
    # TM4: buttons shown with the last text. A tap on one whose id starts with `SAY` reaches
    # the task as if the person had typed the rest of the id.
    choices: tuple[MessageChoice, ...] = ()


SAY = "topic:say:"


# CR8: the label every message about this topic starts with. Arabic is shown too until the
# person's language is known.
LABELS = {
    TopicKind.ORDER: ("New order", "طلب جديد"),
    TopicKind.PICKUP: ("Pickup request", "طلب استلام"),
    TopicKind.CHANGE: ("Order change", "تعديل طلب"),
}


MONTHS_AR = (
    "كانون الثاني",
    "شباط",
    "آذار",
    "نيسان",
    "أيار",
    "حزيران",
    "تموز",
    "آب",
    "أيلول",
    "تشرين الأول",
    "تشرين الثاني",
    "كانون الأول",
)


def draft_label(started: datetime, language: str | None) -> str:
    """CR8: "Draft order from 14 Nov"."""
    english = f"Draft order from {started.day} {started.strftime('%b')}"
    arabic = f"مسودة طلب من {started.day} {MONTHS_AR[started.month - 1]}"
    if language == "en":
        return english
    if language == "ar":
        return arabic
    return f"{english} / {arabic}"


def label(kind: TopicKind, language: str | None) -> str:
    english, arabic = LABELS[kind]
    if language == "en":
        return english
    if language == "ar":
        return arabic
    return f"{english} · {arabic}"


def person_key(person: MessageRecipient) -> str:
    return f"{person.channel.value}:{person.recipient_reference}"


def person_from_key(key: str) -> MessageRecipient:
    """The person a `person_key` names."""
    channel, reference = key.split(":", 1)
    return MessageRecipient(channel=SourceChannel(channel), recipient_reference=reference)
