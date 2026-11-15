"""One entry for every incoming message (CR-1). Code only: no model decides where a message goes.

Rules, in order (owner decisions CR1, CR5, CR8 in the workspace routing discussion):
1. The answer to our "continue or save and start new?" question (CR5).
2. A menu choice: start that task, or ask CR5 first when another task is unfinished.
3. A reply to one of our messages, or a tap, goes to the work that message belongs to.
4. The person's active task continues.
5. Open coordination cases: the coordination entry decides which case.
6. Otherwise a fixed reply points to the menu. Nothing is guessed from the text.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from wasel_core.conversation.outbox import AFTER_THIS, ANSWER_NOW, MerchantOutbox
from wasel_core.conversation.topics import TaskReply, Topic, TopicKind, TopicState, label
from wasel_core.domain.messaging import MessageChoice, MessageRecipient, TextMessage
from wasel_core.memory.topics import SQLiteTopicMemory
from wasel_core.ports.messaging import MessagingPort

CONTINUE = "topic:continue"
BACK = "topic:back"
SAVE_AND_START = "topic:save_and_start"
MENU_REPLY = (
    "Please choose what you need from the menu.",
    "يرجى اختيار ما تحتاجه من القائمة.",
)
CONTINUE_OR_NEW = (
    "You have an unfinished {current}. Continue it, or save it as a draft and start the {new}?",
    "لديك {current} غير مكتمل. هل تريد متابعته، أم حفظه كمسودة وبدء {new}؟",
)
CONTINUING = ("OK, continuing your {current}.", "حسناً، نتابع {current}.")
SAVED_ELSEWHERE = (
    "That {kind} was saved as a draft. Choose it again from the menu to start a new one.",
    "تم حفظ {kind} كمسودة. اختر من القائمة لبدء واحد جديد.",
)
WAITING = (
    "OK. We will show it after you finish this {current}.",
    "حسناً. سنعرضه بعد أن تنهي {current}.",
)
GO_BACK = (
    "When you are done, tap below to go back to your {kind}.",
    "عند الانتهاء، اضغط أدناه للعودة إلى {kind}.",
)
FINISHED_ELSEWHERE = (
    "That {kind} is already finished. Please choose what you need from the menu.",
    "{kind} انتهى. يرجى اختيار ما تحتاجه من القائمة.",
)


BACK_CHOICE = MessageChoice(choice_id=BACK, title="Back to my task")


class TaskHandler(Protocol):
    """An order or pickup conversation. It returns what to say; the front door sends it."""

    async def start(self, topic: Topic) -> TaskReply: ...
    async def receive(self, topic: Topic, text: str) -> TaskReply: ...
    async def save_draft(self, topic: Topic) -> None: ...
    async def resume(self, topic: Topic) -> TaskReply: ...


class CoordinationEntry(Protocol):
    def has_open_cases(self, person: MessageRecipient) -> bool: ...
    def owns_message(self, person: MessageRecipient, provider_reference: str) -> bool: ...
    def restart_silence(self, person: MessageRecipient) -> int: ...
    async def receive(
        self,
        person: MessageRecipient,
        text: str,
        *,
        dedupe_key: str,
        reply_to: str | None,
        choice: str | None,
    ) -> str: ...


@dataclass(frozen=True)
class Incoming:
    person: MessageRecipient
    text: str
    dedupe_key: str
    reply_to: str | None = None
    choice: str | None = None
    # The company menu option chosen, when the channel reports one (P7).
    menu: TopicKind | None = None


@dataclass(frozen=True)
class Routed:
    route: str
    topic_id: UUID | None = None


def _bilingual(pair: tuple[str, str], language: str | None, **values) -> str:
    english, arabic = (part.format(**values) for part in pair)
    if language == "en":
        return english
    if language == "ar":
        return arabic
    return f"{english}\n\n{arabic}"


class FrontDoor:
    def __init__(
        self,
        memory: SQLiteTopicMemory,
        messaging: MessagingPort,
        handlers: dict[TopicKind, TaskHandler],
        coordination: CoordinationEntry,
        clock: Callable[[], datetime],
        outbox: MerchantOutbox | None = None,
    ) -> None:
        self.memory, self.messaging = memory, messaging
        self.handlers, self.coordination, self.clock = handlers, coordination, clock
        self.outbox = outbox

    async def receive(self, event: Incoming) -> Routed:
        if not self.memory.claim_inbound(event.person, event.dedupe_key, self.clock()):
            return Routed("duplicate")
        try:
            return await self._route(event)
        except BaseException:
            # Nothing was decided, or the failure left it unclear: a redelivery may try again.
            self.memory.release_inbound(event.dedupe_key)
            raise

    async def _route(self, event: Incoming) -> Routed:
        person = event.person
        active = self.memory.active(person)
        pending = self.memory.pending_menu(person)
        if event.choice in (CONTINUE, SAVE_AND_START) and pending is not None:
            return await self._answer_continue_or_new(event, active, pending)
        if event.choice == ANSWER_NOW:
            return await self._answer_now(person, active)
        if event.choice == AFTER_THIS and active is not None:
            self.memory.set_notice(person, "after")
            language = self.memory.language(person)
            text = _bilingual(WAITING, language, current=label(active.kind, language).lower())
            await self._say(person, active, text)
            return Routed("waiting_until_done", active.topic_id)
        if event.choice == BACK:
            return await self._back(person, active)
        if event.menu is not None:
            if active is not None:
                self.memory.set_pending_menu(person, event.menu)
                await self._ask_continue_or_new(event, active, event.menu)
                return Routed("asked_continue_or_new", active.topic_id)
            return await self._start(person, event.menu)
        if event.reply_to is not None and self.memory.held_in_release(event.reply_to):
            # A reply to released coordination messages: follow a single one; with several,
            # coordination's router decides between their cases.
            carried = self.memory.held_in_release(event.reply_to)
            reply_to = carried[0] if len(carried) == 1 else None
            return await self._to_coordination(event, reply_to=reply_to)
        if event.reply_to is not None:
            topic = self.memory.topic_for_message(event.reply_to)
            if topic is not None:
                return await self._to_topic(event, topic, active)
            if self.coordination.owns_message(person, event.reply_to):
                return await self._to_coordination(event)
        if event.choice is not None and not event.choice.startswith("topic:"):
            # A tap on one of coordination's choices (M117).
            return await self._to_coordination(event)
        if active is not None:
            return await self._continue(active, event.text)
        if self.coordination.has_open_cases(person):
            return await self._to_coordination(event)
        await self._say(person, None, _bilingual(MENU_REPLY, self.memory.language(person)))
        return Routed("menu_reply")

    async def _start(self, person, kind: TopicKind) -> Routed:
        now = self.clock()
        topic = Topic(person=person, kind=kind, started_at=now, updated_at=now)
        self.memory.start(topic)
        await self._reply(topic, await self.handlers[kind].start(topic))
        return Routed("started", topic.topic_id)

    async def _continue(self, topic: Topic, text: str) -> Routed:
        await self._reply(topic, await self.handlers[topic.kind].receive(topic, text))
        return Routed("task", topic.topic_id)

    async def _to_topic(self, event: Incoming, topic: Topic, active: Topic | None) -> Routed:
        if active is not None and topic.topic_id == active.topic_id:
            return await self._continue(active, event.text)
        language = self.memory.language(event.person)
        kind = label(topic.kind, language)
        pair = SAVED_ELSEWHERE if topic.state == TopicState.SAVED else FINISHED_ELSEWHERE
        await self._say(event.person, None, _bilingual(pair, language, kind=kind))
        return Routed("old_topic", topic.topic_id)

    async def _to_coordination(self, event: Incoming, reply_to="unchanged") -> Routed:
        result = await self.coordination.receive(
            event.person,
            event.text,
            dedupe_key=event.dedupe_key,
            reply_to=event.reply_to if reply_to == "unchanged" else reply_to,
            choice=event.choice,
        )
        return Routed(f"coordination:{result}")

    async def _ask_continue_or_new(self, event: Incoming, active: Topic, new: TopicKind) -> None:
        language = self.memory.language(event.person)
        text = _bilingual(
            CONTINUE_OR_NEW,
            language,
            current=label(active.kind, language).lower(),
            new=label(new, language).lower(),
        )
        choices = (
            MessageChoice(choice_id=CONTINUE, title="Continue"),
            MessageChoice(choice_id=SAVE_AND_START, title="Save and start new"),
        )
        await self._say(event.person, active, text, choices=choices)

    async def _answer_continue_or_new(self, event, active, pending: TopicKind) -> Routed:
        self.memory.set_pending_menu(event.person, None)
        if active is None:
            return await self._start(event.person, pending)
        if event.choice == CONTINUE:
            language = self.memory.language(event.person)
            text = _bilingual(CONTINUING, language, current=label(active.kind, language).lower())
            await self._say(event.person, active, text)
            return Routed("continued", active.topic_id)
        await self.handlers[active.kind].save_draft(active)
        self.memory.set_state(active.topic_id, TopicState.SAVED, self.clock())
        return await self._start(event.person, pending)

    async def _reply(self, topic: Topic, reply: TaskReply) -> None:
        if reply.language is not None:
            self.memory.set_language(topic.person, reply.language)
        for text in reply.texts:
            await self._say(topic.person, topic, text)
        if reply.finished:
            self.memory.set_state(topic.topic_id, TopicState.CLOSED, self.clock())
            await self._release(topic.person)

    async def _answer_now(self, person, active: Topic | None) -> Routed:
        """CR4: save the task as a draft and send what coordination held."""
        if active is not None:
            await self.handlers[active.kind].save_draft(active)
            self.memory.set_state(active.topic_id, TopicState.SAVED, self.clock())
        released = await self._release(person)
        saved = self.memory.latest_saved(person)
        if released and saved is not None:
            language = self.memory.language(person)
            text = _bilingual(GO_BACK, language, kind=label(saved.kind, language).lower())
            await self._say(person, None, text, choices=(BACK_CHOICE,))
        return Routed("answer_now", active.topic_id if active else None)

    async def _back(self, person, active: Topic | None) -> Routed:
        if active is not None:
            language = self.memory.language(person)
            text = _bilingual(CONTINUING, language, current=label(active.kind, language).lower())
            await self._say(person, active, text)
            return Routed("continued", active.topic_id)
        saved = self.memory.latest_saved(person)
        if saved is None:
            await self._say(person, None, _bilingual(MENU_REPLY, self.memory.language(person)))
            return Routed("menu_reply")
        self.memory.set_state(saved.topic_id, TopicState.ACTIVE, self.clock())
        topic = self.memory.topic(saved.topic_id)
        await self._reply(topic, await self.handlers[topic.kind].resume(topic))
        return Routed("resumed", topic.topic_id)

    async def _release(self, person) -> tuple[str, ...]:
        """CR3/CR4: once the person is free, held coordination messages go out and their clock
        starts now."""
        if self.outbox is None or self.memory.active(person) is not None:
            return ()
        released = await self.outbox.release(person)
        if released:
            self.coordination.restart_silence(person)
        return released

    async def _say(self, person, topic: Topic | None, text: str, choices=()) -> None:
        """Send one message, starting with its topic label (CR8), and remember its topic."""
        if topic is not None:
            text = f"{label(topic.kind, self.memory.language(person))}\n{text}"
        now = self.clock()
        request = TextMessage(
            message_reference=uuid5(NAMESPACE_URL, f"front-door:{person}:{now.isoformat()}:{text}"),
            recipient=person,
            text=text,
            choices=tuple(choices),
        )
        result = await self.messaging.send_text(request)
        if topic is not None and result.provider_reference is not None:
            self.memory.remember_message(result.provider_reference, topic.topic_id, now)
