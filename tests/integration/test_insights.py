"""Insights and the weekly weakness report (owner, 2026-11-22), on invented spans and cases whose
answers are known: each view, "too few to judge", version comparison, the weekly report, its
timer and command, and the pages."""

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from test_operations_case_views import NOW, saved  # noqa: F401  (fixture)
from test_service import world  # noqa: F401  (fixture)

from wasel_core.domain.coordination import CaseProposal, CoordinationCase
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.errors import MemoryConflict
from wasel_core.memory.insights import SQLiteWeeklyReports
from wasel_runtime import __main__ as admin
from wasel_runtime import insights
from wasel_runtime.tracing.store import SpanStore

START = NOW - timedelta(days=1)
END = NOW + timedelta(days=1)


class Spans:
    """Invented spans written straight into a span store."""

    def __init__(self, path):
        SpanStore(path)  # creates the table
        self.con = sqlite3.connect(path)
        self.at = int(NOW.timestamp() * 1e9)

    def add(self, name, ms, *, trace=None, parent=None, failure=None, layer="agent", **attributes):
        span_id = uuid4().hex[:16]
        trace = trace or uuid4().hex
        self.at += 1_000_000
        attrs = {f"wasel.{k}": v for k, v in attributes.items()}
        if parent is None and "wasel.version.commit" not in attrs:
            attrs["wasel.version.commit"] = "v1"
        self.con.execute(
            "INSERT INTO spans VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                span_id,
                trace,
                parent,
                name,
                layer,
                self.at,
                self.at + int(ms * 1e6),
                "failed" if failure else "ok",
                failure,
                None,
                json.dumps(attrs),
                "[]",
                "[]",
            ),
        )
        self.con.commit()
        return span_id, trace


def view(saved, path):  # noqa: F811
    return insights.build_from(path, saved.service.database, START, END)


def test_top_problems_rank_by_cases_and_mark_small_groups(saved, tmp_path):  # noqa: F811
    spans = Spans(tmp_path / "spans.sqlite3")
    for n in range(6):
        spans.add("model_call:decide", 10, failure="model_provider.timeout", case=f"case-{n % 2}")
    spans.add("company_try", 10, failure="company_api.unavailable", case="case-9")
    problems = view(saved, tmp_path / "spans.sqlite3")["top_problems"]
    assert [p["code"] for p in problems] == ["model_provider.timeout", "company_api.unavailable"]
    first, second = problems
    assert first["steps"] == 6 and first["cases"] == 2 and first["enough"] and first["who"]
    assert len(first["examples"]) == 3 and not second["enough"]


def test_time_shows_typical_and_slowest_and_what_slows_replies(saved, tmp_path):  # noqa: F811
    spans = Spans(tmp_path / "spans.sqlite3")
    for ms in range(1, 101):  # 1..100 ms
        spans.add("router", ms, layer="conversation")
    for _ in range(3):
        spans.add("rare_step", 50)
    for n in range(10):
        span_id, trace = spans.add("burst_turn", 100 + 900 * (n == 9), layer="conversation")
        spans.add("model_call:order", 80 + 800 * (n == 9), trace=trace, parent=span_id)
    found = view(saved, tmp_path / "spans.sqlite3")["time"]
    router = next(s for s in found["steps"] if s["step"] == "router")
    assert (router["typical_ms"], router["p95_ms"], router["p99_ms"]) == (50, 95, 99)
    rare = next(s for s in found["steps"] if s["step"] == "rare_step")
    assert not rare["enough"] and "p95_ms" not in rare
    assert found["replies"] == 10
    assert found["slowest_replies"][0]["step"] == "model_call:order"


def test_money_by_model_and_per_kind_of_case(saved, tmp_path):  # noqa: F811
    spans = Spans(tmp_path / "spans.sqlite3")
    case = str(saved.case.case_id)  # a delay case
    spans.add(
        "agent_call:decide", 5, case=case, cost_usd="0.02", **{"gen_ai.response.model": "luna"}
    )
    spans.con.execute(
        "UPDATE spans SET attributes=json_set(attributes,'$.\"gen_ai.response.model\"','luna')"
    )
    spans.con.commit()
    spans.add("agent_call:write", 5, case=case, cost_usd="0.03")
    money = view(saved, tmp_path / "spans.sqlite3")["money"]
    assert money["total_usd"] == "0.05" and money["calls"] == 2
    (kind,) = money["per_case_kind"]
    assert kind["kind"] == "Delivery delay" and kind["per_case_usd"] == "0.0500"
    assert not kind["enough"]


