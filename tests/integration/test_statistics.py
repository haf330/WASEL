"""ST1–ST4 (owner, 2026-11-25): the Statistics page draws the numbers as charts for a day,
7 days or 30 days, from saved test runs, cases and recorded steps. No model call."""

from datetime import timedelta

from fastapi.testclient import TestClient
from test_operations_case_views import saved  # noqa: F401  (fixture)
from test_releases import ran, tried
from test_service_coordination import world  # noqa: F401  (fixture)

from wasel_runtime import charts, releases, statistics, statistics_page
from wasel_runtime.http import create_app


def test_charts_say_their_numbers_in_words_and_never_use_red_for_a_plain_value():
    figure = charts.bars("Cases opened", [("01 Nov", 2, "2"), ("02 Nov", 0, "0")])
    assert "<desc" in figure and "01 Nov: 2; 02 Nov: 0" in figure
    assert "var(--red)" not in figure
    assert "None in this period" in charts.bars("Cases closed", [("01 Nov", 0, "0")])
    grid = charts.grid("Each story", ["a", "b"], ["0.1"], {("a", "0.1"): True, ("b", "0.1"): False})
    assert "✓" in grid and "✗" in grid and "a: 0.1 passes; b: 0.1 fails" in grid
    ring = charts.donut("How cases stand", [("Needs you", 1, "needs"), ("Open", 3, "muted")])
    assert "Needs you: 1 (25%)" in ring


def test_buckets_are_hours_for_a_day_and_days_otherwise():
    from datetime import UTC, datetime

    end = datetime(2026, 11, 25, 10, 30, tzinfo=UTC)
    assert len(statistics.buckets(end, 1)) == 24
    days = statistics.buckets(end, 7)
    assert len(days) == 7 and days[-1][2] == "25 Nov"


def test_agent_quality_follows_versions_and_the_page_draws_every_group(world):  # noqa: F811
    service = world.service
    first = service.version["fingerprint"]
    ran(service, first, no_answer_bad_hour=[tried(False)])
    releases.release(
        service, actor="Fixture Staff", override=False, reason=None, agent_version="0.1",
        note="First release",
    )  # fmt: skip
    ran(service, "next-version", no_answer_bad_hour=[tried(True)])

    view = statistics.view(service, span="7d")
    quality = view["quality"]
    assert quality["runs"] == 2
    assert quality["versions"][0] == "0.1" and len(quality["versions"]) == 2
    total = len(releases.gate_stories())
    assert quality["pass_rate"][0]["passed"] == total - 1
    assert quality["cells"][("no-answer-bad-hour", "0.1")] is False
    assert quality["reasons"]["0.1"]["Wrong ending"] == 1

    later = statistics.view(service, span="1d", now=service.clock() + timedelta(days=3))
    assert later["quality"]["runs"] == 0  # outside the last day

    page = statistics_page.page(view, "")
    for title in ("Agent quality", "Case outcomes", "Cost and reliability"):
        assert title in page
    assert "Stories passing, by agent version" in page and "simulated" not in page.lower()


def test_the_page_is_served_for_each_period_and_refuses_others(world):  # noqa: F811
    client = TestClient(
        create_app(world.service, secret="fixture-secret-for-tests", manage=False),
        base_url="http://localhost",
        client=("127.0.0.1", 1),
    )
    for span in ("1d", "7d", "30d"):
        page = client.get(f"/operations/statistics?range={span}")
        assert page.status_code == 200 and "aria-current='page'" in page.text
    assert client.get("/operations/statistics?range=2d").status_code == 422
    assert "/operations/statistics" in client.get("/operations/insights").text  # in the menu


def test_case_outcomes_count_how_cases_stand(saved):  # noqa: F811
    from test_insights import END, NOW, START, proposal

    cases = [saved.case] + [saved.opened(f"ORDER-{n}") for n in range(2, 6)]
    proposal(saved, cases[1], "pending", None)
    saved.store.close_case(
        "shop", cases[0].case_id, closed_by="agent", reason="done", at=NOW + timedelta(hours=2)
    )
    saved.store.flag_case("shop", cases[2].case_id, reason="agent_stalled", at=NOW)
    found = statistics.outcomes(saved.service.database, START, END, 7)
    endings = {name: n for name, n, _ in found["endings"]}
    assert found["cases"] == 5 and found["closed"] == 1
    assert endings["Closed by the agent alone"] + endings["Closed with a person"] == 1
    assert endings["Reported, waiting for the manager"] == 1 and endings["Needs you"] == 1
    assert dict(found["close_hours"])["1–4 h"] == 1


def test_cost_and_reliability_from_recorded_steps(saved, tmp_path):  # noqa: F811
    from test_insights import END, START, Spans

    spans = Spans(tmp_path / "spans.sqlite3")
    turn, trace = spans.add("burst_turn", 3000)
    spans.add("model_try", 900, trace=trace, parent=turn, cost_usd="0.002", provider="OpenAI")
    route, trace2 = spans.add("model_request:decide", 4000)
    spans.add("model_route", 10, trace=trace2, parent=route, provider="azure")
    spans.add(
        "model_route", 10, trace=trace2, parent=route, provider="openai", fallback_from="azure"
    )
    spans.add("model_try", 2000, trace=trace2, parent=route, cost_usd="0.01", provider="Azure")
    found = statistics.reliability(
        tmp_path / "spans.sqlite3", saved.service.database, START, END, 7
    )
    assert round(found["total_usd"], 3) == 0.012
    assert found["per_order_message"] == 0.002 and found["order_messages"] == 1
    assert dict(found["answered"]) == {"OpenAI": 1, "Azure": 1}
    assert found["fallbacks"] == 1 and found["calls"] == 1 and found["failed_calls"] == 0
    assert {t["step"] for t in found["times"]} == {"Reply to a person"}
