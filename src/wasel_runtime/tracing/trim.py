"""What Langfuse receives (owner, 2026-11-29: "Yes, trim it").

Langfuse's free plan counts every span. Each model call is recorded as four nested spans: the
request, the provider route, the call and each provider try. Langfuse gets one: the call, with
the token use and cost of its successful try copied onto it. The request and route wrappers and
successful tries stay in the local store only. A failed try or route is still sent, because it
explains a retry. A child of a span that is not sent hangs under the nearest ancestor that is.
A trace's first span is always sent, since it carries the version stamp. The local store keeps
every span unchanged.
"""

import threading

from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor
from opentelemetry.trace import SpanContext

WRAPPERS = ("model_request:", "model_route", "model_try")
TRY = "model_try"
CALL = "model_call"
# Attributes a successful try carries that its call does not: tokens, cost and provider.
KEEP_OWN = {"wasel.layer", "wasel.result"}


def is_wrapper(name: str) -> bool:
    return name.startswith(WRAPPERS)


class LangfuseTrim(SpanProcessor):
    """Sits in front of the Langfuse sender's processor and passes on only the spans above."""

    def __init__(self, inner: SpanProcessor):
        self.inner = inner
        self.trimmed = 0
        self._lock = threading.Lock()
        self._names: dict[int, str] = {}  # open span -> its name
        self._parent: dict[int, int | None] = {}  # open span -> the nearest sent ancestor
        self._usage: dict[int, dict] = {}  # call -> its successful try's attributes

    def on_start(self, span, parent_context=None) -> None:
        own = span.context.span_id
        parent = span.parent.span_id if span.parent is not None else None
        with self._lock:
            self._names[own] = span.name
            if parent is not None and parent in self._names and self._dropped(parent):
                parent = self._parent.get(parent)
            self._parent[own] = parent
        self.inner.on_start(span, parent_context)

    def _dropped(self, span_id: int) -> bool:
        """Whether an open span is a wrapper that will not be sent if it succeeds; a trace's
        first span is always sent."""
        return is_wrapper(self._names[span_id]) and self._parent.get(span_id) is not None

    def on_end(self, span) -> None:
        own = span.context.span_id
        ok = (span.attributes or {}).get("wasel.result") == "ok"
        with self._lock:
            wrapper = self._dropped(own) if own in self._names else False
            original = span.parent.span_id if span.parent is not None else None
            parent = self._parent.pop(own, original)
            self._names.pop(own, None)
            usage = self._usage.pop(own, None)
            if wrapper and span.name == TRY and parent is not None:
                if not self._names.get(parent, "").startswith(CALL):
                    wrapper = False  # a try outside a call keeps its own usage
                elif ok:
                    self._usage[parent] = dict(span.attributes or {})
        if wrapper and ok:
            with self._lock:
                self.trimmed += 1
            return
        if parent != original or usage:
            span = _copy(span, parent, usage)
        self.inner.on_end(span)

    def shutdown(self) -> None:
        self.inner.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return self.inner.force_flush(timeout_millis)


def _copy(span, parent: int | None, usage: dict | None) -> ReadableSpan:
    attributes = dict(span.attributes or {})
    for key, value in (usage or {}).items():
        if key not in KEEP_OWN and key not in attributes:
            attributes[key] = value
    context = span.context
    parent_context = (
        SpanContext(context.trace_id, parent, is_remote=False, trace_flags=context.trace_flags)
        if parent is not None
        else None
    )
    return ReadableSpan(
        name=span.name,
        context=context,
        parent=parent_context,
        resource=span.resource,
        attributes=attributes,
        events=span.events,
        links=span.links,
        kind=span.kind,
        status=span.status,
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )
