"""Lively dashboard step A (owner, 2026-11-22), decluttered 2026-12-03: the Overview's top row
(needs you, overdue checks, open cases, the 7-day share handled without staff) from saved
records, the needs-you list, the stage track, the rows/cards switch and the shared top bar. No
scripts, no motion; "needs you" stays marked and still."""

import asyncio
import re
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_service import MERCHANT, world  # noqa: F401

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.coordination.messages import CaseMessenger
from wasel_core.domain.coordination import (
    CaseDeadline,
    CaseProposal,
    CoordinationCase,
    ProposalState,
)
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_runtime import case_pages, operations_pulse
from wasel_runtime.http import LIVELY_SCRIPT, create_app
from wasel_runtime.operations_page import STYLE

SCRIPT_TAG = "<script src='/operations/lively.js' defer></script>"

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
        case = opened(at=min(at - timedelta(hours=2), NOW - timedelta(days=5)))
        if flagged:
            store.flag_case(
                "shop", case.case_id, reason="manual_review", at=at - timedelta(hours=1)
            )
        store.close_case("shop", case.case_id, closed_by="wasel:agent", reason="done", at=at)
        return case

    app = create_app(world.service, secret="fixture-secret-for-tests", manage=False)
    client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000))

    def serve(route):
        # Use the real ASGI routes without binding a port for browser tests.
        request = route.request
        reply = client.request(
            request.method,
            request.url,
            headers=request.all_headers(),
            content=request.post_data_buffer,
            follow_redirects=False,
        )
        route.fulfill(status=reply.status_code, headers=reply.headers, body=reply.content)

    return SimpleNamespace(
        service=world.service, store=store, opened=opened, closed=closed, client=client, serve=serve
    )


def counts(board):
    return operations_pulse.today(board.service, [], now=NOW)


def test_week_share_counts_closed_cases_that_needed_no_person(board):
    board.closed(NOW - timedelta(days=8))  # before the 7 days
    board.closed(NOW - timedelta(days=3), flagged=True)
    board.closed(NOW - timedelta(days=2))
    board.closed(NOW - timedelta(hours=1))
    board.closed(NOW - timedelta(hours=2))
    found = counts(board)
    assert found["closed_today"] == 2 and found["handled_alone_today"] == 2
    assert found["closed_week"] == 4 and found["handled_alone_week"] == 3


def test_a_staff_step_counts_as_a_person(board):
    case = board.closed(NOW - timedelta(hours=1))
    assert counts(board)["handled_alone_week"] == 1
    board.store.trace(case, "send_confirmed_by_staff", NOW - timedelta(hours=1), how="resent")
    found = counts(board)
    assert found["closed_today"] == 1 and found["handled_alone_today"] == 0
    assert found["handled_alone_week"] == 0


def test_overdue_counts_past_checks_of_cases_that_do_not_need_a_person():
    rows = [
        {"needs_you": False, "next_check": NOW - timedelta(minutes=1)},
        {"needs_you": True, "next_check": NOW - timedelta(hours=1)},  # already in needs you
        {"needs_you": False, "next_check": NOW + timedelta(minutes=1)},
        {"needs_you": False, "next_check": None},
    ]
    service = SimpleNamespace(clock=lambda: NOW, database=SimpleNamespace(transaction=_no_cases))
    found = operations_pulse.today(service, rows, now=NOW, change_request_count=0)
    assert found["overdue"] == 1 and found["needs_you"] == 1 and found["open"] == 4


class _no_cases:
    def __enter__(self):
        return SimpleNamespace(execute=lambda *_: iter(()))

    def __exit__(self, *_):
        return False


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
        "overdue": 0,
        "closed_today": 0,
        "handled_alone_today": 0,
        "closed_week": 0,
        "handled_alone_week": 0,
    }


def test_overview_shows_the_week_share_and_seven_small_daily_bars(board):
    empty = board.client.get("/operations").text
    assert "No closures" in empty and "None closed yet" in empty
    assert empty.count("<i title=") == 7

    board.closed(NOW - timedelta(days=6))
    board.closed(NOW - timedelta(minutes=30))
    board.closed(NOW - timedelta(minutes=60), flagged=True)
    metrics = operations_pulse.today(board.service, [], now=NOW, include_trend=True)
    trend = metrics["closure_trend"]
    assert [(entry["closed"], entry["handled"]) for entry in trend] == [
        (1, 1),
        (0, 0),
        (0, 0),
        (0, 0),
        (0, 0),
        (0, 0),
        (2, 1),
    ]

    page = board.client.get("/operations").text
    assert "<span class='n'>67%</span>" in page and "2 of 3 closed cases" in page
    assert "Sat 21 Nov: 1 of 2 without staff" in page
    # The big closures chart, the case route and the day streak are gone.
    for gone in ("closure-bar", "overview-metrics", "case-route", "Day streak", "pipeline"):
        assert gone not in page
    script = LIVELY_SCRIPT.read_text(encoding="utf-8")
    assert '"#needs-you"' in script and "#overview-metrics" not in script


