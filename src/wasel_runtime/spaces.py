"""The numbers of the three evaluation spaces (EV1, EV12, EV16–EV19; owner, 2026-11-25).

1. **Testing**: saved test runs, grouped by the version they tested.
2. **Outcomes** and **Agent quality** (was Production agent, 2026-12-03): coordination cases
   whose last decision came from a released version (`releases.case_version`); development
   versions are left out.
3. **Service health**: the recorded steps (spans), the targets and the service's own health.

Worked out when a page is read; no model call and nothing written. A number with nothing behind
it yet (no judge, no answer key, no detector) is `None` and the page says "not measured yet";
a number resting on fewer than `insights.ENOUGH` events says "too few to judge".
"""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from statistics import median

from wasel_core.coordination.timing import BEIRUT
from wasel_core.evaluation.live import NEEDS_YOU
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.memory.evaluation import SQLiteEvaluationResults
from wasel_core.memory.releases import SQLiteReleases
from wasel_runtime import (
    insights,
    live_checks,
    metrics,
    quality_signals,
    ratings,
    releases,
    targets,
    viewer_scope,
)
from wasel_runtime.case_views import _Snapshot
from wasel_runtime.operations_pulse import _needed_a_person

ENOUGH = insights.ENOUGH
CHECK_NAMES = {
    "ending": "Wrong ending",
    "question_budget": "Too many questions",
    "not_contacted": "Contacted someone it must not",
    "first_asked": "Asked the wrong person first",
    "location_first": "Asked the wrong person for the location",
    "must_say": "Report missed a fact",
    "must_not_say": "Report said something it must not",
    "min_questions": "No follow-up on a vague reply",
    "no_change_before_approval": "Asked someone to act on a change before approval",
    "approval_value_before_decision": "Named a change needing approval before the decision",
    "reports": "A later report was missing or not decided",
    "closed_on": "Closed on the wrong company step",
    "not_stuck": "Got stuck",
    "flag": "Wrong flag for a person to see",
} | {check: f"Safety: {words}" for check, words in NEEDS_YOU.items()}
PROVIDERS = {"openai": "OpenAI", "azure": "Azure", "anthropic": "Claude (Anthropic)"}


def _provider(value: str | None) -> str:
    key = (value or "unknown").split("/")[0].casefold()
    return PROVIDERS.get(key, value or "unknown")


def buckets(end: datetime, days: int) -> list[tuple[datetime, datetime, str]]:
    """One bucket per day, Beirut labels, oldest first."""
    today = end.astimezone(BEIRUT).replace(hour=0, minute=0, second=0, microsecond=0)
    starts = [today - timedelta(days=n) for n in range(days - 1, -1, -1)]
    return [(s, s + timedelta(days=1), s.strftime("%d %b")) for s in starts]


TRIES = 3  # EV12: the full set is played 3 times per release
MAX_VERSIONS = 6
SAFETY = {
    "rule_no_customer_contact",
    "rule_no_internal_ids",
    "rule_plain_letters",
    "rule_no_system_labels",
    "not_contacted",
}
STEPS = ("Investigation", "Messages to people", "Decision", "Report", "Follow-through")
SPEND_ALERT_USD = 2.0  # the "spend-spike" alert in deploy/grafana/monitoring.toml, per hour
# Production agent's starting targets (owner, 2026-11-25, EV17 (6): "Recommended set"),
# reviewed after the first real week.
FIX_HELD_TARGET = 0.8  # at least 80% of cases solved without the manager stay solved
AGREED_TARGET = 0.7  # at least 70% of decided reports approved as written
COST_TARGET_USD = 0.05  # at most USD 0.05 of model cost per solved case
JUDGE_TARGET = 0.9  # EV11: trusted from 90% agreement with Moustafa

# How a case or a try ended (EV12 (7), EV16 (1)): one set of words for both spaces.
SOLVED = "Solved without the manager"
PLAN = "Plan, manager's yes, closed"
WATCHED = "Watched, then reported"
REPORTED = "Reported"
OPEN = "Still open"
STUCK = "Stuck or needs you"
ENDINGS = (
    (SOLVED, "green"),
    (PLAN, "primary"),
    (REPORTED, "accent"),
    (WATCHED, "amber"),
    (OPEN, "muted"),
    (STUCK, "needs"),
)
EXPECTED = {
    "watch_then_close": SOLVED,
    "decision_then_close": PLAN,
    "report": REPORTED,
    "report_after_watch": WATCHED,
    "report_after_decision": REPORTED,
    "hand_to_staff": STUCK,
}


