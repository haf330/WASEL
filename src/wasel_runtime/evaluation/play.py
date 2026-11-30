"""One live scorecard try, in a process of its own (owner, 2026-11-25, AV4 and AV5).

Tries run side by side in separate processes: each try already has its own simulated company,
databases, usage ledgers and trace store, and a process keeps tracing and caches apart too. A
job is plain data, so it crosses into a fresh (`spawn`) process.

The agent plays from `agent_settings`; the invented people from `people_settings` (AV5), so a
change to the agent's model never changes who it talks to.
"""

import asyncio
import json
from collections import Counter
from pathlib import Path
from threading import Lock

from wasel_runtime.evaluation import runner


def tracer(folder: Path, story: str, *, langfuse: bool = False):
    """Each live try is traced in its folder. It also goes to Langfuse (with its keys) only when
    the run asks for it with `--langfuse` (owner, 2026-11-29: only chosen runs, to stay on the
    free plan)."""
    from wasel_runtime.tracing import configure, langfuse_exporter, version_stamp

    return configure(
        folder / "spans.sqlite3",
        record_content=True,
        stamp=version_stamp() | {"scorecard": story},
        export=langfuse_exporter() if langfuse else None,
    )


def agent_copy(agent_settings: Path, folder: Path) -> Path:
    return _copy(agent_settings, folder, "coordination-decision.toml")


def people_copy(people_settings: Path, folder: Path) -> Path:
    return _copy(people_settings, folder, "scorecard-people.toml")


def _copy(base: Path, folder: Path, name: str) -> Path:
    from wasel_runtime.geography.settings import load_geo_settings
    from wasel_runtime.geography.usage import UsageLedger

    path = runner.settings_copy(Path(base), folder, name)
    settings = load_geo_settings(path)
    if not settings.usage_ledger.is_file():
        UsageLedger.initialize(settings.usage_ledger, settings.total_usage_usd)
    return path


def job(story: dict, number: int, output: Path, args) -> dict:
    """The plain-data description of try `number` (1-based) of `story`."""
    return {
        "story": story,
        "number": number,
        "folder": str(output / story["story"] / f"try-{number}"),
        "agent_settings": str(Path(args.agent_settings).resolve()),
        "people_settings": str(Path(args.people_settings).resolve()),
        "simulator_settings": str(Path(args.simulator_settings).resolve()),
        "saved_order": getattr(args, "saved_order", None),
        # Loop rework (2026-11-29): play the reworked case agent instead of the investigator.
        "case_agent": getattr(args, "case_agent", False) or bool(getattr(args, "baseline", None)),
        # Course baselines (owner, 2026-11-30): played in the case agent's slot.
        "baseline": getattr(args, "baseline", None),
        "reader": not getattr(args, "no_reader", False),
        "langfuse": getattr(args, "langfuse", False),
    }


def one(work: dict) -> dict:
    """Play one try to its stopping point and return its summary (`runner.summarise`)."""
    from wasel_runtime.coordination_agent import live_coordinator
    from wasel_runtime.evaluation.people import ModelPeople
    from wasel_runtime.evaluation.session import ACTOR, SheetSavedOrders

    agent, people = Path(work["agent_settings"]), Path(work["people_settings"])
    case_models: Counter[str] = Counter()
    model_lock = Lock()

    def record_model(model: str) -> None:
        with model_lock:
            case_models[model] += 1

    def factory(store, messaging, company, policy, clock):
        folder = company.settings.application_database.parent
        if work.get("case_agent"):
            from wasel_runtime.case_agent_model import live_case_coordinator

            return live_case_coordinator(
                store,
                messaging,
                company,
                policy,
                agent_copy(agent, folder),
                actor_reference=ACTOR,
                clock=clock,
                on_model=record_model,
                reader=work.get("reader", True),
                baseline=work.get("baseline"),
            )
        coordinator = live_coordinator(
            store,
            messaging,
            company,
            policy,
            agent_copy(agent, folder),
            actor_reference=ACTOR,
            clock=clock,
        )
        if work.get("saved_order"):  # experiment switch, off unless `--saved-order`
            with company.state.transaction() as con:  # the story's one order
                number = con.execute("SELECT number FROM orders ORDER BY sequence").fetchone()[0]
            coordinator.agent.saved_orders = SheetSavedOrders(work["story"]["sheet"], number)
            coordinator.agent.saved_order_at_start = work["saved_order"] == "at-start"
        return coordinator

    summary = asyncio.run(
        runner.play_story(
            work["story"],
            Path(work["folder"]),
            factory=factory,
            people_for=lambda folder: ModelPeople(people_copy(people, folder)),
            base_settings=Path(work["simulator_settings"]),
            traced=lambda folder, story: tracer(
                folder, story, langfuse=work.get("langfuse", False)
            ),
        )
    )
    # Owner, 2026-11-26: a play decided by the fallback model grades the wrong model, so each
    # try records which models made its calls and the `model_used` check fails any other.
    if work.get("case_agent"):
        summary["models"] = dict(case_models)
        summary["design"] = work.get("baseline") or "case-agent"
        # Baseline A calls no model for the agent, so there is no model to attribute.
        summary["model_attribution_required"] = work.get("baseline") != "manager-first"
    else:
        summary["models"] = models_used(Path(work["folder"]))
    summary["expected_model"] = first_model(agent)
    return summary


