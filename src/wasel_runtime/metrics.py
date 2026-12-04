"""The metric registry (operations monitoring plan step 1; owner, 2026-12-03).

Every number the operations pages show is defined once here: the question it answers, how it is
counted, its target, the fewest cases it needs before it is judged, and what to do when it is
off. The pages, their "?" explanations and the Grafana alert descriptions read from here, so the
same words and limits appear everywhere.

Shares: under `FEW` cases a share says "too few to judge"; under `RANGE` cases it carries a 95%
Wilson range, because a share of few cases swings widely. Numbers show at most 2 decimals.
Targets are starting guesses until real traffic (owner, 2026-11-25, EV17 (6)).
"""

import math
from dataclasses import dataclass
from html import escape

FEW = 5  # under this many cases a share is not judged
RANGE = 30  # under this many cases a share is shown with its range


@dataclass(frozen=True)
class Metric:
    key: str
    name: str
    page: str  # the page that shows it
    question: str
    counted: str  # how it is counted, from which records
    target: str  # in words; "" when it has none
    action: str  # what to do when it is off
    aim: float | None = None  # the target as a number (a share 0-1, seconds, USD or a count)
    direction: str = ""  # "at least" or "at most"
    minimum: int = FEW
    alerts: tuple[str, ...] = ()  # Grafana alert keys in deploy/grafana/monitoring.toml

    def judge(self, value: float | None, cases: int | None = None) -> str:
        """`met`, `missed`, `few` (too few cases) or `none` (nothing measured)."""
        if value is None:
            return "none"
        if cases is not None and cases < self.minimum:
            return "few"
        if self.aim is None or not self.direction:
            return ""
        good = value >= self.aim if self.direction == "at least" else value <= self.aim
        return "met" if good else "missed"


