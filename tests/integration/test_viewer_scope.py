"""Owner, 2026-12-04: on the hosted playground a grader handles only the order at hand and their
dashboards show the recorded history plus their own played cases; staff see only real data.
Real SQLite and the local simulator; no model or provider calls."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_service import Model

from wasel_core.domain.coordination import CoordinationCase
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.memory.database import SQLiteDatabase
from wasel_runtime import access, controls, playground, viewer_scope
from wasel_runtime.channel import LocalChannel
from wasel_runtime.http import create_app
from wasel_runtime.service import Service
from wasel_runtime.settings import RuntimeSettings, SignInSettings, load_settings
from wasel_runtime.simulator.company import SimulatedCompany
from wasel_runtime.simulator.state import SimulatorState

SECRET = "invented-test-secret-0002"
GRADER_PASSWORD = "invented-grader-pass"
STAFF_PASSWORD = "invented-staff-pass"
HOST = "wasel.example.test"
ENV = {
    access.SECRET_VARIABLE: "y" * 40,
    access.STAFF_VARIABLE: "owner=" + access.hash_password(STAFF_PASSWORD),
}


@pytest.fixture
def hosted_company(tmp_path):
    root = Path(__file__).resolve().parents[2]
    data = load_settings(root / "deploy/playground.toml").model_dump()
    data["service"] |= {
        "usage_directory": tmp_path / "usage",
        "background_orders_per_day": 0,
        "tracing": False,
        "tracing_langfuse": False,
        "sign_in": SignInSettings(
            public_hosts=(HOST,), grader_password_hash=access.hash_password(GRADER_PASSWORD)
        ).model_dump(),
    }
    settings = RuntimeSettings.model_validate(
        data
        | {
            "application_database": tmp_path / "a.sqlite3",
            "simulator_database": tmp_path / "c.sqlite3",
        }
    )
    SimulatorState.initialize(settings.simulator_database)
    SQLiteDatabase.initialize(settings.application_database, dataset="synthetic")
    channel = LocalChannel(SQLiteDatabase(settings.application_database, dataset="synthetic"))
    service = Service(
        settings, endpoint=Model(), company=SimulatedCompany(settings), messaging=channel
    )
    app = create_app(
        service, secret=SECRET, channel=channel, manage=False, test_chat=True, environ=ENV
    )

    def client(name, password):
        c = TestClient(app, base_url=f"https://{HOST}", client=("203.0.113.9", 4000))
        done = c.post(
            "/sign-in",
            data={"name": name, "password": password, "next": ""},
            headers={"Origin": f"https://{HOST}"},
            follow_redirects=False,
        )
        assert done.status_code == 303, done.text
        return c

    return service, client


def _open(service, merchant, *, at):
    number = service.company.state.add_portal_order(merchant)
    case = CoordinationCase(
        merchant_id=merchant,
        company_order_number=number,
        trigger="delay",
        trigger_reference=f"test:{number}",
        opened_at=at,
    )
    opened, _ = SQLiteCoordinationStore(service.database).open_case(case)
    return opened, playground.short(number)


def _leased(service):
    with service.database.transaction() as con:
        return [
            row[0]
            for row in con.execute(
                "SELECT target FROM operations_actions WHERE action=? ORDER BY sequence",
                (playground.LEASE,),
            )
        ]


def test_each_viewer_sees_only_their_cases(hosted_company):
    service, client = hosted_company
    first = client("grader", GRADER_PASSWORD)
    second = client("grader", GRADER_PASSWORD)
    staff = client("owner", STAFF_PASSWORD)
    mine, theirs = _leased(service)
    later = datetime.now(UTC) + timedelta(days=30)  # after both leases on any shop clock
    own, own_label = _open(service, mine, at=later)
    other, other_label = _open(service, theirs, at=later)
    history, history_label = _open(service, viewer_scope.HISTORY, at=later)
    real, real_label = _open(service, "fixture-merchant", at=later)
    assert len({own_label, other_label, history_label, real_label}) == 4

    page = first.get("/operations").text
    assert own_label in page and history_label in page
    assert other_label not in page and real_label not in page
    assert first.get(f"/operations/cases/{own.case_id}").status_code == 200
    assert first.get(f"/operations/cases/{other.case_id}").status_code == 404
    assert first.get(f"/operations/cases/{real.case_id}").status_code == 404

    seen = second.get("/operations").text
    assert other_label in seen and own_label not in seen

    desk = staff.get("/operations").text
    assert real_label in desk
    assert not {own_label, other_label, history_label} & {w for w in desk.split() if "#" in w}
    assert staff.get(f"/operations/cases/{history.case_id}").status_code == 404
    assert staff.get(f"/operations/cases/{real.case_id}").status_code == 200


def test_a_case_opened_before_the_session_is_not_the_graders(hosted_company):
    service, client = hosted_company
    grader = client("grader", GRADER_PASSWORD)
    (mine,) = _leased(service)
    earlier = datetime.now(UTC) - timedelta(days=400)
    old, old_label = _open(service, mine, at=earlier)
    assert old_label not in grader.get("/operations").text
    assert grader.get(f"/operations/cases/{old.case_id}").status_code == 404


def test_starting_a_story_sets_the_shops_other_cases_aside(hosted_company):
    service, client = hosted_company
    client("grader", GRADER_PASSWORD)
    (mine,) = _leased(service)
    later = datetime.now(UTC) + timedelta(days=30)
    first, _ = _open(service, mine, at=later)
    elsewhere, _ = _open(service, "fixture-merchant", at=later)
    with service.shop_clock(mine):
        assert playground.set_aside(service, mine) == 1
    store = SQLiteCoordinationStore(service.database)
    closed = store.load_case(mine, first.case_id)
    assert closed.closure_reason == playground.SET_ASIDE and closed.closed_by == "playground"
    assert store.load_case("fixture-merchant", elsewhere.case_id).is_open


OWN_STORY = {
    "title": "A corrected label number",
    "kind": "refused_cancel",
    "reason": "Wrong Number",
    "shop_refusal": "Don't cancel, I have the right number now.",
    "first": "Shop owner",
    "situation": "The label number was wrong. The shop has the right one now.",
    "knows": {"Shop owner": "I can share the new number.", "Driver": "The parcel is back."},
    "good_result": "WASEL gets the number and proposes another attempt to the branch manager.",
}


def test_a_grader_checks_and_starts_their_own_story(hosted_company):
    service, client = hosted_company
    grader = client("grader", GRADER_PASSWORD)
    page = grader.get("/operations/playground")
    assert page.is_success, page.text
    assert page.text.index("Write your own story") < page.text.index("More situations")
    assert "Example ideas" in page.text and "Refused cancellation." in page.text
    token = page.text.split("const TOKEN = ", 1)[1].split(",", 1)[0].strip('"')
    headers = {"X-Wasel-Token": token, "Origin": f"https://{HOST}"}

    def control(**body):
        return grader.post("/test-chat/control", json=body, headers=headers)

    (mine,) = _leased(service)
    older, _ = _open(service, mine, at=datetime.now(UTC))
    store = SQLiteCoordinationStore(service.database)

    pasted = "Here it is:\n```json\n" + json.dumps(OWN_STORY) + "\n```"
    checked = control(action="own_check", story=pasted)
    assert checked.is_success, checked.text
    own = checked.json()["own"]
    assert own["start"]["reason"] == "Wrong Number رقم غلط"
    assert own["start"]["reply"] == OWN_STORY["shop_refusal"]

    bad = control(
        action="scenario",
        name="own",
        story=json.dumps(
            OWN_STORY
            | {
                "kind": "late",
                "reason": "Transfer",
                "first": "Customer",
            }
        ),
    )
    assert bad.status_code == 422
    assert "48 hours" in bad.text and "Driver or Shop owner" in bad.text
    assert store.load_case(mine, older.case_id).is_open

    started = control(action="scenario", name="own", story=pasted)
    assert started.is_success, started.text
    result = started.json()
    assert result["own"] == own and result["next"] == "Shop owner"
    assert result["story"]["order"]
    assert store.load_case(mine, older.case_id).closure_reason == playground.SET_ASIDE
    shop = playground.shop(service, mine)
    state = grader.get("/test-chat/state", params={"sender": shop.owner})
    assert state.is_success, state.text
    events = [event["text"] for event in state.json()["events"]]
    order = result["story"]["order"]
    assert f"Company: order {order} In Warehouse" in events
    assert f"Company: order {order} Request Cancel: Wrong Number رقم غلط" in events
    assert f"Company refused the cancel on {order}" in events


def test_custom_story_validation_checks_delays_and_bad_input():
    from wasel_runtime import playground_stories

    check = playground_stories.check
    assert check("")[0] is None
    assert "JSON block" in check("not json")[1][0]
    late = OWN_STORY | {"kind": "late", "first": "Driver", "reason": "No Answer"}
    own, problems = check(json.dumps(late))
    assert problems == []
    assert own["start"] == {"status": "Delayed", "reason": "No Answer لم يرد", "next": "Driver"}
    own, problems = check(json.dumps(late | {"title": "  ", "knows": {"Customer": "Yes"}}))
    assert own is None
    assert any("title” is missing" in problem for problem in problems)
    assert any("Customer” is not a person here" in problem for problem in problems)
    assert any("driver knows" in problem for problem in problems)


def test_each_grader_shop_has_its_own_manager_and_staff(hosted_company):
    service, _ = hosted_company
    shops = playground.shops(service)
    assert len({s.manager for s in shops}) == len({s.staff for s in shops}) == len(shops)
    for shop in shops:
        assert shop.desk == playground.desk(shop.branch, shop.merchant_id)
        managers = {
            m.branch_id: m.recipient.recipient_reference for m in service.settings.branch_managers
        }
        assert managers[shop.desk] == shop.manager
        assert shop.names[shop.manager]  # shown by the branch manager's name


PAGES = (
    "/operations",
    "/operations/outcomes",
    "/operations/outcomes?days=30",
    "/operations/quality",
    "/operations/quality?days=30",
    "/operations/testing",
    "/operations/system",
    "/operations/health",
    "/operations/state",
    "/operations/pulse",
)


def test_every_page_reads_through_the_filter(hosted_company):
    service, client = hosted_company
    grader = client("grader", GRADER_PASSWORD)
    staff = client("owner", STAFF_PASSWORD)
    (mine,) = _leased(service)
    later = datetime.now(UTC) + timedelta(days=30)
    own, _ = _open(service, mine, at=later)
    _open(service, viewer_scope.HISTORY, at=later)
    _open(service, "fixture-merchant", at=later)
    for who in (grader, staff):
        for path in PAGES:
            response = who.get(path, follow_redirects=False)
            assert response.status_code in (200, 303, 308), (path, response.text[:300])
    assert grader.get(f"/operations/cases/{own.case_id}").status_code == 200


def test_signing_out_ends_the_graders_cases_and_resets_the_view(hosted_company):
    service, client = hosted_company
    grader = client("grader", GRADER_PASSWORD)
    (mine,) = _leased(service)
    with service.shop_clock(mine):  # opened during the session, on the shop's clock
        case, label = _open(service, mine, at=service.clock())
    assert label in grader.get("/operations").text
    grader.post("/sign-out", headers={"Origin": f"https://{HOST}"}, follow_redirects=False)
    store = SQLiteCoordinationStore(service.database)
    assert store.load_case(mine, case.case_id).closure_reason == playground.SESSION_ENDED
    # Every shop is used once before any is given again, then the old case is out of view.
    for _ in range(len(playground.shops(service))):
        again = client("grader", GRADER_PASSWORD)
    assert _leased(service)[-1] == mine
    assert label not in again.get("/operations").text
    assert again.get(f"/operations/cases/{case.case_id}").status_code == 404


def test_an_expired_session_leaves_nothing_waking(hosted_company):
    service, client = hosted_company
    client("grader", GRADER_PASSWORD)
    (mine,) = _leased(service)
    case, _ = _open(service, mine, at=datetime.now(UTC) + timedelta(days=30))
    assert playground.end_old_sessions(service) == 0  # the session is still running
    week_later = datetime.now(UTC) + timedelta(hours=200)
    assert playground.end_old_sessions(service, now=week_later) == 1
    store = SQLiteCoordinationStore(service.database)
    assert not store.load_case(mine, case.case_id).is_open


def test_the_recorded_history_fills_a_graders_dashboards_only(hosted_company):
    from wasel_runtime import history

    service, client = hosted_company
    now = service.clock()
    assert history.refresh(service, now) is True
    assert history.refresh(service, now + timedelta(minutes=30)) is False  # once an hour
    with service.database.transaction() as con:
        cases = con.execute(
            "SELECT case_id, json_extract(payload,'$.opened_at'), closed_at "
            "FROM coordination_cases WHERE merchant_id=?",
            (viewer_scope.HISTORY,),
        ).fetchall()
        pending = con.execute(
            "SELECT d.case_id, MIN(d.due_at) FROM coordination_deadlines d "
            "JOIN coordination_cases c USING(case_id) WHERE c.merchant_id=? "
            "AND d.state='pending' GROUP BY d.case_id",
            (viewer_scope.HISTORY,),
        ).fetchall()
    assert len(cases) == 55
    # A snapshot frozen at now: finished plays end across the four weeks before the last half
    # day; the unfinished ones are in progress, each with its next check still ahead after the
    # next hourly load (so none shows "No next check" or an overdue check).
    ends = [datetime.fromisoformat(c[2]) for c in cases if c[2]]
    assert len(ends) == 49
    assert all(now - timedelta(days=29) < end <= now - history.FINISHED_BY for end in ends)
    still = {c[0] for c in cases if not c[2]}
    assert {row[0] for row in pending} == still and len(still) == 6
    assert all(datetime.fromisoformat(row[1]) > now + history.EVERY for row in pending)
    # The agent never acts on the recorded shop: no wake, no new check (the switch tests
    # show `may_act` False keeps a merchant's due work waiting).
    assert not controls.agent_allowed(service, viewer_scope.HISTORY)
    # A second load replaces the history instead of adding to it.
    assert history.refresh(service, now + timedelta(hours=2)) is True
    assert history.refresh(service, now) is False  # loaded later than this
    with service.database.transaction() as con:
        assert (
            con.execute(
                "SELECT COUNT(*) FROM coordination_cases WHERE merchant_id=?",
                (viewer_scope.HISTORY,),
            ).fetchone()[0]
            == 55
        )

    grader = client("grader", GRADER_PASSWORD)
    staff = client("owner", STAFF_PASSWORD)
    outcomes = grader.get("/operations/outcomes?days=30").text
    assert "Data: recorded test plays and the cases you play here" in outcomes
    assert "playground shops and recorded test plays are hidden" in staff.get("/operations").text
    # The 30-day Outcomes count the history under its own name; staff's do not.
    assert "No real cases yet" not in outcomes and "49 of 49" in outcomes
    assert "No real cases yet" in staff.get("/operations/outcomes?days=30").text
    for path in PAGES:
        assert grader.get(path, follow_redirects=False).status_code in (200, 303, 308), path