def test_needs_you_list_names_each_case_its_reason_and_the_system_queues(board):
    case = board.opened("ORDER-FLAG")
    board.store.flag_case("shop", case.case_id, reason="manual_review", at=NOW - timedelta(hours=3))
    board.opened("ORDER-QUIET")
    page = board.client.get("/operations").text
    start = page.index("<section id='needs-you'")
    panel = page[start : page.index("</section>", start)]
    assert "ORDER-FLAG" in panel and "ORDER-QUIET" not in panel
    assert "waiting since" in panel and "data-rel='since'" in panel
    found = case_pages.needs_list([], [(2, "change-requests", "Change requests")])
    assert "href='/operations/system#change-requests'>Change requests</a>" in found
    assert "2 waiting" in found
    assert "hidden" in case_pages.needs_list([], [])


def test_overview_marks_overdue_checks_and_leaves_cost_and_test_runs_out(board):
    row = {
        "id": "c1",
        "order": "ORDER-LATE",
        "kind": "Delivery delay",
        "stage": "Investigating",
        "needs_you": False,
        "waiting_since": {},
        "flags": [],
        "flag_reason": None,
        "next_check": NOW - timedelta(minutes=5),
        "cost_usd": "0.004829600",
        "partial_cost": False,
    }
    table = case_pages.case_list([row], False, "rows", (), NOW)
    assert "<span class='overdue'>Overdue</span>" in table
    assert "Model cost" not in table and "USD" not in table
    on_time = case_pages.case_list(
        [row | {"next_check": NOW + timedelta(minutes=5)}], False, "rows"
    )
    assert "Overdue" not in on_time
    with board.service.database.transaction(write=True) as db:
        db.execute(
            "INSERT INTO evaluation_runs (run_id, finished_at, story_set, tries, stories, "
            "passed_every_try, graded, total_usd, payload) "
            "VALUES ('r1', ?, 'tuning', 1, 55, 46, 0, '0', '{}')",
            (NOW.isoformat(),),
        )
    page = board.client.get("/operations").text
    assert "Test run" not in page[page.index("<aside class='feed'") :]
    assert any(e["kind"] == "run" for e in operations_pulse.events(board.service))


def test_system_navigation_points_to_each_group(board):
    system = board.client.get("/operations/system").text
    for anchor in (
        "staff-queues",
        "release-controls",
        "company-connection",
        "spending-and-audit",
    ):
        assert f"href='#{anchor}'" in system
        assert f"href='/operations/system#{anchor}'" in system
        assert f"class='system-group' id='{anchor}'" in system