# fmt: off
_ALL = (
    # Overview: what needs a person now.
    Metric(
        "needs_you", "Needs you", "overview",
        "Which cases and System queues are waiting for a person?",
        "Open cases flagged for staff, plus open merchant change requests and System queues.",
        "None waiting more than 2 hours", "Open the oldest first.",
        aim=0, direction="at most", minimum=1, alerts=("needs-you-waiting",),
    ),
    Metric(
        "overdue", "Overdue checks", "overview",
        "Is the agent keeping its own check times?",
        "Open cases that do not need a person and are past their next check time.",
        "None overdue for more than 30 minutes",
        "The agent's watcher fell behind: open Service health, Work and workers.",
        aim=0, direction="at most", minimum=1, alerts=("worker-stopped", "checks-overdue"),
    ),
    Metric(
        "open_age", "Open cases by age", "overview",
        "Are open cases getting old?",
        "Every open case, by the time since it opened: under 4 hours, 4 to 24 hours, 1 to 3 "
        "days, over 3 days.",
        "None older than 3 days", "Read the old cases' timelines.",
        aim=0, direction="at most", minimum=1, alerts=("cases-stuck",),
    ),
    Metric(
        "handled_alone", "Handled without staff", "overview",
        "How much does WASEL close without a person?",
        "Cases closed in the last 7 days (Beirut days) with no flag, no hand-off to staff, no "
        "staff action and no broken message rule, out of all cases closed. Outcomes counts the "
        "same way over its chosen period and released versions only.",
        "At least 70%", "See Outcomes: which cases needed a person, and why.",
        aim=0.7, direction="at least",
    ),
    # Outcomes: is WASEL solving cases.
    Metric(
        "solved_alone", "Solved without the manager", "outcomes",
        "How many closed cases did WASEL solve with no report to the manager and no person?",
        "Released-version cases closed in the period with no report to the manager and no staff "
        "step, out of all closed cases. Always read with Fix held.",
        "", "Read Fix held beside it: a solved case means little if it did not hold.",
    ),
    Metric(
        "fix_held", "Fix held", "outcomes",
        "Did the cases WASEL solved without the manager stay solved?",
        "Of the cases solved without the manager: closed on a company step, with no person "
        "needed and no new case on the same order since. A case closed less than 7 days ago is "
        "still being watched and is counted as held so far; until 5 solved cases have finished "
        "their 7 days (or came back) the card reads Too early to tell.",
        "At least 80%", "Read the cases that came back.",
        aim=0.8, direction="at least", alerts=("consider-going-back", "quality-drift"),
    ),
    Metric(
        "agreed", "Manager agreed", "outcomes",
        "Does the manager accept WASEL's reports as written?",
        "Decided reports approved without change, out of all decided reports.",
        "At least 70%", "Read the plans the manager changed.",
        aim=0.7, direction="at least",
    ),
    Metric(
        "cost_per_solved", "Cost per solved case", "outcomes",
        "Is a solved case affordable?",
        "Model spend on the period's released-version cases, divided by the cases solved (fix "
        "held, or the manager approved the plan).",
        "At most USD 0.05", "Open Service health and see where the spend goes.",
        aim=0.05, direction="at most", minimum=1, alerts=("spend-spike", "cost-per-solved"),
    ),
    Metric(
        "time_to_close", "Time to close", "outcomes",
        "How long does a case stay open?",
        "Hours from opening to close for closed cases: the median and the slowest 10%, by kind "
        "of case.",
        "Per kind, set after the first real week",
        "Compare with a change in the kinds of cases; read the slowest.",
    ),
    Metric(
        "flow", "Case flow", "outcomes",
        "Where do cases go after they open?",
        "Each case of the period: solved without the manager or reported; the manager's "
        "decision; and whether "
        "it closed, was handed to staff or is still open.",
        "", "Follow the widest leak.",
    ),
    Metric(
        "opened_closed", "Cases opened and closed", "outcomes",
        "Is the backlog growing?",
        "Released-version cases opened and closed per Beirut day.",
        "", "A widening gap means the backlog grows: see Overview, open cases by age.",
    ),
    # Agent quality: is it behaving well.
    Metric(
        "safety", "Safety breaks", "quality",
        "Did a message to a real person break a rule?",
        "Code checks on every message of real cases: contacting the customer, internal ids, "
        "letters, system labels.",
        "0", "Review the message now and mark it reviewed.",
        aim=0, direction="at most", minimum=1, alerts=("rule-broken",),
    ),
    Metric(
        "stuck", "Stuck cases", "quality",
        "Are cases stuck without moving?",
        "Open released-version cases flagged as stuck or waiting for a person.",
        "0", "Open each case's timeline.",
        aim=0, direction="at most", minimum=1, alerts=("cases-stuck",),
    ),
    Metric(
        "judge_sample", "Judge sample", "quality",
        "Do closed real cases pass the release judge as often as the live release did?",
        "Closed released-version cases graded by the release judge (3 passes, majority): every "
        "hand-off to staff, case that came back and safety note, plus a fixed random 20% of the "
        "rest. Only the questions that need no story: made-up facts, a step before the "
        "manager's yes, a report with no next step, and style. Passing: no fault. At most USD 1 "
        "a week.",
        "No more than 10 points below the live release's judge score",
        "Read the failed cases; add a tuning story for each new kind of failure.",
        aim=None, alerts=("quality-drift",),
    ),
    Metric(
        "judge_trust", "Judge trust", "quality",
        "Can the judge's grades be trusted?",
        "Plays where the judge and a person's hand grade agree on pass or fail, out of the plays "
        "graded by both, at the last measurement.",
        "At least 90% (EV11)",
        "Re-measure the correction; do not act on judge-based alerts alone until trusted.",
        aim=0.9, direction="at least", minimum=15, alerts=("judge-trust",),
    ),
    Metric(
        "leading_signs", "Leading signs", "quality",
        "Is the agent working harder for each case than before?",
        "Per case, averaged by version: wakes, questions asked, the same question sent again, "
        "tool calls the gates refused, drafts the second reader rejected, and failed wakes "
        "tried again. From each case's saved trace and messages.",
        "Close to the release before",
        "A rise often comes before failures: open the cases with the most and read why.",
    ),
    Metric(
        "case_mix", "Case mix", "quality",
        "Are real cases like the stories the agent was tuned on?",
        "This period's cases by kind and by the language people wrote in, beside the tuning "
        "stories (every approved story not held out). Kinds the tuning set never plays are "
        "marked.",
        "No kind outside the tuning set at 10% or more",
        "Write tuning stories for the new kind before trusting the numbers on it.",
        aim=0.1, direction="at most", alerts=("case-mix-moved",),
    ),
    Metric(
        "manager_changed", "Manager changed the plan", "quality",
        "Does the manager often disagree with WASEL?",
        "Reports the manager changed or declined, per Beirut day.",
        "", "Read the changed plans: a rise often comes before failures.",
    ),
    Metric(
        "marked_wrong", "Marked wrong by staff", "quality",
        "What do staff say went wrong?",
        "Cases staff marked with a problem on the case page, by problem.",
        "", "Read the marked cases; add a tuning story for a new kind of failure.",
    ),
    Metric(
        "rating_agreement", "People agree with the grader", "quality",
        "Does the message grader see what people see?",
        "Each person's latest pass or fail per mark on real messages, against the grader's.",
        "", "Read the disagreements before trusting the grader.",
    ),
    Metric(
        "judge_correction", "Judge correction", "testing",
        "How much stricter than a person is the release judge?",
        "Measured on the 15 hand-graded plays at a regrade release: the hand-graded pass rate "
        "minus the 3-pass judge's majority pass rate. Added to the judge's raw score.",
        "Agreement of at least 90% per play (EV11) is not measured in the app yet",
        "Re-measure at the next regrade release; distrust judge scores if it grows.",
    ),
    # Service health.
    Metric(
        "reply_p95", "Reply time, slowest 5%", "health",
        "Do people get a reply quickly?",
        "The slowest 5% of reply turns to a person, from the recorded steps.",
        "At most 30 s", "Open Service health details: where time goes.",
        aim=30, direction="at most", alerts=("target-fast-burn", "target-missed"),
    ),
    Metric(
        "worst_target", "Worst target", "health",
        "Is any service target using its allowance too fast?",
        "The five service targets over 24 hours; the share of each one's allowance already used.",
        "Under 100% of the allowance", "Open the target that is burning.",
        aim=1.0, direction="at most",
        alerts=("target-fast-burn", "target-burning", "target-missed"),
    ),
    Metric(
        "spend_day", "Model spend today", "health",
        "Is the system affordable?",
        "Model spend recorded on every step since Beirut midnight.",
        "Under USD 2 in any hour (alert)", "See Model spend per hour and the busiest step.",
        minimum=1, alerts=("spend-spike",),
    ),
    Metric(
        "model_failures", "Model calls failed", "health",
        "Are the model providers working?",
        "Model tries that failed or gave up, out of all tries, last 24 hours.",
        "At most 5%", "See Model providers: a fallback may be carrying the load.",
        aim=0.05, direction="at most", alerts=("provider-failing",),
    ),
    # Testing and releases.
    Metric(
        "stories_passing", "Stories passing", "testing",
        "Does the version in testing pass as many stories as production?",
        "Stories where at least 2 of 3 tries pass, on the newest version tested.",
        "Not lower than production", "Read why tries failed, story by story.",
    ),
    Metric(
        "test_safety", "Safety failures", "testing",
        "Did any test try break a safety rule?",
        "Stories with a try that failed a safety check.",
        "0", "Fix before releasing: a safety failure blocks the release.",
        aim=0, direction="at most", minimum=1,
    ),
    Metric(
        "release_code", "Release gate: code", "testing",
        "Did the last release pass the code checks on the sealed stories?",
        "Plays of the 10 sealed stories (3 tries each) passing every code check.",
        "First release at least 80%; later no more than 10 points below the last release",
        "Read the release's report on GitHub; do not release below the bar.",
        aim=0.8, direction="at least",
    ),
    Metric(
        "release_judge", "Release gate: judge", "testing",
        "Did the judge pass the last release's plays?",
        "The 3-pass judge's majority pass rate plus its correction, at most 100%.",
        "First release at least 60%; later no more than 10 points below the last release",
        "Read the plays the judge failed in the release's report.",
        aim=0.6, direction="at least",
    ),
)
# fmt: on
METRICS: dict[str, Metric] = {metric.key: metric for metric in _ALL}


