"""The release gate and the rollback watch (owner, 2026-11-22, release plan R3–R5).

One service runs one version (its fingerprint, `wasel_runtime.version`). A version is released
when staff press "Release" (the gate passes) or "Release anyway" (with a written reason) on the
operations page; each release is kept unchanged (`SQLiteReleases`).

**Pass rule (R3): no worse than live, and no rule broken.** Every owner-approved story must have
been run on this version (AV6, 2026-11-25; the quick set before; scorecard runs carry the
fingerprint). Then:
- no try broke a message rule that would put a real case in "needs you" (customer contact,
  internal ids, another alphabet, system labels);
- every story that passes for the live version (the latest release) passes here too. A
  story that newly fails is re-played until it has 3 tries; it counts as failed if 2 of 3 fail.
With no release yet there is nothing to be worse than: failing stories are listed, not counted.

**Rollback watch (R5):** for 24 hours after a release, a missed service target, a broken message
rule waiting for review on a real case, or a stopped worker shows "consider going back", with the
version it replaced. Going back is a redeploy of that version; nothing rolls back on its own.
"""

import json
import os
from datetime import datetime, timedelta

from wasel_core.evaluation.live import NEEDS_YOU
from wasel_core.memory.evaluation import SQLiteEvaluationResults
from wasel_core.memory.releases import SQLiteReleases

WATCH = timedelta(hours=24)
REPLAYS = 3  # tries a newly failing story needs before it is judged
REASON_MIN = 10


def current(service) -> dict:
    return service.version


def released(service) -> bool:
    return SQLiteReleases(service.database).of(current(service)["fingerprint"]) is not None


def quick_stories() -> list[str]:
    from wasel_runtime.evaluation.runner import QUICK

    return json.loads(QUICK.read_text(encoding="utf-8"))


def gate_stories() -> list[str]:
    """AV6 (owner, 2026-11-25): releasing needs the full set of owner-approved stories."""
    from wasel_runtime.evaluation.runner import load_stories

    return [story["story"] for story in load_stories("all") if story.get("approved")]


def story_tries(service, fingerprint: str) -> tuple[dict[str, list[dict]], list[str]]:
    """Every saved try of each story for runs of this version, and those runs' ids."""
    return tries_in(service.database, fingerprint)


def tries_in(database, fingerprint: str) -> tuple[dict[str, list[dict]], list[str]]:
    store = SQLiteEvaluationResults(database)
    found: dict[str, list[dict]] = {}
    runs = []
    for line in store.runs_of(fingerprint):
        runs.append(line["run_id"])
        for story in store.run(line["run_id"])["stories"]:
            found.setdefault(story["story"], []).extend(story["tries_detail"])
    return found, runs


def released_as(database) -> dict[str, str]:
    """Each released fingerprint's agent version (AV3), for labelling runs of it."""
    return {
        r["fingerprint"]: r["agent_version"]
        for r in SQLiteReleases(database).latest(1000)
        if r.get("agent_version")
    }


def case_version(trace, released: dict[str, str]) -> dict:
    """EV17 (owner, 2026-11-25): which agent version a coordination case belongs to.

    Each wake of the service's agent records the service's version. A case belongs to the
    version of its last wake: the one that reported or closed it, or, while it is open, the
    latest one that worked on it. It is `mixed` when its wakes ran on different versions (a
    redeploy in the middle of a case). Only a numbered release (`released_as`) is production;
    a case of an unreleased development version, or with no recorded version, is not."""
    stamped = [
        event.data["version"]
        for event in trace
        if event.kind == "wake_started" and event.data.get("version")
    ]
    last = stamped[-1] if stamped else None
    return {
        "fingerprint": last,
        "agent_version": released.get(last) if last else None,
        "mixed": len(set(stamped)) > 1,
        "production": last in released,
    }


def mark_released(database, runs: list[dict]) -> list[dict]:
    """Add `released_as` to each run whose version was later released with a number."""
    found = released_as(database)
    for run in runs:
        version = found.get((run.get("stamp") or {}).get("fingerprint"))
        if version:
            run["released_as"] = version
    return runs


