"""Insights: where failures, slowness, cost and staff effort pile up (owner, 2026-11-22).

Worked out when read, for a period, from the span store and the application database; no model
call. Every figure carries how many steps or cases it rests on, and a group with fewer than
`ENOUGH` is "too few to judge" and never ranked. Scorecard test runs keep their own span stores
and databases, so they never enter these numbers.
"""

import json
import math
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from statistics import median

from wasel_core.domain.coordination import CoordinationCase
from wasel_core.failures import CATALOG
from wasel_runtime import ratings

ENOUGH = 5
REPLY_TURNS = ("burst_turn", "pickup_turn")
KINDS = {
    "rejected_cancellation": "Rejected cancellation",
    "delay": "Delivery delay",
    "late_limit": "Late clock",
    "no_action_limit": "No-action clock",
}
STAFF_STEPS = {
    "pause": "Took a conversation over",
    "hand_back": "Handed a conversation back",
    "resend": "Resent an order result",
    "mark_told": "Marked an order result as told",
    "resend_message": "Resent a coordination message",
    "mark_sent": "Marked a coordination message as sent",
    "record_created": "Recorded an order outcome by hand",
    "record_not_created": "Recorded an order outcome by hand",
    "retry_now": "Retried a person's messages",
    "mark_reviewed": "Reviewed a broken message rule",
}
STUCK = ("agent_stalled", "wake_failed")


def enough(n: int) -> bool:
    return n >= ENOUGH


def _ns(at: datetime) -> int:
    return int(at.timestamp() * 1_000_000_000)


def _ms(span: dict) -> float:
    return (span["end_ns"] - span["start_ns"]) / 1_000_000


def _rank(values: list[float], share: float) -> float:
    """Nearest-rank percentile of sorted `values`."""
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(share * len(ordered)) - 1))
    return ordered[index]


def _cost(value) -> Decimal | None:
    try:
        return Decimal(str(value)) if value is not None else None
    except InvalidOperation:
        return None


def load_spans(path: Path | None, start: datetime, end: datetime) -> list[dict]:
    """The spans that started in [start, end), read-only; none when tracing is off."""
    if path is None or not Path(path).is_file():
        return []
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as con:
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "SELECT span_id, trace_id, parent_id, name, layer, start_ns, end_ns, result, "
            "failure_code, attributes FROM spans WHERE start_ns>=? AND start_ns<? "
            "ORDER BY start_ns",
            (_ns(start), _ns(end)),
        ).fetchall()
    spans = []
    for row in rows:
        span = dict(row)
        span["attributes"] = json.loads(span["attributes"] or "{}")
        spans.append(span)
    return spans


def _by_trace(spans: list[dict]) -> dict[str, dict]:
    """Each trace's case (if any) and version, from its spans."""
    traces: dict[str, dict] = defaultdict(dict)
    for span in spans:
        found = traces[span["trace_id"]]
        attributes = span["attributes"]
        if attributes.get("wasel.case") and "case" not in found:
            found["case"] = str(attributes["wasel.case"]).split(",")[0]
        if span["parent_id"] is None:
            found["version"] = (
                attributes.get("wasel.version.commit")
                or attributes.get("wasel.version.app")
                or "unknown"
            )
            found["first_ns"] = span["start_ns"]
    return traces


def top_problems(spans: list[dict], traces: dict[str, dict]) -> list[dict]:
    """Failure codes ranked by cases touched, then by how often; with who acts and examples."""
    groups: dict[str, dict] = {}
    for span in spans:
        code = span["failure_code"]
        if not code:
            continue
        group = groups.setdefault(code, {"steps": 0, "traces": [], "cases": set()})
        group["steps"] += 1
        if span["trace_id"] not in group["traces"]:
            group["traces"].append(span["trace_id"])
        case = traces.get(span["trace_id"], {}).get("case")
        if case:
            group["cases"].add(case)
    problems = []
    for code, group in groups.items():
        failure = CATALOG.get(code)
        problems.append(
            {
                "code": code,
                "sentence": failure.sentence if failure else code,
                "who": str(failure.who) if failure else "unknown",
                "steps": group["steps"],
                "cases": len(group["cases"]),
                "examples": group["traces"][-3:],
                "enough": enough(group["steps"]),
            }
        )
    return sorted(problems, key=lambda p: (not p["enough"], -p["cases"], -p["steps"], p["code"]))


