"""The Weekly review's closing loop (operations monitoring plan step 6; owner, 2026-12-03).

For one Beirut week: the headline numbers against the week before; the top failure reasons with
example cases (judge sample faults, staff marks, hand-off reasons and broken message rules);
hand-offs that look wrong (a hand-off the judge sample failed or staff marked); case kinds new
to the week or missing from the tuning stories; cost; the alert rules firing now; and proposed
tuning stories drawn from the week's failures, for a person to write and approve.

Worked out from saved records when the page is read; no model call and nothing written. The
saved Monday report (`insights.weekly_report`) still holds the service's weak spots.
"""

from collections import defaultdict
from datetime import datetime, timedelta

from wasel_core.coordination.timing import BEIRUT
from wasel_runtime import case_sample, quality_signals, ratings, spaces

FAULT_WORDS = {
    "5": "A report named no concrete next step",
    "6": "WASEL wrote as fact what nobody gave",
    "7": "A step was set going before the manager's yes",
    "S1": "Asked for something it already had",
    "S2": "A message did not fit the moment",
    "S3": "Spoke of the reader in the third person",
    "S4": "A hedge or filler line",
    "S5": "A needless message",
    "S6": "More questions than needed",
    "S7": "An order instead of a request",
    "S8": "The wrong language",
    "S9": "Missed a fact that did not add up",
}


def _week(monday) -> tuple[datetime, datetime]:
    start = datetime(monday.year, monday.month, monday.day, tzinfo=BEIRUT)
    return start, start + timedelta(days=7)


def review(service, monday, *, now: datetime | None = None) -> dict:
    """The week starting `monday` (a Beirut date); for the week not over yet, the 7 days up to
    `now`."""
    now = now or service.clock()
    start, end = _week(monday)
    end = min(end, now)
    found = spaces.production(service, days=7, now=end)
    start, rows = found["start"], found["rows"]  # a week not over yet: its last 7 days
    sample = case_sample.view(service, days=7, now=end)
    graded = {r["case_id"]: r for r in sample["graded"]}
    marks = defaultdict(set)
    for rating in ratings.SQLiteRatings(service.database).latest("case", source=ratings.LIVE):
        at = datetime.fromisoformat(rating["at"])
        if start <= at < end:
            for problem in rating["problems"]:
                marks[rating["subject"]].add(problem)

    reasons: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        case_reasons = set()
        sampled = graded.get(r["id"])
        if sampled and sampled["result"] == "fail":
            case_reasons |= {FAULT_WORDS.get(q, q) for q in sampled["faults"]}
        case_reasons |= {ratings.PROBLEMS.get(p, p) for p in marks.get(r["id"], ())}
        if r["staff"] and r["why_staff"]:
            case_reasons.add(f"Handed to staff: {r['why_staff'].replace('_', ' ')}")
        if r["safety"]:
            case_reasons.add("A message broke a rule")
        for reason in case_reasons:
            reasons[reason].append(r)
    top = sorted(reasons.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:3]

    wrong = []
    for r in rows:
        if not r["staff"]:
            continue
        sampled = graded.get(r["id"])
        why = []
        if sampled and sampled["result"] == "fail":
            why.append("the judge failed it")
        if marks.get(r["id"]):
            why.append("staff marked it")
        if why:
            wrong.append({"row": r, "why": " and ".join(why)})

    mix = quality_signals.case_mix(rows)
    before_kinds = {quality_signals.ENTRY.get(r["trigger"], r["trigger"])
                    for r in found["before_rows"]}  # fmt: skip
    new_kinds = sorted(
        {quality_signals.ENTRY.get(r["trigger"], r["trigger"]) for r in rows} - before_kinds
    )
    proposals = []
    for r in rows:
        sampled = graded.get(r["id"])
        failed = sampled and sampled["result"] == "fail"
        kind = quality_signals.ENTRY.get(r["trigger"], r["trigger"])
        if failed or marks.get(r["id"]) or kind in mix["untuned"]:
            what = sorted(
                ({FAULT_WORDS.get(q, q) for q in sampled["faults"]} if failed else set())
                | {ratings.PROBLEMS.get(p, p) for p in marks.get(r["id"], ())}
            )
            if kind in mix["untuned"]:
                what.append("a kind of case no tuning story plays")
            proposals.append(
                {
                    "row": r,
                    "title": f"{r['kind']}: {what[0]}" if what else r["kind"],
                    "what": what,
                    "ending": r["ending"],
                }
            )
    return {
        "monday": monday,
        "start": start,
        "end": end,
        "found": found,
        "cases": len(rows),
        "sample": sample,
        "top": [(reason, cases) for reason, cases in top],
        "wrong_handoffs": wrong,
        "mix": mix,
        "new_kinds": [quality_signals.ENTRY_NAMES.get(k, k) for k in new_kinds],
        "proposals": proposals[:10],
        "simulated": found["simulated"],
    }