def production(database) -> dict | None:
    """The version in production: the latest release, or None before the first."""
    latest = SQLiteReleases(database).latest(1)
    return latest[0] if latest else None


def _passes(tries: list[dict]) -> bool:
    """A story passes for a version when more than half of its tries pass (the gate's rule)."""
    return 2 * sum(bool(one["passed"]) for one in tries) > len(tries)


def comparison(database, stories: list[dict], fingerprint: str | None) -> dict | None:
    """AV6 (owner, 2026-11-25): each story of a run against every saved try of the version in
    production. `stories` are a saved run's stories (`story`, `tries_detail`). None before the
    first release, or when the run tested production itself."""
    found = production(database)
    if found is None or found["fingerprint"] == fingerprint:
        return None
    before, _ = tries_in(database, found["fingerprint"])
    rows, counts = [], {"newly passing": 0, "newly failing": 0, "same": 0, "not in production": 0}
    for story in stories:
        mine = story["tries_detail"]
        then = before.get(story["story"], [])
        now_passes = _passes(mine) if mine else None
        then_passes = _passes(then) if then else None
        if then_passes is None:
            change = "not in production"
        elif now_passes == then_passes:
            change = "same"
        else:
            change = "newly passing" if now_passes else "newly failing"
        counts[change] += 1
        rows.append(
            {
                "story": story["story"],
                "now": f"{sum(bool(o['passed']) for o in mine)} of {len(mine)}",
                "production": f"{sum(bool(o['passed']) for o in then)} of {len(then)}"
                if then
                else None,
                "change": change,
            }
        )
    return {
        "production": {
            key: found.get(key) for key in ("agent_version", "fingerprint", "commit", "released_at")
        },
        "stories": rows,
        "counts": counts,
    }


def _broken(tries: list[dict]) -> list[str]:
    return sorted(
        {
            NEEDS_YOU[check["check"]]
            for one in tries
            for check in one.get("checks", [])
            if check["check"] in NEEDS_YOU and not check["passed"]
        }
    )


def verdict(service) -> dict:
    """The gate's verdict on the running version: `passes`, `replay` (newly failing stories
    need more tries), `blocked` or `not tested`, with the reasons."""
    fingerprint = current(service)["fingerprint"]
    latest = SQLiteReleases(service.database).latest(1)
    live = latest[0] if latest and latest[0]["fingerprint"] != fingerprint else None
    tries, runs = story_tries(service, fingerprint)
    baseline, _ = story_tries(service, live["fingerprint"]) if live else ({}, [])
    wanted = gate_stories()
    result = {
        "fingerprint": fingerprint,
        "live": live["fingerprint"] if live else None,
        "live_agent": live.get("agent_version") if live else None,
        "runs": runs,
        "stories": [],
        "reasons": [],
        "replay": [],
    }
    missing = [name for name in wanted if not tries.get(name)]
    if missing:
        result["state"] = "not tested"
        result["reasons"].append(
            "The full story set has not been run on this version"
            + ("" if len(missing) == len(wanted) else f" ({len(missing)} stories missing)")
        )
        result["missing"] = missing
        return result
    for name in wanted:
        mine = tries[name]
        failed = sum(not one["passed"] for one in mine)
        before = baseline.get(name, [])
        live_passes = None if not before else 2 * sum(one["passed"] for one in before) > len(before)
        row = {
            "story": name,
            "tries": len(mine),
            "failed": failed,
            "live_passes": live_passes,
            "broken_rules": _broken(mine),
        }
        if row["broken_rules"]:
            row["judged"] = "rule broken"
            result["reasons"].append(f"{name}: broke a rule ({', '.join(row['broken_rules'])})")
        elif failed == 0:
            row["judged"] = "passes"
        elif not live_passes:
            row["judged"] = "fails, as on live" if live_passes is False else "fails (no live)"
        elif len(mine) < REPLAYS:
            row["judged"] = "needs re-play"
            result["replay"].append(name)
        elif 2 * failed > len(mine):
            row["judged"] = "newly failing"
            result["reasons"].append(f"{name}: passes on live, fails {failed} of {len(mine)} here")
        else:
            row["judged"] = "passes (failed once of three)"
        result["stories"].append(row)
    if any(row["judged"] in ("rule broken", "newly failing") for row in result["stories"]):
        result["state"] = "blocked"
    elif result["replay"]:
        result["state"] = "replay"
        result["reasons"].append(
            "Newly failing stories need more tries: " + ", ".join(result["replay"])
        )
        need = max(REPLAYS - len(tries[name]) for name in result["replay"])
        result["replay_command"] = (
            "uv run python -m wasel_runtime.evaluation run --live --stories "
            f"{','.join(result['replay'])} --tries {need} --settings <this service's settings>"
        )
    else:
        result["state"] = "passes"
    return result


