"""Operations monitoring plan steps 1–3 (owner, 2026-12-03): one metric registry, one page
layout, and the Outcomes additions (case flow, held pairing, time to close, opened vs closed) and
the Overview's open-case age bar. Offline; no model call."""

import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_coordination_records import DRIVER
from test_coordination_staff import seed
from test_service_coordination import world  # noqa: F401  (fixture)
from test_spaces import client

from wasel_runtime import case_pages, charts, grafana, metrics, releases, spaces, tiles

ROOT = Path(__file__).parents[2]


def test_shares_say_too_few_under_5_and_a_range_under_30():
    assert metrics.share(0, 0)["shown"] == "No cases yet"
    few = metrics.share(3, 4)
    assert few["shown"] == "Too few to judge" and not few["enough"]
    small = metrics.share(12, 15)
    assert small["shown"] == "80%" and small["range"] == "likely between 55% and 93%"
    large = metrics.share(40, 50)
    assert large["shown"] == "80%" and large["range"] == ""
    low, high = metrics.wilson(0, 10)
    assert low == 0 and 0.27 < high < 0.28  # never a zero-width range at 0 of 10
    assert metrics.number(2.345) == "2.35" and metrics.number(3.0) == "3"
    assert metrics.number(0.004829600) == "0" and metrics.pct(0.123456, 5) == "12.35%"
    assert metrics.hours(0.5) == "30 min" and metrics.hours(5.25) == "5.2 h"
    assert metrics.hours(72) == "3 d"


def test_every_metric_has_its_words_and_alerts_name_real_rules():
    spec = tomllib.loads((ROOT / "deploy/grafana/monitoring.toml").read_text(encoding="utf-8"))
    keys = {alert["key"] for alert in spec["alert"]}
    for metric in metrics.METRICS.values():
        assert metric.question.endswith("?") and metric.counted and metric.action, metric.key
        assert set(metric.alerts) <= keys, metric.key
        if metric.aim is not None:
            assert metric.direction in ("at least", "at most"), metric.key
    # The page target and the Grafana spend alert are one number.
    (spike,) = [a for a in spec["alert"] if a["key"] == "spend-spike"]
    assert spaces.SPEND_ALERT_USD == spike["above"]
    assert metrics.get("fix_held").aim == spaces.FIX_HELD_TARGET
    assert metrics.get("agreed").aim == spaces.AGREED_TARGET
    assert metrics.get("cost_per_solved").aim == spaces.COST_TARGET_USD
    # The alert text carries the registry's words (runbook line).
    rule = grafana.rule(next(a for a in spec["alert"] if a["key"] == "rule-broken"), "uid")
    assert "When off: Review the message now" in rule["annotations"]["description"]
    # Every alert carries a "check first" line (monitoring plan step 5).
    for alert in spec["alert"]:
        assert grafana.rule(alert, "uid")["annotations"].get("description"), alert["key"]


def test_judging_respects_the_minimum_count():
    held = metrics.get("fix_held")
    assert held.judge(0.9, 4) == "few" and held.judge(0.9, 10) == "met"
    assert held.judge(0.5, 10) == "missed" and held.judge(None, 10) == "none"
    assert metrics.get("cost_per_solved").judge(0.06, 1) == "missed"
    page = metrics.help_html("fix_held")
    assert (
        "aria-label='What is Fix held?'" in page and "When off" in page and "At least 80%" in page
    )


def test_trend_draws_target_previous_and_release_markers_in_words():
    drawn = charts.trend(
        "Fix held",
        ["1 Dec", "2 Dec", "3 Dec"],
        [("Held", "primary", [0.5, None, 0.9])],
        shown=metrics.pct,
        top=1,
        target=(0.8, "target: 80%"),
        previous=([0.4, 0.6, 0.7], "previous 7 days"),
        markers=[(1.2, "0.2 released")],
    )
    for said in ("Held: 1 Dec 50%, 3 Dec 90%", "target: 80%", "previous 7 days: 40%, 60%, 70%",
                 "0.2 released at 2 Dec", "class='target'", "class='previous'",
                 "class='marker'", "chart-key"):  # fmt: skip
        assert said in drawn, said
    assert "var(--red)" not in drawn
    assert "Nothing in this period" in charts.trend("Empty", ["a"], [("x", "primary", [None])])
    paired = charts.pairs("Solved and held", [("1 Dec", 3, 2)], ("Solved", "Held"))
    assert "1 Dec: Solved 3, Held 2" in paired


def test_case_flow_follows_each_case_to_where_it_is_now():
    def row(**kw):
        return {"reported_at": None, "decision": None, "staff": False, "closed_at": None,
                "ending": spaces.OPEN} | kw  # fmt: skip

    now = datetime(2026, 12, 3, tzinfo=UTC)
    rows = [
        row(ending=spaces.SOLVED, closed_at=now),
        row(ending=spaces.SOLVED, closed_at=now),
        row(reported_at=now, decision="approved", closed_at=now, ending=spaces.PLAN),
        row(reported_at=now, decision="changed", staff=True, ending=spaces.REPORTED),
        row(),
    ]
    columns, links = spaces._flow(rows)
    counts = {name: n for col in columns for name, n, _ in col}
    assert counts["Opened"] == 5 and counts["Solved without the manager"] == 2
    assert counts["Reported"] == 2
    assert counts["Manager agreed"] == 1 and counts["Manager changed"] == 1
    assert counts["Closed"] == 3 and counts["Handed to staff"] == 1 and counts["Still open"] == 1
    assert ("Manager changed", "Handed to staff", 1) in links
    drawn = charts.flow("Case flow", columns, links)
    assert "Opened to Solved without the manager: 2" in drawn
    assert "Not reported to Still open: 1" in drawn


