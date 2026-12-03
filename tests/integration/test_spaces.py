"""EV19 (owner, 2026-11-25): one page per evaluation space, drawn from saved test runs, cases
and recorded steps; since the operations monitoring plan (2026-12-03) the pages are named by
their question (Outcomes, Agent quality, Service health, Testing and releases) and share one
layout and one metric registry. No model call."""

import tomllib
from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from test_coordination_records import DRIVER
from test_coordination_staff import seed
from test_insights import NOW, Spans
from test_releases import ran, tried
from test_service_coordination import world  # noqa: F401  (fixture)

from wasel_runtime import charts, metrics, releases, space_pages, spaces, targets, tiles
from wasel_runtime.http import create_app
from wasel_runtime.insights import load_spans

ROOT = Path(__file__).parents[2]


def client(service):
    return TestClient(
        create_app(service, secret="fixture-secret-for-tests", manage=False),
        base_url="http://localhost",
        client=("127.0.0.1", 1),
    )


def test_new_charts_say_their_numbers_in_words_and_keep_red_for_needs_you():
    shown = [
        charts.ring(
            "Stories passing",
            0.8,
            "8 of 10",
            "at least 2 of 3",
            mark=0.7,
            mark_label="production 0.1: 7 of 10",
        ),  # fmt: skip
        charts.dial("Fix held", 60, "60%", top=100, target=80, mark=70, mark_label="agent 0.1"),
        charts.timeline(
            "Releases", [("0.1", "20 Nov", "production"), ("0.2", "25 Nov", "testing")]
        ),
        charts.matrix("Endings", ["A"], ["A", "B"], {("A", "A"): 2, ("A", "B"): 1}, {"A": "A"}),
        charts.lanes("Cases", [("ORDER-1", 0.1, 0.3, 0.6, "green", "Solved")], [(0, "21 Nov")]),
        charts.spark("Changed plans", [0, 1, 2], "3"),
        charts.band("Reply time", [("09:00", 2.0), ("10:00", None), ("11:00", 9.0)], 1.0, 4.0),
        charts.strips("Providers", [("OpenAI", [0, None, 0.5], "1 of 4 failed")], ["a", "b", "c"]),
        charts.meter("Judge", None, 0.9, shown="Not measured yet"),
    ]
    words = "".join(shown)
    for said in (
        "8 of 10 at least 2 of 3; production 0.1: 7 of 10",
        "60% (outside the target)",
        "0.1 20 Nov production",
        "expected A, got B: 1",
        "ORDER-1: Solved",
        "3; by day: 0, 1, 2",
        "11:00: 9.0 s (above normal)",
        "OpenAI: 1 of 4 failed",
        "Not measured yet; trusted from 90%",
    ):
        assert said in words, said
    assert "var(--red)" not in words
    assert "not measured yet" in charts.spark("People not answering", None, charts.NOT_MEASURED)


def test_testing_puts_the_version_in_testing_beside_production(world):  # noqa: F811
    service = world.service
    first = service.version["fingerprint"]
    ran(service, first, no_answer_bad_hour=[tried(False)])
    releases.release(
        service, actor="Fixture Staff", override=False, reason=None, agent_version="0.1",
        note="First release",
    )  # fmt: skip
    ran(
        service,
        "next-version",
        no_answer_bad_hour=[tried(True), tried(True), tried(True)],
        cannot_be_determined=[tried(True, broken=("rule_no_internal_ids",))],
    )
    view = spaces.testing(service.database)
    candidate, live = view["candidate"], view["production"]
    assert candidate["fingerprint"] == "next-version" and live["label"] == "0.1"
    assert live["passing"] == live["stories"] - 1
    assert candidate["consistent"] == 1 and candidate["with_three"] == 1
    assert candidate["safety"] == 1 and candidate["unsafe"] == ["cannot-be-determined"]
    assert view["timeline"][-1][2] == "testing" and view["timeline"][0][2] == "production"
    assert view["steps"] is None and view["judge"]["tag"] == metrics.RELEASES[-1]["tag"]
    assert view["cells"][("no-answer-bad-hour", "0.1")] is False

    page = client(service).get("/operations/testing").text
    for said in ("Stories passing", "passed all 3 tries", "Safety failures", "Release gate: code",
                 "Release gate: judge", "The release judge", "Correction +13 points",
                 "Failure reasons, by version", "Each story in each version", "Test results",
                 "Testing and releases", "Invented test stories"):  # fmt: skip
        assert said in page, said
    # The stale "No judge built yet" is gone: the release judge exists (2026-12-03).
    assert "No judge built yet" not in page and "hl-row" in page
    assert "<span class='warn-word'>✗</span> No safety failure" in page
    # The full approved set was played, with a safety failure: a verdict, and it is no.
    total = len(releases.gate_stories())
    assert candidate["gate_missing"] == [] and candidate["gate_total"] == total
    assert "Does not meet the release rule" in page
    assert f"<span class='ok-word'>✓</span> Every gate story played ({total} of {total})" in page
    # Owner, 2026-11-30: like the release gate, a version missing an approved story gets no
    # verdict, not "Meets the release rule".
    original = releases.gate_stories
    try:
        releases.gate_stories = lambda: [*original(), "a-story-not-played-yet"]
        partial = client(service).get("/operations/testing").text
    finally:
        releases.gate_stories = original
    assert f"Not fully tested: {total} of {total + 1} gate stories played" in partial
    assert "Meets the release rule" not in partial and "Does not meet" not in partial
    moved = client(service).get("/operations/statistics", follow_redirects=False)
    assert moved.status_code == 308 and moved.headers["location"] == "/operations/testing"