def proposal(saved, case, state, decided):  # noqa: F811
    """A report on `case`, decided (or not) by the manager; written as the store keeps it."""
    record = CaseProposal(
        case_id=case.case_id,
        text="Report",
        what_happened="Delay",
        proposed_solution="Wait",
        claim_ids=(),
        created_at=case.opened_at + timedelta(hours=2),
    ).model_dump(mode="json")
    if state != "pending":
        record |= {
            "state": state,
            "decided_by": "manager",
            "decided_at": decided.isoformat(),
            "decision_message_id": str(uuid4()),
            "decision_words": "As you see fit.",
        }
    with saved.service.database.transaction(write=True) as con:
        con.execute(
            "INSERT INTO coordination_proposals VALUES (?,?,?,?)",
            (record["proposal_id"], str(case.case_id), state, json.dumps(record)),
        )


def test_stages_and_why_people_stepped_in(saved):  # noqa: F811
    cases = [saved.case] + [saved.opened(f"ORDER-{n}") for n in range(2, 7)]
    for case in cases[:5]:
        proposal(
            saved, case, "approved" if case is cases[0] else "changed", NOW + timedelta(hours=3)
        )
    saved.store.close_case(
        "shop", cases[0].case_id, closed_by="staff", reason="done", at=NOW + timedelta(hours=4)
    )
    saved.store.flag_case("shop", cases[5].case_id, reason="agent_stalled", at=NOW)
    with saved.service.database.transaction(write=True) as con:
        for n in range(5):
            con.execute(
                "INSERT INTO operations_actions (action_id,actor,action,target,result,at) "
                "VALUES (?,?,?,?,?,?)",
                (f"a-{n}", "Fixture Staff", "pause", "x", "done", NOW.isoformat()),
            )
    found = view(saved, None)
    (delay,) = found["stages"]
    assert (delay["cases"], delay["reported"], delay["closed"], delay["open"], delay["stuck"]) == (
        6,
        5,
        1,
        5,
        1,
    )
    assert delay["hours_to_report"] == 2.0 and delay["hours_to_close"] is None  # 1 close: too few
    people = found["stepped_in"]
    assert people["actions"] == [{"what": "Took a conversation over", "count": 5}]
    assert (people["decisions"], people["against"], people["against_share"]) == (5, 4, 80)
    assert not found["traced"] and found["steps"] == 0


def test_versions_flag_a_real_change(saved, tmp_path):  # noqa: F811
    spans = Spans(tmp_path / "spans.sqlite3")
    for _ in range(10):
        spans.add("burst_turn", 100, layer="conversation", **{"version.commit": "old"})
    for n in range(10):
        spans.add(
            "burst_turn",
            100,
            layer="conversation",
            failure="model_provider.timeout" if n < 5 else None,
            **{"version.commit": "new"},
        )
    found = view(saved, tmp_path / "spans.sqlite3")["versions"]
    assert [v["version"] for v in found["versions"]] == ["old", "new"]
    assert found["versions"][1]["failures_per_100"] == 50.0
    # From zero failures there is no ratio; the reply time did not change.
    assert found["changes"] == []


def test_the_weekly_report_is_due_after_monday_eight_beirut():
    sunday = datetime(2026, 11, 22, 20, tzinfo=UTC)
    monday_early = datetime(2026, 11, 23, 5, 59, tzinfo=UTC)  # 07:59 Beirut
    monday_late = datetime(2026, 11, 23, 6, 1, tzinfo=UTC)  # 08:01 Beirut
    assert insights.due_week(sunday) == date(2026, 11, 9)
    assert insights.due_week(monday_early) is None
    assert insights.due_week(monday_late) == date(2026, 11, 16)


def test_weekly_report_picks_weak_spots_with_change_and_next_steps(saved, tmp_path):  # noqa: F811
    spans = Spans(tmp_path / "spans.sqlite3")
    for n in range(8):
        spans.add("model_call:decide", 10, failure="config.missing_credentials", case=f"c{n}")
    monday = date(2026, 11, 16)
    report = insights.weekly_report(
        tmp_path / "spans.sqlite3", saved.service.database, monday, made_at=NOW
    )
    assert report["week"] == "2026-11-16" and report["steps"] == 8
    (spot,) = report["weak_spots"]
    assert spot["next_step"] == insights.NEXT_STEP["us"]
    assert spot["change"] == "new this week" and spot["examples"]
    empty = insights.weekly_report(None, saved.service.database, date(2026, 10, 5), made_at=NOW)
    assert empty["weak_spots"] == [] and empty["steps"] == 0


