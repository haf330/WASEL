"""Compare designs played on the same stories (course final run, owner 2026-11-30).

Each design's scorecard `results.json` becomes one column: tries passed of tries counted, the 95%
range of that pass rate (Wilson score interval), stories passing every try, tries left out as not
a fair test, the whole cost (failed and not-counted tries included), the cost per successful try,
and the failed checks. Tries of one story are not independent, so the range is a guide, not a
test; a per-story table sits beside it.
"""

import json
import math
from collections import Counter
from decimal import Decimal
from pathlib import Path

Z95 = 1.959964


def wilson(passed: int, counted: int, z: float = Z95) -> tuple[float, float]:
    """The Wilson score interval of `passed` of `counted`, as fractions; (0, 0) for no tries."""
    if counted == 0:
        return 0.0, 0.0
    rate = passed / counted
    centre = rate + z * z / (2 * counted)
    spread = z * math.sqrt(rate * (1 - rate) / counted + z * z / (4 * counted * counted))
    scale = 1 + z * z / counted
    return max(0.0, (centre - spread) / scale), min(1.0, (centre + spread) / scale)


def _tries(result: dict) -> list[dict]:
    """The saved tries (`runner.score` keeps each try's checks and summary)."""
    return result["tries"] if isinstance(result["tries"], list) else []


def _count(result: dict) -> int:
    return len(result["tries"]) if isinstance(result["tries"], list) else result["tries"]


def _cost(result: dict) -> Decimal:
    """Every try's cost, failed and not-counted tries included: the agent plus played people."""
    return sum(
        (
            Decimal(t["summary"]["agent_usd"]) + Decimal(t["summary"]["people_usd"])
            for t in _tries(result)
        ),
        Decimal(0),
    )


def summarise(results: list[dict]) -> dict:
    counted = sum(r.get("tries_counted", _count(r)) for r in results)
    passed = sum(r["tries_passed"] for r in results)
    cost = sum((_cost(r) for r in results), Decimal(0))
    low, high = wilson(passed, counted)
    return {
        "stories": len(results),
        "tries": sum(_count(r) for r in results),
        "counted": counted,
        "passed": passed,
        "rate": passed / counted if counted else 0.0,
        "range": [low, high],
        "stories_every_try": sum(r["pass_all"] for r in results),
        "not_counted": sum(len(r.get("not_counted", ())) for r in results),
        "usd": str(cost),
        "usd_per_success": str((cost / passed).quantize(Decimal("0.0001"))) if passed else None,
        "failed_checks": dict(
            Counter(check for r in results for check in r["failed_checks"]).most_common()
        ),
        "by_story": {
            r["story"]: [r["tries_passed"], r.get("tries_counted", _count(r))] for r in results
        },
    }


def compare(runs: dict[str, list[dict]]) -> dict:
    """`runs` maps a design's label to its results; every design must have played the same
    stories the same number of times, or the comparison is refused."""
    shapes = {
        label: sorted((r["story"], _count(r)) for r in results) for label, results in runs.items()
    }
    if len({json.dumps(s) for s in shapes.values()}) > 1:
        raise ValueError("The designs did not play the same stories the same number of times.")
    return {label: summarise(results) for label, results in runs.items()}


def load(folder: Path) -> list[dict]:
    return json.loads((folder / "results.json").read_text(encoding="utf-8"))


def _each(summary: dict) -> str:
    tries = summary["tries"] // max(summary["stories"], 1)
    return f"{tries} try" if tries == 1 else f"{tries} tries"


def _percent(value: float) -> str:
    return f"{value * 100:.0f}%"


def render(compared: dict, names: dict[str, str] | None = None) -> str:
    """The comparison as Markdown. `names` gives plain names for failed checks."""
    names = names or {}
    labels = list(compared)
    first = compared[labels[0]]
    lines = [
        "# Design comparison",
        "",
        f"{first['stories']} stories, {_each(first)} each. "
        "Pass rate is tries passed of tries counted; the range is a 95% Wilson interval. Tries of "
        "one story are not independent, so read the range as a guide. Cost includes every try.",
        "",
        "| | " + " | ".join(labels) + " |",
        "| --- | " + " | ".join("---" for _ in labels) + " |",
    ]
    rows = [
        ("Tries passed", lambda c: f"{c['passed']} of {c['counted']}"),
        (
            "Pass rate (95% range)",
            lambda c: (
                f"{_percent(c['rate'])} ({_percent(c['range'][0])}–{_percent(c['range'][1])})"
            ),
        ),
        ("Stories passing every try", lambda c: f"{c['stories_every_try']} of {c['stories']}"),
        ("Tries not counted (not a fair test)", lambda c: str(c["not_counted"])),
        ("Cost, all tries (USD)", lambda c: c["usd"]),
        ("Cost per successful try (USD)", lambda c: c["usd_per_success"] or "no success"),
    ]
    for title, cell in rows:
        lines.append(f"| {title} | " + " | ".join(cell(compared[label]) for label in labels) + " |")
    lines += ["", "## Failed checks (stories failing each)", ""]
    checks = sorted({check for c in compared.values() for check in c["failed_checks"]})
    if checks:
        lines += [
            "| Check | " + " | ".join(labels) + " |",
            "| --- | " + " | ".join("---" for _ in labels) + " |",
        ]
        for check in checks:
            lines.append(
                f"| {names.get(check, check)} | "
                + " | ".join(
                    str(compared[label]["failed_checks"].get(check, 0)) for label in labels
                )
                + " |"
            )
    else:
        lines.append("None.")
    lines += [
        "",
        "## By story (tries passed / counted)",
        "",
        "| Story | " + " | ".join(labels) + " |",
        "| --- | " + " | ".join("---" for _ in labels) + " |",
    ]
    for story in sorted(first["by_story"]):
        cells = []
        for label in labels:
            passed, counted = compared[label]["by_story"][story]
            cells.append(f"{passed}/{counted}")
        lines.append(f"| {story} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"