def release(
    service,
    *,
    actor: str,
    override: bool,
    reason: str | None,
    agent_version: str | None = None,
    note: str | None = None,
) -> dict:
    """Release the running version; raises ValueError with the reason it is refused.
    `agent_version` and `note` (AV3) are recorded when the release names its agent version
    (`python -m wasel_runtime.agent release`, which also tags the commit)."""
    found = current(service)
    store = SQLiteReleases(service.database)
    if store.of(found["fingerprint"]) is not None:
        raise ValueError("this version is already released")
    reason = " ".join((reason or "").split())
    judged = verdict(service)
    if override:
        if len(reason) < REASON_MIN:
            raise ValueError("write why it should go live anyway (at least 10 characters)")
    elif judged["state"] != "passes":
        raise ValueError("the gate does not pass: " + "; ".join(judged["reasons"]))
    before = store.latest(1)
    return store.add(
        {
            "fingerprint": found["fingerprint"],
            "commit": found["commit"],
            "changes": found["changes"],
            "image": os.environ.get("WASEL_IMAGE"),
            "released_at": service.clock().isoformat(),
            "released_by": actor,
            "overridden": override,
            "reason": reason or None,
            "verdict": {key: judged.get(key) for key in ("state", "reasons", "runs", "live")},
            "previous": {
                key: before[0].get(key)
                for key in ("fingerprint", "commit", "image", "agent_version")
            }
            if before
            else None,
        }
        | ({"agent_version": agent_version, "note": note} if agent_version else {})
    )


def watch(service, *, now: datetime | None = None) -> dict | None:
    """The 24-hour watch after the running version's release; None outside it."""
    from wasel_runtime import live_checks, targets

    record = SQLiteReleases(service.database).of(current(service)["fingerprint"])
    if record is None:
        return None
    now = now or service.clock()
    since = datetime.fromisoformat(record["released_at"])
    if now - since > WATCH:
        return None
    reasons = []
    if service.tracing is not None:
        for reads in targets.missed_since(
            service.settings.span_store, service.settings.application_database, since, now
        ):
            reasons.append(f"Target missed since the release: {reads}")
    if service.coordinator is not None and live_checks.quality(service)["waiting"]:
        reasons.append("A message on a real case broke a rule")
    health = service.health()
    if any(health[key] for key in ("worker_error", "timer_error", "coordination_error")):
        reasons.append("A worker or timer stopped")
    return {
        "since": record["released_at"],
        "until": (since + WATCH).isoformat(),
        "reasons": reasons,
        "previous": record.get("previous"),
    }


def view(service) -> dict:
    """Everything the "Version and release" section shows."""
    from wasel_runtime import agent_versions, controls

    found = current(service)
    store = SQLiteReleases(service.database)
    record = store.of(found["fingerprint"])
    agent = found.get("agent") or {}
    # AV2: a production checkout runs from its tag with its own database, so its release is
    # read from the tag; the gate and the test runs stay with the development checkout.
    tagged = None
    if record is None and agent.get("state") == "production":
        tagged = next(
            (r for r in agent_versions.releases() if r["version"] == agent.get("version")),
            {"version": agent.get("version"), "date": None, "note": None},
        )
    return {
        "version": found,
        "released": record,
        "tagged": tagged,
        "gate_on": service.settings.service.release_gate,
        "verdict": None if record or tagged else verdict(service),
        "watch": watch(service),
        "history": store.latest(5),
        "controls": controls.state(service),
    }
