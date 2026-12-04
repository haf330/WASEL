"""One entry for every incoming message (CR-1). Code only: no model decides where a message goes.

Rules, in order (owner decisions CR1, CR5, CR8 in the workspace routing discussion):
1. The answer to our "continue or save and start new?" question (CR5).
2. A menu choice: start that task, or ask CR5 first when another task is unfinished.
3. A reply to one of our messages, or a tap, goes to the work that message belongs to.
4. The person's active task continues.
5. Open coordination cases: the coordination entry decides which case.
6. Otherwise a fixed reply points to the menu. Nothing is guessed from the text.

OL1 (owner decisions OL2-OL4 in the workspace order-loop discussion): a confirmed order's
company result is reported through `report_result` under the order's label. Until then a
reply to that order's messages gets a fixed "being sent" notice.

MB1 (owner decisions B1-B8 in the workspace message-bursts discussion), only when `bursts` is
given: text messages are held and handled together after a short wait, as one turn with one
reply; taps and menu choices are handled at once, after any held text. A reply made stale
by a newer message is not sent (at most once in a row), and a task may stop before an
action that cannot be undone when a newer message waits.

SN2 (owner decisions N1-N9 in the workspace shared-number discussion), only when `takeover`
is given: staff may write to people from the agent's number. From a reported staff message or
a manual pause, the agent stays quiet for that one person: their text and taps are saved and
not interpreted, coordination messages wait, and results of confirmed orders still go out.
A hand-back, a menu choice by the person, or the quiet period ending returns the agent.

SV38: with `record_turn`, every handled message or burst is reported with how long it waited
and how long it took (`TurnTiming`), so slow replies can be explained. Recording only.
"""

import threading
import time
from collections.abc import Callable
from contextlib import nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal, Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from wasel_core.concurrency import LEVEL_PERSON, KeyedLocks
from wasel_core.conversation.outbox import AFTER_THIS, ANSWER_NOW, MerchantOutbox
from wasel_core.conversation.topics import (
    LABELS,
    SAY,
    BurstTimings,
    DraftTimings,
    HeldMessage,
    RetryTimings,
    TakeoverTimings,
    TaskReply,
    Topic,
    TopicKind,
    TopicState,
    draft_label,
    label,
    person_key,
)
from wasel_core.domain.messaging import MessageChoice, MessageRecipient, TextMessage
from wasel_core.memory.topics import SQLiteTopicMemory
from wasel_core.ports.messaging import MessagingPort

CONTINUE = "topic:continue"
BACK = "topic:back"
START_NEW = "topic:start_new"
OPEN_DRAFT = "topic:open:"  # followed by the draft's topic id
DELETE_DRAFT = "topic:delete:"
MAX_DRAFT_CHOICES = 3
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
DRAFTS_WAITING = (
    "You have {count} saved. Open one, or start a new order?",
    "لديك {count_ar} محفوظة. هل تفتح واحدة أم تبدأ طلباً جديداً؟",
)
FINISH_FIRST = (
    "Please finish or save your current {current} first, then open the draft.",
    "يرجى إنهاء أو حفظ {current} الحالي أولاً، ثم فتح المسودة.",
)
AUTO_SAVED = (
    "Your unfinished order was saved as a draft. You can open it until {until}.",
    "تم حفظ طلبك غير المكتمل كمسودة. يمكنك فتحه حتى {until}.",
)
PICKUP_CLOSED = (
    "Your pickup request was closed because it was not finished. Nothing was sent.",
    "تم إغلاق طلب الاستلام لأنه لم يكتمل. لم يُرسل شيء.",
)
CHANGE_CLOSED = (
    "Your order change was closed because it was not finished. Nothing was changed.",
    "تم إغلاق تعديل الطلب لأنه لم يكتمل. لم يتغير شيء.",
)
# Tasks that are closed rather than kept as drafts: nothing was sent (CR7, AM10).
CLOSED_NOT_KEPT = (TopicKind.PICKUP, TopicKind.CHANGE)
REMINDER = (
    "You have a draft order from {date}. Finish it or it will be deleted on {until}.",
    "لديك مسودة طلب من {date}. أكملها وإلا ستُحذف في {until}.",
)
DELETED = ("Your draft was deleted.", "تم حذف المسودة.")
# K3: a failed turn is retried by itself; the person is never asked to send it again.
SLOW = (
    "We are a little slow right now. We have your message and will reply shortly.",
    "نحن أبطأ قليلاً الآن. وصلتنا رسالتك وسنرد قريباً.",
)
TEAM = (
    "We could not handle your message yet. A team member will follow up with you.",
    "لم نتمكن من معالجة رسالتك بعد. سيتابع معك أحد أعضاء الفريق.",
)
FINISHED_ELSEWHERE = (
    "That {kind} is already finished. Please choose what you need from the menu.",
    "{kind} انتهى. يرجى اختيار ما تحتاجه من القائمة.",
)
BEING_SENT = (
    "Your order is being sent. We will tell you the result first.",
    "يتم إرسال طلبك الآن. سنخبرك بالنتيجة أولاً.",
)
CHANGE_UNAVAILABLE = (
    "This order was already sent. To change it, choose Change an order from the menu.",
    "تم إرسال هذا الطلب. لتعديله، اختر تعديل طلب من القائمة.",
)