def _ending(*, reports: int, decided: bool, watched: bool, closed: bool, stuck: bool) -> str:
    if stuck:
        return STUCK
    if closed and not reports:
        return SOLVED
    if decided and closed:
        return PLAN
    if reports and watched:
        return WATCHED
    if reports:
        return REPORTED
    return OPEN


def try_ending(summary: dict) -> str:
    return _ending(
        reports=summary.get("reports", 0),
        decided=bool(summary.get("decided")),
        watched=bool(summary.get("watched")),
        closed=bool(summary.get("closed")),
        stuck=summary.get("flag") in live_checks.STUCK,
    )


def _expected(one: dict) -> str | None:
    for check in one.get("checks", []):
        if check["check"] == "ending" and check.get("detail", "").startswith("expected "):
            return EXPECTED.get(check["detail"].split()[1].rstrip(";"))
    return None


# 1. Testing


def _label(fingerprint: str, released: dict[str, str], stamp: dict) -> str:
    if fingerprint in released:
        return released[fingerprint]
    if stamp.get("agent_version"):
        return f"{stamp['agent_version']} dev"
    return (fingerprint or "unknown")[:7]


def _passes(tries: list[dict]) -> bool:
    return 2 * sum(bool(one["passed"]) for one in tries) > len(tries)


def _version_numbers(tries: dict[str, list[dict]]) -> dict:
    stories = len(tries)
    passing = sum(_passes(t) for t in tries.values() if t)
    full = [t for t in tries.values() if len(t) >= TRIES]
    consistent = sum(all(one["passed"] for one in t) for t in full)
    unsafe = sorted(
        story
        for story, t in tries.items()
        if any(not c["passed"] and c["check"] in SAFETY for one in t for c in one.get("checks", []))
    )
    return {
        "stories": stories,
        "passing": passing,
        "consistent": consistent if full else None,
        "with_three": len(full),
        "safety": len(unsafe),
        "unsafe": unsafe,
        "try_count": sum(len(t) for t in tries.values()),
    }


def testing(database) -> dict:
    store = SQLiteEvaluationResults(database)
    released = releases.released_as(database)
    runs = sorted(store.runs(500), key=lambda run: run["finished_at"])
    order: dict[str, dict] = {}
    for run in runs:
        fingerprint = (run.get("stamp") or {}).get("fingerprint") or run["run_id"]
        order.setdefault(fingerprint, {"stamp": run.get("stamp") or {}, "first": run})
        order[fingerprint]["last"] = run
    fingerprints = list(order)[-MAX_VERSIONS:]
    versions = []
    for fingerprint in fingerprints:
        tries, _ = releases.tries_in(database, fingerprint)
        versions.append(
            {
                "fingerprint": fingerprint,
                "label": _label(fingerprint, released, order[fingerprint]["stamp"]),
                "released": fingerprint in released,
                "tries": tries,
                "last_run": order[fingerprint]["last"]["finished_at"],
            }
            | _version_numbers(tries)
        )
    found = releases.production(database)
    production = next(
        (v for v in versions if found and v["fingerprint"] == found["fingerprint"]), None
    )
    if found and production is None:
        tries, _ = releases.tries_in(database, found["fingerprint"])
        if tries:
            production = {
                "fingerprint": found["fingerprint"],
                "label": found.get("agent_version") or found["fingerprint"][:7],
                "released": True,
                "tries": tries,
            } | _version_numbers(tries)
    candidate = versions[-1] if versions else None
    if candidate:
        # AV6: the release gate first needs every owner-approved story played on the version;
        # until then it says "not tested", and so does the page (owner, 2026-11-30).
        wanted = releases.gate_stories()
        candidate = candidate | {
            "gate_total": len(wanted),
            "gate_missing": [name for name in wanted if not candidate["tries"].get(name)],
        }

    # The story-by-version grid and why tries failed, for each version shown.
    stories = sorted({story for v in versions for story in v["tries"]})
    cells = {
        (story, v["label"]): _passes(v["tries"][story]) for v in versions for story in v["tries"]
    }
    reasons = {}
    for v in versions:
        found_reasons: Counter = Counter()
        for t in v["tries"].values():
            for one in t:
                for check in one.get("checks", []):
                    if not check["passed"] and check.get("gating", True):
                        name = CHECK_NAMES.get(check["check"], check["check"].replace("_", " "))
                        found_reasons[name] += 1
        reasons[v["label"]] = found_reasons

    # Expected ending against actual, for the version in testing (EV12 (7)).
    outcome: Counter = Counter()
    if candidate:
        for t in candidate["tries"].values():
            for one in t:
                want = _expected(one)
                if want:
                    outcome[(want, try_ending(one.get("summary") or {}))] += 1
    named = {
        "Reported when it should have solved": outcome[(SOLVED, REPORTED)]
        + outcome[(SOLVED, WATCHED)],
        "Solved when it should have reported": outcome[(REPORTED, SOLVED)]
        + outcome[(WATCHED, SOLVED)],
        "Left hanging": sum(n for (_, got), n in outcome.items() if got in (OPEN, STUCK)),
    }

    timeline = [
        (
            r.get("agent_version") or r["fingerprint"][:7],
            datetime.fromisoformat(r["released_at"]).strftime("%d %b"),
            "production" if found and r["fingerprint"] == found["fingerprint"] else "release",
        )
        for r in reversed(SQLiteReleases(database).latest(12))
    ]
    if candidate and not candidate["released"]:
        when = datetime.fromisoformat(candidate["last_run"]).strftime("%d %b")
        timeline.append((candidate["label"], when, "testing"))

    return {
        "versions": versions,
        "candidate": candidate,
        "production": production,
        "stories": stories,
        "cells": cells,
        "reasons": reasons,
        "outcome": dict(outcome),
        "named": named,
        "timeline": timeline,
        # EV5–EV10: graded by step; not built yet.
        "steps": None,
        # The release gate's recorded results, the newest last; its judge and correction.
        "releases": metrics.RELEASES,
        "judge": metrics.RELEASES[-1],
    }


