"""Operations monitoring plan steps 4–6 (owner, 2026-12-03): the judge sample of closed cases
under its weekly cap, leading signs and case mix, the six new alerts and the 6-hour burn tier,
the local alert check, and the Weekly review. Offline: the judge is a stand-in; no model call."""

import json
import tomllib
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from test_coordination_records import DRIVER
from test_coordination_staff import seed
from test_insights import Spans
from test_service_coordination import world  # noqa: F401  (fixture)
from test_spaces import client

from wasel_runtime import (
    case_sample,
    grafana,
    metrics,
    monitoring,
    quality_signals,
    releases,
    spaces,
    targets,
)
from wasel_runtime.geography.settings import load_geo_settings

ROOT = Path(__file__).parents[2]
NOW = datetime(2026, 12, 3, 12, tzinfo=UTC)


class StandInJudge:
    """A panel member that answers at once: `result` and its reported cost per call."""

    def __init__(self, result="clean pass", cost="0.02", faults=()):
        self.settings = load_geo_settings(ROOT / "examples/scorecard-judge.toml")
        self.result, self.cost, self.faults = result, cost, list(faults)
        self.asked = []

    async def judge_sheet(self, item, story, questions=None):
        self.asked.append((item, story, questions))
        return {"id": item["id"], "story": item["story"], "try": 0, "code_passed": True,
                "result": self.result, "faults": self.faults, "style": [], "details": {},
                "cost_usd": self.cost, "error": None}  # fmt: skip


def closed_row(n: int, **kw) -> dict:
    row = {"id": str(uuid4()), "merchant_id": "m", "version": "0.2", "closed_at": NOW
           - timedelta(hours=n + 1), "staff": False, "reopened": False, "safety": 0}  # fmt: skip
    return row | kw


def fake_cases(monkeypatch, rows):
    monkeypatch.setattr(case_sample, "_rows", lambda service, start, end: rows)
    monkeypatch.setattr(
        case_sample,
        "judge_item",
        lambda service, row: {"id": row["id"], "story": "real case", "try": 0,
                              "payload": {"play": row["id"], "code_checks": [], "timeline": [
                                  {"at": "12-03 10:00", "who": "To Driver", "text": "Hi"}]}},
    )  # fmt: skip


def test_the_sample_takes_every_risky_case_and_a_fixed_fifth_of_the_rest():
    assert case_sample.why_graded(closed_row(1, staff=True)) == "staff"
    assert case_sample.why_graded(closed_row(1, reopened=True)) == "reopened"
    assert case_sample.why_graded(closed_row(1, safety=2)) == "safety"
    assert case_sample.why_graded(closed_row(1, closed_at=None, staff=True)) is None
    ids = [str(uuid4()) for _ in range(2000)]
    share = sum(case_sample.picked(i) for i in ids) / len(ids)
    assert 0.17 < share < 0.23
    assert all(case_sample.picked(i) == case_sample.picked(i) for i in ids[:50])  # fixed


def test_grading_stops_at_the_weekly_cap_and_the_page_says_so(world, monkeypatch):  # noqa: F811
    service = world.service
    rows = [closed_row(n, staff=True) for n in range(12)]
    fake_cases(monkeypatch, rows)
    members = [StandInJudge(cost="0.05") for _ in range(3)]
    done = case_sample.grade(service, members, now=NOW, cap=Decimal("0.60"))
    assert done["stopped"] == "cap" and 0 < done["graded"] < 12
    assert done["spent_usd"] <= Decimal("0.60")  # the cap is never passed
    # Each member got the real-case answer box and only the questions that need no story.
    _, story, questions = members[0].asked[0]
    assert "Real case" in story["answer_box"][0]
    assert {q["id"] for q in questions} <= set(case_sample.QUESTIONS)
    shown = case_sample.view(service, now=NOW)
    assert shown["capped"] and shown["waiting"] == 12 - done["graded"]
    page = client(service).get("/operations/quality").text
    assert "Grading stopped: this week" in page and "Judge sample of closed cases" in page
    # A new week starts with a fresh allowance.
    again = case_sample.grade(service, members, now=NOW + timedelta(days=7), cap=Decimal("0.60"))
    assert again["graded"] >= 1 and again["week"] != done["week"]


def test_an_unreported_cost_is_charged_at_its_upper_bound(world, monkeypatch):  # noqa: F811
    fake_cases(monkeypatch, [closed_row(1, staff=True)])
    members = [StandInJudge(cost="0") for _ in range(3)]
    item = case_sample.judge_item(world.service, closed_row(1))
    bound = case_sample.upper_usd(item, members)
    done = case_sample.grade(world.service, members, now=NOW)
    assert done["graded"] == 1 and done["spent_usd"] == bound > 0


