"""Run the coordination scorecard.

    python -m wasel_runtime.evaluation list --stories quick --tries 3
    python -m wasel_runtime.evaluation run --stories quick --tries 3 --live [--grade]

`list` makes no calls. `run --live` makes PAID model calls (the agent and the model-played
people; with `--grade` also the wording grader) on invented stories and their own simulated
company. Unapproved story endings are refused unless `--allow-draft`, which never gives a score
to report. Results go to `--output` (default `data/evaluation/<time>`).
"""

import argparse
import asyncio
import json
import os
from datetime import datetime
from pathlib import Path

from wasel_runtime.coordination_agent import live_coordinator
from wasel_runtime.evaluation import grader as wording
from wasel_runtime.evaluation import runner
from wasel_runtime.evaluation.people import ModelPeople
from wasel_runtime.evaluation.session import ACTOR
from wasel_runtime.geography.settings import load_credentials_file, load_geo_settings
from wasel_runtime.geography.usage import UsageLedger

GRADE_ESTIMATE_USD = "0.01"


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description="WASEL coordination scorecard")
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("list", "run"):
        command = commands.add_parser(name)
        command.add_argument("--stories", default="quick", help="'quick', 'all' or a comma list")
        command.add_argument("--tries", type=int, default=3)
        command.add_argument("--grade", action="store_true", help="grade each message (PAID)")
    run = commands.choices["run"]
    run.add_argument("--live", action="store_true", help="required: the run makes PAID calls")
    run.add_argument("--allow-draft", action="store_true", help="play unapproved endings")
    run.add_argument("--output", type=Path)
    run.add_argument("--simulator-settings", type=Path, default=Path("examples/simulator.toml"))
    run.add_argument(
        "--agent-settings", type=Path, default=Path("examples/coordination-decision.toml")
    )
    run.add_argument("--grader-settings", type=Path, default=Path("examples/scorecard-grader.toml"))
    run.add_argument("--env-file", type=Path, default=Path(".env"))
    return cli


def _list(stories, args) -> int:
    print(f"{len(stories)} stories × {args.tries} tries would run:")
    for story in stories:
        mark = "" if story.get("approved") else " — draft"
        print(f"  {story['story']} ({story['expected']['ending']}){mark}")
    if args.grade:
        print(f"Every message would then be graded (about USD {GRADE_ESTIMATE_USD} each).")
    return 0


def _credentials(env_file: Path) -> None:
    if env_file.is_file():
        load_credentials_file(env_file)
        from wasel_runtime.serve import LANGFUSE_NAMES, _load_names

        _load_names(env_file, LANGFUSE_NAMES)
    if not os.environ.get("OPENROUTER_API_KEY"):
        raise SystemExit("Missing OPENROUTER_API_KEY (set it or pass --env-file).")


def _tracer(folder: Path, story: str):
    """Each live try is traced in its folder and, with the Langfuse keys, in Langfuse."""
    from wasel_runtime.tracing import configure, langfuse_exporter, version_stamp

    return configure(
        folder / "spans.sqlite3",
        record_content=True,
        stamp=version_stamp() | {"scorecard": story},
        export=langfuse_exporter(),
    )


def _run(stories, args) -> int:
    if not args.live:
        raise SystemExit("A run makes paid model calls: add --live to confirm.")
    drafts = [s["story"] for s in stories if not s.get("approved")]
    if drafts and not args.allow_draft:
        raise SystemExit("Endings not approved by the owner: " + ", ".join(drafts))
    _credentials(args.env_file)
    output = args.output or Path("data/evaluation") / datetime.now().strftime("%Y%m%dT%H%M%S")
    output.mkdir(parents=True)

    def agent_settings(folder: Path) -> Path:
        path = runner.settings_copy(args.agent_settings, folder, "coordination-decision.toml")
        settings = load_geo_settings(path)
        if not settings.usage_ledger.is_file():
            UsageLedger.initialize(settings.usage_ledger, settings.total_usage_usd)
        return path

    def factory(store, messaging, company, policy, clock):
        folder = company.settings.application_database.parent
        return live_coordinator(
            store,
            messaging,
            company,
            policy,
            agent_settings(folder),
            actor_reference=ACTOR,
            clock=clock,
        )

    results = asyncio.run(
        runner.run(
            stories,
            args.tries,
            output,
            factory=factory,
            people_for=lambda folder: ModelPeople(agent_settings(folder)),
            base_settings=args.simulator_settings,
            traced=_tracer,
        )
    )
    graded = None
    if args.grade:
        grader_settings = load_geo_settings(
            runner.settings_copy(args.grader_settings, output, "scorecard-grader.toml")
        )
        graded = asyncio.run(runner.grade(results, stories, wording.WordingGrader(grader_settings)))
        (output / "wording_grades.json").write_text(
            json.dumps(graded, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
        (output / "wording_report.md").write_text(wording.render_report(graded), encoding="utf-8")
    (output / "results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=1, default=str), encoding="utf-8"
    )
    (output / "report.md").write_text(
        runner.report(results, draft=bool(drafts), wording_summary=graded), encoding="utf-8"
    )
    passed = sum(r["pass_all"] for r in results)
    print(f"Stories passing every try: {passed} of {len(results)}. Report: {output / 'report.md'}")
    return 0


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        stories = runner.load_stories(args.stories)
    except ValueError as error:
        raise SystemExit(str(error)) from None
    return _list(stories, args) if args.command == "list" else _run(stories, args)


if __name__ == "__main__":
    raise SystemExit(main())
