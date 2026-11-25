"""The Statistics page's numbers (owner, 2026-11-25, ST1–ST3), worked out when read from saved
records for the last day, 7 days or 30 days; no model call and nothing written.

1. **Agent quality across versions**, from saved test runs (each tried story).
2. **Case outcomes**, from the service's coordination cases.
3. **Cost and reliability**, from the service's recorded steps (spans).

Each group names its source, so test-run numbers are never mixed into case numbers (ST3).
"""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from statistics import median

from wasel_core.coordination.timing import BEIRUT
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.memory.evaluation import SQLiteEvaluationResults
from wasel_runtime import insights, releases
from wasel_runtime.case_views import _Snapshot
from wasel_runtime.operations_pulse import _needed_a_person

RANGES = {"1d": ("Last day", 1), "7d": ("7 days", 7), "30d": ("30 days", 30)}
MAX_VERSIONS = 6  # versions shown side by side
CHECK_NAMES = {
    "ending": "Wrong ending",
    "question_budget": "Too many questions",
    "not_contacted": "Contacted someone it must not",
    "first_asked": "Asked the wrong person first",
    "must_say": "Report missed a fact",
    "must_not_say": "Report said something it must not",
    "min_questions": "No follow-up on a vague reply",
    "not_stuck": "Got stuck",
}


def buckets(end: datetime, days: int) -> list[tuple[datetime, datetime, str]]:
    """Hours for one day, days otherwise; Beirut labels, oldest first."""
    local = end.astimezone(BEIRUT)
    if days == 1:
        last = local.replace(minute=0, second=0, microsecond=0)
        starts = [last - timedelta(hours=n) for n in range(23, -1, -1)]
        return [(s, s + timedelta(hours=1), s.strftime("%H:00")) for s in starts]
    today = local.replace(hour=0, minute=0, second=0, microsecond=0)
    starts = [today - timedelta(days=n) for n in range(days - 1, -1, -1)]
    return [(s, s + timedelta(days=1), s.strftime("%d %b")) for s in starts]


def _in(when: datetime, start: datetime, end: datetime) -> bool:
    return start <= when < end


def _version(run: dict) -> str:
    stamp = run.get("stamp") or {}
    if run.get("released_as"):
        return run["released_as"]
    if stamp.get("agent_version"):
        return f"{stamp['agent_version']} dev"
    return (stamp.get("fingerprint") or stamp.get("commit") or "unknown")[:7]


# 1. Agent quality across versions (test runs)


def quality(database, start: datetime, end: datetime) -> dict:
    store = SQLiteEvaluationResults(database)
    runs = [
        run
        for run in store.runs(500)
        if _in(datetime.fromisoformat(run["finished_at"]), start, end)
    ]
    runs.sort(key=lambda run: run["finished_at"])
    releases.mark_released(database, runs)
    trend = [
        {
            "when": datetime.fromisoformat(run["finished_at"]),
            "version": _version(run),
            "passed": run["passed_every_try"],
            "stories": run["stories_total"],
            "usd": float(run["total_usd"] or 0),
        }
        for run in runs
    ]
    # The latest, largest run of each version stands for it (a full-set run over a re-play).
    chosen: dict[str, dict] = {}
    for run in runs:
        version = _version(run)
        best = chosen.get(version)
        if best is None or run["stories_total"] >= best["stories_total"]:
            chosen[version] = run
    versions = list(chosen)[-MAX_VERSIONS:]
    detail = {version: store.run(chosen[version]["run_id"]) for version in versions}
    stories = sorted({s["story"] for run in detail.values() for s in run["stories"]})
    cells = {
        (s["story"], version): bool(s["pass_all"])
        for version, run in detail.items()
        for s in run["stories"]
    }
    reasons: dict[str, Counter] = {}
    asked: dict[str, list[int]] = defaultdict(list)
    for version, run in detail.items():
        found: Counter = Counter()
        for story in run["stories"]:
            for check in story["failed_checks"]:
                found[CHECK_NAMES.get(check, check.replace("_", " "))] += 1
        reasons[version] = found
    latest = detail[versions[-1]] if versions else None
    if latest:
        for story in latest["stories"]:
            for one in story["tries_detail"]:
                for person, n in (one.get("summary") or {}).get("questions_to", {}).items():
                    asked[person].append(n)
    return {
        "runs": len(runs),
        "trend": trend,
        "versions": versions,
        "pass_rate": [
            {
                "version": version,
                "passed": chosen[version]["passed_every_try"],
                "stories": chosen[version]["stories_total"],
                "usd_per_story": float(chosen[version]["total_usd"] or 0)
                / max(chosen[version]["stories_total"], 1),
            }
            for version in versions
        ],
        "stories": stories,
        "cells": cells,
        "reasons": reasons,
        "latest_version": versions[-1] if versions else None,
        "questions": {
            person: round(sum(ns) / len(ns), 1) for person, ns in sorted(asked.items()) if ns
        },
    }