SUMMARY = "summary.json"
CRASH = "crash.json"


def crashed(work: dict, error: BaseException) -> dict:
    """The summary of a try that stopped on an error: played nothing that can be checked, so it
    is not counted (run of 2026-12-01: one provider error ended all 37 stories)."""
    why = f"{type(error).__name__}: {error}"[:300]
    return {
        "phase": "open",
        "reports": 0,
        "decided_reports": 0,
        "last_report_decided": False,
        "watched": False,
        "decided": False,
        "closed": False,
        "closed_on_step": False,
        "closed_on_status": None,
        "closed_on_detail": None,
        "flag": None,
        "asked": [],
        "questions": [],
        "questions_to": {},
        "questions_before_report": {},
        "messages_to": {},
        "messages_to_before_decision": {},
        "provider_failures": 0,
        "messages": [],
        "instructions": [],
        "reports_text": [],
        "transcript": [],
        "agent_usd": "0",
        "people_usd": "0",
        "details_reads": 0,
        "hours": 0,
        "speed": {},
        "crashed": why,
        "not_counted": f"the play stopped on an error ({why})",
    }


def saved_one(work: dict, *, play=None) -> dict:
    """Play one try and save its summary in its folder as soon as it ends. A try already saved is
    read back, not played again (`--resume`); a try that stops on an error is saved as a crash,
    not counted, and played again on resume, so one error no longer ends the whole run."""
    import shutil

    folder = Path(work["folder"])
    saved = folder / SUMMARY
    if saved.is_file():
        return json.loads(saved.read_text(encoding="utf-8"))
    if folder.exists():  # an unfinished or crashed try from an earlier attempt: start it again
        shutil.rmtree(folder)
    try:
        summary = (play or one)(work)
    except Exception as error:  # noqa: BLE001 - any error ends this try only
        summary = crashed(work, error)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / CRASH).write_text(
            json.dumps(summary, ensure_ascii=False, indent=1, default=str), encoding="utf-8"
        )
        return summary
    folder.mkdir(parents=True, exist_ok=True)
    saved.write_text(
        json.dumps(summary, ensure_ascii=False, indent=1, default=str), encoding="utf-8"
    )
    return summary


def first_model(settings: Path) -> str | None:
    """The model of the first route in the agent's settings: the one a play is meant to grade."""
    import tomllib

    candidates = tomllib.loads(Path(settings).read_text(encoding="utf-8")).get("candidates") or []
    return candidates[0].get("model") if candidates else None


def models_used(folder: Path) -> dict[str, int]:
    """Model calls per model in the try's decision diagnostics (empty when none were written)."""
    counts: dict[str, int] = {}
    path = Path(folder) / "coordination-decision-diagnostics.jsonl"
    if not path.is_file():
        return counts
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            events = json.loads(line).get("events") or []
        except ValueError:
            continue
        for event in events:
            if event.get("kind") == "model" and event.get("model"):
                counts[event["model"]] = counts.get(event["model"], 0) + 1
    return counts


def results(stories: list[dict], tries: int, summaries: dict[tuple[str, int], dict]) -> list[dict]:
    """Scored results in story order from summaries keyed by (story, try number)."""
    return [
        runner.score(story, [summaries[(story["story"], n)] for n in range(1, tries + 1)])
        for story in stories
    ]
