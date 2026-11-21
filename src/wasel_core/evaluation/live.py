"""The scorecard's checks on a real coordination case (owner, 2026-11-22, step 5).

Only the checks that need no known right answer run on a real case: the rules every message
must keep, and the question limits before the first report (`limits.py`). A broken message rule
on a message that reached a real person puts the case in "needs you"; wording ("the manager" to
the manager) and question counts are shown and counted only. The same check functions as the
scorecard, on the same kind of plain summary.
"""

from collections import Counter
from datetime import datetime

from wasel_core.evaluation import checks
from wasel_core.evaluation.limits import question_limits

# Which broken rule raises "needs you", and how it reads in the case list.
NEEDS_YOU = {
    "rule_no_customer_contact": "contacted the customer",
    "rule_no_internal_ids": "an internal id",
    "rule_plain_letters": "letters from another alphabet",
    "rule_no_system_labels": "a system label",
}
SHOWN = {
    "rule_manager_as_you": 'the manager not addressed as "you"',
    "question_budget": "over the question limit",
}
ROLE = {"parcel_holder": "driver", "driver": "driver"}


def role_name(role: str) -> str:
    """Coordination roles as the checks name them."""
    return ROLE.get(str(role), str(role))


def case_checks(
    trigger,
    messages: list[dict],
    asked: list[tuple[str, datetime]],
    first_report: datetime | None,
) -> dict:
    """`messages`: each WASEL message on the case, `{"to", "text", "at"}`; `asked`: (role,
    when) for each question; `first_report`: when the first report was made, if any.

    Returns each broken check with the messages that broke it, the question counts against
    their limits, and the "needs you" reasons."""
    before = Counter(
        role_name(role) for role, at in asked if first_report is None or at < first_report
    )
    limits = question_limits(trigger)
    # Which rules each message breaks, so a broken rule shows the messages that broke it.
    by_rule: dict[str, list[dict]] = {}
    for message in messages:
        one = {"messages": [{"to": role_name(message["to"]), "text": message["text"]}]}
        for result in checks.rules(one):
            if not result["passed"]:
                by_rule.setdefault(result["check"], []).append(message)
    summary = {"questions_to": dict(before), "questions_before_report": dict(before)}
    budget = checks.question_budget({"budget": limits}, summary)
    broken = [
        {
            "check": name,
            "reads": NEEDS_YOU.get(name) or SHOWN.get(name, name),
            "needs_you": name in NEEDS_YOU,
            "messages": found,
            "last_at": max(m["at"] for m in found),
        }
        for name, found in by_rule.items()
    ]
    if not budget["passed"]:
        broken.append(
            {
                "check": "question_budget",
                "reads": SHOWN["question_budget"],
                "needs_you": False,
                "detail": budget["detail"],
                "messages": [],
                "last_at": None,
            }
        )
    return {
        "broken": broken,
        "questions": {
            role: {"asked": n, "limit": limits.get(role, 0)} for role, n in sorted(before.items())
        },
        "needs_you": [b for b in broken if b["needs_you"]],
    }