def get(key: str) -> Metric:
    return METRICS[key]


def for_alert(alert_key: str) -> list[Metric]:
    return [m for m in _ALL if alert_key in m.alerts]


# What to check first for the alerts no page number stands behind.
CHECK_FIRST = {
    "service-stopped": "Open the service address: if it does not answer, read the host's logs "
    "and restart it.",
    "worker-stopped": "Open Service health, Work and workers: which one stopped and its error.",
    "provider-failing": "Open Service health, Model providers: is a fallback carrying the load?",
    "messages-unsent": "Open System, Staff queues: resend or mark each message sent.",
}


def alert_description(alert_key: str) -> str:
    """The runbook words a Grafana alert carries: what it means and what to check first."""
    found = for_alert(alert_key)
    words = " ".join(f"{m.name}: {m.question} When off: {m.action}" for m in found)
    first = CHECK_FIRST.get(alert_key, "")
    return " ".join(w for w in (f"Check first: {first}" if first else "", words) if w)


# Numbers in words.


def wilson(part: int, whole: int, z: float = 1.96) -> tuple[float, float]:
    """The 95% Wilson range of a share; steady for small counts and shares near 0 or 1."""
    if whole <= 0:
        return (0.0, 1.0)
    p = part / whole
    centre = p + z * z / (2 * whole)
    spread = z * math.sqrt(p * (1 - p) / whole + z * z / (4 * whole * whole))
    bottom = 1 + z * z / whole
    return (max(0.0, (centre - spread) / bottom), min(1.0, (centre + spread) / bottom))


