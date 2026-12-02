"""Rescore a finished run with today's checks and stories, without any model call (owner,
2026-11-30: pass/fail levels; `latest/scorecard_pass_fail_proposal.md` in the workspace).

    python -m wasel_runtime.evaluation.rescore <run folder> [--story-folder <folder>]

Reads the run's `results.json` (each try's saved summary) and writes `rescored_results.json` and
`rescored_report.md` beside it. A try is left out of the pass rate (not counted) when another
model answered, the model provider failed (counted from the try's saved trace when the summary
predates the count), or the owner confirmed it unfair in the run folder's `not_counted.json`:

    {"<story>/try-<n>": "why, in the owner's words"}

The fairness check's `fairness.json`, if present, only proposes: its unfair plays are listed for
the owner to confirm and change nothing by themselves.
"""

import argparse
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

from wasel_runtime.evaluation import runner


def _saved_trace(folder: Path) -> list:
    database = folder / "application.sqlite3"
    if not database.exists():
        return []
    with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as db:
        rows = db.execute("select payload from coordination_trace order by rowid").fetchall()
    events = (json.loads(payload) for (payload,) in rows)
    return [SimpleNamespace(kind=e["kind"], data=e.get("data") or {}) for e in events]


def rescore(folder: Path, story_folder: Path | None = None) -> tuple[list[dict], list[str]]:
    """The run's stories scored again, and the fairness check's proposals not yet confirmed.
    `story_folder` reads the stories from outside the app, such as the fresh held-out set."""
    saved = json.loads((folder / "results.json").read_text(encoding="utf-8"))
    confirmed_path = folder / "not_counted.json"
    confirmed = (
        json.loads(confirmed_path.read_text(encoding="utf-8")) if confirmed_path.exists() else {}
    )
    names = ",".join(r["story"] for r in saved)
    stories = {s["story"]: s for s in runner.load_stories(names, story_folder or runner.STORIES)}
    results = []
    for old in saved:
        summaries = []
        for number, one in enumerate(old["tries"], start=1):
            summary = dict(one["summary"])
            play = f"{old['story']}/try-{number}"
            if "provider_failures" not in summary:
                summary["provider_failures"] = runner.provider_failures(
                    _saved_trace(folder / old["story"] / f"try-{number}")
                )
            if play in confirmed:
                summary["not_counted"] = confirmed[play]
            summaries.append(summary)
        results.append(runner.score(stories[old["story"]], summaries))
    proposed = []
    fairness = folder / "fairness.json"
    if fairness.exists():
        rows = json.loads(fairness.read_text(encoding="utf-8")).get("plays", ())
        proposed = [
            f"{row['play']} ({', '.join(row['unfair_people'])})"
            for row in rows
            if row["result"] == "unfair" and row["play"] not in confirmed
        ]
    return results, proposed


def main(argv=None) -> int:
    cli = argparse.ArgumentParser(description="Rescore a finished scorecard run (no model calls)")
    cli.add_argument("folder", type=Path)
    cli.add_argument("--story-folder", type=Path, help="read the stories from this folder")
    args = cli.parse_args(argv)
    folder = args.folder
    results, proposed = rescore(folder, args.story_folder)
    text = runner.report(results, draft=False)
    text += "\nRescored with today's checks and stories (no model calls).\n"
    if proposed:
        text += (
            "\nThe fairness check proposes these plays as unfair; they count until the owner "
            "confirms them in `not_counted.json`: " + "; ".join(proposed) + ".\n"
        )
    (folder / "rescored_results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=1, default=str), encoding="utf-8"
    )
    (folder / "rescored_report.md").write_text(text, encoding="utf-8")
    passed = sum(r["tries_passed"] for r in results)
    counted = sum(r["tries_counted"] for r in results)
    print(f"Tries passed: {passed} of {counted} counted. Report: {folder / 'rescored_report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
