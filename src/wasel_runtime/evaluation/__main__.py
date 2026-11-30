"""Run the coordination scorecard.

    python -m wasel_runtime.evaluation list --stories quick --tries 3
    python -m wasel_runtime.evaluation run --stories quick --tries 3 --live [--grade]
    python -m wasel_runtime.evaluation final --live [--stories held-out] [--tries 3] [--parallel 11]
    python -m wasel_runtime.evaluation compare --run LABEL=FOLDER --run LABEL=FOLDER [--output DIR]

`list` makes no calls. `run --live` makes PAID model calls (the agent and the model-played
people; with `--grade` also the wording grader) on invented stories and their own simulated
company. Unapproved story endings are refused unless `--allow-draft`, which never gives a score
to report. Each finished run is saved in the app database of `--settings` (default
`examples/demo.toml`, which plays the "points" design, AV1) for the operations page; files
go to `--output` (default `data/evaluation/<time>`).

Each try saves `summary.json` in its folder when it ends. A try that stops on an error is saved
as `crash.json` and not counted, and the run goes on. `--resume` with the same `--output`
continues a run: saved tries are read back, crashed or unfinished ones are played again.
"""

import argparse
import asyncio
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from wasel_core.coordination.investigation.agent import PROMPT_VERSION
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.errors import MemoryFailure
from wasel_core.memory.evaluation import SQLiteEvaluationResults
from wasel_runtime.evaluation import grader as wording
from wasel_runtime.evaluation import play, runner, variants
from wasel_runtime.geography.settings import load_credentials_file, load_geo_settings

GRADE_ESTIMATE_USD = "0.01"


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description="WASEL coordination scorecard")
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("list", "run", "final"):
        command = commands.add_parser(name)
        command.add_argument(
            "--stories",
            default="held-out" if name == "final" else "quick",
            help="'quick', 'all', 'held-out', 'tuning' or a comma list",
        )
        command.add_argument("--tries", type=int, default=3)
        command.add_argument("--grade", action="store_true", help="grade each message (PAID)")
        command.add_argument(
            "--variants",
            default=None,
            help="play each story as these variants, a comma list such as 'none,rude-driver' "
            "('none' is the story as written; see evaluation/variants.py)",
        )
        command.add_argument(
            "--story-folder", type=Path, default=None, help="read stories from this folder"
        )
    for run in (commands.choices["run"], commands.choices["final"]):
        run.add_argument("--live", action="store_true", help="required: the run makes PAID calls")
        run.add_argument("--allow-draft", action="store_true", help="play unapproved endings")
        run.add_argument("--output", type=Path)
        run.add_argument(
            "--saved-order",
            nargs="?",
            const="on-read",
            choices=("on-read", "at-start"),
            default=None,
            help="experiment: WASEL's saved order from the sheet, in the agent's order-details "
            "read (on-read) or also in its opening view (at-start); default off",
        )
        run.add_argument(
            "--case-agent",
            action="store_true",
            help="play the reworked case agent (loop rework) instead of the investigator",
        )
        run.add_argument(
            "--baseline",
            choices=("manager-first", "simple"),
            default=None,
            help="play a course baseline in the case agent's slot: manager-first (today's "
            "practice, no model) or simple (one page of instructions, no reader)",
        )
        run.add_argument(
            "--no-reader",
            action="store_true",
            help="with --case-agent: skip the second reader's model check "
            "(code's screen still runs)",
        )
        run.add_argument("--simulator-settings", type=Path, default=Path("examples/demo.toml"))
        run.add_argument(
            "--agent-settings", type=Path, default=Path("examples/coordination-decision.toml")
        )
        # AV5: the invented people play on their own model settings, not the agent's.
        run.add_argument(
            "--people-settings", type=Path, default=Path("examples/scorecard-people.toml")
        )
        # AV4: tries played side by side, each in its own process; 1 plays them one by one.
        run.add_argument("--parallel", type=int, default=4, help="tries played at once (default 4)")
        run.add_argument(
            "--resume",
            action="store_true",
            help="continue a run in an existing --output folder: tries already saved are not "
            "played again; crashed or unfinished ones are",
        )
        run.add_argument(
            "--grader-settings", type=Path, default=Path("examples/scorecard-grader.toml")
        )
        run.add_argument("--env-file", type=Path, default=Path(".env"))
        run.add_argument(
            "--langfuse",
            action="store_true",
            help="also send this run's traces to Langfuse (off by default: free-plan limit)",
        )
        run.add_argument(
            "--settings",
            type=Path,
            default=Path("examples/demo.toml"),
            help="service settings whose application database keeps the run's results",
        )
    commands.choices["final"].add_argument(
        "--designs",
        default="case-agent,manager-first,simple",
        help="designs to play and compare: case-agent, manager-first, simple, investigator",
    )
    compare_runs = commands.add_parser("compare", help="one table from several saved runs")
    compare_runs.add_argument(
        "--run",
        action="append",
        required=True,
        metavar="LABEL=FOLDER",
        help="a design's label and the run folder holding its results.json; repeat per design",
    )
    compare_runs.add_argument("--output", type=Path, help="write comparison.md and .json here")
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