BACK_CHOICE = MessageChoice(choice_id=BACK, title="Back to my task")


class TaskHandler(Protocol):
    """An order or pickup conversation. It returns what to say; the front door sends it."""

    async def start(self, topic: Topic) -> TaskReply: ...
    async def receive(self, topic: Topic, text: str) -> TaskReply: ...
    async def save_draft(self, topic: Topic) -> str:
        """The task's own state as JSON text, kept until the draft expires (CR-3)."""
        ...

    async def resume(self, topic: Topic, draft: str | None) -> TaskReply: ...

    # Optional (B4): `async def receive_many(topic, messages: tuple[HeldMessage, ...])` takes a
    # burst as separate messages. Without it the burst arrives as one text with line breaks.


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
        released_references: tuple[str, ...] = (),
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
    """A value given as (english, arabic) fills each language's sentence with its own words."""
    english = pair[0].format(**{k: v[0] if isinstance(v, tuple) else v for k, v in values.items()})
    arabic = pair[1].format(**{k: v[1] if isinstance(v, tuple) else v for k, v in values.items()})
    if language == "en":
        return english
    if language == "ar":
        return arabic
    return f"{english}\n\n{arabic}"


def stale(memory: SQLiteTopicMemory, person: MessageRecipient, after: int) -> bool:
    """B5: true when the person wrote again after message `after`, so this reply should not
    be sent. Never twice in a row: a fast typist still gets an answer."""
    if memory.skipped_reply(person) or not memory.pending_after(person, after):
        return False
    memory.set_skipped_reply(person, True)
    return True


@dataclass(frozen=True)
class TurnTiming:
    """SV38: one handled message or burst. `waited_seconds` runs from the last message of the
    burst to the start of handling (the burst wait); `since_first_seconds` from the first;
    `handled_seconds` is the turn itself, replies included. `started_at` is the door's clock."""

    person: str
    messages: int
    outcome: str
    started_at: datetime
    waited_seconds: float
    since_first_seconds: float
    handled_seconds: float


_DEFERRED_WAKES: ContextVar[list | None] = ContextVar("wasel_deferred_wakes", default=None)


