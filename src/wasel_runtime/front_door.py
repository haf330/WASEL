"""Serialized front-door entry and stoppable draft timer for a synchronous channel host.

All receive/run_due calls share one lock, including timer ticks. Model turns run to completion
before an idle save can inspect their state. Timer failures are retained and surfaced by the
host; no failed tick is hidden as success. This is one-process synchronization, not a worker
lease or a real messaging adapter.
"""

import asyncio
import math
import threading

from wasel_core.conversation.front_door import FrontDoor, Incoming, Routed


class FrontDoorRuntime:
    def __init__(self, door: FrontDoor, *, timer_seconds: float = 60):
        if not math.isfinite(timer_seconds) or timer_seconds <= 0:
            raise ValueError("timer interval must be positive and finite")
        self.door, self.timer_seconds = door, timer_seconds
        self.lock = threading.RLock()
        self.timer_error: Exception | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def receive(self, event: Incoming) -> Routed:
        with self.lock:
            return asyncio.run(self.door.receive(event))

    def run_due(self) -> int:
        with self.lock:
            return asyncio.run(self.door.run_due())

    def start_timer(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self.timer_error = None
        self._thread = threading.Thread(target=self._tick, daemon=True, name="wasel-draft-timer")
        self._thread.start()

    def _tick(self) -> None:
        # Run once at startup, then periodically, so overdue drafts do not need an inbound.
        while not self._stop.is_set():
            try:
                self.run_due()
            except Exception as error:
                self.timer_error = error
                return
            if self._stop.wait(self.timer_seconds):
                return

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