_tracer = play.tracer  # kept under its old name for callers


def _results_store(settings_path: Path) -> SQLiteEvaluationResults:
    """The app database that keeps saved runs; checked before any paid call."""
    from wasel_runtime.settings import load_settings

    try:
        path = load_settings(settings_path).application_database
        return SQLiteEvaluationResults(SQLiteDatabase(path, dataset="synthetic"))
    except (MemoryFailure, OSError, ValueError) as error:
        raise SystemExit(
            f"Cannot save results in the database of {settings_path}: {error}. "
            "Run `python -m wasel_runtime --settings ... db-init` or `db-upgrade` first."
        ) from None


def commit() -> str | None:
    """The app's commit: `WASEL_COMMIT` when the host sets it, else the checkout's."""
    if os.environ.get("WASEL_COMMIT"):
        return os.environ["WASEL_COMMIT"]
    try:
        found = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            cwd=Path(__file__).resolve().parent,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return found.stdout.strip() or None


def stamp(
    agent_settings: Path,
    grader_settings: Path | None,
    settings: Path | None = None,
    people_settings: Path | None = None,
) -> dict:
    """What a run was produced by: app commit, the agent's prompt version, the models and the
    version fingerprint (release plan R1) of the service in `settings` played with this agent
    file, so the release gate can tell which version the run tested."""

    def model(path):
        endpoint = load_geo_settings(path).candidates[0]
        return {"model": endpoint.model, "provider": endpoint.provider}

    return {
        "commit": commit(),
        "prompt_version": PROMPT_VERSION,
        "agent_model": model(agent_settings),
        "grader_model": model(grader_settings) if grader_settings else None,
        "people_model": model(people_settings) if people_settings else None,  # AV5
    } | (_fingerprint(settings, agent_settings) if settings is not None else {})


def _fingerprint(settings: Path, agent_settings: Path) -> dict:
    from wasel_runtime import version
    from wasel_runtime.settings import load_settings

    loaded = load_settings(settings)
    found = version.fingerprint(loaded, coordination_file=agent_settings)
    # Which coordination design the stories played (M156-M159), so runs can be told apart.
    return {
        "fingerprint": found["fingerprint"],
        "changes": found["changes"],
        "coordination_memory": loaded.coordination_memory,
        # AV3: the numbered agent version this run tested.
        "agent_version": found["agent"]["version"],
        "agent_version_text": found["agent"]["text"],
    }


def same_coordination(simulator_settings: Path, settings: Path) -> None:
    """The stories play the coordination limits and timings of `--simulator-settings`, but the
    run is saved under the version of `--settings`; refuse a run where the two differ, so the
    release gate never counts a test of other settings (review 2026-11-22, finding 1)."""
    from wasel_runtime.settings import load_settings
    from wasel_runtime.version import TOP_BEHAVIOUR

    played = load_settings(simulator_settings).model_dump(mode="json")
    saved = load_settings(settings).model_dump(mode="json")
    differ = [key for key in TOP_BEHAVIOUR if played[key] != saved[key]]
    if differ:
        raise SystemExit(
            f"The stories would play other {' and '.join(differ)} than the version the run is "
            f"saved for: make them the same in {simulator_settings} and {settings}."
        )