def test_a_judge_that_cannot_be_reached_stops_without_charging(world, monkeypatch):  # noqa: F811
    fake_cases(monkeypatch, [closed_row(1, staff=True)])
    members = [StandInJudge(result=None, cost="0") for _ in range(3)]
    for m in members:
        m.judge_sheet = _failing(m)
    done = case_sample.grade(world.service, members, now=NOW)
    assert done["graded"] == 0 and done["stopped"].startswith("judge unavailable")
    assert done["spent_usd"] == 0


def _failing(member):
    async def judge_sheet(item, story, questions=None):
        return {"id": item["id"], "story": "x", "try": 0, "result": None, "faults": [],
                "style": [], "cost_usd": "0", "error": "missing_credentials"}  # fmt: skip

    return judge_sheet


def test_a_majority_failure_counts_against_the_live_release(world, monkeypatch):  # noqa: F811
    rows = [closed_row(n, staff=True) for n in range(6)]
    fake_cases(monkeypatch, rows)
    members = [StandInJudge("fail", faults=["6"]), StandInJudge("fail", faults=["6"]),
               StandInJudge("clean pass")]  # fmt: skip
    case_sample.grade(world.service, members, now=NOW)
    share = case_sample.recent_share(world.service, now=NOW)
    assert share["whole"] == 6 and share["share"] == 0
    page = client(world.service).get("/operations/quality").text
    assert "Wrote as fact what nobody gave" in page and "More than 10 points below" in page


def test_a_real_case_reads_as_the_judge_expects(world):  # noqa: F811
    service = world.service
    seed(world.company, DRIVER, "delay")
    service.coordinate_once()
    releases.release(service, actor="Fixture Staff", override=True, reason="fixture: no test run",
                     agent_version="0.1", note="First release")  # fmt: skip
    rows, _ = spaces._case_rows(service, service.clock() - timedelta(days=1), service.clock())
    (row,) = rows
    item = case_sample.judge_item(service, row)
    whos = {e["who"] for e in item["payload"]["timeline"]}
    assert "Company record" in whos and any(w.startswith("To ") for w in whos)
    assert row["signs"]["wakes"] >= 1 and row["language"] in ("No reply", "English", "Arabic")
    assert {q["id"] for q in case_sample.questions_for(item)} <= {"5", "6", "7"}


def test_signs_and_mix_are_counted_per_case():
    trace = [SimpleNamespace(kind=k, data={}) for k in
             ("case_wake_started", "case_wake_started", "case_tool_refused", "reader_rejected",
              "case_wake_failed")]  # fmt: skip
    thread = uuid4()

    def sent(text):
        return SimpleNamespace(dedupe_key="x", thread_id=thread,
                               request=SimpleNamespace(text=text))  # fmt: skip

    found = quality_signals.signs(trace, [sent("Where is it?"), sent("Where is it ?"), sent("ok")])
    assert found == {"wakes": 2, "questions": 2, "repeats": 1, "refused": 1, "rejected": 1,
                     "retries": 1}  # fmt: skip
    rows = [{"trigger": "delay", "language": "English"}] * 8 + [
        {"trigger": "late_pickup", "language": "Arabic"}
    ] * 2
    mix = quality_signals.case_mix(rows)
    assert mix["untuned"] == {"late_pickup": 2} and mix["untuned_share"] == 0.2
    assert ("late_pickup", 2, 0, True) in mix["kinds"]
    assert mix["tuning_stories"] >= 50


def test_six_new_alerts_and_the_six_hour_tier_read_numbers_the_app_sends():
    spec = grafana.load()
    keys = {a["key"] for a in spec["alert"]}
    new = {"needs-you-waiting", "checks-overdue", "target-burning", "quality-drift",
           "judge-trust", "case-mix-moved", "cost-per-solved"}  # fmt: skip
    assert new <= keys and set(monitoring.LOCAL) == keys
    for key in new:
        assert metrics.alert_description(key), key
    numbers = {
        "workers": {"w": 1}, "errors": 0, "queues": {"unsent_messages": 0},
        "rule_broken_waiting": 0, "stuck_cases": 0, "rollback_suggested": 0,
        "needs_you_oldest_hours": 3.0, "overdue_oldest_minutes": 10.0, "quality_drift": 1,
        "judge_trust": 13 / 15, "untuned_kind_share": 0.1, "cost_over_target_days": 3,
        "targets": {"6h": {"reply": {"enough": True, "burn": 7.0}}},
    }  # fmt: skip
    firing = {a["key"] for a in monitoring.local_alerts(numbers, spec) if a["firing"]}
    assert firing == {"needs-you-waiting", "quality-drift", "judge-trust", "case-mix-moved",
                      "cost-per-solved", "target-burning"}  # fmt: skip
    quiet = monitoring.local_alerts({}, spec)
    assert not any(a["firing"] for a in quiet)
    assert {a["key"] for a in quiet if not a["local"]} >= {"provider-failing", "spend-spike"}