# 2. Case outcomes (coordination cases)

ENDINGS = (
    ("Closed by the agent alone", "green"),
    ("Closed with a person", "primary"),
    ("Reported, waiting for the manager", "accent"),
    ("Watching an agreed step", "amber"),
    ("Open, investigating", "muted"),
    ("Needs you", "needs"),
)
CLOSE_TIMES = (
    ("Under 1 h", 1),
    ("1–4 h", 4),
    ("4–24 h", 24),
    ("1–3 days", 72),
    ("Over 3 days", None),
)
MESSAGE_COUNTS = (("1", 1), ("2", 2), ("3", 3), ("4–5", 5), ("6–9", 9), ("10+", None))


def _band(value: float, bands) -> str:
    for label, limit in bands:
        if limit is None or value <= limit:
            return label
    return bands[-1][0]


def outcomes(database, start: datetime, end: datetime, days: int) -> dict:
    slots = buckets(end, days)
    opened = Counter()
    closed = Counter()
    endings: Counter = Counter()
    close_hours: Counter = Counter()
    messages: Counter = Counter()
    alone = closed_total = 0
    with database.transaction() as db:
        store = SQLiteCoordinationStore(_Snapshot(db))
        for case in insights.cases_in(db, start, end):
            case_id = str(case.case_id)
            for s, e, label in slots:
                if _in(case.opened_at, s, e):
                    opened[label] += 1
                if case.closed_at and _in(case.closed_at, s, e):
                    closed[label] += 1
            reported = db.execute(
                "SELECT 1 FROM coordination_proposals WHERE case_id=? LIMIT 1", (case_id,)
            ).fetchone()
            if case.closed_at:
                needed = _needed_a_person(db, store, case)
                ending = ENDINGS[1][0] if needed else ENDINGS[0][0]
                if _in(case.closed_at, start, end):
                    closed_total += 1
                    alone += not needed
                    hours = (case.closed_at - case.opened_at).total_seconds() / 3600
                    close_hours[_band(hours, CLOSE_TIMES)] += 1
            elif case.flagged_at is not None:
                ending = ENDINGS[5][0]
            elif reported:
                ending = ENDINGS[2][0]
            elif case.delay_watch is not None:
                ending = ENDINGS[3][0]
            else:
                ending = ENDINGS[4][0]
            endings[ending] += 1
            (sent,) = db.execute(
                "SELECT COUNT(*) FROM coordination_message_cases mc JOIN coordination_messages m "
                "ON m.message_id = mc.message_id WHERE mc.case_id=? AND m.direction='outbound'",
                (case_id,),
            ).fetchone()
            if sent:
                messages[_band(sent, MESSAGE_COUNTS)] += 1
    return {
        "cases": sum(endings.values()),
        "closed": closed_total,
        "alone": alone,
        "opened_closed": [(label, opened[label], closed[label]) for _, _, label in slots],
        "endings": [(name, endings[name], tone) for name, tone in ENDINGS],
        "close_hours": [(label, close_hours[label]) for label, _ in CLOSE_TIMES],
        "messages": [(label, messages[label]) for label, _ in MESSAGE_COUNTS],
    }