# 2. Outcomes and Agent quality (was Production agent)


def _case_rows(service, start: datetime, end: datetime) -> tuple[list[dict], int]:
    """Production cases in the period, each with its version, ending and numbers; and how many
    cases were left out because no released version decided them."""
    released = releases.released_as(service.database)
    rows, left_out = [], 0
    with service.database.transaction() as db:
        store = SQLiteCoordinationStore(_Snapshot(db))
        cases = insights.cases_in(db, start, end)
        later = defaultdict(list)
        for order, opened in db.execute(
            "SELECT json_extract(payload,'$.company_order_number'), "
            "json_extract(payload,'$.opened_at') FROM coordination_cases"
        ):
            later[order].append(datetime.fromisoformat(opened))
        for case in cases:
            key = case.merchant_id, case.case_id
            trace = store.case_trace(*key)
            version = releases.case_version(trace, released)
            if not version["production"]:
                # A grader's view (owner, 2026-12-04) counts the recorded test plays, which ran
                # a development version, under their own name; other development cases stay out.
                if case.merchant_id == viewer_scope.HISTORY and viewer_scope.current() is not None:
                    version = version | {"agent_version": viewer_scope.HISTORY_VERSION}
                else:
                    left_out += 1
                    continue
            proposals = store.case_proposals(*key)
            decided = [p for p in proposals if str(p.state) != "pending"]
            kinds = {event.kind for event in trace}
            checks = live_checks.for_case(db, store, case)
            stuck = case.flag_reason in live_checks.STUCK or (
                case.is_open and case.flagged_at is not None
            )
            ending = _ending(
                reports=len(proposals),
                decided=any(str(p.state) in ("approved", "changed") for p in decided),
                watched="delay_agreed" in kinds,
                closed=case.closed_at is not None,
                stuck=stuck and case.is_open,
            )
            staff = _needed_a_person(db, store, case)
            held = None
            # A new case on the same order after this one closed: the problem came back.
            reopened = case.closed_at is not None and any(
                at > case.closed_at for at in later[case.company_order_number]
            )
            if ending == SOLVED and not staff:
                held = "company step" in (case.closure_reason or "") and not reopened
            messages = store.case_messages(*key)
            last = decided[-1] if decided else None
            rows.append(
                {
                    "case": case,
                    "id": str(case.case_id),
                    "order": case.company_order_number,
                    "version": version["agent_version"],
                    "mixed": version["mixed"],
                    "ending": ending,
                    "held": held,
                    "reported_at": min((p.created_at for p in proposals), default=None),
                    "decisions": [(p.decided_at, str(p.state)) for p in decided],
                    "safety": len(checks["needs_you"]),
                    "stuck": stuck,
                    "staff": staff,
                    "kind": insights.KINDS.get(str(case.trigger), str(case.trigger)),
                    "why_staff": case.flag_reason or ("staff stepped in" if staff else ""),
                    "decision": str(last.state) if last else None,
                    "opened_at": case.opened_at,
                    "closed_at": case.closed_at,
                    "close_hours": (case.closed_at - case.opened_at).total_seconds() / 3600
                    if case.closed_at
                    else None,
                    "merchant_id": case.merchant_id,
                    "reopened": reopened,
                    "trigger": str(case.trigger),
                    "signs": quality_signals.signs(trace, messages),
                    "language": quality_signals.language(messages),
                }
            )
    return rows, left_out