@pytest.mark.parametrize("width", [1440, 375])
def test_sidebar_jumps_to_nested_sections_and_tracks_the_location(board, width):
    playwright = pytest.importorskip("playwright.sync_api")
    case = board.opened()
    board.store.flag_case("shop", case.case_id, reason="manual_review", at=NOW)
    overview = "http://localhost/operations"
    system = f"{overview}/system"

    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": width, "height": 820})
            page.route("http://localhost/**", board.serve)
            page.goto(overview)
            sidebar = page.get_by_role("navigation", name="Operations navigation")
            menu = page.get_by_role("button", name="Menu", exact=True)

            def open_menu():
                if width == 375:
                    if menu.get_attribute("aria-expanded") == "false":
                        menu.click()
                    playwright.expect(menu).to_have_attribute("aria-expanded", "true")

            open_menu()
            current = page.locator("#admin-links [aria-current]")
            playwright.expect(current).to_have_text("Overview")
            admin = sidebar.get_by_role("group", name="Administration")
            system_sections = admin.locator("li:has(> a[href='/operations/system']) > ul")
            staff = system_sections.get_by_role("link", name="Staff queues")
            if width == 375:
                staff.focus()
                playwright.expect(staff).to_be_focused()
                staff.press("Enter")
            else:
                staff.click()
            page.wait_for_url(f"{system}#staff-queues")
            queues = page.get_by_role("region", name="Staff queues")
            playwright.expect(queues).to_be_in_viewport()
            playwright.expect(queues.get_by_text("No open change requests.")).to_be_visible()
            if width == 375:
                playwright.expect(menu).to_have_attribute("aria-expanded", "false")
            open_menu()
            playwright.expect(staff).to_have_attribute("aria-current", "location")
            playwright.expect(current).to_have_count(1)

            page.get_by_role("navigation", name="System sections").get_by_role(
                "link", name="Switches and release controls"
            ).click()
            page.wait_for_url(f"{system}#release-controls")
            playwright.expect(current).to_have_text("Release controls")
            page.go_back()
            playwright.expect(current).to_have_text("Staff queues")
            page.go_forward()
            playwright.expect(current).to_have_text("Release controls")

            page.goto(f"{system}#change-requests")
            page.reload()
            playwright.expect(current).to_have_text("Staff queues")
            open_menu()
            cases = sidebar.locator("li:has(> a[href='/operations']) > ul")
            cases.get_by_role("link", name="Open cases").click()
            page.wait_for_url(f"{overview}#cases")
            playwright.expect(page.get_by_role("heading", name="Open cases")).to_be_in_viewport()
            open_menu()
            playwright.expect(current).to_have_text("Open cases")
            assert page.evaluate(
                "document.documentElement.scrollWidth === document.documentElement.clientWidth"
            )
        finally:
            browser.close()


def test_stage_track_places_every_known_stage_and_keeps_unknown_on_the_first_step():
    assert [
        case_pages.stage_step(s)
        for s in ("Investigating", "Report with manager", "Watching agreed step", "Following up")
    ] == [0, 1, 2, 3]
    assert case_pages.stage_step("Something new") == 0
    track = case_pages.stage_track("Report prepared")
    assert "Step 2 of 5: Report" in track and track.count("<i class='done'>") == 1


def test_case_pages_show_the_owner_of_a_sent_changed_plan_until_the_check_fires(board):
    case = board.opened("ORDER-RETRY")
    key = case.merchant_id, case.case_id
    plan = board.store.save_proposal(
        case.merchant_id,
        CaseProposal(
            case_id=case.case_id,
            text="Please approve a retry at 6 pm.",
            what_happened="The customer did not answer.",
            proposed_solution="Retry at 6 pm.",
            claim_ids=(),
            created_at=NOW - timedelta(minutes=10),
        ),
    )
    board.store.decide_proposal(
        case.merchant_id,
        plan.proposal_id,
        state=ProposalState.CHANGED,
        decided_by="Manager",
        decision_message_id=None,
        decision_words="Retry at 7 pm only.",
        decided_at_step=2,
        at=NOW,
        recorded_by="Staff",
        heard_by_phone=True,
    )
    driver = board.store.thread_for(
        MessageRecipient(channel="whatsapp", recipient_reference="synthetic:retry-driver"),
        at=NOW,
    )
    board.store.add_participant(*key, driver.thread_id, "parcel_holder", at=NOW)
    sent_at = NOW + timedelta(seconds=1)
    messenger = CaseMessenger(board.store, RecordingMessagingAdapter(), clock=lambda: sent_at)
    instruction = asyncio.run(
        messenger.send(driver.thread_id, (key,), "Retry at 7 pm only.", dedupe_key="retry")
    )
    board.store.trace(
        case,
        "message_purpose",
        sent_at,
        wake="retry-wake",
        message_id=str(instruction.message_id),
        purpose="instruct",
        for_plan=1,
    )
    case_url = f"/operations/cases/{case.case_id}"
    assert "Next to act" not in board.client.get(case_url).text
    scheduled_at = NOW + timedelta(seconds=2)
    due = NOW + timedelta(hours=5, minutes=30)
    deadline, _ = board.store.schedule_deadline(
        case.merchant_id,
        CaseDeadline(
            case_id=case.case_id,
            kind="timeline_check",
            due_at=due,
            created_at=scheduled_at,
            note="wake: check the record after the approved retry",
        ),
    )
    board.store.trace(case, "wake_set", scheduled_at, wake="retry-wake")
    page = board.client.get(case_url).text
    assert "Watching agreed step" in page
    assert "<dt>Next to act</dt><dd>Parcel holder</dd>" in page
    assert "<dt>Next check</dt><dd>21 Nov 19:30</dd>" in page
    assert "<dt>Flags</dt><dd>None</dd>" in page
    assert "Watching agreed step" in board.client.get("/operations").text

    board.store.fire_deadline(case.merchant_id, deadline.deadline_id, at=due)
    page = board.client.get(case_url).text
    assert "Next to act" not in page and "Watching agreed step" not in page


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