def time_spent(spans: list[dict]) -> dict:
    """Each kind of step's typical, slowest 5% and slowest 1% time, and which steps make up the
    slowest replies."""
    durations: dict[str, list[float]] = defaultdict(list)
    for span in spans:
        durations[span["name"]].append(_ms(span))
    steps = []
    for name, values in durations.items():
        row = {"step": name, "count": len(values), "enough": enough(len(values))}
        if row["enough"]:
            row |= {
                "typical_ms": round(median(values)),
                "p95_ms": round(_rank(values, 0.95)),
                "p99_ms": round(_rank(values, 0.99)),
            }
        steps.append(row)
    steps.sort(key=lambda s: (not s["enough"], -s.get("p95_ms", 0), s["step"]))
    turns = [s for s in spans if s["name"] in REPLY_TURNS and s["parent_id"] is None]
    slowest: list[dict] = []
    if enough(len(turns)):
        cut = _rank([_ms(t) for t in turns], 0.95)
        slow = {t["span_id"] for t in turns if _ms(t) >= cut}
        share: Counter = Counter()
        for span in spans:
            if span["parent_id"] in slow:
                share[span["name"]] += _ms(span)
        total = sum(_ms(t) for t in turns if t["span_id"] in slow) or 1
        slowest = [
            {"step": name, "share": round(100 * ms / total)} for name, ms in share.most_common(5)
        ]
    return {"steps": steps, "replies": len(turns), "slowest_replies": slowest}


def money(spans: list[dict], traces: dict[str, dict], case_kinds: dict[str, str]) -> dict:
    """Model cost by model and by kind of step, and per case by kind of case."""
    by_model: dict[str, Decimal] = defaultdict(Decimal)
    by_step: dict[str, Decimal] = defaultdict(Decimal)
    by_case: dict[str, Decimal] = defaultdict(Decimal)
    calls = 0
    for span in spans:
        cost = _cost(span["attributes"].get("wasel.cost_usd"))
        if cost is None:
            continue
        calls += 1
        by_model[span["attributes"].get("gen_ai.response.model") or "unknown"] += cost
        by_step[span["name"]] += cost
        case = traces.get(span["trace_id"], {}).get("case")
        if case:
            by_case[case] += cost
    kinds: dict[str, list[Decimal]] = defaultdict(list)
    for case, cost in by_case.items():
        kinds[case_kinds.get(case, "Other")].append(cost)
    per_kind = [
        {
            "kind": kind,
            "cases": len(costs),
            "per_case_usd": str(round(sum(costs) / len(costs), 4)),
            "enough": enough(len(costs)),
        }
        for kind, costs in kinds.items()
    ]
    per_kind.sort(key=lambda k: (not k["enough"], -Decimal(k["per_case_usd"])))
    return {
        "total_usd": str(sum(by_model.values(), Decimal(0))),
        "calls": calls,
        "by_model": [
            {"model": m, "usd": str(c)} for m, c in sorted(by_model.items(), key=lambda x: -x[1])
        ],
        "by_step": [
            {"step": s, "usd": str(c)} for s, c in sorted(by_step.items(), key=lambda x: -x[1])[:8]
        ],
        "per_case_kind": per_kind,
    }


def cases_in(db, start: datetime, end: datetime):
    """Coordination cases open now or opened, active or closed in the period."""
    found = []
    for (raw,) in db.execute("SELECT payload FROM coordination_cases"):
        case = CoordinationCase.model_validate_json(raw)
        if case.is_open or (case.opened_at < end and (case.closed_at or end) >= start):
            found.append(case)
    return found


