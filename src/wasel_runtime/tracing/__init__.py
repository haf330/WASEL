"""Turning tracing on (tracing step 2a). The service wires this in later (step 2d)."""

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult

from wasel_core import tracing
from wasel_runtime.tracing.store import SpanStore, StoreExporter, first_cause, tree_text
from wasel_runtime.tracing.trim import LangfuseTrim

__all__ = [
    "Tracing",
    "configure",
    "version_stamp",
    "first_cause",
    "tree_text",
    "SpanStore",
    "CountingBatch",
    "CountingExporter",
    "langfuse_exporter",
    "LangfuseTrim",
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


LANGFUSE_EU = "https://cloud.langfuse.com"
# 2026-11-29: smaller batches for Langfuse, so one send carries less (model inputs and outputs
# make spans large), and two more tries after these pauses before a batch counts as failed.
EXPORT_BATCH = 128
EXPORT_PAUSES = (2.0, 6.0)


class CountingExporter(SpanExporter):
    """Sends spans to an outside service (Langfuse, 2h); a failed send is counted, never raised.

    A failed batch is sent again after each pause in `pauses` (2026-11-29: Langfuse timed out on
    a few batches in every paid run, and those spans never reached it). The library's own retries
    share one deadline, so a slow answer used them all up; each try here has the full timeout.
    It runs on the sender's own thread, never on the request path."""

    def __init__(self, inner, *, pauses: tuple[float, ...] = (), sleep=time.sleep):
        self.inner, self.pauses, self.sleep = inner, tuple(pauses), sleep
        self.failures = 0
        self.retried = 0  # batches that needed more than one try

    def export(self, spans):
        outcome = self._once(spans)
        if outcome != SpanExportResult.SUCCESS and self.pauses:
            self.retried += 1
        for pause in self.pauses:
            if outcome == SpanExportResult.SUCCESS:
                break
            self.sleep(pause)
            outcome = self._once(spans)
        if outcome != SpanExportResult.SUCCESS:
            self.failures += 1
        return outcome

    def _once(self, spans):
        try:
            return self.inner.export(spans)
        except Exception:  # noqa: BLE001  sending traces must never stop the work
            return SpanExportResult.FAILURE

    def shutdown(self) -> None:
        self.inner.shutdown()


def langfuse_exporter(environ=None, *, timeout: float = 30):
    """Tracing 2h (owner: Langfuse's free EU cloud): an OpenTelemetry HTTP export to Langfuse,
    or None while `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are not both set."""
    import base64
    import os

    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    environ = os.environ if environ is None else environ
    public, secret = environ.get("LANGFUSE_PUBLIC_KEY"), environ.get("LANGFUSE_SECRET_KEY")
    if not public or not secret:
        return None
    host = environ.get("LANGFUSE_HOST", LANGFUSE_EU).rstrip("/")
    token = base64.b64encode(f"{public}:{secret}".encode()).decode()
    return OTLPSpanExporter(
        endpoint=f"{host}/api/public/otel/v1/traces",
        headers={"Authorization": f"Basic {token}", "x-langfuse-ingestion-version": "4"},
        timeout=timeout,
    )


@dataclass
class Tracing:
    provider: TracerProvider
    store: SpanStore
    exporter: StoreExporter
    processor: SpanProcessor = field(repr=False)
    sender: CountingExporter | None = None

    @property
    def recording_failures(self) -> int:
        """Spans that could not be written or were dropped; shown on /health (2g)."""
        return self.exporter.failures + getattr(self.processor, "dropped", 0)

    @property
    def export_failures(self) -> int:
        """Batches Langfuse did not accept (2h); the local store still has them."""
        return self.sender.failures if self.sender else 0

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
        from wasel_runtime import version

        found = version.fingerprint(settings)  # release plan R1: the one version identity
        stamp["fingerprint"] = found["fingerprint"]
        stamp["commit"] = stamp["commit"] or found["commit"]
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
    export=None,
    export_pauses: tuple[float, ...] = EXPORT_PAUSES,
) -> Tracing:
    """Record WASEL's spans in the local store. `batch=False` writes each span at once (tests
    and short commands); the service batches them off the request path."""
    store = SpanStore(store_path)
    exporter = StoreExporter(store)
    provider = TracerProvider(resource=Resource.create({"service.name": "wasel"}))
    processor = CountingBatch(exporter) if batch else SimpleSpanProcessor(exporter)
    provider.add_span_processor(processor)
    sender = None
    if export is not None:  # 2h: a second, separate batch so a slow service never delays the store
        sender = CountingExporter(export, pauses=export_pauses)
        inner = CountingBatch(sender, batch=EXPORT_BATCH) if batch else SimpleSpanProcessor(sender)
        provider.add_span_processor(LangfuseTrim(inner))  # 2026-11-29: fewer spans to Langfuse
    tracing.use_provider(provider, record_content=record_content, stamp=stamp)
    return Tracing(provider, store, exporter, processor, sender)
