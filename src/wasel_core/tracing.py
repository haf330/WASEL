"""Recording every step as a trace (tracing step 2a, owner, 2026-11-20).

One trace per piece of work; each step inside it is a span with a parent, so a reply, a wake or a
job reads as a timed tree. Failed steps carry their name from the failure catalog
(`wasel_core.failures`) beside the raw code, so the first cause can be found. Built on the
OpenTelemetry API; with no recorder configured (`use_provider`), every call here is a cheap
no-op, so code can be traced before the service records anything.

Use:

    with step("model_call:decide", layer="model_provider", model="luna") as span:
        ...
        attempt(span, 2, fallback_from="azure")

An exception leaving a step marks it failed (catalog name, raw code, temporary, who acts) and is
re-raised unchanged. `fail` and `refused` mark a step without an exception.
"""

import contextvars
import json
import weakref
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Link, SpanContext, Status, StatusCode, TraceFlags

from wasel_core.failures import CATALOG, Source, classify

TRACER_NAME = "wasel"
# Characters of model input or output kept on one span. Owner, 2026-12-02: 20,000 kept the case
# agent's instructions (about 18,000) but cut most of the case file it saw; the file's
# conversations alone may reach 60,000 (`case_file.CONVERSATION_CHARS`).
CONTENT_LIMIT = 250_000

_state: dict[str, Any] = {"provider": None, "record_content": False, "stamp": {}}
# Steps already marked failed with a precise reason, so the exception leaving them does not
# overwrite it with a vaguer one.
_marked: "weakref.WeakSet" = weakref.WeakSet()


def use_provider(provider, *, record_content: bool = False, stamp: dict | None = None) -> None:
    """Send WASEL's spans to `provider` (None stops recording). `record_content` keeps model
    inputs and outputs (invented data only, owner choice 3); `stamp` is the version stamp put on
    every trace's first step."""
    _state.update(provider=provider, record_content=record_content, stamp=dict(stamp or {}))


def tracer():
    provider = _state["provider"]
    return provider.get_tracer(TRACER_NAME) if provider is not None else trace.NoOpTracer()


def _attributes(span, values: dict) -> None:
    for key, value in values.items():
        if value is None:
            continue
        if not isinstance(value, str | bool | int | float):
            value = json.dumps(value, ensure_ascii=False, default=str)
        span.set_attribute(key if "." in key else f"wasel.{key}", value)


@contextmanager
def step(name: str, *, layer: str, link: str | None = None, **attributes) -> Iterator[Any]:
    """One step of work. A step with no current parent starts a new trace; `link` ties it to the
    step that scheduled it (from `trace_link`)."""
    root = not trace.get_current_span().get_span_context().is_valid
    links = [found] if (found := _parse_link(link)) is not None else None
    with tracer().start_as_current_span(
        name, links=links, record_exception=False, set_status_on_exception=False
    ) as span:
        span.set_attribute("wasel.layer", layer)
        span.set_attribute("wasel.result", "ok")
        if root:
            _attributes(span, {f"wasel.version.{k}": v for k, v in _state["stamp"].items()})
        _attributes(span, attributes)
        try:
            yield span
        except BaseException as error:
            if not _is_marked(span):
                fail(span, error)
            raise


def _is_marked(span) -> bool:
    try:
        return span in _marked
    except TypeError:
        return False


def current():
    """The step being recorded now (a no-op span when none)."""
    return trace.get_current_span()


def mark_current(source: Source | str, raw: str) -> None:
    """Mark the current step failed with a precise raw code, just before raising."""
    fail(current(), source=source, raw=raw)


def _raw(error: BaseException) -> tuple[Source, str]:
    from wasel_core.geography.execution import DependencyFailure, LimitReached

    if isinstance(error, LimitReached):
        return Source.LIMIT, error.code
    if isinstance(error, DependencyFailure):
        return Source.DEPENDENCY, error.code
    if type(error).__name__ == "JobStopped" and hasattr(error, "code"):
        return Source.JOB_STOP, error.code
    return Source.EXCEPTION, type(error).__name__


