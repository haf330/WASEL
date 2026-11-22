"""Lively dashboard step A (owner, 2026-11-22): today's counts and streak from saved records,
the stage track, the rows/cards switch, the pipeline strip and the shared top bar. No scripts,
no motion; "needs you" stays marked and still."""

import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_service import MERCHANT, world  # noqa: F401

from wasel_core.domain.coordination import CoordinationCase
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_runtime import case_pages, operations_pulse
from wasel_runtime.http import create_app
from wasel_runtime.operations_page import STYLE

# 14:00 in Beirut on 21 Nov 2026.
NOW = datetime(2026, 11, 21, 12, tzinfo=UTC)


@pytest.fixture
def board(world):  # noqa: F811
    world.now = NOW
    store = SQLiteCoordinationStore(world.service.database)
    n = iter(range(1, 1000))

    def opened(number=None, at=NOW - timedelta(days=5)):
        number = number or f"ORDER-{next(n)}"
        case = CoordinationCase(
            merchant_id="shop",
            company_order_number=number,
            trigger="delay",
            trigger_reference=number,
            opened_at=at,
        )
        return store.open_case(case)[0]

    def closed(at, *, flagged=False):
        case = opened()
        if flagged:
            store.flag_case(
                "shop", case.case_id, reason="manual_review", at=at - timedelta(hours=1)
            )
        store.close_case("shop", case.case_id, closed_by="wasel:agent", reason="done", at=at)
        return case

    app = create_app(world.service, secret="fixture-secret-for-tests", manage=False)
    client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000))
    return SimpleNamespace(
        service=world.service, store=store, opened=opened, closed=closed, client=client
    )


def counts(board):
    return operations_pulse.today(board.service, [], now=NOW)


def test_streak_counts_days_where_every_closed_case_needed_no_person(board):
    board.closed(NOW - timedelta(days=3), flagged=True)  # breaks the streak before it
    board.closed(NOW - timedelta(days=2))
    # One day with no closed case neither adds nor breaks.
    board.closed(NOW - timedelta(hours=1))
    board.closed(NOW - timedelta(hours=2))
    found = counts(board)
    assert found["closed_today"] == 2 and found["handled_alone_today"] == 2
    assert found["streak_days"] == 2


def test_a_staff_step_today_resets_the_streak(board):
    board.closed(NOW - timedelta(days=1))
    case = board.closed(NOW - timedelta(hours=1))
    assert counts(board)["streak_days"] == 2
    board.store.trace(case, "send_confirmed_by_staff", NOW - timedelta(hours=1), how="resent")
    found = counts(board)
    assert found["closed_today"] == 1 and found["handled_alone_today"] == 0
    assert found["streak_days"] == 0


def test_a_handoff_or_a_staff_action_on_the_case_counts_as_a_person(board):
    handed = board.closed(NOW - timedelta(hours=1))
    board.store.trace(handed, "open_handoff", NOW - timedelta(hours=2), next_owner="staff")
    acted = board.closed(NOW - timedelta(hours=1))
    with board.service.database.transaction(write=True) as db:
        db.execute(
            "INSERT INTO operations_actions (action_id, actor, action, target, detail, result, at)"
            " VALUES ('a1', 'Rana', 'mark_reviewed', ?, NULL, 'done', ?)",
            (str(acted.case_id), NOW.isoformat()),
        )
    board.closed(NOW - timedelta(hours=1))
    found = counts(board)
    assert found["closed_today"] == 3 and found["handled_alone_today"] == 1


def test_empty_board_counts_zero(board):
    assert counts(board) == {
        "open": 0,
        "needs_you": 0,
        "closed_today": 0,
        "handled_alone_today": 0,
        "streak_days": 0,
    }


def test_stage_track_places_every_known_stage_and_keeps_unknown_on_the_first_step():
    assert [
        case_pages.stage_step(s)
        for s in ("Investigating", "Report with manager", "Watching agreed step", "Following up")
    ] == [0, 1, 2, 3]
    assert case_pages.stage_step("Something new") == 0
    track = case_pages.stage_track("Report prepared")
    assert "Step 2 of 5: Report" in track and track.count("<i class='done'>") == 1


def cases(page):
    start = page.index("<section class='case-section")
    return page[start : page.index("</section>", start)]


def test_rows_cards_and_the_phone_default(board):
    board.opened("ORDER-<b>")
    flagged = board.opened("ORDER-FLAG")
    board.store.flag_case("shop", flagged.case_id, reason="manual_review", at=NOW)
    page = board.client.get("/operations").text
    auto = cases(page)
    # No choice made: both are sent; the style shows rows on a wide screen, cards on a phone.
    assert "view-auto" in auto and "case-list" in auto and "case-cards" in auto
    assert "ORDER-&lt;b&gt;" in auto and "ORDER-<b>" not in page
    reply = board.client.get("/operations?view=cards")
    shown = cases(reply.text)
    assert "case-cards" in shown and "<table class='case-list'" not in shown
    assert "wasel_cases_as=cards" in reply.headers["set-cookie"]
    # Remembered on this browser.
    assert "<table class='case-list'" not in cases(board.client.get("/operations").text)
    rows = cases(board.client.get("/operations?view=rows").text)
    assert "<table class='case-list'" in rows and "case-cards" not in rows
    # "Needs you" first, marked in words as well as colour.
    board.client.get("/operations?view=cards")
    cards = cases(board.client.get("/operations").text)
    assert cards.index("ORDER-FLAG") < cards.index("ORDER-&lt;b&gt;")
    assert "<p class='needs-label'>Needs you</p>" in cards
    filtered = cases(board.client.get("/operations?needs_you=1").text)
    assert "needs_you=1&view=rows" in filtered and "ORDER-&lt;b&gt;" not in filtered


def test_header_counts_and_pipeline_show_saved_cases_only(board):
    board.opened("ORDER-OPEN")
    board.closed(NOW - timedelta(hours=1))
    page = board.client.get("/operations").text
    strip = page[page.index("<ul class='counts'") : page.index("</ul>", page.index("counts"))]
    numbers = dict(
        (what, n)
        for n, what in re.findall(
            r"<span class='n'>([^<]+)</span><span class='what'>([^<]+)", strip
        )
    )
    assert numbers == {
        "Open": "1",
        "Needs you": "0",
        "Closed today": "1",
        "Handled without a person today": "1",
        "Streak": "1 day",
    }
    pipe = page[page.index("<ol class='pipeline'") : page.index("</ol>", page.index("pipeline"))]
    assert pipe.count("<a class='dot") == 1 and "ORDER-OPEN" in pipe


def test_calm_rule_nothing_moves_and_reduce_motion_is_respected():
    styles = STYLE + case_pages.STYLE
    assert "@keyframes" not in styles and "animation:" not in styles.split("reduce")[0]
    assert "prefers-reduced-motion:reduce" in STYLE


def test_every_operations_page_has_the_shared_top_bar(board):
    for path, current in (
        ("/operations", "/operations"),
        ("/operations/insights", "/operations/insights"),
        ("/operations/insights/weekly", "/operations/insights/weekly"),
        ("/operations/ratings", "/operations/ratings"),
    ):
        page = board.client.get(path).text
        assert "<header class='topbar'>" in page
        assert f"<a href='{current}' aria-current='page'>" in page
    case = board.opened("ORDER-PAGE")
    page = board.client.get(f"/operations/cases/{case.case_id}").text
    assert "<header class='topbar'>" in page and "Step 1 of 5: Investigating" in page
    assert "<script" not in page and "<script" not in board.client.get("/operations").text
    assert MERCHANT  # the shared world fixture is in use