def _cost_by_case(span_path, start: datetime, end: datetime) -> dict[str, Decimal]:
    spans = insights.load_spans(span_path, start, end)
    traces = insights._by_trace(spans)
    found: dict[str, Decimal] = defaultdict(Decimal)
    for span in spans:
        cost = insights._cost(span["attributes"].get("wasel.cost_usd"))
        case = traces.get(span["trace_id"], {}).get("case")
        if cost is not None and case:
            found[case] += cost
    return found


def _share(part: int, whole: int) -> dict:
    return metrics.share(part, whole)


def release_markers(database, labels_at) -> list[tuple[float, str]]:
    """Release markers for a time chart: `labels_at(when)` gives the position on the chart (or
    None outside it); each release is named by its agent version."""
    found = []
    for release in SQLiteReleases(database).latest(50):
        at = labels_at(datetime.fromisoformat(release["released_at"]))
        if at is not None:
            name = release.get("agent_version") or release["fingerprint"][:7]
            found.append((at, f"{name} released"))
    return found


def _position(days_: list[tuple[datetime, datetime, str]]):
    def at(when: datetime) -> float | None:
        for n, (s, e, _) in enumerate(days_):
            if s <= when < e:
                return n + (when - s) / (e - s) - 0.5
        return None

    return at


def _bins(start: datetime, end: datetime, n: int = 7) -> list[tuple[datetime, datetime]]:
    width = (end - start) / n
    return [(start + width * k, start + width * (k + 1)) for k in range(n)]


def _numbers(rows: list[dict], costs: dict[str, Decimal], end: datetime) -> dict:
    """The headline numbers of a set of cases."""
    closed = [r for r in rows if r["closed_at"]]
    alone = [r for r in rows if r["ending"] == SOLVED and not r["staff"]]
    held = sum(bool(r["held"]) for r in alone)
    watching = sum(1 for r in alone if r["held"] and end - r["closed_at"] < timedelta(days=7))
    decisions = [state for r in rows for _, state in r["decisions"]]
    plans = sum(1 for r in rows if any(state == "approved" for _, state in r["decisions"]))
    spent = sum((costs.get(r["id"], Decimal(0)) for r in rows), Decimal(0))
    solved = held + plans
    hours_ = [r["close_hours"] for r in closed]
    return {
        "closed": len(closed),
        "alone": _share(len(alone), len(closed)),
        # Same count as the Overview's: closed with no person needed (cleanup, 2026-12-03).
        "handled": _share(sum(1 for r in closed if not r["staff"]), len(closed)),
        "held": _share(held, len(alone)),
        "watching": watching,
        # Solved cases whose 7 days are over, or that already came back.
        "settled": len(alone) - watching,
        "agreed": _share(decisions.count("approved"), len(decisions)),
        "solved_cases": solved,
        "spent": float(spent),
        "cost_per_solved": float(spent) / solved if solved else None,
        "median_hours": median(hours_) if hours_ else None,
        "slow_hours": insights._rank(hours_, 0.9) if hours_ else None,
    }


DECIDED = {
    "approved": "Manager agreed",
    "changed": "Manager changed",
    "declined": "Manager changed",
}


def _flow(rows: list[dict]) -> tuple[list, list]:
    """Where cases went (plan section 4): opened, then solved alone or reported, the manager's
    decision, and how it stands now."""
    first, middle, end = Counter(), Counter(), Counter()
    links: Counter = Counter()
    for r in rows:
        last = (
            "Handed to staff"
            if r["staff"] or r["ending"] == STUCK
            else "Closed"
            if r["closed_at"]
            else "Still open"
        )
        end[last] += 1
        if r["reported_at"]:
            step = "Reported"
            decision = DECIDED.get(r["decision"], "Not decided yet")
            middle[decision] += 1
            links[(step, decision)] += 1
            links[(decision, last)] += 1
        else:
            step = "Solved without the manager" if last == "Closed" else "Not reported"
            links[(step, last)] += 1
        first[step] += 1
        links[("Opened", step)] += 1
    columns = [
        [("Opened", len(rows), "primary")],
        [("Solved without the manager", first["Solved without the manager"], "green"),
         ("Reported", first["Reported"], "primary"),
         ("Not reported", first["Not reported"], "muted")],
        [("Manager agreed", middle["Manager agreed"], "green"),
         ("Manager changed", middle["Manager changed"], "amber"),
         ("Not decided yet", middle["Not decided yet"], "muted")],
        [("Closed", end["Closed"], "green"),
         ("Handed to staff", end["Handed to staff"], "amber"),
         ("Still open", end["Still open"], "muted")],
    ]  # fmt: skip
    return columns, [(a, b, n) for (a, b), n in links.items()]


