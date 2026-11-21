"""Turning tracing on (tracing step 2a). The service wires this in later (step 2d)."""

import threading
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor

from wasel_core import tracing
from wasel_runtime.tracing.store import SpanStore, StoreExporter, first_cause, tree_text

__all__ = [
    "Tracing",
    "configure",
    "version_stamp",
    "first_cause",
    "tree_text",
    "SpanStore",
    "CountingBatch",
]


class CountingBatch(SpanProcessor):
    """Writes finished spans in batches off the request path. Unlike the library's batch
    processor, a span dropped because the queue is full is counted, never lost silently."""

    def __init__(self, exporter, *, max_queue: int = 20_000, batch: int = 512, every: float = 0.5):
        self.exporter, self.max_queue, self.batch, self.every = exporter, max_queue, batch, every
        self.dropped = 0
        self._queue: deque = deque()
        self._lock = threading.Lock()
        # One writer at a time, so a flush waits for a batch the timer thread is still writing.
        self._writing = threading.Lock()
        self._wake = threading.Event()
        self._stopped = False
        self._thread = threading.Thread(target=self._run, name="wasel-spans", daemon=True)
        self._thread.start()

    def on_start(self, span, parent_context=None) -> None:
        return None

    def on_end(self, span) -> None:
        with self._lock:
            if len(self._queue) >= self.max_queue:
                self.dropped += 1
                return
            self._queue.append(span)
            full = len(self._queue) >= self.batch
        if full:
            self._wake.set()

    def _drain(self) -> None:
        with self._writing:
            while True:
                with self._lock:
                    count = min(self.batch, len(self._queue))
                    items = [self._queue.popleft() for _ in range(count)]
                if not items:
                    return
                self.exporter.export(items)  # the exporter counts its own failures

    def _run(self) -> None:
        while not self._stopped:
            self._wake.wait(self.every)
            self._wake.clear()
            self._drain()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        self._drain()
        return True

    def shutdown(self) -> None:
        self._stopped = True
        self._wake.set()
        self._thread.join(timeout=2)
        self._drain()


@dataclass
class Tracing:
    provider: TracerProvider
    store: SpanStore
    exporter: StoreExporter
    processor: SpanProcessor = field(repr=False)

    @property
    def recording_failures(self) -> int:
        """Spans that could not be written or were dropped; shown on /health later (2g)."""
        return self.exporter.failures + getattr(self.processor, "dropped", 0)

    def flush(self) -> None:
        self.provider.force_flush()

    def stop(self) -> None:
        self.provider.shutdown()
        tracing.use_provider(None)


def version_stamp(settings=None) -> dict:
    """What a trace was produced by: the app version, the deployed commit when the host sets
    `WASEL_COMMIT`, and a fingerprint of the service settings."""
    import hashlib
    import os
    from importlib.metadata import PackageNotFoundError, version

    try:
        app = version("wasel")
    except PackageNotFoundError:
        app = "unknown"
    stamp = {"app": app, "commit": os.environ.get("WASEL_COMMIT")}
    if settings is not None:
        stamp["settings"] = hashlib.sha256(settings.service.model_dump_json().encode()).hexdigest()[
            :12
        ]
    return {key: value for key, value in stamp.items() if value}


def configure(
    store_path: Path,
    *,
    record_content: bool = False,
    stamp: dict | None = None,
    batch: bool = True,
) -> Tracing:
    """Record WASEL's spans in the local store. `batch=False` writes each span at once (tests
    and short commands); the service batches them off the request path."""
    store = SpanStore(store_path)
    exporter = StoreExporter(store)
    provider = TracerProvider(resource=Resource.create({"service.name": "wasel"}))
    processor = CountingBatch(exporter) if batch else SimpleSpanProcessor(exporter)
    provider.add_span_processor(processor)
    tracing.use_provider(provider, record_content=record_content, stamp=stamp)
    return Tracing(provider, store, exporter, processor)