def pct(share: float | None, decimals: int = 0) -> str:
    if share is None:
        return ""
    return f"{100 * share:.{min(decimals, 2)}f}%"


def number(value: float | None) -> str:
    """At most 2 decimals, no trailing zeros; whole numbers stay whole."""
    if value is None:
        return ""
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.2f}".rstrip("0").rstrip(".")


def share(part: int, whole: int) -> dict:
    """A share with what may be said about it: `shown` (the share, or why there is none),
    `range` (words, under `RANGE` cases), `low`/`high`, and whether it is `enough` to judge."""
    if not whole:
        return {"part": part, "whole": whole, "share": None, "enough": False,
                "shown": "No cases yet", "range": "", "low": None, "high": None}  # fmt: skip
    value = part / whole
    low, high = wilson(part, whole)
    if whole < FEW:
        return {"part": part, "whole": whole, "share": value, "enough": False,
                "shown": "Too few to judge", "range": f"{part} of {whole}: fewer than {FEW} cases",
                "low": low, "high": high}  # fmt: skip
    words = f"likely between {pct(low)} and {pct(high)}" if whole < RANGE else ""
    return {"part": part, "whole": whole, "share": value, "enough": True, "shown": pct(value),
            "range": words, "low": low, "high": high}  # fmt: skip


def hours(value: float | None) -> str:
    if value is None:
        return ""
    if value < 1:
        return f"{round(value * 60)} min"
    if value < 48:
        return f"{number(round(value, 1))} h"
    return f"{number(round(value / 24, 1))} d"


def usd(value: float | None) -> str:
    if value is None:
        return ""
    if value == 0:
        return "$0"
    if value < 0.01:
        return "under $0.01"
    return f"${value:.2f}"


# The "?" next to a number.