def fail(
    span,
    error: BaseException | None = None,
    *,
    source: Source | str | None = None,
    raw: str | None = None,
    result: str = "failed",
    code: str | None = None,
) -> None:
    """Mark a step failed, by its exception or by a raw code from a known source. `code`
    names the catalog entry directly when the raw code alone is ambiguous."""
    if error is not None and (source is None or raw is None):
        source, raw = _raw(error)
    failure = CATALOG[code] if code else classify(source or Source.EXCEPTION, raw or "unknown")
    span.set_attribute("wasel.result", result)
    _attributes(
        span,
        {
            "wasel.failure.code": failure.code,
            "wasel.failure.layer": failure.layer,
            "wasel.failure.source": str(source),
            "wasel.failure.raw": raw,
            "wasel.failure.temporary": failure.temporary,
            "wasel.failure.who": failure.who.value,
        },
    )
    if error is not None:
        span.add_event(
            "exception",
            {"exception.type": type(error).__name__, "exception.message": str(error)[:500]},
        )
    span.set_status(Status(StatusCode.ERROR, failure.code))
    try:
        _marked.add(span)
    except TypeError:
        pass


def refused(span, reason: str, *, source: Source | str = Source.EXCEPTION, raw: str) -> None:
    """A rule refused the step, as designed (not a fault, but counted)."""
    fail(span, source=source, raw=raw, result="refused")
    span.set_attribute("wasel.refused_reason", reason[:500])


def usage(span, event: dict | None, *, cost: bool = True) -> None:
    """Model, provider, tokens and cost from a model call's usage record. `cost=False` leaves
    the cost off a step that only repeats its try's record, so spend sums count it once."""
    if not event:
        return
    _attributes(
        span,
        {
            "gen_ai.response.model": event.get("model"),
            "wasel.provider": event.get("provider"),
            "gen_ai.usage.input_tokens": event.get("prompt_tokens"),
            "gen_ai.usage.output_tokens": event.get("completion_tokens"),
            "wasel.cached_tokens": event.get("cached_tokens"),
            "wasel.cost_usd": event.get("reported_cost_usd") if cost else None,
        },
    )


def attempt(span, number: int, *, of: int | None = None, fallback_from: str | None = None) -> None:
    """Which try this step is, and what it fell back from."""
    _attributes(span, {"attempt": number, "attempt_of": of, "fallback_from": fallback_from})


def content(span, key: str, text: str | None) -> None:
    """Keep a model input or output on the step, only when recording content is on."""
    if _state["record_content"] and text is not None:
        span.set_attribute(f"wasel.content.{key}", text[:CONTENT_LIMIT])
        # Langfuse shows a step's input and output from these names (2h).
        if key in ("input", "text"):
            span.set_attribute("langfuse.observation.input", text[:CONTENT_LIMIT])
        elif key in ("output", "answer"):
            span.set_attribute("langfuse.observation.output", text[:CONTENT_LIMIT])


def trace_link() -> str | None:
    """The current step as 'trace_id:span_id', to save with work that runs later."""
    context = trace.get_current_span().get_span_context()
    if not context.is_valid:
        return None
    return f"{context.trace_id:032x}:{context.span_id:016x}"


def _parse_link(text: str | None) -> Link | None:
    try:
        trace_hex, span_hex = (text or "").split(":")
        context = SpanContext(
            trace_id=int(trace_hex, 16),
            span_id=int(span_hex, 16),
            is_remote=True,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
        )
    except ValueError:
        return None
    return Link(context) if context.is_valid else None


def carry(function: Callable) -> Callable:
    """`function` bound to the caller's trace context, for a thread pool or another thread."""
    context = contextvars.copy_context()

    def run(*args, **kwargs):
        return context.run(function, *args, **kwargs)

    return run
