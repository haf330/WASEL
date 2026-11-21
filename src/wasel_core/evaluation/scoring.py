"""One definition of a scorecard story's result, from its tries (owner, 2026-11-21).

Used by the runner when a run ends and when saved runs are read back for the dashboard, so a
number means the same thing in both places. Each try is `{"checks": [...], "summary": {...}}`
as the runner records it: the code checks' results and the plain summary they read.
"""

import statistics
from collections import Counter
from decimal import Decimal

from wasel_core.evaluation import checks


def _share(values) -> float:
    """How many of the values match the most common one."""
    if not values:
        return 0.0
    return Counter(values).most_common(1)[0][1] / len(values)


def story_result(story: str, tries: list[dict]) -> dict:
    """pass^k (every try), pass@k (at least one try), consistency across the tries (same
    ending, same first person asked, same people contacted), and the ranges."""
    summaries = [t["summary"] for t in tries]
    same = {
        "ending": _share([s["phase"] for s in summaries]),
        "first_asked": _share([s["asked"][0] if s["asked"] else None for s in summaries]),
        "contacted": _share([tuple(sorted(s["messages_to"])) for s in summaries]),
    }
    questions = [sum(s["questions_to"].values()) for s in summaries]
    costs = [Decimal(s["agent_usd"]) + Decimal(s["people_usd"]) for s in summaries]
    passed = [checks.passed(t["checks"]) for t in tries]
    return {
        "story": story,
        "tries": len(tries),
        "tries_passed": sum(passed),
        "pass_all": bool(tries) and all(passed),
        "pass_any": any(passed),
        "consistency": round(statistics.mean(same.values()), 2) if tries else 0.0,
        "same": same,
        "questions": [min(questions), max(questions)] if questions else [],
        "usd": [str(min(costs)), str(max(costs))] if costs else [],
        "failed_checks": sorted(
            {c["check"] for t in tries for c in t["checks"] if c["gating"] and not c["passed"]}
        ),
    }


def wording_result(messages: list[dict]) -> dict:
    """Wording marks for a story's graded messages: how many were graded, how many passed all
    four marks, and the fault codes found. Each message is a grader result: `marks` (each with
    `passed` and, when failed, `fault`), `all_passed` and `error`. Informational only."""
    faults: Counter = Counter()
    errors = all_four = 0
    for message in messages:
        if message.get("error") or not message.get("marks"):
            errors += 1
            continue
        all_four += bool(message.get("all_passed"))
        for mark in message["marks"].values():
            if mark.get("fault"):
                faults[mark["fault"]] += 1
    return {
        "messages": len(messages),
        "all_four": all_four,
        "errors": errors,
        "faults": dict(sorted(faults.items())),
    }