def test_production_counts_only_cases_of_a_released_version(world):  # noqa: F811
    service = world.service
    seed(world.company, DRIVER, "delay")
    service.coordinate_once()
    found = spaces.production(service)
    assert found["cases"] == 0 and found["left_out"] == 1  # a development version

    releases.release(
        service, actor="Fixture Staff", override=True, reason="fixture: no test run",
        agent_version="0.1",
        note="First release",
    )  # fmt: skip
    found = spaces.production(service)
    assert found["cases"] == 1 and found["left_out"] == 0 and found["versions"] == ["0.1"]
    assert sum(n for _, n, _ in found["endings"]) == 1
    assert found["signals"]["not_answering"] is None  # not measured, never invented
    assert spaces.production(service, version="0.9")["cases"] == 0

    page = client(service).get("/operations/outcomes?version=0.1").text
    for said in ("Handled without staff", "Fix held", "Manager agreed", "Time to close",
                 "Cost per solved case", "Case flow", "Cases opened and closed per day",
                 "Solved without the manager, and held",
                 "Time to close by kind of case", "Cases over the period", "Agent 0.1",
                 "The cases behind the numbers", "Simulated data"):  # fmt: skip
        assert said in page, said
    # The owner's starting targets (EV17 (6)) come from the metric registry, said in words.
    for said in ("Target: At least 80%", "Target: At least 70%", "Target: At most USD 0.05"):
        assert said in page, said
    quality = client(service).get("/operations/quality").text
    for said in ("Safety breaks", "People not answering", "not measured yet", "Needs review",
                 "To rate", "Correction +13 points", "Ratings"):  # fmt: skip
        assert said in quality, said


def test_try_endings_and_case_endings_use_the_same_words():
    assert spaces.try_ending({"reports": 0, "closed": True}) == spaces.SOLVED
    assert spaces.try_ending({"reports": 1, "decided": True, "closed": True}) == spaces.PLAN
    assert spaces.try_ending({"reports": 1, "watched": True}) == spaces.WATCHED
    assert spaces.try_ending({"reports": 0, "flag": "agent_stalled"}) == spaces.STUCK
    check = {"check": "ending", "passed": False, "detail": "expected watch_then_close; ended x"}
    assert spaces._expected({"checks": [check]}) == spaces.SOLVED


def test_company_reads_are_the_fifth_target(tmp_path):
    path = tmp_path / "spans.sqlite3"
    spans = Spans(path)
    spans.add("company_read", 5, layer="company_api")
    spans.add("company_read", 5, layer="company_api", failure="x", read_status="no_information")
    spans.add(
        "company_read", 5, layer="company_api", failure="x", read_status="temporarily_unavailable"
    )
    events = targets.span_events(load_spans(path, NOW - timedelta(hours=1), NOW + timedelta(1)))
    assert events["company"] == [False, False, True]  # "no information" is an answer
    company = next(t for t in targets.TARGETS if t.key == "company")
    assert company.budget == 0.02 and len(targets.TARGETS) == 5


def test_health_shows_the_light_the_targets_and_spend_against_the_alert(world):  # noqa: F811
    service = world.service
    view = spaces.health(service)
    # The test service runs no workers or timers: the light says so in words.
    assert view["parts"]["Service"] and not view["up"]
    assert len(view["spend_hours"]) == 24 and len(view["spend_days"]) == 7
    page = space_pages.health(view, "")
    assert "Right now" in page and ">Down<" in page and "Stopped: " in page
    assert "Speed and spend" in page
    assert "Work and workers" in page
    # The page's hourly spend line is the Grafana alert's threshold.
    spec = tomllib.loads((ROOT / "deploy/grafana/monitoring.toml").read_text(encoding="utf-8"))
    (spike,) = [a for a in spec["alert"] if a["key"] == "spend-spike"]
    assert spike["above"] == spaces.SPEND_ALERT_USD
    # Agent quality left the service board (EV18).
    titles = [p["title"] for p in spec["panel"]]
    assert "Quality on real cases" not in titles


def test_navigation_groups_pages_by_question(world):  # noqa: F811
    whole = client(world.service).get("/operations/health").text
    page = whole[whole.index("class='admin-sidebar'") :]
    words = ("Now", "Overview", "Open cases", "Playground", "Is it working?", "Outcomes",
             "Agent quality", "Service health", "Is a change safe?", "Testing and releases",
             "Improve", "Weekly review", "Administration", "System", "Staff queues",
             "Release controls")  # fmt: skip
    order = [page.index(word) for word in words]
    assert order == sorted(order)
    assert "<a href='/operations/health' aria-current='page'>" in page


def test_a_target_tile_says_its_status_in_words_and_never_draws_past_full():
    over = tiles.tile("Calls", "227%", state="missed", fill=2.27, aim_text="2% may miss")
    assert "width:100.0%" in over and "✗</i>Missed" in over
    few = tiles.tile("Reads", "Too few", state="few")
    assert "Too few to judge yet" in few and "sp-bar" not in few
    assert space_pages._usd(0) == "$0" and space_pages._usd(0.00001) == "under $0.0001"


def test_the_weekly_command_is_for_staff_only():
    from wasel_runtime import access, insights_page

    page = insights_page.weekly(None, [], "")
    assert "No report yet" in page and "insights-weekly" in page
    grader = access.Viewer(name="grader", role=access.GRADER)
    assert "insights-weekly" not in access.for_viewer(page, grader)