def test_waits_measure_the_longest_needs_you_and_the_most_overdue_check():
    rows = [
        {"needs_you": True, "waiting_since": {"Staff": NOW - timedelta(hours=3)}, "since": None,
         "opened_at": NOW - timedelta(days=1), "next_check": None},
        {"needs_you": False, "waiting_since": {}, "since": None, "opened_at": NOW,
         "next_check": NOW - timedelta(minutes=45)},
    ]  # fmt: skip
    found = monitoring.waits(rows, NOW)
    assert found == {"needs_you_oldest_hours": 3.0, "overdue_oldest_minutes": 45.0}
    assert monitoring.waits([], NOW) == {"needs_you_oldest_hours": 0.0,
                                         "overdue_oldest_minutes": 0.0}  # fmt: skip


def test_six_slow_hours_put_a_target_at_risk(tmp_path):
    later = datetime(2026, 11, 22, 20, tzinfo=UTC)
    spans = Spans(tmp_path / "spans.sqlite3")
    spans.at = int((later - timedelta(hours=20)).timestamp() * 1e9)
    for _ in range(900):
        spans.add("burst_turn", 1_000, layer="conversation")
    spans.at = int((later - timedelta(hours=3)).timestamp() * 1e9)
    for n in range(50):  # 6 hours: 15 of 50 slow (burn 6), the last hour: none
        spans.add("burst_turn", 40_000 if n < 16 else 1_000, layer="conversation")
    found = targets.windows(tmp_path / "spans.sqlite3", None, later)
    assert found["6h"]["reply"]["burn"] > targets.SLOW_BURN and found["24h"]["reply"]["burn"] < 1
    assert found["1h"]["reply"]["events"] == 0
    lines = {line["key"]: line for line in targets.status(tmp_path / "spans.sqlite3", None, later)}
    assert lines["reply"]["state"] == "at risk"


def test_alert_numbers_and_the_quality_and_weekly_pages(world):  # noqa: F811
    service = world.service
    seed(world.company, DRIVER, "delay")
    service.coordinate_once()
    releases.release(service, actor="Fixture Staff", override=True, reason="fixture: no test run",
                     agent_version="0.1", note="First release")  # fmt: skip
    found = spaces.alert_numbers(service)
    assert found["judge_trust"] == metrics.JUDGE_TRUST["agree"] / metrics.JUDGE_TRUST["plays"]
    assert found["quality_drift"] == 0 and found["cost_over_target_days"] == 0
    numbers = monitoring.service_numbers(service)
    assert {"needs_you_oldest_hours", "untuned_kind_share", "quality_drift"} <= set(numbers)
    web = client(service)
    page = web.get("/operations/quality").text
    for said in ("Leading signs per case", "Drafts rejected", "Case mix against the tuning set",
                 "Judge trust", "87% agreement", "None graded yet",
                 "What is Judge sample?"):  # fmt: skip
        assert said in page, said
    assert page.count("class='hl-card") == 4
    weekly = web.get("/operations/insights/weekly").text
    for said in ("This week against the week before", "Top failure reasons",
                 "Hand-offs that look wrong", "New kinds of case", "Alert rules",
                 "needs-you-waiting", "Proposed tuning stories", "Service weak spots"):  # fmt: skip
        assert said in weekly, said
    assert "var(--red)" not in weekly.split("<main", 1)[1]


def test_the_hosted_playground_sends_service_alerts_only(world):  # noqa: F811
    service = world.service
    seed(world.company, DRIVER, "delay")
    service.coordinate_once()
    quiet = service.settings.service.model_copy(update={"monitoring_case_alerts": False})
    service.settings = service.settings.model_copy(update={"service": quiet})
    numbers = monitoring.service_numbers(service)
    for key in ("needs_you", "rule_broken_waiting", "stuck_cases", "rollback_suggested"):
        assert numbers[key] is None, key
    for key in ("needs_you_oldest_hours", "overdue_oldest_minutes", "quality_drift"):
        assert key not in numbers, key
    assert "workers" in numbers and "queues" in numbers
    hosted = tomllib.loads(
        (Path(__file__).parents[2] / "deploy/playground.toml").read_text(encoding="utf-8")
    )["service"]
    assert hosted["monitoring_alerts"] is True and hosted["monitoring_case_alerts"] is False
    compose = (Path(__file__).parents[2] / "deploy/azure/compose.yml").read_text(encoding="utf-8")
    for name in monitoring.KEY_NAMES:
        assert f"{name}: ${{{name}:-}}" in compose, name


def test_the_command_lists_what_it_would_grade_without_calling(world, monkeypatch, capsys):  # noqa: F811
    fake_cases(monkeypatch, [closed_row(1, staff=True)])
    monkeypatch.setattr(case_sample, "_members", lambda judge, env: [StandInJudge()] * 3)
    monkeypatch.setattr(case_sample, "_service", lambda settings: world.service)
    assert case_sample.main(["grade", "--settings", "unused.toml"]) == 0
    said = capsys.readouterr().out
    assert "Handed to staff" in said and "Nothing was called" in said
    assert (
        not Path(case_sample.path_for(world.service)).exists()
        or json.dumps(case_sample.view(world.service, now=NOW)["graded"]) == "[]"
    )