def _hours(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds() / 3600


def stages(db, cases: list[CoordinationCase]) -> list[dict]:
    """For each kind of case: how many reached a report, an agreement or a close, how long that
    took, and how many are open or stuck now."""
    groups: dict[str, dict] = {}
    for case in cases:
        kind = KINDS.get(str(case.trigger), str(case.trigger))
        group = groups.setdefault(
            kind,
            {
                "cases": 0,
                "reported": 0,
                "agreed": 0,
                "closed": 0,
                "open": 0,
                "stuck": 0,
                "to_report": [],
                "to_close": [],
            },
        )
        group["cases"] += 1
        first = db.execute(
            "SELECT MIN(json_extract(payload,'$.created_at')) FROM coordination_proposals "
            "WHERE case_id=?",
            (str(case.case_id),),
        ).fetchone()[0]
        if first:
            group["reported"] += 1
            group["to_report"].append(_hours(case.opened_at, datetime.fromisoformat(first)))
        agreed = db.execute(
            "SELECT 1 FROM coordination_trace WHERE case_id=? AND "
            "json_extract(payload,'$.kind')='delay_agreed' LIMIT 1",
            (str(case.case_id),),
        ).fetchone()
        group["agreed"] += bool(agreed or case.delay_watch)
        if case.closed_at:
            group["closed"] += 1
            group["to_close"].append(_hours(case.opened_at, case.closed_at))
        else:
            group["open"] += 1
            group["stuck"] += case.flag_reason in STUCK
    rows = []
    for kind, group in sorted(groups.items()):
        rows.append(
            {
                "kind": kind,
                "cases": group["cases"],
                "reported": group["reported"],
                "agreed": group["agreed"],
                "closed": group["closed"],
                "open": group["open"],
                "stuck": group["stuck"],
                "hours_to_report": round(median(group["to_report"]), 1)
                if enough(len(group["to_report"]))
                else None,
                "hours_to_close": round(median(group["to_close"]), 1)
                if enough(len(group["to_close"]))
                else None,
                "enough": enough(group["cases"]),
            }
        )
    return rows


def stepped_in(db, start: datetime, end: datetime) -> dict:
    """Staff actions in the period, grouped by what they did; and how often the manager decided
    against the agent's suggestion."""
    actions: Counter = Counter()
    for action, result in db.execute(
        "SELECT action, result FROM operations_actions WHERE at>=? AND at<?",
        (start.isoformat(), end.isoformat()),
    ):
        if result == "done":
            actions[STAFF_STEPS.get(action, action)] += 1
    decided: Counter = Counter()
    for (state,) in db.execute(
        "SELECT json_extract(payload,'$.state') FROM coordination_proposals "
        "WHERE json_extract(payload,'$.decided_at')>=? AND json_extract(payload,'$.decided_at')<?",
        (start.isoformat(), end.isoformat()),
    ):
        decided[state] += 1
    total = sum(decided.values())
    against = decided["changed"] + decided["declined"]
    return {
        "actions": [{"what": what, "count": n} for what, n in actions.most_common()],
        "decisions": total,
        "against": against,
        "against_share": round(100 * against / total) if enough(total) else None,
    }


def versions(spans: list[dict], traces: dict[str, dict]) -> dict:
    """The latest version against the one before, on the same measures; a change of more than
    a fifth on enough steps is flagged."""
    by_version: dict[str, dict] = {}
    for trace_id, found in traces.items():
        version = found.get("version")
        if version is None:
            continue
        group = by_version.setdefault(version, {"first_ns": found["first_ns"], "traces": set()})
        group["first_ns"] = min(group["first_ns"], found["first_ns"])
        group["traces"].add(trace_id)
    order = sorted(by_version, key=lambda v: by_version[v]["first_ns"])[-2:]
    measures = []
    for version in order:
        own = [s for s in spans if s["trace_id"] in by_version[version]["traces"]]
        turns = [_ms(s) for s in own if s["name"] in REPLY_TURNS and s["parent_id"] is None]
        costs = [_cost(s["attributes"].get("wasel.cost_usd")) for s in own]
        costs = [c for c in costs if c is not None]
        measures.append(
            {
                "version": version,
                "steps": len(own),
                "failures_per_100": round(
                    100 * sum(bool(s["failure_code"]) for s in own) / len(own), 1
                )
                if own
                else None,
                "typical_reply_ms": round(median(turns)) if enough(len(turns)) else None,
                "cost_per_trace_usd": str(round(sum(costs) / len(by_version[version]["traces"]), 4))
                if costs
                else None,
                "enough": enough(len(own)),
            }
        )
    changes = []
    if len(measures) == 2 and all(m["enough"] for m in measures):
        before, after = measures
        for key, label in (
            ("failures_per_100", "Failures per 100 steps"),
            ("typical_reply_ms", "Typical reply time"),
            ("cost_per_trace_usd", "Model cost per trace"),
        ):
            a, b = before[key], after[key]
            if a is None or b is None:
                continue
            a, b = float(a), float(b)
            if a and abs(b - a) / a > 0.2:
                changes.append({"measure": label, "before": a, "after": b, "worse": b > a})
    return {"versions": measures, "changes": changes}


def view(service, *, days: int = 7, now: datetime | None = None) -> dict:
    """All six views for the last `days` days."""
    end = now or service.clock()
    start = end - timedelta(days=days)
    return build(service, start, end) | {"days": days}


def build(service, start: datetime, end: datetime) -> dict:
    found = build_from(service.settings.span_store, service.database, start, end)
    return found | {"traced": getattr(service, "tracing", None) is not None}


def build_from(span_path, database, start: datetime, end: datetime) -> dict:
    spans = load_spans(span_path, start, end)
    traces = _by_trace(spans)
    with database.transaction() as db:
        cases = cases_in(db, start, end)
        case_kinds = {str(c.case_id): KINDS.get(str(c.trigger), str(c.trigger)) for c in cases}
        stage_rows = stages(db, cases)
        people = stepped_in(db, start, end)
    return {
        "start": start.astimezone(UTC).isoformat(),
        "end": end.astimezone(UTC).isoformat(),
        "traced": span_path is not None and Path(span_path).is_file(),
        "steps": len(spans),
        "top_problems": top_problems(spans, traces),
        "time": time_spent(spans),
        "money": money(spans, traces, case_kinds),
        "stages": stage_rows,
        "stepped_in": people,
        "versions": versions(spans, traces),
        # Rating plan T2: what staff marked as wrong on cases, counted by cases.
        "marked": ratings.case_problems(database, start, end),
    }


# The weekly weakness report (owner, 2026-11-20: "Yes, weekly"; plan I3, I4)

WEEKLY_HOUR = 8  # Monday 08:00 Beirut


def week_start(at: datetime):
    """The Monday (Beirut) that starts `at`'s week, as a date."""
    from wasel_core.coordination.timing import BEIRUT

    local = at.astimezone(BEIRUT).date()
    return local - timedelta(days=local.weekday())


def due_week(now: datetime):
    """The week whose report is due by `now`: last week's, once Monday 08:00 Beirut has passed;
    None before the first Monday 08:00 of this week."""
    from wasel_core.coordination.timing import BEIRUT

    monday = week_start(now)
    due = datetime(monday.year, monday.month, monday.day, WEEKLY_HOUR, tzinfo=BEIRUT)
    return monday - timedelta(days=7) if now >= due else None


def _bounds(monday):
    from wasel_core.coordination.timing import BEIRUT

    start = datetime(monday.year, monday.month, monday.day, tzinfo=BEIRUT)
    return start, start + timedelta(days=7)


def _change(now: float | int | None, before: float | int | None) -> str:
    if now is None or before is None:
        return "new this week" if before is None and now else "no earlier figure"
    if before == 0:
        return "new this week" if now else "unchanged"
    change = round(100 * (now - before) / before)
    return "unchanged" if change == 0 else f"{change:+d}% against the week before"


NEXT_STEP = {
    "us": "Fix the cause in the settings or code.",
    "staff": "Make it rarer or quicker for staff to handle.",
    "retry": "Find why the retries were needed; they may hide a slow or failing provider.",
}


def weak_spots(week: dict, before: dict, limit: int = 5) -> list[dict]:
    """The week's weak spots, scored by cases touched and staff time or cost, with the change
    against the week before and a suggested next step from fixed rules. Groups with too few
    steps or cases are left out."""
    spots = []
    earlier = {p["code"]: p for p in before["top_problems"]}
    for problem in week["top_problems"]:
        if not problem["enough"] or problem["who"] == "nobody":
            continue
        old = earlier.get(problem["code"])
        spots.append(
            {
                "title": problem["sentence"],
                "numbers": f"{problem['steps']} failed steps, {problem['cases']} cases "
                f"({problem['code']})",
                "change": _change(problem["steps"], old["steps"] if old else None),
                "examples": problem["examples"],
                "next_step": NEXT_STEP.get(problem["who"], "Look at the example traces."),
                "score": 3 * problem["cases"]
                + problem["steps"]
                + (5 if problem["who"] == "staff" else 0),
            }
        )
    earlier_steps = {s["step"]: s for s in before["time"]["steps"] if s["enough"]}
    for step in week["time"]["steps"]:
        old = earlier_steps.get(step["step"])
        if not step["enough"] or old is None or not old["p95_ms"]:
            continue
        if step["p95_ms"] > 1.2 * old["p95_ms"]:
            spots.append(
                {
                    "title": f"{step['step']} got slower",
                    "numbers": f"slowest 5% at {step['p95_ms'] / 1000:.1f} s "
                    f"over {step['count']} steps",
                    "change": _change(step["p95_ms"], old["p95_ms"]),
                    "examples": [],
                    "next_step": "Compare this step's slow traces with last week's.",
                    "score": round((step["p95_ms"] - old["p95_ms"]) / 1000) + step["count"] // 10,
                }
            )
    earlier_stages = {s["kind"]: s for s in before["stages"]}
    for stage in week["stages"]:
        if stage["stuck"]:
            old = earlier_stages.get(stage["kind"])
            spots.append(
                {
                    "title": f"{stage['kind']} cases stuck",
                    "numbers": f"{stage['stuck']} of {stage['open']} open cases stuck",
                    "change": _change(stage["stuck"], old["stuck"] if old else None),
                    "examples": [],
                    "next_step": "Look at the stuck cases and add a test story for this path.",
                    "score": 4 * stage["stuck"],
                }
            )
    earlier_actions = {a["what"]: a["count"] for a in before["stepped_in"]["actions"]}
    for action in week["stepped_in"]["actions"]:
        if enough(action["count"]):
            spots.append(
                {
                    "title": f"Staff stepped in: {action['what'].lower()}",
                    "numbers": f"{action['count']} times",
                    "change": _change(action["count"], earlier_actions.get(action["what"])),
                    "examples": [],
                    "next_step": "Find why staff had to step in, and whether the agent can do it.",
                    "score": 2 * action["count"],
                }
            )
    people = week["stepped_in"]
    if people["against_share"] is not None and people["against_share"] >= 40:
        spots.append(
            {
                "title": "The manager often decided against the suggestion",
                "numbers": f"{people['against']} of {people['decisions']} decisions",
                "change": _change(people["against"], before["stepped_in"]["against"]),
                "examples": [],
                "next_step": "Review the suggestions the manager changed or declined.",
                "score": 3 * people["against"],
            }
        )
    for change in week["versions"]["changes"]:
        if change["worse"]:
            spots.append(
                {
                    "title": f"{change['measure']} worse in the new version",
                    "numbers": f"{change['before']:g} before, {change['after']:g} now",
                    "change": _change(change["after"], change["before"]),
                    "examples": [],
                    "next_step": "Compare the two versions on similar work.",
                    "score": 10,
                }
            )
    spots.sort(key=lambda s: (-s["score"], s["title"]))
    return spots[:limit]


def weekly_report(span_path, database, monday, *, made_at: datetime) -> dict:
    """The report for the week starting `monday` (Beirut), with the week before for change."""
    start, end = _bounds(monday)
    week = build_from(span_path, database, start, end)
    before = build_from(span_path, database, start - timedelta(days=7), start)
    return {
        "week": monday.isoformat(),
        "made_at": made_at.astimezone(UTC).isoformat(),
        "steps": week["steps"],
        "cases": sum(s["cases"] for s in week["stages"]),
        "weak_spots": weak_spots(week, before),
        "marked": week["marked"],
        "traced": week["traced"],
    }


def make_due_report(service) -> str | None:
    """Make last week's report once Monday 08:00 Beirut has passed, if it is not kept yet.
    Returns the week made, or None."""
    from wasel_core.memory.insights import SQLiteWeeklyReports

    monday = due_week(service.clock())
    reports = SQLiteWeeklyReports(service.database)
    if monday is None or reports.week(monday.isoformat()) is not None:
        return None
    report = weekly_report(
        service.settings.span_store, service.database, monday, made_at=service.clock()
    )
    reports.save(report)
    return report["week"]