def test_the_service_keeps_one_report_per_week(world, tmp_path):  # noqa: F811
    service = world.service
    world.now = datetime(2026, 11, 23, 7, tzinfo=UTC)  # Monday 09:00 Beirut
    assert service.weekly_once() == "2026-11-16"
    assert service.weekly_once() is None  # already kept
    kept = SQLiteWeeklyReports(service.database).weeks()
    assert [w["week"] for w in kept] == ["2026-11-16"]
    with pytest.raises(MemoryConflict), service.database.transaction(write=True) as con:
        con.execute("UPDATE insights_weekly SET made_at='x'")


def settings_copy(tmp_path):
    """The example settings, copied with the files they name, so the copy's data lives in
    `tmp_path/data`."""
    import shutil
    from pathlib import Path

    app = Path(admin.__file__).resolve().parents[2]
    shutil.copytree(app / "examples", tmp_path / "examples")
    return tmp_path / "examples/simulator.toml"


def test_the_command_makes_a_week_on_demand_once(tmp_path, capsys):
    settings = settings_copy(tmp_path)
    SQLiteDatabase.initialize(tmp_path / "data/wasel.sqlite3", dataset="synthetic")
    args = ["--settings", str(settings), "insights-weekly", "--week", "2026-11-16"]
    assert admin.main(args) == 0
    assert json.loads(capsys.readouterr().out)["made"] is True
    assert admin.main(args) == 0
    assert json.loads(capsys.readouterr().out)["made"] is False
    assert admin.main(["--settings", str(settings), "insights-weekly", "--week", "2026-11-17"]) == 1
    assert "must be a Monday" in capsys.readouterr().err


def test_the_pages_are_local_and_show_the_views(saved, world):  # noqa: F811
    """EV19: the Insights views live on Outcomes (was Production agent) and Service health."""
    world.now = datetime(2026, 11, 23, 7, tzinfo=UTC)
    moved = saved.client.get("/operations/insights", follow_redirects=False)
    assert moved.status_code == 308 and moved.headers["location"] == "/operations/outcomes"
    production = saved.client.get("/operations/outcomes")
    assert production.status_code == 200
    for title in ("Where cases get stuck", "Why people stepped in", "Case flow"):
        assert title in production.text
    assert "test runs are on Testing and releases" in production.text
    assert "Needs review" in saved.client.get("/operations/quality").text
    assert saved.client.get("/operations/outcomes?days=30").status_code == 200
    assert saved.client.get("/operations/outcomes?days=3").status_code == 422
    # The old address keeps its query (operations monitoring plan, 2026-12-03).
    old = saved.client.get("/operations/production?days=30", follow_redirects=False)
    assert old.status_code == 308 and old.headers["location"] == "/operations/outcomes?days=30"
    health = saved.client.get("/operations/health").text
    for title in ("Top problems", "Where time goes", "Version against version"):
        assert title in health
    assert "No report yet" in saved.client.get("/operations/insights/weekly").text
    saved.service.weekly_once()
    weekly = saved.client.get("/operations/insights/weekly").text
    assert "week of 16 Nov 2026" in weekly
    assert "23 Nov 09:00" in weekly and "Sunday 23 November 2026" not in weekly
    assert "Monday 23 November 2026, 09:00:00 Beirut" in weekly
    assert "href='/operations/insights/weekly?week=2026-11-16'>Week of 16 Nov 2026</a>" in weekly
    assert saved.client.get("/operations/insights/weekly?week=2020-01-06").status_code == 404
    assert "/operations/outcomes" in saved.client.get("/operations").text
    from fastapi.testclient import TestClient

    remote = TestClient(saved.app, base_url="http://localhost", client=("192.0.2.7", 50000))
    for path in ("/operations/testing", "/operations/outcomes", "/operations/quality",
                 "/operations/health"):  # fmt: skip
        assert remote.get(path).status_code == 403
    assert remote.get("/operations/insights/weekly").status_code == 403


def test_cases_count_by_period(saved):  # noqa: F811
    old = saved.opened("ORDER-OLD")
    saved.store.close_case("shop", old.case_id, closed_by="staff", reason="done", at=NOW)
    later = insights.build_from(
        None, saved.service.database, NOW + timedelta(days=10), NOW + timedelta(days=17)
    )
    assert [s["cases"] for s in later["stages"]] == [1]  # only the open one
    assert isinstance(CoordinationCase, type)
