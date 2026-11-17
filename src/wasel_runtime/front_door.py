"""Serialized front-door entry and stoppable draft timer for a synchronous channel host.

MB1: when the front door groups bursts, text messages are stored without waiting for the
lock, and a second stoppable thread handles each burst once its wait is over.

All receive/run_due calls share one lock, including timer ticks. Model turns run to completion
before an idle save can inspect their state. Timer failures are retained and surfaced by the
host; no failed tick is hidden as success. This is one-process synchronization, not a worker
lease or a real messaging adapter.
"""

import asyncio
import logging
import math
import threading

from wasel_core.conversation.front_door import FrontDoor, Incoming, Routed

log = logging.getLogger("wasel.front_door")


class FrontDoorRuntime:
    def __init__(
        self, door: FrontDoor, *, timer_seconds: float = 60, burst_tick_seconds: float = 0.5
    ):
        if not all(math.isfinite(s) and s > 0 for s in (timer_seconds, burst_tick_seconds)):
            raise ValueError("timer interval must be positive and finite")
        self.door, self.timer_seconds = door, timer_seconds
        self.burst_tick_seconds = burst_tick_seconds
        self._burst_thread: threading.Thread | None = None
        self._groups = getattr(door, "bursts", None) is not None
        self.lock = threading.RLock()
        self.timer_error: Exception | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def receive(self, event: Incoming) -> Routed:
        staffed = getattr(self.door, "takeover", None) is not None
        if staffed and self.door.memory.staff_until(event.person) is not None:
            # A conversation staff hold may be handed back by this event: take the lock.
            with self.lock:
                return asyncio.run(self.door.receive(event))
        if self._groups and self.door.holds(event):
            # MB1: holding a text message only writes to the database, so it never waits
            # behind a running turn; that turn can then see the newer message (B5/B6).
            return asyncio.run(self.door.receive(event))
        with self.lock:
            return asyncio.run(self.door.receive(event))

    def staff_wrote(self, person, text: str, message_id: str) -> Routed:
        """SN2: staff events are serialized with turns like any other entry."""
        with self.lock:
            return asyncio.run(self.door.staff_wrote(person, text, message_id))

    def pause(self, person) -> Routed:
        with self.lock:
            return asyncio.run(self.door.pause(person))

    def hand_back(self, person) -> Routed:
        with self.lock:
            return asyncio.run(self.door.hand_back(person))

    def run_bursts(self, *, force: bool = False) -> int:
        with self.lock:
            return asyncio.run(self.door.run_bursts(force=force))

    def run_due(self) -> int:
        with self.lock:
            return asyncio.run(self.door.run_due())

    def awaits_result(self, reference: str) -> bool:
        with self.lock:
            return self.door.awaits_result(reference)

    def report_result(
        self, reference: str, text: str, *, state: str, message_reference, expect=("pending",)
    ):
        """OL2: the background worker's result message, serialized with merchant turns."""
        with self.lock:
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
        with self.lock:
            found = self.door.memory.awaited(reference)
        return found[1] if found else None

    def start_timer(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self.timer_error = None
        self._thread = threading.Thread(target=self._tick, daemon=True, name="wasel-draft-timer")
        self._thread.start()
        if self._groups:
            self._burst_thread = threading.Thread(
                target=self._tick_bursts, daemon=True, name="wasel-burst-timer"
            )
            self._burst_thread.start()

    def _tick_bursts(self) -> None:
        # A failed burst is kept in door.burst_errors; only a storage failure stops the timer.
        while not self._stop.wait(self.burst_tick_seconds):
            try:
                self.run_bursts()
            except Exception as error:
                self.timer_error = error
                log.exception("front-door burst timer stopped (%s)", type(error).__name__)
                return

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