def test_top_row_shows_saved_cases_only(board):
    board.opened("ORDER-OPEN")
    board.closed(NOW - timedelta(hours=1))
    page = board.client.get("/operations").text
    start = page.index("<ul class='counts'")
    strip = page[start : page.index("</ul>", start)]
    numbers = dict(
        (what, n)
        for n, what in re.findall(
            r"<span class='n'[^>]*>([^<]+)</span><span class='what'>([^<]+)", strip
        )
    )
    assert numbers == {
        "Needs you": "0",
        "Overdue checks": "0",
        "Open cases": "1",
        "Handled without staff · 7 days": "100%",
    }


def test_calm_rule_motion_only_when_allowed_and_never_on_needs_you():
    styles = STYLE + case_pages.STYLE
    allowed = styles.index("@media(prefers-reduced-motion:no-preference){")
    block = styles[allowed : styles.index("\n}\n", allowed)]
    outside = styles.replace(block, "")
    assert "@keyframes" not in outside
    assert outside.count("animation:") == outside.count("animation:none")
    assert all(
        line.startswith(("html:not(.calm)", "@keyframes", "@media", "100%"))
        for line in re.sub(r"\n\s+", "", block).splitlines()
        if line
    )
    assert "needs-you" not in block
    assert ".calm *" in STYLE and "prefers-reduced-motion:reduce" in STYLE


def test_every_operations_page_has_the_shared_top_bar(board):
    for path, current in (
        ("/operations", "/operations"),
        ("/operations/testing", "/operations/testing"),
        ("/operations/production", "/operations/outcomes"),
        ("/operations/quality", "/operations/quality"),
        ("/operations/health", "/operations/health"),
        ("/operations/insights/weekly", "/operations/insights/weekly"),
        ("/operations/ratings", "/operations/quality"),
    ):
        page = board.client.get(path).text
        assert "<header class='topbar'>" in page
        assert f"<a href='{current}' aria-current='page'>" in page
    case = board.opened("ORDER-PAGE")
    page = board.client.get(f"/operations/cases/{case.case_id}").text
    assert "<header class='topbar'>" in page and "Step 1 of 5: Investigating" in page
    # Small scripts from the app, the same on every page (motion, and the responsive buttons of
    # the design refresh), plus the page's tour (2026-12-04); no inline script.
    for shown in (page, board.client.get("/operations").text):
        assert shown.count("<script") == 3 and SCRIPT_TAG in shown
        assert shown.count("<script src='/operations/") == 3
        assert "<script src='/operations/assets/tour.js' data-tour='" in shown
        assert "<script src='/operations/assets/buttons.js' defer></script>" in shown
    assert MERCHANT  # the shared world fixture is in use


def test_pulse_gives_counts_work_and_real_events_only(board):
    case = board.opened("ORDER-<i>", at=NOW - timedelta(hours=3))
    board.store.trace(case, "open_step", NOW - timedelta(hours=2), stage="investigating")
    board.store.trace(case, "open_step", NOW - timedelta(hours=1), stage="following_up")
    board.store.trace(case, "open_step", NOW - timedelta(minutes=50), stage="following_up")
    done = board.closed(NOW - timedelta(minutes=10))
    reply = board.client.get("/operations/pulse")
    assert reply.headers["cache-control"] == "no-store"
    pulse = reply.json()
    assert pulse["counts"]["open"] == 1 and pulse["counts"]["closed_today"] == 1
    assert pulse["working"] is False
    assert pulse["watching"] is False
    found = [(e["kind"], e.get("order"), e["text"]) for e in pulse["events"]]
    # Newest first; a repeated stage and the first "investigating" are not events.
    assert found[0] == ("closed", done.company_order_number, "Closed: done")
    assert [e for e in found if e[1] == "ORDER-<i>"] == [
        ("stage", "ORDER-<i>", "Moved to Following up"),
        ("opened", "ORDER-<i>", "Case opened"),
    ]
    assert len({e["id"] for e in pulse["events"]}) == len(pulse["events"])
    # The signature changes only when something shown changes.
    again = board.client.get("/operations/pulse").json()["signature"]
    assert again == pulse["signature"]
    board.store.trace(case, "open_step", NOW, stage="decided")
    assert board.client.get("/operations/pulse").json()["signature"] != again


