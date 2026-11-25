"""Controls and the release gate (owner, 2026-11-22, release plan R1–R6): one version identity,
the switches, the gate's verdict on invented test runs, the start check, the 24-hour watch and
the page. No paid call."""

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from test_coordination_records import DRIVER
from test_coordination_staff import seed
from test_evaluation_results import run_meta
from test_service_coordination import FIRST, HOLDER, staffed, world  # noqa: F401  (fixture)

from wasel_core.memory.evaluation import SQLiteEvaluationResults
from wasel_core.memory.releases import SQLiteReleases
from wasel_runtime import controls, releases, version
from wasel_runtime.evaluation import __main__ as command
from wasel_runtime.http import create_app
from wasel_runtime.operations import Operations
from wasel_runtime.service import Service
from wasel_runtime.settings import load_settings

APP = Path(__file__).resolve().parents[2]
SIMULATOR = APP / "examples/simulator.toml"
AGENT = APP / "examples/coordination-decision.toml"
QUICK = releases.gate_stories()  # AV6: the full approved set


def act(service, action, target="all", detail=None, n=[0]):  # noqa: B006  (a counter)
    n[0] += 1
    return Operations(service).act(
        action_id=f"t-{n[0]}", actor="Fixture Staff", action=action, target=target, detail=detail
    )["result"]


# R1: one version identity


def test_the_fingerprint_follows_behaviour_not_where_it_runs(tmp_path):
    settings = load_settings(SIMULATOR)
    base = version.fingerprint(settings, coordination_file=AGENT)["fingerprint"]
    assert version.fingerprint(settings, coordination_file=AGENT)["fingerprint"] == base

    elsewhere = settings.model_copy(
        update={
            "port": 9999,
            "service": settings.service.model_copy(
                update={"monitoring_alerts": True, "release_gate": True, "port": 1}
            ),
        }
    )
    assert version.fingerprint(elsewhere, coordination_file=AGENT)["fingerprint"] == base

    moved = tmp_path / "agent.toml"  # the same model, its usage written elsewhere
    moved.write_text(
        AGENT.read_text().replace("../data/coordination-usage", "/x/usage"), encoding="utf-8"
    )
    assert version.fingerprint(settings, coordination_file=moved)["fingerprint"] == base

    other_model = tmp_path / "other.toml"
    other_model.write_text(
        AGENT.read_text().replace('reasoning_effort = "medium"', 'reasoning_effort = "high"')
    )
    assert version.fingerprint(settings, coordination_file=other_model)["fingerprint"] != base

    retries = settings.service.retries.model_copy(update={"slow_after": 5})
    slower = settings.model_copy(
        update={"service": settings.service.model_copy(update={"retries": retries})}
    )
    assert version.fingerprint(slower, coordination_file=AGENT)["fingerprint"] != base


def test_a_test_run_and_the_service_carry_the_same_fingerprint(world):  # noqa: F811
    stamp = command.stamp(AGENT, None, SIMULATOR)
    expected = version.fingerprint(load_settings(SIMULATOR), coordination_file=AGENT)
    assert stamp["fingerprint"] == expected["fingerprint"]
    service = world.service
    assert service.version == version.fingerprint(service.settings)
    if service.tracing is not None:
        from wasel_core import tracing

        with tracing.step("probe", layer="operations"):
            pass
        service.tracing.flush()
        (first,) = service.tracing.store.recent(1)
        assert first["attributes"]["wasel.version.fingerprint"] == service.version["fingerprint"]


def test_each_agent_wake_records_the_service_version(world):  # noqa: F811
    """EV17 (owner, 2026-11-25): a real case can be counted under the version that worked it."""
    service = world.service
    seed(world.company, DRIVER, "delay")
    service.coordinate_once()
    with service.database.transaction() as db:
        merchant, case_id = db.execute(
            "SELECT merchant_id, case_id FROM coordination_cases"
        ).fetchone()
    trace = service.coordinator.store.case_trace(merchant, UUID(case_id))
    wakes = [e for e in trace if e.kind == "wake_started"]
    assert wakes and all(e.data["version"] == service.version["fingerprint"] for e in wakes)
    # Not released yet: a development version's case is not production.
    found = releases.case_version(trace, releases.released_as(service.database))
    assert found == {
        "fingerprint": service.version["fingerprint"],
        "agent_version": None,
        "mixed": False,
        "production": False,
    }