def _run(stories, args) -> int:
    if not args.live:
        raise SystemExit("A run makes paid model calls: add --live to confirm.")
    drafts = [s["story"] for s in stories if not s.get("approved")]
    if drafts and not args.allow_draft:
        raise SystemExit("Endings not approved by the owner: " + ", ".join(drafts))
    same_coordination(args.simulator_settings, args.settings)
    store = _results_store(args.settings)
    _credentials(args.env_file)
    started = datetime.now(UTC)
    output = args.output or Path("data/evaluation") / datetime.now().strftime("%Y%m%dT%H%M%S")
    output.mkdir(parents=True, exist_ok=args.resume)

    if args.parallel < 1:
        raise SystemExit("--parallel must be 1 or more")
    jobs = [play.job(story, n, output, args) for story in stories for n in range(1, args.tries + 1)]
    summaries = {}
    if args.parallel == 1:
        for work in jobs:
            summaries[(work["story"]["story"], work["number"])] = play.saved_one(work)
    else:
        import multiprocessing
        from concurrent.futures import ProcessPoolExecutor, as_completed

        context = multiprocessing.get_context("spawn")  # a clean process for every worker
        with ProcessPoolExecutor(max_workers=args.parallel, mp_context=context) as pool:
            running = {pool.submit(play.saved_one, work): work for work in jobs}
            for done in as_completed(running):
                work = running[done]
                summaries[(work["story"]["story"], work["number"])] = done.result()
                crash = summaries[(work["story"]["story"], work["number"])].get("crashed")
                print(
                    f"{len(summaries)}/{len(jobs)} {work['story']['story']} try-{work['number']}"
                    + (f" (stopped on an error, not counted: {crash})" if crash else ""),
                    flush=True,
                )
    results = play.results(stories, args.tries, summaries)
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
    run_stamp = stamp(
        args.agent_settings,
        args.grader_settings if args.grade else None,
        args.settings,
        args.people_settings,
    )
    (output / "results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=1, default=str), encoding="utf-8"
    )
    (output / "report.md").write_text(
        runner.report(
            results,
            draft=bool(drafts),
            wording_summary=graded,
            coordination_memory=run_stamp.get("coordination_memory"),
        ),
        encoding="utf-8",
    )
    run_id = store.save_run(
        {
            "run_id": str(uuid4()),
            "started_at": started.isoformat(),
            "finished_at": datetime.now(UTC).isoformat(),
            "story_set": args.stories,
            "tries": args.tries,
            "stamp": run_stamp,
            "output": str(output),
        },
        results,
        graded,
    )
    by_variant = variants.report_lines(results)
    if by_variant:
        with (output / "report.md").open("a", encoding="utf-8") as handle:
            handle.write("\n".join(by_variant) + "\n")
    # AV6: the run against the version in production, once it is saved and can be read back.
    from wasel_runtime import releases

    compared = releases.comparison(
        store.database, store.run(run_id)["stories"], run_stamp.get("fingerprint")
    )
    if compared:
        with (output / "report.md").open("a", encoding="utf-8") as handle:
            handle.write("\n".join(runner.comparison_lines(compared)) + "\n")
        print(", ".join(f"{n} {change}" for change, n in compared["counts"].items() if n))
    print(f"Saved as run {run_id}.")
    stopped = sum(1 for summary in summaries.values() if summary.get("crashed"))
    if stopped:
        print(
            f"{stopped} tries stopped on an error; add --resume with the same --output "
            "to replay them."
        )
    passed = sum(r["pass_all"] for r in results)
    print(f"Stories passing every try: {passed} of {len(results)}. Report: {output / 'report.md'}")
    print("Speed on the story clock (reported only). " + runner.speed_lines(results)[-1])
    return 0


# Course final run (owner, 2026-11-30): each design's switches in the scorecard's agent slot.
DESIGNS = {
    "case-agent": {"case_agent": True, "baseline": None},
    "manager-first": {"case_agent": False, "baseline": "manager-first"},
    "simple": {"case_agent": False, "baseline": "simple"},
    "investigator": {"case_agent": False, "baseline": None},
}


def _write_comparison(runs: dict[str, Path], output: Path | None) -> Path | None:
    from wasel_runtime.evaluation import compare
    from wasel_runtime.spaces import CHECK_NAMES

    try:
        compared = compare.compare({label: compare.load(folder) for label, folder in runs.items()})
    except (OSError, ValueError, KeyError) as error:
        raise SystemExit(f"Cannot compare: {error}") from None
    text = compare.render(compared, CHECK_NAMES)
    if output is None:
        print(text)
        return None
    output.mkdir(parents=True, exist_ok=True)
    (output / "comparison.md").write_text(text, encoding="utf-8")
    (output / "comparison.json").write_text(
        json.dumps({"runs": {k: str(v) for k, v in runs.items()}, "designs": compared}, indent=1)
        + "\n",
        encoding="utf-8",
    )
    return output / "comparison.md"


def _compare(args) -> int:
    runs = {}
    for item in args.run:
        label, sep, folder = item.partition("=")
        if not sep or not label or not folder:
            raise SystemExit(f"--run needs LABEL=FOLDER, got {item!r}")
        runs[label] = Path(folder)
    written = _write_comparison(runs, args.output)
    if written:
        print(f"Comparison: {written}")
    return 0


def _final(stories, args) -> int:
    """Play each design on the same stories and tries, one after another, then compare them."""
    designs = [d.strip() for d in args.designs.split(",") if d.strip()]
    unknown = [d for d in designs if d not in DESIGNS]
    if unknown or not designs:
        raise SystemExit(f"Unknown designs: {', '.join(unknown)}; choose from {', '.join(DESIGNS)}")
    if not args.live:
        raise SystemExit("A final run makes paid calls for every design: add --live to confirm.")
    output = args.output or Path("data/evaluation") / (
        "final-" + datetime.now().strftime("%Y%m%dT%H%M%S")
    )
    runs = {}
    for design in designs:
        print(f"== {design}", flush=True)
        _run(
            stories,
            argparse.Namespace(**(vars(args) | DESIGNS[design] | {"output": output / design})),
        )
        runs[design] = output / design
    print(f"Comparison: {_write_comparison(runs, output)}")
    return 0


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    if args.command == "compare":
        return _compare(args)
    try:
        stories = (
            runner.load_stories(args.stories, args.story_folder)
            if args.story_folder
            else runner.load_stories(args.stories)
        )
        stories = variants.expand(stories, args.variants)
    except ValueError as error:
        raise SystemExit(str(error)) from None
    if args.command == "list":
        return _list(stories, args)
    return _final(stories, args) if args.command == "final" else _run(stories, args)


if __name__ == "__main__":
    raise SystemExit(main())