def test_open_case_page_refreshes_its_summary_when_staff_close_it(board):
    playwright = pytest.importorskip("playwright.sync_api")
    case = board.opened()
    url = f"http://localhost/operations/cases/{case.case_id}"
    reason = "Delivery verified with the merchant."

    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        try:
            viewer = browser.new_page()
            staff = browser.new_page()
            for page in (viewer, staff):
                page.route("http://localhost/**", board.serve)

            viewer.clock.install(time=NOW)
            viewer.clock.pause_at(NOW + timedelta(minutes=1))
            with viewer.expect_response("**/operations/pulse"):
                viewer.goto(url)
            badge = viewer.locator(".case-head .state")
            stage = viewer.locator(".stages [aria-current='step'] .name")
            now = viewer.get_by_role("region", name="Now")
            timeline = viewer.get_by_role("region", name="Timeline")
            agent_events = timeline.get_by_role("button", name="Agent and staff")
            playwright.expect(badge).to_have_text("With the agent")
            playwright.expect(stage).to_have_text("Investigating")
            playwright.expect(now.get_by_text("Investigating", exact=True)).to_be_visible()
            agent_events.click()

            staff.goto(url)
            close = staff.get_by_role("button", name="Close the case")
            form = staff.locator("form").filter(has=close)
            form.get_by_label("Your name").fill("Rana")
            form.get_by_label("Reason").fill(reason)
            with staff.expect_response(f"{url}/act") as submitted:
                close.click()
            response = submitted.value
            assert response.status == 303, response.text()

            navigations = []
            viewer.on("framenavigated", lambda frame: navigations.append(frame.url))
            viewer.clock.fast_forward(10_000)
            playwright.expect(timeline.get_by_text(reason)).to_be_visible()
            playwright.expect(badge).to_have_text("Closed")
            playwright.expect(stage).to_have_text("Closed")
            playwright.expect(now.get_by_text("Closed", exact=True)).to_be_visible()
            playwright.expect(timeline).to_have_attribute("data-show", "agent")
            playwright.expect(agent_events).to_have_attribute("aria-pressed", "true")
            assert not navigations
        finally:
            browser.close()


def test_feed_and_card_latest_line_are_escaped_and_newest_first(board):
    case = board.opened("ORDER-<b>", at=NOW - timedelta(hours=3))
    board.store.trace(case, "open_step", NOW - timedelta(hours=1), stage="decided")
    page = board.client.get("/operations?view=cards").text
    start = page.index("<aside class='feed'")
    feed = page[start : page.index("</aside>", start)]
    assert "ORDER-&lt;b&gt;" in feed and "ORDER-<b>" not in page
    assert feed.index("Moved to Decided") < feed.index("Case opened")
    assert "aria-live='polite'" in feed
    card = cases(page)
    assert "Latest: Moved to Decided" in card and "data-rel='since'" in card


def test_the_script_is_served_and_never_builds_html_from_data(board):
    reply = board.client.get("/operations/lively.js")
    assert reply.status_code == 200 and reply.headers["content-type"].startswith("text/javascript")
    code = reply.text
    assert code == LIVELY_SCRIPT.read_text(encoding="utf-8")
    for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert unsafe not in code
    assert "prefers-reduced-motion: reduce" in code and 'closest(".needs-you")' in code
    node = shutil.which("node")
    if node:
        assert subprocess.run([node, "--check", str(LIVELY_SCRIPT)]).returncode == 0


def test_moments_refresh_parts_and_stay_off_needs_you(board):
    page = board.client.get("/operations/system").text
    for part in ("part-release", "part-targets", "part-test-results"):
        if f"id='{part}'" in page:
            assert page.count(f"id='{part}'") == 1
    assert "<div class='live-part' id='part-release'>" in page
    code = LIVELY_SCRIPT.read_text(encoding="utf-8")
    # A closing case, a release, a test run and a target met each have their moment; a part
    # with typed text is never replaced; a closing case that needs a person stays still.
    for piece in ('"#part-release"', '"#part-targets"', '"#part-test-results"', "defaultValue"):
        assert piece in code
    closing = code[code.index("async function closing") : code.index("function moments")]
    assert 'classList.contains("needs-you")' in closing and "if (still()) return;" in closing
    styles = STYLE + case_pages.STYLE
    motion = styles[styles.index("@media(prefers-reduced-motion:no-preference){") :]
    for name in ("closing", "bump", "moment"):
        assert f"html:not(.calm) .{name}{{animation:" in motion