class FrontDoor:
    def __init__(
        self,
        memory: SQLiteTopicMemory,
        messaging: MessagingPort,
        handlers: dict[TopicKind, TaskHandler],
        coordination: CoordinationEntry,
        clock: Callable[[], datetime],
        outbox: MerchantOutbox | None = None,
        timings: DraftTimings | None = None,
        bursts: BurstTimings | None = None,
        admit=None,
        takeover: TakeoverTimings | None = None,
        retries: RetryTimings | None = None,
        record_turn: Callable[["TurnTiming"], None] | None = None,
        person_locks: KeyedLocks | None = None,
    ) -> None:
        self.memory, self.messaging = memory, messaging
        self.handlers, self.coordination, self.clock = handlers, coordination, clock
        self.queue_clock = clock
        self.outbox = outbox
        self.timings = timings or DraftTimings()
        self.bursts = bursts
        # SV1 (A3): async (person) -> None when the sender may use the service, else the
        # fixed text to send. The host decides; nothing here knows about accounts.
        self.admit = admit
        self.takeover = takeover
        # K3: with `retries`, a failed burst is tried again on a timer; without, it waits for
        # the person's next message (B2, unchanged).
        self.retries = retries
        self.record_turn = record_turn
        self.turn_scope = lambda _key: nullcontext(True)
        self.turn_partition = lambda _key: None
        self.person_locks = person_locks or (
            outbox.person_locks
            if outbox is not None and getattr(outbox, "person_locks", None) is not None
            else KeyedLocks(level=LEVEL_PERSON, name="person")
        )
        self._state_lock = threading.Lock()
        self._bursts: dict[str, tuple[HeldMessage, ...]] = {}
        self.burst_errors: dict[MessageRecipient, Exception] = {}
        # AM18: a failure while starting a kept change after a result; the result itself
        # was delivered, and the change starts on her next message instead.
        self.result_errors: list[Exception] = []

    def _set_burst(self, person, group: tuple[HeldMessage, ...]) -> None:
        key = person_key(person)
        with self._state_lock:
            if group:
                self._bursts[key] = group
            else:
                self._bursts.pop(key, None)

    def _get_burst(self, person) -> tuple[HeldMessage, ...]:
        with self._state_lock:
            return self._bursts.get(person_key(person), ())

    def burst_error_count(self) -> int:
        with self._state_lock:
            return len(self.burst_errors)

    def burst_error_items(self) -> list[tuple[MessageRecipient, Exception]]:
        with self._state_lock:
            return list(self.burst_errors.items())

    def holds(self, event: Incoming) -> bool:
        """B3: plain text waits for the rest of its burst; taps and menu choices do not."""
        return self.bursts is not None and event.choice is None and event.menu is None

    # SN2: staff takeover.

    async def staff_wrote(self, person, text: str, message_id: str) -> Routed:
        """N1/N9: the channel reports a message staff sent to this person. Each one restarts
        the quiet period (N7). Text still waiting for its burst is kept for staff."""
        if self.takeover is None:
            raise ValueError("Staff takeover is not configured.")
        with self.person_locks.hold(person_key(person)):
            now = self.clock()
            if not self.memory.record_staff_message(person, message_id, text, now):
                return Routed("duplicate")
            self._hold_for_staff(person, now)
            return Routed("staff_took_over")

    async def pause(self, person) -> Routed:
        """N1: the manual switch; works when the channel reports nothing."""
        if self.takeover is None:
            raise ValueError("Staff takeover is not configured.")
        with self.person_locks.hold(person_key(person)):
            self._hold_for_staff(person, self.clock())
            return Routed("staff_took_over")

    def _hold_for_staff(self, person, now) -> None:
        moved = self.memory.hold_for_staff(person, now + timedelta(hours=self.takeover.quiet_hours))
        with self._state_lock:
            self.burst_errors.pop(person, None)
        if self.retries is not None and moved:
            self._cleared(person)

    async def hand_back(self, person) -> Routed:
        """N7: the agent returns. It says nothing by itself and replays nothing; coordination
        messages that waited go out now, unless the person is busy in an order or pickup."""
        with self.person_locks.hold(person_key(person)):
            if self.memory.staff_until(person) is None:
                return Routed("not_held")
            self.memory.set_staff_until(person, None)
            await self._release(person)
            return Routed("handed_back")

    def _hold(self, event: Incoming, now) -> str:
        """Keep a burst's text: `held`, `duplicate`, `staff_holding` (kept for staff), or
        `expired` (the staff quiet period is over; the caller hands back under the lock)."""
        if self.takeover is None:
            held = self.memory.hold_inbound(
                event.person, event.dedupe_key, event.text, event.reply_to, now
            )
            return "held" if held else "duplicate"
        return self.memory.hold_inbound(
            event.person,
            event.dedupe_key,
            event.text,
            event.reply_to,
            now,
            check_staff=True,
            staff_at=self.clock() if self.queue_clock is not self.clock else now,
        )

    def hold_unlocked(self, event: Incoming) -> Routed | None:
        """MB1: holding a burst's text only writes to the database, so it never waits behind
        a running turn, and that turn can see the newer message (B5/B6). None: take the lock."""
        if not self.holds(event):
            return None
        outcome = self._hold(event, self.queue_clock())
        return None if outcome == "expired" else Routed(outcome)

    async def receive(self, event: Incoming) -> Routed:
        held = self.hold_unlocked(event)
        if held is not None:
            return held
        with self.person_locks.hold(person_key(event.person)):
            routed, wakes = await self.receive_locked(event)
        if wakes:
            await self.coordination.run_wakes(wakes)
        return routed

    async def receive_locked(self, event: Incoming) -> tuple[Routed, tuple]:
        """Run one person's receive step while holding `person_locks.hold(person_key)`.

        Returns `(routed, deferred_wakes)` so coordination case wakes execute after releasing
        the person lock, preventing `person_lock -> case_lock` lock-order inversions."""
        now = self.clock()
        if self.takeover is not None and self.memory.staff_until(event.person) is not None:
            if event.menu is not None or not self.memory.staff_holding(event.person, now):
                # N4: a menu choice is the person asking for the agent. N7: or time is up.
                await self.hand_back(event.person)
            else:
                kept = self.memory.keep_for_staff(
                    event.person, event.dedupe_key, event.text, event.reply_to, event.choice, now
                )
                return Routed("staff_holding" if kept else "duplicate"), ()
        if self.holds(event):
            outcome = self._hold(event, self.queue_clock())
            return Routed(outcome if outcome in ("held", "staff_holding") else "duplicate"), ()
        if not self.memory.claim_inbound(event.person, event.dedupe_key, now):
            return Routed("duplicate"), ()
        if event.choice is not None and event.choice.startswith(SAY):
            # TM4: a task's own button stands for the words on it. Like any tap it is
            # handled at once (B3), after text sent just before it.
            event = replace(event, text=event.choice.removeprefix(SAY)[:200], choice=None)
        wakes: list = []
        token = _DEFERRED_WAKES.set(wakes)
        try:
            if self.bursts is not None:
                await self._flush(event.person)  # text sent just before the tap comes first
            routed = await self._timed(event.person, (), now, event)
            return routed, tuple(wakes)
        except BaseException:
            # Nothing was decided, or the failure left it unclear: a redelivery may try again.
            self.memory.release_inbound(event.dedupe_key)
            raise
        finally:
            _DEFERRED_WAKES.reset(token)

    async def _route(self, event: Incoming) -> Routed:
        person = event.person
        if self.admit is not None:
            refusal = await self.admit(person)
            if refusal is not None:
                await self._say(person, None, refusal)
                return Routed("not_admitted")
        active = self.memory.active(person)
        pending = self.memory.pending_menu(person)
        if event.choice in (CONTINUE, SAVE_AND_START) and pending is not None:
            return await self._answer_continue_or_new(event, active, pending)
        if event.choice == ANSWER_NOW:
            return await self._answer_now(person, active)
        if event.choice == AFTER_THIS and active is not None:
            self.memory.set_notice(person, "after")
            language = self.memory.language(person)
            text = _bilingual(WAITING, language, current=_names(active.kind))
            await self._say(person, active, text)
            return Routed("waiting_until_done", active.topic_id)
        if event.choice == BACK:
            return await self._back(person, active)
        if event.choice and event.choice.startswith(OPEN_DRAFT):
            return await self._open(person, UUID(event.choice[len(OPEN_DRAFT) :]), active)
        if event.choice and event.choice.startswith(DELETE_DRAFT):
            return await self._delete(person, UUID(event.choice[len(DELETE_DRAFT) :]))
        if event.choice == START_NEW and active is None:
            self.memory.set_pending_menu(person, None)
            return await self._start(person, TopicKind.ORDER)
        if event.menu is not None:
            if active is not None:
                self.memory.set_pending_menu(person, event.menu)
                await self._ask_continue_or_new(event, active, event.menu)
                return Routed("asked_continue_or_new", active.topic_id)
            drafts = self.memory.saved_drafts(person)
            if event.menu == TopicKind.ORDER and drafts:
                await self._offer_drafts(person, drafts)
                return Routed("offered_drafts")
            return await self._start(person, event.menu)
        if event.reply_to is not None and self.memory.held_in_release(event.reply_to):
            # A reply to released coordination messages: follow a single one; with several,
            # coordination's router decides between their cases.
            carried = self.memory.held_in_release(event.reply_to)
            reply_to = carried[0] if len(carried) == 1 else None
            return await self._to_coordination(
                event, reply_to=reply_to, released_references=carried if len(carried) > 1 else ()
            )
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

    # MB1: bursts.

    def ready_burst_people(self, *, force: bool = False) -> tuple[MessageRecipient, ...]:
        """People whose held burst wait ended or whose retry is due."""
        if self.bursts is None:
            return ()
        now = self.queue_clock()
        wait = timedelta(seconds=self.bursts.wait_seconds)
        longest = timedelta(seconds=self.bursts.longest_seconds)
        ready = [
            person
            for person, first, last in self.memory.pending_people()
            if force or now - last >= wait or now - first >= longest
        ]
        if self.retries is not None:
            due = self.memory.retry_due(now, self.retries.delays_seconds)
            ready += [person for person in due if person not in ready]
        return tuple(ready)

    async def _flush_locked(self, person: MessageRecipient, partition=None) -> tuple[bool, tuple]:
        messages = self.memory.pending(person)
        if partition is not None and (
            not messages or self.turn_partition(messages[0].dedupe_key) != partition
        ):
            return False, ()
        if self.takeover is not None and self.memory.staff_until(person) is not None:
            now = self.clock()
            if self.memory.staff_holding(person, now):
                moved = self.memory.move_pending_to_staff(person)
                with self._state_lock:
                    self.burst_errors.pop(person, None)
                if self.retries is not None and moved:
                    self._cleared(person)
                return False, ()
            await self.hand_back(person)
        texts = [m.text for m in messages]
        if not texts:
            return False, ()
        wakes: list = []
        token = _DEFERRED_WAKES.set(wakes)
        try:
            await self._flush(person, only_partition=partition)
            with self._state_lock:
                self.burst_errors.pop(person, None)
            if self.retries is not None and texts and self.memory.pending(person) == ():
                self._cleared(person)
            return True, tuple(wakes)
        except Exception as error:
            await self._failed(person, error, texts)
            return True, ()
        finally:
            _DEFERRED_WAKES.reset(token)

    async def flush_person(self, person: MessageRecipient, *, non_blocking: bool = False) -> bool:
        """Handle one person's pending burst under their person lock; run coordination wakes
        after releasing the person lock."""
        handled, wakes = await self.flush_person_attributed(person, non_blocking=non_blocking)
        if wakes:
            await self.coordination.run_wakes(wakes)
        return handled

    async def flush_person_attributed(
        self, person: MessageRecipient, *, non_blocking: bool, partition=None
    ) -> tuple[bool, tuple]:
        """Flush a burst and return its saved coordination work without executing it."""
        key = person_key(person)
        if non_blocking:
            with self.person_locks.try_hold(key) as owned:
                if not owned:
                    return False, ()
                return await self._flush_locked(person, partition)
        with self.person_locks.hold(key):
            return await self._flush_locked(person, partition)

    async def run_bursts(self, *, force: bool = False) -> int:
        """Handle every burst whose wait is over (B1) or that has waited the longest allowed
        (B2). A failure is kept in `burst_errors` and recorded. With `retries` (K3) the burst
        is tried again after each wait; otherwise it waits for the person's next message."""
        ready = self.ready_burst_people(force=force)
        handled = 0
        for person in ready:
            if await self.flush_person(person, non_blocking=True):
                handled += 1
        return handled

    def _cleared(self, person) -> None:
        if any(key == person_key(person) for key, _ in self.memory.team_people()):
            self.memory.set_team(person, None)

    async def _failed(self, person, error, texts) -> None:
        """K3: keep the messages, record the failure, and tell the person only that we are
        slow or that the team will follow up. Technical text never reaches them."""
        now = self.clock()
        tries = self.memory.mark_pending_tried(person, self.queue_clock())
        with self._state_lock:
            self.burst_errors[person] = error
        reason = getattr(error, "reason", None) or f"{type(error).__name__}: {error}"
        self.memory.record_turn_failure(person, tries, reason[:4000], texts, now)
        if self.retries is None:
            return
        language = self.memory.language(person)
        try:
            if tries == self.retries.slow_after <= len(self.retries.delays_seconds):
                await self._say(person, None, _bilingual(SLOW, language))
            if tries == len(self.retries.delays_seconds) + 1:
                self.memory.set_team(person, now)
                await self._say(person, None, _bilingual(TEAM, language))
        except Exception:
            pass  # the failure is recorded; a lost note must not hide it

    async def _flush(self, person, *, only_partition=None) -> None:
        messages = self.memory.pending(person)
        while messages:
            partition = self.turn_partition(messages[0].dedupe_key)
            if only_partition is not None and only_partition != partition:
                return
            if self.takeover is not None and self.memory.staff_holding(person, self.clock()):
                self.memory.move_pending_to_staff(person)
                return
            target = self._target(person, messages[0])
            count = 1
            while (
                count < len(messages)
                and self.turn_partition(messages[count].dedupe_key) == partition
                and self._target(person, messages[count]) == target
            ):
                count += 1
            group, messages = messages[:count], messages[count:]
            event = Incoming(
                person=person,
                text="\n".join(m.text for m in group),
                dedupe_key=group[-1].dedupe_key,
                reply_to=group[0].reply_to,
            )
            self._set_burst(person, group)
            try:
                routed = await self._timed(person, group, None, event)
            finally:
                self._set_burst(person, ())
            if routed.route == "superseded":
                return  # B6: read again together with the newer message
            self.memory.clear_pending(person, group[-1].sequence)

    async def _timed(self, person, group, received, event: Incoming) -> Routed:
        """SV38: run one turn and report its wait and duration; the turn is unchanged."""
        with self.turn_scope(event.dedupe_key) as active:
            if not active:
                return Routed("session_expired")
            return await self._timed_scoped(person, group, received, event)

    async def _timed_scoped(self, person, group, received, event: Incoming) -> Routed:
        if self.record_turn is None:
            return await self._route(event)
        started, began = self.clock(), time.perf_counter()
        queue_now = self.queue_clock() if group else started
        first = group[0].received_at if group else received
        last = group[-1].received_at if group else received
        outcome = "failed"
        try:
            routed = await self._route(event)
            outcome = routed.route
            return routed
        finally:
            self.record_turn(
                TurnTiming(
                    person=person_key(person),
                    messages=max(len(group), 1),
                    outcome=outcome,
                    started_at=started,
                    waited_seconds=(queue_now - last).total_seconds(),
                    since_first_seconds=(queue_now - first).total_seconds(),
                    handled_seconds=time.perf_counter() - began,
                )
            )

    def _target(self, person, message: HeldMessage):
        """Where the routing rules send this text, so one burst is split only when its
        messages belong to different work."""
        active = self.memory.active(person)
        reference = message.reply_to
        if reference is not None:
            if self.memory.held_in_release(reference):
                return ("coordination", reference)
            topic = self.memory.topic_for_message(reference)
            if topic is not None:
                same = active is not None and topic.topic_id == active.topic_id
                return ("task" if same else "old", topic.topic_id)
            if self.coordination.owns_message(person, reference):
                return ("coordination", reference)
        if active is not None:
            return ("task", active.topic_id)
        if self.coordination.has_open_cases(person):
            return ("coordination", None)
        return ("menu", None)

    def newer(self, person) -> bool:
        """B6, for a task about to do something that cannot be undone: has this person
        written again since the burst being handled?"""
        burst = self._get_burst(person)
        return bool(burst) and self.memory.pending_after(person, burst[-1].sequence)

    async def _start(self, person, kind: TopicKind) -> Routed:
        now = self.clock()
        topic = Topic(person=person, kind=kind, started_at=now, updated_at=now)
        self.memory.start(topic)
        await self._reply(topic, await self.handlers[kind].start(topic))
        return Routed("started", topic.topic_id)

    async def _continue(self, topic: Topic, text: str) -> Routed:
        self.memory.touch(topic.topic_id, self.clock())
        handler, group = self.handlers[topic.kind], self._get_burst(topic.person)
        if group and hasattr(handler, "receive_many"):
            reply = await handler.receive_many(topic, group)
        else:
            reply = await handler.receive(topic, text)
        if reply.superseded:
            return Routed("superseded", topic.topic_id)
        if (
            group
            and reply.texts
            and not (reply.finished or reply.always)
            and stale(self.memory, topic.person, group[-1].sequence)
        ):
            return Routed("reply_skipped", topic.topic_id)  # B5
        await self._reply(topic, reply)
        return Routed("task", topic.topic_id)

    async def _to_topic(self, event: Incoming, topic: Topic, active: Topic | None) -> Routed:
        if active is not None and topic.topic_id == active.topic_id:
            return await self._continue(active, event.text)
        language = self.memory.language(event.person)
        result = self.memory.result_state(topic.topic_id)
        if result in ("pending", "created"):
            # OL3/OL4: fixed notices; no model guesses what the reply asks for.
            pair = BEING_SENT if result == "pending" else CHANGE_UNAVAILABLE
            await self._say(event.person, topic, _bilingual(pair, language))
            return Routed(
                "being_sent" if result == "pending" else "change_unavailable", topic.topic_id
            )
        kind = _names(topic.kind)
        pair = SAVED_ELSEWHERE if topic.state == TopicState.SAVED else FINISHED_ELSEWHERE
        await self._say(event.person, None, _bilingual(pair, language, kind=kind))
        return Routed("old_topic", topic.topic_id)

    async def _to_coordination(
        self, event: Incoming, reply_to="unchanged", released_references=()
    ) -> Routed:
        kwargs = {"released_references": released_references} if released_references else {}
        effective_reply_to = event.reply_to if reply_to == "unchanged" else reply_to
        deferred = _DEFERRED_WAKES.get()
        if deferred is not None and hasattr(self.coordination, "receive_attributed"):
            result, wakes = await self.coordination.receive_attributed(
                event.person,
                event.text,
                dedupe_key=event.dedupe_key,
                reply_to=effective_reply_to,
                choice=event.choice,
                **kwargs,
            )
            deferred.extend(wakes)
            return Routed(f"coordination:{result}")
        result = await self.coordination.receive(
            event.person,
            event.text,
            dedupe_key=event.dedupe_key,
            reply_to=effective_reply_to,
            choice=event.choice,
            **kwargs,
        )
        return Routed(f"coordination:{result}")

    async def _ask_continue_or_new(self, event: Incoming, active: Topic, new: TopicKind) -> None:
        language = self.memory.language(event.person)
        text = _bilingual(
            CONTINUE_OR_NEW,
            language,
            current=_names(active.kind),
            new=_names(new),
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
            text = _bilingual(CONTINUING, language, current=_names(active.kind))
            await self._say(event.person, active, text)
            return Routed("continued", active.topic_id)
        await self._save(active)
        return await self._start(event.person, pending)

    async def _reply(self, topic: Topic, reply: TaskReply) -> None:
        if reply.language is not None:
            self.memory.set_language(topic.person, reply.language)
        for n, text in enumerate(reply.texts, 1):
            choices = reply.choices if n == len(reply.texts) else ()
            await self._say(topic.person, topic, text, choices=choices)
        if reply.texts and self.bursts is not None:
            self.memory.set_skipped_reply(topic.person, False)
        if reply.finished:
            self.memory.set_state(topic.topic_id, TopicState.CLOSED, self.clock())
            await self._release(topic.person)

    async def _answer_now(self, person, active: Topic | None) -> Routed:
        """CR4: save the task as a draft and send what coordination held."""
        if active is not None:
            await self._save(active)
        released = await self._release(person)
        drafts = self.memory.saved_drafts(person)
        saved = drafts[0] if drafts else None
        if released and saved is not None:
            language = self.memory.language(person)
            text = _bilingual(GO_BACK, language, kind=_names(saved.kind))
            await self._say(person, None, text, choices=(BACK_CHOICE,))
        return Routed("answer_now", active.topic_id if active else None)

    async def _back(self, person, active: Topic | None) -> Routed:
        if active is not None:
            language = self.memory.language(person)
            text = _bilingual(CONTINUING, language, current=_names(active.kind))
            await self._say(person, active, text)
            return Routed("continued", active.topic_id)
        drafts = self.memory.saved_drafts(person)
        if not drafts:
            await self._say(person, None, _bilingual(MENU_REPLY, self.memory.language(person)))
            return Routed("menu_reply")
        return await self._open(person, drafts[0].topic_id, None)

    # CR-3: drafts.

    async def _save(self, topic: Topic) -> None:
        """An order is kept as a draft with its data; a pickup or an order change is closed
        (CR7, AM10: nothing sent)."""
        now = self.clock()
        if topic.kind in CLOSED_NOT_KEPT:
            self.memory.set_state(topic.topic_id, TopicState.CLOSED, now)
            return
        payload = await self.handlers[topic.kind].save_draft(topic)
        self.memory.save_draft(topic.topic_id, payload, now)

    async def _offer_drafts(self, person, drafts) -> None:
        language = self.memory.language(person)
        shown = drafts[:MAX_DRAFT_CHOICES]
        count = "a draft order" if len(drafts) == 1 else f"{len(drafts)} draft orders"
        count_ar = "مسودة طلب" if len(drafts) == 1 else f"{len(drafts)} مسودات طلبات"
        text = _bilingual(DRAFTS_WAITING, language, count=count, count_ar=count_ar)
        choices = tuple(
            MessageChoice(
                choice_id=f"{OPEN_DRAFT}{d.topic_id}",
                title=f"Open {d.started_at.day} {d.started_at.strftime('%b')}"
                + (
                    f" ({n})"
                    if sum(x.started_at.date() == d.started_at.date() for x in shown) > 1
                    else ""
                ),
            )
            for n, d in enumerate(shown, start=1)
        ) + (MessageChoice(choice_id=START_NEW, title="Start new"),)
        self.memory.set_pending_menu(person, TopicKind.ORDER)
        await self._say(person, None, text, choices=choices)

    async def _open(self, person, topic_id: UUID, active: Topic | None) -> Routed:
        topic = self.memory.topic(topic_id)
        draft = self.memory.draft(topic_id)
        language = self.memory.language(person)
        if topic is None or topic.person != person or draft is None or draft["deleted_at"]:
            await self._say(person, None, _bilingual(MENU_REPLY, language))
            return Routed("menu_reply")
        if active is not None:
            current = _names(active.kind)
            await self._say(person, active, _bilingual(FINISH_FIRST, language, current=current))
            return Routed("finish_first", active.topic_id)
        self.memory.set_pending_menu(person, None)
        now = self.clock()
        self.memory.reopen(topic_id, now)
        self.memory.touch(topic_id, now)
        topic = self.memory.topic(topic_id)
        try:
            reply = await self.handlers[topic.kind].resume(topic, draft["payload"])
        except BaseException:
            # A host/account/load failure must leave the original draft available.
            self.memory.set_state(topic_id, TopicState.SAVED, now)
            raise
        await self._reply(topic, reply)
        return Routed("resumed", topic_id)

    async def _delete(self, person, topic_id: UUID) -> Routed:
        topic = self.memory.topic(topic_id)
        if topic is not None and topic.person == person and topic.state == TopicState.SAVED:
            self.memory.delete_draft(topic_id, self.clock())
            await self._say(person, None, _bilingual(DELETED, self.memory.language(person)))
            return Routed("deleted", topic_id)
        await self._say(person, None, _bilingual(MENU_REPLY, self.memory.language(person)))
        return Routed("menu_reply")

    async def run_due(self, includes=lambda _person: True) -> int:
        """CR7 timings, run now and then by the runtime: idle tasks, reminders, deletions."""
        now, t = self.clock(), self.timings
        handled = 0
        if self.takeover is not None:
            for person, until in self.memory.staff_holds():
                if includes(person) and now >= until:  # N7: quiet period over
                    with self.person_locks.try_hold(person_key(person)) as owned:
                        if not owned:
                            continue
                        current_until = self.memory.staff_until(person)
                        if current_until is not None and now >= current_until:
                            await self.hand_back(person)
                            handled += 1
        idle_cutoff = now - timedelta(hours=t.idle_hours)
        for topic in self.memory.idle_active(idle_cutoff):
            if not includes(topic.person):
                continue
            with self.person_locks.try_hold(person_key(topic.person)) as owned:
                if not owned:
                    continue
                current = self.memory.active(topic.person)
                if (
                    current is None
                    or current.topic_id != topic.topic_id
                    or current.updated_at >= idle_cutoff
                ):
                    continue
                language = self.memory.language(current.person)
                # AM20: a task may have its own closing notice (a change kept for an order
                # still being sent); read before closing, from the task's saved state.
                notice = getattr(self.handlers.get(current.kind), "closing_notice", None)
                special = notice(current) if notice is not None else None
                await self._save(current)
                if current.kind in CLOSED_NOT_KEPT:
                    closed = PICKUP_CLOSED if current.kind == TopicKind.PICKUP else CHANGE_CLOSED
                    closed = special or closed
                    await self._say(current.person, None, _bilingual(closed, language))
                else:
                    draft = self.memory.draft(current.topic_id)
                    changed_at = datetime.fromisoformat(draft["last_change_at"])
                    until = _day(changed_at + timedelta(days=t.keep_days))
                    await self._say(
                        current.person,
                        None,
                        _bilingual(AUTO_SAVED, language, until=until),
                        choices=(
                            MessageChoice(
                                choice_id=f"{OPEN_DRAFT}{current.topic_id}", title="Open draft"
                            ),
                        ),
                    )
                await self._release(current.person)
                handled += 1
        delete_cutoff = now - timedelta(days=t.keep_days)
        for topic, _ in self.memory.drafts_changed_before(delete_cutoff):
            if not includes(topic.person):
                continue
            with self.person_locks.try_hold(person_key(topic.person)) as owned:
                if not owned:
                    continue
                current_topic = self.memory.topic(topic.topic_id)
                draft = self.memory.draft(topic.topic_id)
                if (
                    current_topic is None
                    or current_topic.state != TopicState.SAVED
                    or draft is None
                    or draft["deleted_at"] is not None
                    or datetime.fromisoformat(draft["last_change_at"]) >= delete_cutoff
                ):
                    continue
                self.memory.delete_draft(topic.topic_id, now)
                handled += 1
        remind_cutoff = now - timedelta(days=t.remind_day)
        for topic, reminded in self.memory.drafts_changed_before(remind_cutoff):
            if reminded or not includes(topic.person):
                continue
            with self.person_locks.try_hold(person_key(topic.person)) as owned:
                if not owned:
                    continue
                current_topic = self.memory.topic(topic.topic_id)
                draft = self.memory.draft(topic.topic_id)
                if (
                    current_topic is None
                    or current_topic.state != TopicState.SAVED
                    or draft is None
                    or draft["deleted_at"] is not None
                    or draft["reminded_at"] is not None
                ):
                    continue
                changed = datetime.fromisoformat(draft["last_change_at"])
                if changed >= remind_cutoff:
                    continue
                language = self.memory.language(topic.person)
                text = _bilingual(
                    REMINDER,
                    language,
                    date=_day(topic.started_at),
                    until=_day(changed + timedelta(days=t.keep_days)),
                )
                choices = (
                    MessageChoice(choice_id=f"{OPEN_DRAFT}{topic.topic_id}", title="Open draft"),
                    MessageChoice(choice_id=f"{DELETE_DRAFT}{topic.topic_id}", title="Delete now"),
                )
                await self._say(topic.person, None, text, choices=choices)
                self.memory.mark_reminded(topic.topic_id, now)
                handled += 1
        return handled

    async def _release(self, person) -> tuple[str, ...]:
        """CR3/CR4: once the person is free, held coordination messages go out and their clock
        starts now."""
        if self.outbox is None or self.outbox.is_holding(person):
            return ()
        released = await self.outbox.release(person)
        if released:
            self.coordination.restart_silence(person)
        return released

    async def report_result(
        self,
        reference: str,
        text: str,
        *,
        state: Literal["pending", "created", "not_created", "unknown"],
        message_reference: UUID,
        expect: tuple[str, ...] = ("pending",),
    ):
        """OL2: one result message for a confirmed order, under its label and linked to its
        topic, sent at once even when the person is busy. The caller claims the send first and
        never resends; the saved state changes only after the channel accepts the message.
        `expect`: the saved states this message may follow (SV5: a manual check may follow
        an "unknown" result)."""
        found = self.memory.awaited(reference)
        if found is None:
            raise ValueError("No confirmed order is waiting for this result")
        with self.person_locks.hold(person_key(found[0].person)):
            found = self.memory.awaited(reference)
            if found is None or found[1] not in expect:
                raise ValueError("No confirmed order is waiting for this result")
            topic = found[0]
            result = await self._say(topic.person, topic, text, reference=message_reference)
            if result.status == "accepted":
                self.memory.set_result(reference, state)
                await self._after_result(topic.person, reference, state)
            return result

    async def _after_result(self, person, reference: str, state: str) -> None:
        """AM18, AM19: after the result message, the person's active task may be waiting
        for it (a change kept while the order was being sent). Called under the person's
        lock. A failure is kept and never undoes the delivered result."""
        active = self.memory.active(person)
        handler = self.handlers.get(active.kind) if active is not None else None
        if handler is None or not hasattr(handler, "result_arrived"):
            return
        try:
            reply = await handler.result_arrived(active, reference, state)
            if reply is not None:
                await self._reply(active, reply)
        except Exception as error:  # the task's own state still holds the kept change
            self.result_errors.append(error)

    def mark_result(
        self,
        reference: str,
        *,
        state: Literal["pending", "created", "not_created", "unknown"],
        expect: tuple[str, ...] = ("pending",),
    ) -> bool:
        """SV5: update a confirmed order's result state under the person's lock without sending."""
        found = self.memory.awaited(reference)
        if found is None:
            return False
        with self.person_locks.hold(person_key(found[0].person)):
            found = self.memory.awaited(reference)
            if found is None or found[1] not in expect:
                return False
            self.memory.set_result(reference, state)
            return True

    async def _say(self, person, topic: Topic | None, text: str, choices=(), reference=None):
        """Send one message and remember its topic. The topic label (CR8) goes on the first
        message of a topic, and on anything sent after it closed (a company result can arrive
        while the person does something else), with a blank line after it (NC7). A saved draft
        keeps its label."""
        if topic is not None:
            language = self.memory.language(person)
            if self.memory.draft(topic.topic_id) is not None:
                text = f"{draft_label(topic.started_at, language)}\n\n{text}"
            elif topic.state != TopicState.ACTIVE or not self.memory.has_messages(topic.topic_id):
                banner, rest = ("", text)
                if text.startswith("SIMULATED - ") and "\n" in text:
                    banner, rest = text.split("\n", 1)  # the test-only banner stays on top
                    banner += "\n"
                text = f"{banner}{label(topic.kind, language)}\n\n{rest}"
        now = self.clock()
        request = TextMessage(
            message_reference=reference
            or uuid5(NAMESPACE_URL, f"front-door:{person}:{now.isoformat()}:{text}"),
            recipient=person,
            text=text,
            choices=tuple(choices),
        )
        result = await self.messaging.send_text(request)
        if topic is not None and result.provider_reference is not None:
            self.memory.remember_message(result.provider_reference, topic.topic_id, now)
        return result


def _day(moment: datetime) -> str:
    return f"{moment.day} {moment.strftime('%b')}"


def _names(kind: TopicKind) -> tuple[str, str]:
    """A task's name inside a sentence: English words for English, Arabic for Arabic."""
    english, arabic = LABELS[kind]
    return english.lower(), arabic