def test_headline_row_holds_at_most_four_numbers_with_comparison_and_link():
    card = tiles.stat(
        "Fix held", "80%", href="/operations/outcomes?show=solved#cases", state="met",
        target="At least 80%", versus=tiles.compare(0.8, 0.7, "previous 7 days"),
        sparkline=[0.5, 0.6, None, 0.8], fill=0.8, aim=0.8,
    )  # fmt: skip
    assert "▲ 10 pts vs previous 7 days" in card and "hl-spark" in card
    assert "<a class='sp-num' href='/operations/outcomes?show=solved#cases'" in card
    assert "✓</i>Met" in card
    assert tiles.compare(0.5, 0.5, "the release before") == "■ no change vs the release before"
    assert tiles.compare(None, 0.5, "yesterday").startswith("No figure")
    with pytest.raises(ValueError):
        tiles.headline([card] * 5)


def test_outcomes_link_each_number_to_its_cases(world):  # noqa: F811
    service = world.service
    seed(world.company, DRIVER, "delay")
    service.coordinate_once()
    releases.release(
        service, actor="Fixture Staff", override=True, reason="fixture: no test run",
        agent_version="0.1", note="First release",
    )  # fmt: skip
    found = spaces.production(service, show="open")
    assert found["cases"] == 1 and found["show_title"] == "Still open"
    assert len(found["listed"]) == 1 and found["opened_per_day"][-1] == 1
    assert len(found["spark"]) == 7 and len(found["labels"]) == 7
    assert found["markers"] and found["markers"][0][1] == "0.1 released"
    assert sum(n for _, n, _ in found["flow"][0][0]) == 1
    page = client(service).get("/operations/outcomes?show=open").text
    assert "The cases behind the numbers: Still open" in page
    assert "href='/operations/outcomes?days=7&amp;show=solved#cases'" in page
    assert "aria-current='page'>Still open</a>" in page
    assert page.count("class='hl-card") == 4 and "What is Fix held?" in page
    # Unknown filters show every case rather than failing.
    assert spaces.production(service, show="nonsense")["show"] == "all"


def test_overview_shows_open_cases_by_age_without_red():
    now = datetime(2026, 12, 3, 12, tzinfo=UTC)
    rows = [{"opened_at": now - age} for age in
            (timedelta(hours=1), timedelta(hours=5), timedelta(days=2), timedelta(days=4),
             timedelta(days=9))]  # fmt: skip
    drawn = case_pages.age_bar(rows, now)
    for said in ("Open cases by age", "Under 4 h <strong>1</strong>", "4–24 h <strong>1</strong>",
                 "1–3 days <strong>1</strong>", "Over 3 days <strong>2</strong>",
                 "2 open more than 3 days", "What is Open cases by age?"):  # fmt: skip
        assert said in drawn, said
    assert "var(--red)" not in drawn
    assert case_pages.age_bar([], now) == ""


def test_old_addresses_lead_to_the_renamed_pages(world):  # noqa: F811
    web = client(world.service)
    for old, new in (
        ("/operations/production?days=30&version=0.1", "/operations/outcomes?days=30&version=0.1"),
        ("/operations/ratings", "/operations/quality#ratings"),
        ("/operations/insights", "/operations/outcomes"),
    ):
        moved = web.get(old, follow_redirects=False)
        assert moved.status_code == 308 and moved.headers["location"] == new, old
    assert "Weekly review" in web.get("/operations/insights/weekly").text


def test_outcomes_numbers_agree_and_fix_held_waits_for_its_seven_days():
    """Outcomes cleanup (owner, 2026-12-03): one "handled without staff" count, like the
    Overview's; Fix held reads Too early to tell until 5 solved cases finished their 7 days."""
    from wasel_runtime import space_pages

    def row(closed_at, **kw):
        base = {"id": "c", "reported_at": None, "decisions": [], "staff": False, "held": None}
        return base | {"closed_at": closed_at, "close_hours": 1.0, "ending": spaces.SOLVED} | kw

    now = datetime(2026, 12, 3, tzinfo=UTC)
    fresh = [row(now, held=True) for _ in range(6)]
    staff = row(now, staff=True)
    plan = row(now, reported_at=now, decisions=[(now, "approved")], ending=spaces.PLAN)
    numbers = spaces._numbers([*fresh, staff, plan], {}, now)
    assert (numbers["handled"]["part"], numbers["handled"]["whole"]) == (7, 8)
    assert numbers["watching"] == 6 and numbers["settled"] == 0
    assert "6 still inside their 7 days" in space_pages._too_early(numbers)
    old = [row(now - timedelta(days=9), held=True)] * 5
    assert space_pages._too_early(spaces._numbers([*fresh, *old], {}, now)) == ""