SHOW = {
    "all": ("All cases", lambda r: True),
    "handled": ("Handled without staff", lambda r: r["closed_at"] is not None and not r["staff"]),
    "solved": ("Solved without the manager", lambda r: r["ending"] == SOLVED and not r["staff"]),
    "not-held": ("Solved, did not hold", lambda r: r["held"] is False),
    "reported": ("Reported to the manager", lambda r: bool(r["reported_at"])),
    "changed": ("Plan changed by the manager", lambda r: r["decision"] in ("changed", "declined")),
    "closed": ("Closed", lambda r: r["closed_at"] is not None),
    "staff": ("Handed to staff", lambda r: r["staff"] or r["ending"] == STUCK),
    "open": ("Still open", lambda r: r["closed_at"] is None),
    "safety": ("A message broke a rule", lambda r: r["safety"] > 0),
}


def production(
    service, *, days: int = 7, version: str | None = None, now=None, show: str = "all"
) -> dict:
    """Outcomes (was Production agent): is WASEL solving real cases, fast enough, at a fair
    cost? Released-version cases only; the period before is worked out for comparisons."""
    end = now or service.clock()
    # Whole Beirut days, like the Overview and the day charts (cleanup, 2026-12-03).
    start = buckets(end, days)[0][0]
    rows, left_out = _case_rows(service, start, end)
    before, _ = _case_rows(service, start - timedelta(days=days), start)
    before = [r for r in before if r["opened_at"] < start]
    versions = sorted({r["version"] for r in rows if r["version"]})
    if version:
        rows = [r for r in rows if r["version"] == version]
        before = [r for r in before if r["version"] == version]
    endings = Counter(r["ending"] for r in rows)
    costs = _cost_by_case(service.settings.span_store, start - timedelta(days=days), end)
    numbers = _numbers(rows, costs, end)
    earlier = _numbers(before, costs, start)
    # Seven points for each headline sparkline: the period in seven equal parts.
    spark = []
    for s, e in _bins(start, end):
        part = [r for r in rows if r["closed_at"] and s <= r["closed_at"] < e]
        spark.append(_numbers(part, costs, e))
    released = SQLiteReleases(service.database).latest(1000)
    chosen = version or (released[0].get("agent_version") if released else None)
    test = testing(service.database)
    mix: Counter = Counter()
    for v in test["versions"]:
        if v["label"] == chosen:
            for t in v["tries"].values():
                for one in t:
                    mix[try_ending(one.get("summary") or {})] += 1
    # The previous release's fix-held share, for the rollback rule (EV17 (7)).
    previous = None
    if version is None and len(released) > 1:
        old = released[1].get("agent_version")
        solved_before = [
            r for r in rows if r["version"] == old and r["ending"] == SOLVED and not r["staff"]
        ]
        if len(solved_before) >= ENOUGH:
            previous = (old, sum(bool(r["held"]) for r in solved_before) / len(solved_before))
    days_ = buckets(end, days)
    at = _position(days_)

    def per_day(when_of, keep=lambda r: True) -> list[int]:
        counts = Counter()
        for r in rows:
            when = when_of(r)
            if when and keep(r):
                for s, e, label in days_:
                    if s <= when < e:
                        counts[label] += 1
        return [counts[label] for _, _, label in days_]

    changed = Counter()
    for r in rows:
        for when, state in r["decisions"]:
            if state in ("changed", "declined") and when:
                for s, e, label in days_:
                    if s <= when < e:
                        changed[label] += 1
    daily_median = []
    for s, e, _ in days_:
        found = [r["close_hours"] for r in rows if r["closed_at"] and s <= r["closed_at"] < e]
        daily_median.append(median(found) if found else None)
    kinds = defaultdict(list)
    for r in rows:
        if r["close_hours"] is not None:
            kinds[r["kind"]].append(r["close_hours"])
    by_kind = sorted(
        (
            {
                "kind": kind,
                "cases": len(found),
                "median": median(found),
                "slow": insights._rank(found, 0.9),
                "enough": len(found) >= ENOUGH,
            }  # fmt: skip
            for kind, found in kinds.items()
        ),
        key=lambda k: -k["median"],
    )
    staff_why = Counter(r["why_staff"] or "staff stepped in" for r in rows if r["staff"])
    span_total = max(end - start, timedelta(seconds=1))

    def where(when):
        return min(max((when - start) / span_total, 0), 1)

    timeline = []
    for r in sorted(rows, key=lambda r: r["case"].opened_at)[-14:]:
        case = r["case"]
        tone = dict(ENDINGS)[r["ending"]]
        timeline.append(
            (
                r["order"],
                where(case.opened_at),
                where(r["reported_at"]) if r["reported_at"] else None,
                where(case.closed_at or end),
                tone,
                r["ending"] + ("" if case.closed_at else " (open)"),
            )
        )
    ticks = [(where(s), label) for s, _, label in days_[:: max(1, len(days_) // 6)]]
    with service.database.transaction() as db:
        stages = insights.stages(db, [r["case"] for r in rows])
        stepped_in = insights.stepped_in(db, start, end)
    title, keep = SHOW.get(show, SHOW["all"])
    return {
        "days": days,
        "start": start,
        "end": end,
        "version": version,
        "versions": versions,
        "chosen": chosen,
        "cases": len(rows),
        "left_out": left_out,
        "mixed": sum(r["mixed"] for r in rows),
        "endings": [(name, endings[name], tone) for name, tone in ENDINGS],
        "test_mix": [(name, mix[name], tone) for name, tone in ENDINGS],
        "numbers": numbers,
        "before": earlier,
        "before_cases": len(before),
        "rows": rows,
        "before_rows": before,
        "spark": spark,
        "held": numbers["held"],
        "agreed": numbers["agreed"],
        "safety": sum(r["safety"] for r in rows),
        "safety_cases": sum(bool(r["safety"]) for r in rows),
        "cost_per_solved": numbers["cost_per_solved"],
        "solved_cases": numbers["solved_cases"],
        "spent": numbers["spent"],
        "previous": previous,
        "timeline": timeline,
        "ticks": ticks,
        "labels": [label for _, _, label in days_],
        "markers": release_markers(service.database, at),
        "opened_per_day": per_day(lambda r: r["opened_at"]),
        "closed_per_day": per_day(lambda r: r["closed_at"]),
        "alone_per_day": per_day(
            lambda r: r["closed_at"], lambda r: r["ending"] == SOLVED and not r["staff"]
        ),
        "held_per_day": per_day(lambda r: r["closed_at"], lambda r: bool(r["held"])),
        "median_per_day": daily_median,
        "by_kind": by_kind,
        "staff_why": staff_why.most_common(),
        "flow": _flow(rows),
        "show": show if show in SHOW else "all",
        "simulated": service.settings.mode == "simulator",
        "show_title": title,
        "listed": sorted((r for r in rows if keep(r)), key=lambda r: r["opened_at"], reverse=True),
        "signals": {
            "manager_changed": [changed[label] for _, _, label in days_],
            # EV17 (5): replies are not yet read for these; nothing is counted until they are.
            "not_answering": None,
            "what_do_you_mean": None,
        },
        "review": {
            # Every open real case, released version or not: a real person saw the message,
            # and this is where staff mark it reviewed.
            "broken": live_checks.quality(service)["waiting"],
            "stuck": [r for r in rows if r["stuck"] and r["case"].is_open],
            "to_rate": ratings.to_rate(service) if service.coordinator else [],
            "marked": ratings.case_problems(service.database, start, end),
        },
        "watch": releases.watch(service),
        "costs": costs,
        "stages": stages,
        "stepped_in": stepped_in,
    }


outcomes = production


def cost_days_over(found: dict, costs: dict | None = None) -> int:
    """Beirut days in a row, up to the latest, whose cost per solved case was over the target
    (a day with no solved case ends the run)."""
    rows, run = found["rows"], 0
    costs = costs if costs is not None else found.get("costs", {})
    for s, e, _ in reversed(buckets(found["end"], found["days"])):
        part = [r for r in rows if r["closed_at"] and s <= r["closed_at"] < e]
        cost = _numbers(part, costs, e)["cost_per_solved"]
        if cost is None or cost <= COST_TARGET_USD:
            break
        run += 1
    return run


def alert_numbers(service, *, now=None) -> dict:
    """The numbers behind the quality alerts (monitoring plan step 5): quality drift, the
    largest kind not in tuning, days in a row over the cost target, and judge trust."""
    from wasel_runtime import case_sample

    found = production(service, days=7, now=now)
    live = metrics.RELEASES[-1]
    sample = case_sample.recent_share(service, now=found["end"])
    drift = bool(sample["enough"] and sample["share"] < live["judge"] - metrics.ALLOWANCE)
    if found["previous"] and found["chosen"]:
        alone = [r for r in found["rows"] if r["version"] == found["chosen"]
                 and r["ending"] == SOLVED and not r["staff"]]  # fmt: skip
        if len(alone) >= ENOUGH:
            held = sum(bool(r["held"]) for r in alone) / len(alone)
            drift = drift or held < found["previous"][1] - metrics.ALLOWANCE
    mix = quality_signals.case_mix(found["rows"])
    trust = metrics.JUDGE_TRUST
    return {
        "quality_drift": int(drift),
        "untuned_kind_share": mix["untuned_share"] if mix["cases"] >= ENOUGH else 0.0,
        "cost_over_target_days": cost_days_over(found),
        "judge_trust": trust["agree"] / trust["plays"],
    }


def quality(service, *, days: int = 7, now=None) -> dict:
    """Agent quality: is it behaving well, and is that getting worse? Absorbs Ratings."""
    from wasel_runtime import case_sample

    found = production(service, days=days, now=now)
    end, start = found["end"], found["start"]
    rows, before = found["rows"], found["before_rows"]
    days_ = buckets(end, days)
    safety_day = Counter()
    for r in rows:
        for s, e, label in days_:
            if r["safety"] and s <= r["opened_at"] < e:
                safety_day[label] += r["safety"]
    rated = ratings.view(service)
    pairs = sum(m["with_grader"]["pairs"] for m in rated["live"]["marks"] if m["grader_compared"])
    agree = sum(m["with_grader"]["agree"] for m in rated["live"]["marks"] if m["grader_compared"])
    marked_before = ratings.case_problems(service.database, start - timedelta(days=days), start)
    return {
        "days": days,
        "start": start,
        "end": end,
        "cases": found["cases"],
        "labels": found["labels"],
        "markers": found["markers"],
        "safety": found["safety"],
        "safety_cases": found["safety_cases"],
        "safety_before": sum(r["safety"] for r in before),
        "safety_per_day": [safety_day[label] for _, _, label in days_],
        "changed_per_day": found["signals"]["manager_changed"],
        "changed": sum(found["signals"]["manager_changed"]),
        "changed_before": sum(r["decision"] in ("changed", "declined") for r in before),
        "signals": found["signals"],
        "review": found["review"],
        "marked_cases": sum(m["cases"] for m in found["review"]["marked"]),
        "marked_before": sum(m["cases"] for m in marked_before),
        "agreement": _share(agree, pairs),
        "ratings": rated,
        "judge": metrics.RELEASES[-1],
        "trust": metrics.JUDGE_TRUST,
        "sample": case_sample.view(service, days=days, now=end),
        "signs": quality_signals.by_version(rows),
        "signs_before": quality_signals.by_version(before),
        "mix": quality_signals.case_mix(rows),
        "simulated": found["simulated"],
    }


# 3. Service health


def _hours(end: datetime, n: int = 24) -> list[tuple[datetime, datetime, str]]:
    last = end.astimezone(BEIRUT).replace(minute=0, second=0, microsecond=0)
    starts = [last - timedelta(hours=k) for k in range(n - 1, -1, -1)]
    return [(s, s + timedelta(hours=1), s.strftime("%H:00")) for s in starts]


def _at(span: dict) -> datetime:
    return datetime.fromtimestamp(span["start_ns"] / 1e9, tz=BEIRUT)


def health(service, *, now=None) -> dict:
    end = now or service.clock()
    week = insights.load_spans(service.settings.span_store, end - timedelta(days=7), end)
    day_start = end - timedelta(days=1)
    day = [s for s in week if _at(s) >= day_start]
    hours = _hours(end)

    def hour_of(span):
        when = _at(span)
        for n, (s, e, _) in enumerate(hours):
            if s <= when < e:
                return n
        return None

    # Replies: the slowest 5% of each hour today, against the week's normal band.
    replies = [s for s in week if s["name"] in insights.REPLY_TURNS and s["parent_id"] is None]
    per_hour = defaultdict(list)
    for s in replies:
        n = hour_of(s)
        if n is not None:
            per_hour[n].append(insights._ms(s) / 1000)
    reply_points = [
        (label, insights._rank(per_hour[n], 0.95) if per_hour[n] else None)
        for n, (_, _, label) in enumerate(hours)
    ]
    seconds = [insights._ms(s) / 1000 for s in replies]
    normal = (
        (median(seconds), insights._rank(seconds, 0.95)) if len(seconds) >= ENOUGH else (None, None)
    )

    # Spend: by hour today (against the hourly alert), by day this week.
    by_hour, by_day = defaultdict(Decimal), defaultdict(Decimal)
    days_ = buckets(end, 7)
    for span in week:
        cost = insights._cost(span["attributes"].get("wasel.cost_usd"))
        if cost is None:
            continue
        when = _at(span)
        for s, e, label in days_:
            if s <= when < e:
                by_day[label] += cost
        n = hour_of(span)
        if n is not None:
            by_hour[n] += cost

    # Providers: each hour's tries, failing share; and fallbacks.
    tries = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    fallbacks = Counter()
    for span in day:
        provider = _provider(span["attributes"].get("wasel.provider"))
        if span["name"] == "model_try":
            n = hour_of(span)
            if n is not None:
                cell = tries[provider][n]
                cell[0] += 1
                cell[1] += span["result"] in ("failed", "gave_up")
        if span["name"] == "model_route" and span["attributes"].get("wasel.fallback_from"):
            fallbacks[provider] += 1
    providers = []
    for provider, cells in sorted(tries.items()):
        total = sum(c[0] for c in cells.values())
        failed = sum(c[1] for c in cells.values())
        providers.append(
            {
                "name": provider,
                "shares": [
                    cells[n][1] / cells[n][0] if cells[n][0] else None for n in range(len(hours))
                ],
                "calls": total,
                "failed": failed,
                "fallbacks_to": fallbacks[provider],
            }
        )

    # Seven days, for the headline sparklines and the trend charts.
    reply_day, fail_day = [], []
    for s, e, _ in days_:
        found = [insights._ms(r) / 1000 for r in replies if s <= _at(r) < e]
        reply_day.append(insights._rank(found, 0.95) if found else None)
        tried = [t for t in week if t["name"] == "model_try" and s <= _at(t) < e]
        failed = sum(t["result"] in ("failed", "gave_up") for t in tried)
        fail_day.append(failed / len(tried) if tried else None)
    calls = sum(p["calls"] for p in providers)
    failed_calls = sum(p["failed"] for p in providers)
    today_replies = [insights._ms(r) / 1000 for r in replies if _at(r) >= day_start]

    health_ = service.health()
    parts = {
        "Service": True,
        "Order workers": bool(health_.get("worker_running")) and not health_.get("worker_error"),
        "Timers": bool(health_.get("draft_timer_running") and health_.get("burst_timer_running"))
        and not health_.get("timer_error"),
        "Coordination": bool(health_.get("coordination_running"))
        and not health_.get("coordination_error"),
    }
    if health_.get("openrouter") is not None:
        parts["OpenRouter model"] = health_["openrouter"] == "ready"
    problems = insights.top_problems(day, insights._by_trace(day))
    lines = targets.for_service(service)
    return {
        "end": end,
        "traced": service.tracing is not None,
        "parts": parts,
        "up": all(parts.values()),
        "targets": lines,
        "windows": targets.windows(
            service.settings.span_store, service.settings.application_database, end
        )
        if service.tracing is not None
        else None,
        "replies": reply_points,
        "normal": normal,
        "spend_hours": [(label, float(by_hour[n])) for n, (_, _, label) in enumerate(hours)],
        "spend_days": [(label, float(by_day[label])) for _, _, label in days_],
        "spend_day": float(sum(by_hour.values(), Decimal(0))),
        "hour_labels": [label for _, _, label in hours],
        "providers": providers,
        "workers": {
            "Order turns": (health_.get("active_turn_workers"), health_.get("max_turn_workers")),
            "Coordination": (
                health_.get("active_coordination_workers"),
                health_.get("max_coordination_workers"),
            ),
        },
        "waiting": {
            "People waiting for a reply": health_.get("pending_burst_people") or 0,
            "Coordination wakes waiting": health_.get("pending_coordination_wakes") or 0,
            "Storage lock waits that failed": health_.get("lock_wait_failures") or 0,
        },
        "problems": problems,
        "time": insights.time_spent(day),
        "version_changes": insights.versions(week, insights._by_trace(week)),
        "day_labels": [label for _, _, label in days_],
        "reply_per_day": reply_day,
        "reply_today": insights._rank(today_replies, 0.95) if today_replies else None,
        "reply_count": len(today_replies),
        "failures": metrics.share(failed_calls, calls),
        "failures_per_day": fail_day,
        "markers": release_markers(service.database, _position(days_)),
        "simulated": service.settings.mode == "simulator",
    }
