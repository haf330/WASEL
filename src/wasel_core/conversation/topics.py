"""Topics a person can be in, and what a task returns (CR1, CR8). Owner-approved design in the
workspace `conversation_routing_discussion.md`; no company channel capability is assumed."""

from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field

from wasel_core.domain.messaging import MessageRecipient
from wasel_core.domain.records import Record


class TopicKind(StrEnum):
    """A merchant's own tasks, started from the company menu (P7)."""

    ORDER = "order"
    PICKUP = "pickup"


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


class TaskReply(Record):
    """What a task wants said back. The front door adds the topic label and sends it."""

    texts: tuple[str, ...] = ()
    finished: bool = False
    # Set once the task knows which language the person writes in (labels follow it, CR8).
    language: Literal["en", "ar"] | None = None


# CR8: the label every message about this topic starts with. Arabic is shown too until the
# person's language is known.
LABELS = {
    TopicKind.ORDER: ("New order", "طلب جديد"),
    TopicKind.PICKUP: ("Pickup request", "طلب استلام"),
}


def label(kind: TopicKind, language: str | None) -> str:
    english, arabic = LABELS[kind]
    if language == "en":
        return english
    if language == "ar":
        return arabic
    return f"{english} / {arabic}"


def person_key(person: MessageRecipient) -> str:
    return f"{person.channel.value}:{person.recipient_reference}"