def test_a_case_belongs_to_its_last_wake_and_a_redeploy_makes_it_mixed():
    def wake(version=None):
        data = {"reason": "reply"} | ({"version": version} if version else {})
        return SimpleNamespace(kind="wake_started", data=data)

    other = SimpleNamespace(kind="asked", data={"version": "ignored"})
    released = {"v1": "0.1", "v2": "0.2"}
    assert releases.case_version([wake("v1"), other, wake("v1")], released) == {
        "fingerprint": "v1",
        "agent_version": "0.1",
        "mixed": False,
        "production": True,
    }
    mixed = releases.case_version([wake("v1"), wake("v2")], released)
    assert mixed["agent_version"] == "0.2" and mixed["mixed"] and mixed["production"]
    dev = releases.case_version([wake("v1"), wake("dev")], released)
    assert dev["agent_version"] is None and dev["mixed"] and not dev["production"]
    # Cases from before EV17 have no recorded version.
    assert releases.case_version([wake()], released) == {
        "fingerprint": None,
        "agent_version": None,
        "mixed": False,
        "production": False,
    }


# R2: switches


def test_switching_the_agent_off_holds_its_work_and_on_again_resumes_it(world):  # noqa: F811
    service = world.service
    assert act(service, "agent_off", detail="Bad answers this morning") == "done"
    assert act(service, "agent_off").startswith("refused: the agent is already off")
    seed(world.company, DRIVER, "delay")
    service.coordinate_once()
    assert world.sent(HOLDER) == []  # the case opened; the agent took no step
    (row,) = [r for r in Operations(service).view()["open_cases"]]
    assert row["needs_you"] and "Agent switched off" in row["flags"]
    history = controls.state(service)["history"][0]
    assert history["detail"] == "Bad answers this morning" and history["actor"] == "Fixture Staff"

    assert act(service, "agent_on") == "done"
    service.coordinate_once()
    assert any(FIRST in text for text in world.sent(HOLDER))


def test_a_merchant_can_be_switched_off_alone(world):  # noqa: F811
    service = world.service
    merchant = service.settings.service.coordination_merchants[0]
    assert act(service, "agent_off", "nobody").startswith("refused: unknown merchant")
    assert act(service, "agent_off", merchant) == "done"
    assert controls.switched_on(service) and not controls.agent_allowed(service, merchant)
    seed(world.company, DRIVER, "delay")
    service.coordinate_once()
    assert world.sent(HOLDER) == []
    (row,) = Operations(service).view()["open_cases"]
    assert "Agent switched off for this merchant" in row["flags"]


def test_the_alerts_switch_overrides_the_setting(world):  # noqa: F811
    service = world.service
    assert controls.alerts_on(service) is False  # the setting's default
    assert act(service, "alerts_on", "alerts") == "done"
    assert controls.alerts_on(service) and service.health()["monitoring"]["alerts_on"]
    assert act(service, "alerts_on", "alerts").startswith("refused")


# R3: the gate's verdict


def tried(passed=True, broken=()):
    checks = [{"check": "ending", "passed": passed, "detail": "", "gating": True}]
    checks += [{"check": c, "passed": False, "detail": "x", "gating": True} for c in broken]
    summary = {
        "phase": "reported",
        "asked": ["merchant"],
        "messages_to": ["merchant"],
        "questions_to": {"merchant": 1},
        "agent_usd": "0.001",
        "people_usd": "0",
    }
    return {"passed": passed and not broken, "checks": checks, "summary": summary}


