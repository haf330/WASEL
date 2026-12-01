"""The graders' results page (owner, 2026-11-25, AV7): `docs/agent-results.md`, written from the
saved scorecard runs of the agent version in production. No model call."""

from collections import Counter
from pathlib import Path

from wasel_core.memory.evaluation import SQLiteEvaluationResults
from wasel_runtime import agent_versions, releases
from wasel_runtime.evaluation.runner import load_stories

ENDINGS = {
    "report": "reports to the branch manager",
    "watch_then_close": "watches an agreed step, then closes on the company's update",
    "report_after_watch": "watches an agreed step, then reports when it is missed",
    "decision_then_close": "reports, then closes on the manager's decision",
    "report_after_decision": "reports, then reports again when the decided step fails",
    "hand_to_staff": "hands the case to staff when the manager will not decide or it cannot move",
}


def _passes(tries: list[dict]) -> bool:
    return 2 * sum(bool(one["passed"]) for one in tries) > len(tries)


def page(here) -> str:
    found = releases.production(here.database)
    if found is None:
        raise SystemExit("Nothing is released yet: release a version first.")
    tries, _ = releases.tries_in(here.database, found["fingerprint"])
    runs = SQLiteEvaluationResults(here.database).runs_of(found["fingerprint"])
    stories = {s["story"]: s for s in load_stories("all") if s.get("approved")}
    number = found.get("agent_version") or "unnumbered"
    label = (
        f"{number} {agent_versions.stage(number)}".strip() if found.get("agent_version") else number
    )
    played = [name for name in stories if tries.get(name)]
    passing = [name for name in played if _passes(tries[name])]
    all_tries = [one for name in played for one in tries[name]]
    cost = sum(float(run.get("total_usd") or 0) for run in runs)
    kinds = Counter(stories[name]["expected"]["ending"] for name in stories)
    lines = [
        "# Coordination agent: test results",
        "",
        "Written by `python -m wasel_runtime.agent results` from the saved test runs of the",
        "agent version in production. Every story is invented and played against the simulated",
        "company; none is a real case.",
        "",
        f"- **Agent version:** {label}, released {str(found['released_at'])[:10]}"
        + (f": {found['note']}" if found.get("note") else ""),
        f"- **Code:** commit `{found.get('commit')}`, version fingerprint `{found['fingerprint']}`",
        f"- **Stories passing:** {len(passing)} of {len(stories)} owner-approved stories "
        "(a story passes when more than half of its tries pass)",
        f"- **Tries passing:** {sum(bool(o['passed']) for o in all_tries)} of {len(all_tries)}",
        f"- **Runs:** {len(runs)}, total model cost USD {cost:.2f}",
        "",
        "## How a story is played and judged",
        "",
        "Each story is one late, stuck or refused delivery. Model-played people (the driver, the",
        "merchant, branch staff, the branch manager) answer only from their private sheet. Code",
        "checks the ending, who was asked first, who must not be contacted, the question budget",
        "per person, words that must or must not reach the manager, and message rules (no",
        "internal ids, no other alphabet, no system labels). Endings in this set: "
        + ", ".join(f"{ENDINGS.get(k, k)} ({n})" for k, n in sorted(kinds.items()))
        + ".",
        "",
        "## Each story",
        "",
        "| Story | Expected ending | Tries passed | Passes | Failed checks |",
        "| --- | --- | --- | --- | --- |",
    ]
    for name, story in stories.items():
        mine = tries.get(name, [])
        failed = sorted(
            {c["check"] for one in mine for c in one.get("checks", []) if not c.get("passed")}
        )
        lines.append(
            f"| {name} | {ENDINGS.get(story['expected']['ending'], story['expected']['ending'])} "
            f"| {sum(bool(o['passed']) for o in mine)} of {len(mine)} "
            f"| {'yes' if mine and _passes(mine) else ('not played' if not mine else 'no')} "
            f"| {', '.join(failed)} |"
        )
    history = agent_versions.releases()
    if history:
        lines += ["", "## Agent versions", "", "| Version | Date | What changed |"]
        lines += ["| --- | --- | --- |"]
        for row in reversed(history):
            lines.append(
                f"| {row['version']} {agent_versions.stage(row['version'])} "
                f"| {str(row['date'] or '')[:10]} | {row['note'] or ''} |"
            )
    return "\n".join(lines) + "\n"


def write(here, output: Path) -> int:
    text = page(here)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8")
    print(f"Wrote {output}")
    return 0