# 3. Cost and reliability (recorded steps)

PROVIDERS = {"openai": "OpenAI", "azure": "Azure", "anthropic": "Claude (Anthropic)"}
STEP_TIMES = (
    ("Reply to a person", lambda name: name in insights.REPLY_TURNS),
    ("One model call", lambda name: name.startswith("model_call:")),
    ("Coordination decision", lambda name: name.startswith("agent_call:")),
)


def _provider(value: str | None) -> str:
    key = (value or "unknown").split("/")[0].casefold()
    return PROVIDERS.get(key, value or "unknown")


def reliability(span_path, database, start: datetime, end: datetime, days: int) -> dict:
    spans = insights.load_spans(span_path, start, end)
    traces = insights._by_trace(spans)
    slots = buckets(end, days)
    # A merchant message is one order-chat turn; its model calls share its trace.
    turn_traces = {s["trace_id"] for s in spans if s["name"] == "burst_turn"}
    cost_by_slot: dict[str, Decimal] = defaultdict(Decimal)
    total = Decimal(0)
    order_cost = Decimal(0)
    for span in spans:
        cost = insights._cost(span["attributes"].get("wasel.cost_usd"))
        if cost is None:
            continue
        total += cost
        when = datetime.fromtimestamp(span["start_ns"] / 1e9, tz=BEIRUT)
        for s, e, label in slots:
            if _in(when, s, e):
                cost_by_slot[label] += cost
                break
        if span["trace_id"] in turn_traces:
            order_cost += cost
    with database.transaction() as db:
        kinds = {
            str(c.case_id): insights.KINDS.get(str(c.trigger), str(c.trigger))
            for c in insights.cases_in(db, start, end)
        }
    money = insights.money(spans, traces, kinds)
    turns = [s for s in spans if s["name"] == "burst_turn" and s["parent_id"] is None]
    times = []
    for label, wanted in STEP_TIMES:
        values = [insights._ms(s) for s in spans if wanted(s["name"])]
        if values:
            times.append(
                {
                    "step": label,
                    "count": len(values),
                    "typical_s": median(values) / 1000,
                    "p95_s": insights._rank(values, 0.95) / 1000,
                }
            )
    answered: Counter = Counter()
    fallbacks = 0
    for span in spans:
        if span["name"] == "model_try" and span.get("result") == "ok":
            answered[_provider(span["attributes"].get("wasel.provider"))] += 1
        if span["name"] == "model_route" and span["attributes"].get("wasel.fallback_from"):
            fallbacks += 1
    # A model request is one answer asked for, across its retries and fallbacks.
    requests = [
        s
        for s in spans
        if s["name"].startswith("model_request:") or s["name"].startswith("model_call:order_chat")
    ]
    calls = len(requests)
    failed = sum(1 for s in requests if s.get("result") == "failed")
    return {
        "steps": len(spans),
        "total_usd": float(total),
        "cost_by_slot": [(label, float(cost_by_slot[label])) for _, _, label in slots],
        "per_case_kind": money["per_case_kind"],
        "per_order_message": float(order_cost) / len(turns) if turns else None,
        "order_messages": len(turns),
        "times": times,
        "answered": answered.most_common(),
        "fallbacks": fallbacks,
        "calls": calls,
        "failed_calls": failed,
    }


def view(service, *, span: str = "7d", now: datetime | None = None) -> dict:
    label, days = RANGES.get(span, RANGES["7d"])
    end = now or service.clock()
    start = end - timedelta(days=days)
    return {
        "range": span if span in RANGES else "7d",
        "label": label,
        "start": start,
        "end": end,
        "quality": quality(service.database, start, end),
        "outcomes": outcomes(service.database, start, end, days),
        "reliability": reliability(service.settings.span_store, service.database, start, end, days),
    }
