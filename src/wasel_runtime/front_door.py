"""Per-person front-door entry, bounded burst pool, and stoppable draft timer.

MB1: when the front door groups bursts, text messages are stored without waiting for the
person's lock, and a stoppable burst driver fans ready people out across a bounded worker
pool (`max_turn_workers`). Unrelated people run concurrently while every action for the same
person stays strictly ordered under `door.person_locks`. Timer failures are retained and
surfaced by the host; no failed tick is hidden as success.
"""

from __future__ import annotations

import asyncio
import logging
import math
import threading
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, as_completed, wait

from wasel_core import tracing
from wasel_core.conversation.front_door import FrontDoor, Incoming, Routed
from wasel_core.conversation.topics import person_key

log = logging.getLogger("wasel.front_door")


class FrontDoorRuntime:
    def __init__(
        self,
        door: FrontDoor,
        *,
        timer_seconds: float = 60,
        burst_tick_seconds: float = 0.5,
        max_turn_workers: int = 8,
    ):
        if not all(math.isfinite(s) and s > 0 for s in (timer_seconds, burst_tick_seconds)):
            raise ValueError("timer interval must be positive and finite")
        if max_turn_workers < 1:
            raise ValueError("max_turn_workers must be at least 1")
        self.door, self.timer_seconds = door, timer_seconds
        self.burst_tick_seconds = burst_tick_seconds
        self.max_turn_workers = max_turn_workers
        self._burst_thread: threading.Thread | None = None
        self._groups = door.bursts is not None
        self.person_locks = door.person_locks
        self._turn_slots = threading.BoundedSemaphore(max_turn_workers)
        self._turn_pool = ThreadPoolExecutor(
            max_workers=max_turn_workers, thread_name_prefix="wasel-turn"
        )
        self._active_lock = threading.Lock()
        self._active_turns = 0
        self.timer_error: Exception | None = None
        self.draft_clocks = None
        self.draft_shops: dict[str, str] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def active_turn_workers(self) -> int:
        with self._active_lock:
            return self._active_turns

    @property
    def draft_timer_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    @property
    def burst_timer_running(self) -> bool:
        return bool(self._burst_thread and self._burst_thread.is_alive())

    def _inc_active(self) -> None:
        with self._active_lock:
            self._active_turns += 1

    def _dec_active(self) -> None:
        with self._active_lock:
            self._active_turns = max(0, self._active_turns - 1)

    def receive(self, event: Incoming) -> Routed:
        # Tracing 2d: each incoming message or tap starts a trace; its route ends it.
        with tracing.step(
            "incoming",
            layer="conversation",
            person=person_key(event.person),
            channel=event.person.channel,
            kind="tap" if event.choice else "menu" if event.menu else "text",
            reply_to=event.reply_to,
        ) as span:
            tracing.content(span, "text", event.text)
            routed = self._receive(event)
            span.set_attribute("wasel.route", routed.route)
            return routed

    def _receive(self, event: Incoming) -> Routed:
        key = person_key(event.person)
        if self._groups:
            held = self.door.hold_unlocked(event)
            if held is not None:
                return held
        wakes: tuple = ()
        self._turn_slots.acquire()
        self._inc_active()
        try:
            with self.person_locks.hold(key):
                routed, wakes = asyncio.run(self.door.receive_locked(event))
        finally:
            self._dec_active()
            self._turn_slots.release()
        if wakes:
            asyncio.run(self.door.coordination.run_wakes(wakes))
        return routed

    def staff_wrote(self, person, text: str, message_id: str) -> Routed:
        """SN2: staff events are serialized per person like any other entry."""
        with tracing.step("staff_wrote", layer="conversation", person=person_key(person)):
            return asyncio.run(self.door.staff_wrote(person, text, message_id))

    def pause(self, person) -> Routed:
        with tracing.step("staff_pause", layer="conversation", person=person_key(person)):
            return asyncio.run(self.door.pause(person))

    def hand_back(self, person) -> Routed:
        with tracing.step("staff_hand_back", layer="conversation", person=person_key(person)):
            return asyncio.run(self.door.hand_back(person))

    def _run_burst_person(self, person, partition=None) -> tuple[bool, tuple]:
        with tracing.step("burst_turn", layer="conversation", person=person_key(person)):
            return self._run_burst_person_traced(person, partition)

    def _run_burst_person_traced(self, person, partition) -> tuple[bool, tuple]:
        self._turn_slots.acquire()
        self._inc_active()
        try:
            return asyncio.run(
                self.door.flush_person_attributed(person, non_blocking=True, partition=partition)
            )
        finally:
            self._dec_active()
            self._turn_slots.release()

    def _run_burst_from_slot(self, person) -> bool:
        with tracing.step("burst_turn", layer="conversation", person=person_key(person)):
            return self._run_burst_from_slot_traced(person)

    def _run_burst_from_slot_traced(self, person) -> bool:
        self._inc_active()
        try:
            return asyncio.run(self.door.flush_person(person, non_blocking=True))
        finally:
            self._dec_active()
            self._turn_slots.release()

    def run_bursts(self, *, force: bool = False, partition=None) -> int:
        ready = self.door.ready_burst_people(force=force)
        if partition is not None:
            # Shared role senders can have text from several graders. Respect FIFO, and only
            # skip the burst wait when this session owns the head of that person's queue.
            ready = tuple(
                person
                for person in ready
                if (pending := self.door.memory.pending(person))
                and self.door.turn_partition(pending[0].dedupe_key) == partition
            )
        if not ready:
            return 0
        if len(ready) == 1 or self.max_turn_workers == 1:
            flushed = [self._run_burst_person(person, partition) for person in ready]
        else:
            futures = [
                self._turn_pool.submit(self._run_burst_person, person, partition)
                for person in ready
            ]
            flushed = [future.result() for future in as_completed(futures)]
        wakes = tuple(wake for _, pending in flushed for wake in pending)
        if wakes:
            asyncio.run(self.door.coordination.run_wakes(wakes))
        return sum(handled for handled, _ in flushed)

    def run_due(self) -> int:
        return asyncio.run(self._run_due())

    async def _run_due(self) -> int:
        clocks = self.draft_clocks
        if clocks is None:
            return await self.door.run_due()
        shops = set(clocks.clock_shops())

        def clock_for(person):
            merchant = self.draft_shops.get(person.recipient_reference)
            return merchant if merchant in shops else None

        handled = 0
        for merchant in (None, *sorted(shops)):
            with clocks.shop_clock(merchant):
                handled += await self.door.run_due(
                    lambda person, merchant=merchant: clock_for(person) == merchant
                )
        return handled

    def awaits_result(self, reference: str) -> bool:
        found = self.door.memory.awaited(reference)
        return found is not None and found[1] == "pending"

    def report_result(
        self, reference: str, text: str, *, state: str, message_reference, expect=("pending",)
    ):
        """OL2: the background worker's result message, serialized per person."""
        tracing.current().add_event("order_result_reported", {"state": state})
        return asyncio.run(
            self.door.report_result(
                reference,
                text,
                state=state,
                message_reference=message_reference,
                expect=expect,
            )
        )

    def result_state(self, reference: str) -> str | None:
        """SV5: the saved result state of a confirmed order, or None if no topic waits."""
        found = self.door.memory.awaited(reference)
        return found[1] if found else None

    def mark_result(
        self, reference: str, *, state: str, expect: tuple[str, ...] = ("pending",)
    ) -> bool:
        """SV5: record a confirmed order's result state under the person's lock."""
        return self.door.mark_result(reference, state=state, expect=expect)

    def start_timer(self) -> None:
        draft_alive = self.draft_timer_running
        burst_alive = self.burst_timer_running if self._groups else True
        if draft_alive and burst_alive:
            return
        self._stop.clear()
        self.timer_error = None
        if not draft_alive:
            self._thread = threading.Thread(
                target=self._tick, daemon=True, name="wasel-draft-timer"
            )
            self._thread.start()
        if self._groups and not burst_alive:
            self._burst_thread = threading.Thread(
                target=self._tick_bursts, daemon=True, name="wasel-burst-timer"
            )
            self._burst_thread.start()

    def _tick_bursts(self) -> None:
        # A failed burst is kept in door.burst_errors; only a storage failure stops the timer.
        inflight: dict[Future, str] = {}
        try:
            while not self._stop.is_set():
                try:
                    for done in [f for f in inflight if f.done()]:
                        inflight.pop(done)
                        done.result()
                    ready = self.door.ready_burst_people(force=False)
                    active_keys = set(inflight.values())
                    for person in ready:
                        key = person_key(person)
                        if key in active_keys:
                            continue
                        if not self._turn_slots.acquire(blocking=False):
                            break
                        try:
                            future = self._turn_pool.submit(self._run_burst_from_slot, person)
                        except BaseException:
                            self._turn_slots.release()
                            raise
                        inflight[future] = key
                        active_keys.add(key)
                except Exception as error:
                    self.timer_error = error
                    log.exception("front-door burst timer stopped (%s)", type(error).__name__)
                    return
                if inflight:
                    wait(inflight, timeout=self.burst_tick_seconds, return_when=FIRST_COMPLETED)
                elif self._stop.wait(self.burst_tick_seconds):
                    return
        finally:
            if inflight:
                wait(inflight)
                for future in inflight:
                    try:
                        future.result()
                    except Exception:
                        pass

    def _tick(self) -> None:
        # Run once at startup, then periodically, so overdue drafts do not need an inbound.
        while not self._stop.is_set():
            try:
                self.run_due()
            except Exception as error:
                self.timer_error = error
                log.exception("front-door draft timer stopped (%s)", type(error).__name__)
                return
            if self._stop.wait(self.timer_seconds):
                return

    def close(self) -> None:
        self._stop.set()
        for thread in (self._thread, self._burst_thread):
            if thread is not None:
                thread.join()
        self._turn_pool.shutdown(wait=True)