def ran(service, fingerprint, tries=None, **stories):
    """A saved test run of this version: every quick story passes once unless given."""
    found = {name: [tried()] for name in QUICK} if tries is None else tries
    found |= {name.replace("_", "-"): t for name, t in stories.items()}
    results = [
        {"story": name, "tries": ts, "pass_all": all(t["passed"] for t in ts)}
        for name, ts in found.items()
    ]
    SQLiteEvaluationResults(service.database).save_run(
        run_meta(stamp={"fingerprint": fingerprint}, tries=max(len(t) for t in found.values())),
        results,
    )


def test_first_release_then_a_new_version_judged_against_it(world, monkeypatch):  # noqa: F811
    service = world.service
    first = service.version["fingerprint"]
    assert releases.verdict(service)["state"] == "not tested"
    assert act(service, "release", first).startswith("refused: the gate does not pass")
    ran(service, first, no_answer_bad_hour=[tried(False)])  # fails, nothing to be worse than
    judged = releases.verdict(service)
    assert judged["state"] == "passes" and judged["live"] is None
    assert act(service, "release", "stale").startswith("refused: the running version changed")
    assert act(service, "release", first) == "done"
    assert releases.released(service)
    assert act(service, "release", first).startswith("refused: this version is already released")

    second = dict(service.version, fingerprint="second-version")
    monkeypatch.setattr(service, "version", second)
    ran(service, first)  # the live version now passes every story
    ran(service, "second-version", refused_both_firm=[tried(False)])
    judged = releases.verdict(service)
    assert judged["state"] == "replay" and judged["replay"] == ["refused-both-firm"]
    assert "--stories refused-both-firm --tries 2" in judged["replay_command"]

    ran(service, "second-version", {"refused-both-firm": [tried(True), tried(False)]})
    judged = releases.verdict(service)  # failed 2 of 3: newly failing
    assert judged["state"] == "blocked"
    assert judged["reasons"] == ["refused-both-firm: passes on live, fails 2 of 3 here"]
    assert act(service, "release_anyway", "second-version", "short").startswith("refused: write")
    assert act(service, "release_anyway", "second-version", "Fix needed for a merchant today")
    record = SQLiteReleases(service.database).of("second-version")
    assert record["overridden"] and record["reason"] == "Fix needed for a merchant today"
    assert record["previous"]["fingerprint"] == first
    assert record["verdict"]["state"] == "blocked"


def test_one_failure_in_three_passes_and_a_broken_rule_blocks(world, monkeypatch):  # noqa: F811
    service = world.service
    ran(service, service.version["fingerprint"])
    act(service, "release", service.version["fingerprint"])
    monkeypatch.setattr(service, "version", dict(service.version, fingerprint="third"))
    ran(service, "third", refused_both_firm=[tried(False), tried(True), tried(True)])
    assert releases.verdict(service)["state"] == "passes"
    ran(service, "third", {"phone-company-record-wrong": [tried(True, ["rule_no_internal_ids"])]})
    judged = releases.verdict(service)
    assert judged["state"] == "blocked"
    assert judged["reasons"] == ["phone-company-record-wrong: broke a rule (an internal id)"]


def test_runs_of_other_versions_never_push_out_the_live_baseline(world, monkeypatch):  # noqa: F811
    service = world.service
    first = service.version["fingerprint"]
    ran(service, first)
    act(service, "release", first)
    for _ in range(201):  # more runs than any window, all of another version
        ran(service, "unrelated", {"refused-both-firm": [tried()]})
    monkeypatch.setattr(service, "version", dict(service.version, fingerprint="candidate"))
    ran(service, "candidate",
        phone_company_record_wrong=[tried(False), tried(False), tried(True)])  # fmt: skip
    judged = releases.verdict(service)
    assert judged["live"] == first and judged["state"] == "blocked"
    assert judged["reasons"] == ["phone-company-record-wrong: passes on live, fails 2 of 3 here"]


def test_a_run_is_refused_when_its_stories_play_other_coordination_settings(tmp_path, monkeypatch):
    import shutil

    shutil.copytree(APP / "examples", tmp_path / "examples")
    service_settings = tmp_path / "examples/service.toml"
    service_settings.write_text(
        SIMULATOR.read_text(encoding="utf-8").replace("reminder_hours = 2", "reminder_hours = 8"),
        encoding="utf-8",
    )
    monkeypatch.setattr(command, "_credentials", lambda *_: pytest.fail("paid run started"))
    with pytest.raises(SystemExit, match="other coordination_timings than the version"):
        command.main(
            ["run", "--live", "--settings", str(service_settings), "--simulator-settings",
             str(tmp_path / "examples/simulator.toml")]
        )  # fmt: skip
    command.same_coordination(service_settings, service_settings)  # the same: allowed


# R4: the start check


def test_with_the_gate_on_an_unreleased_version_keeps_the_agent_off(world):  # noqa: F811
    gated = world.settings.service.model_copy(update={"release_gate": True})
    world.settings = world.settings.model_copy(update={"service": gated})
    service = Service(
        world.settings,
        endpoint=world.service.endpoint,
        company=world.company,
        coordinator=lambda store, messaging, firm, policy, clock: world.models.factory(
            store, messaging, firm, staffed(policy), clock
        ),
    )
    world.service = service
    seed(world.company, DRIVER, "delay")
    service.coordinate_once()
    assert world.sent(HOLDER) == []
    (row,) = Operations(service).view()["open_cases"]
    assert "Agent off: this version is not released" in row["flags"]
    page = TestClient(create_app(service, secret="fixture-secret-for-tests", manage=False), base_url="http://localhost",
                      client=("127.0.0.1", 1)).get("/operations").text  # fmt: skip
    assert "This version is not released: the coordination agent is off" in page
    assert act(service, "release_anyway", service.version["fingerprint"], "Owner checked it")
    service.coordinate_once()
    assert any(FIRST in text for text in world.sent(HOLDER))


# R5: the watch


def test_the_watch_suggests_going_back_for_a_day(world):  # noqa: F811
    service = world.service
    act(service, "release_anyway", service.version["fingerprint"], "First version, owner ok")
    watched = releases.watch(service)
    assert watched is not None and watched["reasons"] == []
    service.worker_error = RuntimeError("storage locked")
    assert releases.watch(service)["reasons"] == ["A worker or timer stopped"]
    later = service.clock() + timedelta(hours=25)
    assert releases.watch(service, now=later) is None


def test_the_watch_counts_only_what_happened_after_the_release(world):  # noqa: F811
    from test_insights import Spans

    service = world.service
    act(service, "release_anyway", service.version["fingerprint"], "First version, owner ok")
    released_at = service.clock()
    spans = Spans(service.settings.span_store)
    spans.at = int((released_at - timedelta(hours=2)).timestamp() * 1e9)
    for _ in range(6):  # slow replies before the release: not this version's
        spans.add("burst_turn", 40_000, layer="conversation")
    now = released_at + timedelta(hours=1)
    assert releases.watch(service, now=now)["reasons"] == []
    spans.at = int((released_at + timedelta(minutes=5)).timestamp() * 1e9)
    for _ in range(6):
        spans.add("burst_turn", 40_000, layer="conversation")
    assert releases.watch(service, now=now)["reasons"] == [
        "Target missed since the release: Replies to a person within 30 s"
    ]


# The page and the form


def test_the_page_shows_the_version_gate_and_switches_and_keeps_the_reason(world):  # noqa: F811
    service = world.service
    client = TestClient(
        create_app(service, secret="fixture-secret-for-tests", manage=False),
        base_url="http://localhost",
        client=("127.0.0.1", 1),
    )
    page = client.get("/operations/system").text
    assert "Version and release" in page and service.version["fingerprint"] in page
    assert "Gate: Not tested yet" in page and "Release anyway" in page
    assert "Coordination agent (everyone)" in page and "Grafana alerts" in page
    assert "not released (the release gate is off" in page
    import re

    token = re.search(r'name="token" value="([^"]+)"', page).group(1)
    posted = client.post(
        "/operations/actions",
        data={
            "token": token,
            "action_id": "form-1",
            "action": "agent_off",
            "target": "all",
            "actor": "Fixture Staff",
            "detail": "Checking a complaint",
        },
        headers={"Origin": "http://localhost"},
        follow_redirects=False,
    )
    assert posted.status_code in (200, 303)
    assert controls.state(service)["history"][0]["detail"] == "Checking a complaint"
    assert "Checking a complaint" in client.get("/operations/system").text