def test_the_release_warning_is_refreshed_with_the_release_section(board):
    """Review 2026-11-22, finding 9: the warning is in a part the script replaces."""
    page = board.client.get("/operations").text
    assert page.count("id='release-banner'") == 1
    assert '"#release-banner"' in LIVELY_SCRIPT.read_text(encoding="utf-8")


def test_target_totals_change_the_pulse_signature(board, monkeypatch):
    """Review 2026-11-22, finding 10: 5 of 5 on time becoming 50 of 50 refreshes the page."""
    from wasel_runtime import targets

    def lines(events):
        return [{"key": "reply", "reads": "Replies", "state": "met", "events": events, "bad": 0}]

    monkeypatch.setattr(targets, "for_service", lambda service: lines(5))
    five = board.client.get("/operations/pulse").json()["signature"]
    monkeypatch.setattr(targets, "for_service", lambda service: lines(50))
    assert board.client.get("/operations/pulse").json()["signature"] != five


def _luminance(colour):
    channels = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(a, b):
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_soft_ui_text_colours_meet_wcag_aa_on_the_page_surface():
    # Soft UI (owner, 2026-11-22): one surface; words stay readable (4.5:1), control outlines 3:1.
    tokens = dict(re.findall(r"--([a-z-]+):(#[0-9a-f]{6})", STYLE))
    paper = tokens["paper"]
    for name in ("ink", "muted", "label", "primary", "accent-ink", "red", "green"):
        assert _contrast(tokens[name], paper) >= 4.5, name
    assert _contrast("#ffffff", tokens["red-fill"]) >= 4.5  # the "Needs you" label
    assert _contrast(tokens["edge"], paper) >= 3


def test_home_points_to_the_release_and_action_queues_on_system(board, monkeypatch):
    from wasel_runtime.operations import Operations

    read = Operations.view
    monkeypatch.setattr(
        Operations,
        "view",
        lambda self: (
            read(self)
            | {
                "held_coordination": [
                    {
                        "person": "Fixture sender",
                        "since": NOW.isoformat(),
                        "text": "Fixture message",
                    }
                ]
            }
        ),
    )
    home = board.client.get("/operations").text
    assert "System needs attention" in home
    start = home.index("<section id='needs-you'")
    panel = home[start : home.index("</section>", start)]
    assert "Messages waiting for review</a>" in panel and "1 waiting" in panel
    assert "href='/operations/system#waiting-messages'" in home
    assert "the release gate is off" not in home
    assert "Fixture message" not in home
    system = board.client.get("/operations/system").text
    assert "id='waiting-messages'" in system
    assert "Fixture message" in system
    assert "the release gate is off" in system


def test_home_keeps_a_blocking_release_notice(board, monkeypatch):
    from wasel_runtime.operations import Operations

    read = Operations.view

    def gated(operations):
        view = read(operations)
        return view | {"release": view["release"] | {"gate_on": True}}

    monkeypatch.setattr(Operations, "view", gated)
    home = board.client.get("/operations").text
    assert "the coordination agent is off" in home
    assert "href='/operations/system#release'" in home


def test_next_checks_use_saved_check_times_and_a_flagged_case_needs_you(board):
    ready = board.opened("ORDER-CHECK")
    flagged = board.opened("ORDER-FLAGGED-CHECK")
    due = NOW + timedelta(minutes=12)
    for case in (ready, flagged):
        board.store.schedule_deadline(
            "shop", CaseDeadline(case_id=case.case_id, kind="wake", created_at=NOW, due_at=due)
        )
    board.store.flag_case("shop", flagged.case_id, reason="manual_review", at=NOW)

    home = board.client.get("/operations").text
    # Both cases, once in the rows and once in the cards (no view chosen shows both).
    assert home.count(f"<time datetime='{due.isoformat()}' data-rel='until'") == 4
    start = home.index("<section id='needs-you'")
    panel = home[start : home.index("</section>", start)]
    assert "ORDER-FLAGGED-CHECK" in panel and "ORDER-CHECK<" not in panel
    assert "<span class='overdue'>" not in home
    assert board.client.get("/operations/pulse").json()["watching"] is True