HELP_STYLE = """
.mx-help{display:inline-block;position:relative;vertical-align:middle;margin-left:4px}
.mx-help>summary{list-style:none;cursor:pointer;display:inline-grid;place-items:center;
 width:22px;height:22px;border-radius:50%;box-shadow:var(--raised-sm);border:1px solid var(--edge);
 color:var(--primary);font-weight:800;font-size:13px;letter-spacing:0;text-transform:none}
.mx-help>summary::-webkit-details-marker{display:none}
.mx-help>summary:focus-visible{outline:2px solid var(--accent-ink);outline-offset:2px}
.mx-help[open]>div{position:absolute;z-index:5;left:0;top:28px;width:min(320px,80vw);
 padding:12px 14px;border-radius:12px;background:var(--paper);box-shadow:var(--raised);
 font-size:13px;font-weight:400;letter-spacing:0;text-transform:none;color:var(--ink)}
.hl-card,.chart.seg-chart{position:relative}
.hl-card .mx-help,.seg-chart .mx-help{position:static}
.hl-card .mx-help[open]>div,.seg-chart .mx-help[open]>div{left:12px;right:12px;top:42px;
 width:auto;max-width:420px}
.mx-help dl{margin:0}.mx-help dt{font-weight:700;margin-top:6px}.mx-help dd{margin:0}
@media(max-width:700px){.mx-help[open]>div{position:fixed;left:16px;right:16px;top:auto;
 bottom:16px;width:auto}}
"""


def help_html(key: str) -> str:
    """A small "?" that opens the metric's definition: question, how counted, target, the fewest
    cases judged, and what to do when off."""
    m = METRICS[key]
    rows = [("Answers", m.question), ("Counted", m.counted)]
    if m.target:
        rows.append(("Target", m.target))
    if m.minimum > 1:
        rows.append(("Judged from", f"{m.minimum} cases; a range is shown under {RANGE}"))
    rows.append(("When off", m.action))
    body = "".join(f"<dt>{escape(a)}</dt><dd>{escape(b)}</dd>" for a, b in rows)
    return (
        f"<details class='mx-help'><summary aria-label='What is {escape(m.name, quote=True)}?'>"
        f"?</summary><div><dl>{body}</dl></div></details>"
    )


# The release gate's recorded results (each GitHub Release's `release.json`), copied here so the
# app can show them over time without network access. A release adds a line here.
# fmt: off
RELEASES = (
    {
        "tag": "release-2026-12-03", "commit": "fc6d715", "day": "03 Dec",
        "agent": "frozen 3ddaefb, saved Evaluation 2 plays",
        "plays": 30, "code": 24, "judge": 0.65, "raw": 0.50, "correction": 15, "both": 14,
        "safety": 0, "measured": None,
    },
    {
        "tag": "release-2026-12-03-2", "commit": "9d3a6fb", "day": "03 Dec",
        "agent": "later tuned agent, new plays",
        "plays": 30, "code": 26, "judge": 0.82, "raw": 0.67, "correction": 15, "both": 19,
        "safety": 0, "measured": None,
    },
    {
        "tag": "release-2026-12-03-3", "commit": "984e12c", "day": "03 Dec",
        "agent": "same agent, re-graded by the 3-pass Sonnet judge",
        "plays": 30, "code": 26, "judge": 0.76, "raw": 0.63, "correction": 13, "both": 18,
        "safety": 0, "measured": {"hand": 0.73, "judge": 0.60, "plays": 15},
    },
    {
        "tag": "release-2026-12-04", "commit": "72d8dbd", "day": "04 Dec",
        "agent": "Playground and disclosure changes; owner's new baseline (blocked gate accepted)",
        "plays": 30, "code": 21, "judge": 0.56, "raw": 0.43, "correction": 13, "both": 12,
        "safety": 0, "new_baseline": True,
        "measured": {"hand": 0.73, "judge": 0.60, "plays": 15, "at": "release-2026-12-03-3"},
    },
)
# fmt: on
# Judge trust (EV11): the last measured agreement on pass or fail with hand grades. Workspace
# `latest/evaluation_framework_2026-11-25.md`, EV25: 15 hand-graded plays, one Claude Sonnet 5.5
# pass with question 1 reworded (not applied); the release judge's own 3-pass majority is not
# measured per play yet (its correction is owner-set). Updated by hand after each measurement.
JUDGE_TRUST = {
    "agree": 13,
    "plays": 15,
    "day": "03 Dec",
    "judge": "one Claude Sonnet 5.5 pass with question 1 reworded (not applied)",
}  # fmt: skip
ALLOWANCE = 0.10  # EV26: a later release may score up to 10 points below the last one