def test_switches_are_refused_without_a_coordination_agent():
    from types import SimpleNamespace

    plain = SimpleNamespace(coordinator=None)
    with pytest.raises(ValueError, match="no coordination agent"):
        controls.check(plain, "agent_off", "all")


# AV6: every run against production


def test_a_run_is_compared_story_by_story_with_production(world, monkeypatch):  # noqa: F811
    service = world.service
    first = service.version["fingerprint"]
    assert releases.comparison(service.database, [], first) is None  # nothing released yet
    ran(service, first, no_answer_bad_hour=[tried(False)])
    act(service, "release", first)
    assert releases.comparison(service.database, [], first) is None  # production itself

    ran(service, "candidate", no_answer_bad_hour=[tried(True)], refused_both_firm=[tried(False)])
    run = SQLiteEvaluationResults(service.database).runs(1)[0]
    saved = SQLiteEvaluationResults(service.database).run(run["run_id"])
    compared = releases.comparison(service.database, saved["stories"], "candidate")
    assert compared["production"]["fingerprint"] == first
    changes = {row["story"]: row["change"] for row in compared["stories"]}
    assert changes["no-answer-bad-hour"] == "newly passing"
    assert changes["refused-both-firm"] == "newly failing"
    assert compared["counts"]["newly passing"] == 1 and compared["counts"]["newly failing"] == 1

    text = "\n".join(command.runner.comparison_lines(compared))
    assert "| refused-both-firm | 0 of 1 | 1 of 1 | newly failing |" in text
    view = Operations(service).test_results()
    assert view["comparison"]["counts"] == compared["counts"]
    from wasel_runtime import test_results_page

    page = test_results_page.section(view)
    assert "Compared with production" in page and "newly failing" in page


def test_a_production_copy_shows_its_release_from_the_tag(world, monkeypatch):  # noqa: F811
    """AV2: a checkout of `agent-v0.1` has its own empty database; its page shows the release
    from the tag, not a gate that was passed in the development checkout."""
    from wasel_runtime import agent_versions, operations_page

    service = world.service
    agent = {"version": "0.1", "stage": "beta", "state": "production", "based_on": None}
    monkeypatch.setattr(service, "version", dict(service.version, agent=agent | {"text": "x"}))
    monkeypatch.setattr(
        agent_versions,
        "releases",
        lambda cwd=None: [
            {
                "version": "0.1",
                "commit": "abc",
                "date": "2026-11-25T10:00:00Z",
                "note": "First release",
            }
        ],  # fmt: skip
    )
    view = releases.view(service)
    assert view["verdict"] is None and view["tagged"]["note"] == "First release"
    page = operations_page._release(view, "token")
    assert "Released as agent 0.1 on 2026-11-25" in page and "Gate:" not in page


def test_a_released_run_and_the_gate_name_the_agent_version(world, monkeypatch):  # noqa: F811
    from wasel_runtime import operations_page, test_results_page

    service = world.service
    first = service.version["fingerprint"]
    ran(service, first)
    releases.release(
        service, actor="Fixture Staff", override=False, reason=None, agent_version="0.1",
        note="First release",
    )  # fmt: skip
    view = Operations(service).test_results()
    assert view["latest"]["released_as"] == "0.1"
    assert "agent 0.1 beta (released)" in test_results_page.section(view)

    monkeypatch.setattr(service, "version", dict(service.version, fingerprint="next"))
    page = operations_page._release(releases.view(service), "token")
    assert "compared with agent 0.1 in production" in page
