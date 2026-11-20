"""The local span store (tracing step 2a; owner choice 1: every span kept on our own server).

Spans land in one SQLite file in the usage folder. The dashboard, the scorecard and the weekly
weakness report read it; Langfuse can receive the same spans later. Writing never raises into
the work being recorded: a failed write is counted, and the count is shown (step 2g).
"""

import json
import sqlite3
import threading
from collections.abc import Sequence
from pathlib import Path

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from wasel_core.failures import CATALOG

SCHEMA = """
CREATE TABLE IF NOT EXISTS spans (
    span_id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL,
    parent_id TEXT,
    name TEXT NOT NULL,
    layer TEXT,
    start_ns INTEGER NOT NULL,
    end_ns INTEGER NOT NULL,
    result TEXT,
    failure_code TEXT,
    failure_raw TEXT,
    attributes TEXT NOT NULL,
    events TEXT NOT NULL,
    links TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS spans_trace ON spans (trace_id, start_ns);
CREATE INDEX IF NOT EXISTS spans_start ON spans (start_ns);
CREATE INDEX IF NOT EXISTS spans_failure ON spans (failure_code);
"""
FAILED = ("failed", "gave_up")


class SpanStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript(SCHEMA)

    def _connect(self):
        return sqlite3.connect(self.path, timeout=5)

    def write(self, spans: Sequence[ReadableSpan]) -> None:
        rows = [_row(span) for span in spans]
        with self._connect() as db:
            db.executemany("INSERT OR REPLACE INTO spans VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)

    def trace(self, trace_id: str) -> list[dict]:
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                "SELECT * FROM spans WHERE trace_id = ? ORDER BY start_ns", (trace_id,)
            ).fetchall()
        return [_loaded(row) for row in rows]

    def recent(self, limit: int = 20, *, failed_only: bool = False) -> list[dict]:
        """The latest traces, newest first, by their first step."""
        where = "WHERE parent_id IS NULL" + (
            " AND trace_id IN (SELECT trace_id FROM spans WHERE result IN ('failed','gave_up'))"
            if failed_only
            else ""
        )
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                f"SELECT * FROM spans {where} ORDER BY start_ns DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_loaded(row) for row in rows]


def _hex(value: int | None, width: int) -> str | None:
    return f"{value:0{width}x}" if value else None


def _row(span: ReadableSpan) -> tuple:
    attributes = dict(span.attributes or {})
    context = span.get_span_context()
    return (
        _hex(context.span_id, 16),
        _hex(context.trace_id, 32),
        _hex(span.parent.span_id, 16) if span.parent else None,
        span.name,
        attributes.get("wasel.layer"),
        span.start_time,
        span.end_time,
        attributes.get("wasel.result"),
        attributes.get("wasel.failure.code"),
        attributes.get("wasel.failure.raw"),
        json.dumps(attributes, ensure_ascii=False, default=str),
        json.dumps(
            [
                {"name": e.name, "at": e.timestamp, "attributes": dict(e.attributes or {})}
                for e in span.events
            ],
            ensure_ascii=False,
            default=str,
        ),
        json.dumps(
            [
                {
                    "trace_id": _hex(link.context.trace_id, 32),
                    "span_id": _hex(link.context.span_id, 16),
                }
                for link in span.links
            ]
        ),
    )


def _loaded(row) -> dict:
    found = dict(row)
    for key in ("attributes", "events", "links"):
        found[key] = json.loads(found[key])
    return found


class StoreExporter(SpanExporter):
    """Hands finished spans to the store; counts a failed write instead of raising."""

    def __init__(self, store: SpanStore):
        self.store = store
        self.failures = 0
        self._lock = threading.Lock()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            self.store.write(spans)
        except Exception:  # noqa: BLE001  recording must never stop the work
            with self._lock:
                self.failures += 1
            return SpanExportResult.FAILURE
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None


def first_cause(spans: list[dict]) -> dict | None:
    """The step that failed first: among failed steps with no failed step under them, the one
    that ended earliest."""
    failed = [s for s in spans if s["result"] in FAILED]
    parents_of_failed = {s["parent_id"] for s in failed}
    leaves = [s for s in failed if s["span_id"] not in parents_of_failed]
    return min(leaves, key=lambda s: s["end_ns"], default=None)


_SHOWN = (
    "gen_ai.request.model",
    "wasel.provider",
    "wasel.attempt",
    "wasel.fallback_from",
    "wasel.case",
    "wasel.order",
    "wasel.tool",
)


def tree_text(spans: list[dict]) -> str:
    """One trace as an indented, timed tree, with its first cause on top."""
    if not spans:
        return "No such trace."
    children: dict = {}
    for span in spans:
        children.setdefault(span["parent_id"], []).append(span)
    known = {s["span_id"] for s in spans}
    roots = [s for s in spans if s["parent_id"] is None or s["parent_id"] not in known]
    start = min(s["start_ns"] for s in spans)
    end = max(s["end_ns"] for s in spans)
    lines = [f"Trace {spans[0]['trace_id']}  ({(end - start) / 1e6:.0f} ms)"]
    cause = first_cause(spans)
    if cause is not None:
        failure = CATALOG.get(cause["failure_code"] or "", None)
        # A failed step under a step that still finished ok was recovered (a retry or fallback).
        failed_roots = any(r["result"] in FAILED for r in roots)
        failed_count = sum(s["result"] in FAILED for s in spans)
        lines.append(
            (
                "Failed at: "
                if failed_roots
                else f"Recovered after {failed_count} failed step(s); first: "
            )
            + f"{cause['name']} — {cause['failure_code']}"
            + (f": {failure.sentence}" if failure else "")
            + (f" (raw: {cause['failure_raw']})" if cause["failure_raw"] else "")
        )
    lines.append("")

    def walk(span, depth):
        attributes = span["attributes"]
        extra = ", ".join(
            f"{key.split('.')[-1]}={attributes[key]}" for key in _SHOWN if key in attributes
        )
        mark = "" if span["result"] in (None, "ok") else f"  [{span['result']}"
        if span["failure_code"]:
            mark += f": {span['failure_code']}"
        mark += "]" if mark else ""
        offset = (span["start_ns"] - start) / 1e6
        took = (span["end_ns"] - span["start_ns"]) / 1e6
        lines.append(
            f"{'  ' * depth}{span['name']}  +{offset:.0f} ms, {took:.0f} ms"
            + (f"  ({extra})" if extra else "")
            + mark
        )
        for child in sorted(children.get(span["span_id"], []), key=lambda s: s["start_ns"]):
            walk(child, depth + 1)

    for root in sorted(roots, key=lambda s: s["start_ns"]):
        walk(root, 0)
    return "\n".join(lines)
