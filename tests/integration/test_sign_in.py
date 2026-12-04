"""GA1-GA4 (owner, 2026-11-25): sign-in for the hosted service, the grader's view-only pages
and the playground's own shop per grader. Scripted model answers, the local simulator and real
SQLite; no model or provider calls."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_service import Model

from wasel_core.memory.database import SQLiteDatabase
from wasel_runtime import access, playground
from wasel_runtime.channel import LocalChannel
from wasel_runtime.http import create_app
from wasel_runtime.service import Service
from wasel_runtime.settings import RuntimeSettings, SignInSettings

SECRET = "invented-test-secret-0001"
GRADER_PASSWORD = "invented-grader-pass"
STAFF_PASSWORD = "invented-staff-pass"
HOST = "wasel.example.test"
ENV = {
    access.SECRET_VARIABLE: "x" * 40,
    access.STAFF_VARIABLE: "owner=" + access.hash_password(STAFF_PASSWORD),
}


def _settings(simulator_settings, sign_in=True):
    data = simulator_settings.model_dump()
    if sign_in:
        data["service"]["sign_in"] = SignInSettings(
            public_hosts=(HOST,),
            grader_password_hash=access.hash_password(GRADER_PASSWORD),
        ).model_dump()
    return RuntimeSettings.model_validate(data)


@pytest.fixture
def hosted(simulator_settings, company):
    settings = _settings(simulator_settings)
    SQLiteDatabase.initialize(settings.application_database, dataset="synthetic")
    database = SQLiteDatabase(settings.application_database, dataset="synthetic")
    channel = LocalChannel(database)
    service = Service(settings, endpoint=Model(), company=company, messaging=channel)
    app = create_app(
        service, secret=SECRET, channel=channel, manage=False, test_chat=True, environ=ENV
    )

    def client():
        return TestClient(app, base_url=f"https://{HOST}", client=("203.0.113.5", 4000))

    return service, client


def _sign_in(client, name, password):
    return client.post(
        "/sign-in",
        data={"name": name, "password": password, "next": ""},
        headers={"Origin": f"https://{HOST}"},
        follow_redirects=False,
    )


def _token(page):
    return page.text.split("const TOKEN = ", 1)[1].split(",", 1)[0].strip('"')


def test_pages_need_a_session_on_the_hosted_service(hosted):
    _, client = hosted
    c = client()
    page = c.get("/operations", headers={"Accept": "text/html"}, follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"].startswith("/sign-in?next=")
    assert c.get("/operations/state").status_code == 401
    assert c.get("/sign-in").status_code == 200
    assert c.get("/operations/assets/buttons.js").status_code == 200
    other = TestClient(c.app, base_url="https://elsewhere.example.test")
    assert other.get("/sign-in").status_code == 403
    assert _sign_in(c, "grader", "wrong").headers["location"].startswith("/sign-in?")


def test_wrong_passwords_are_slowed(hosted):
    _, client = hosted
    c = client()
    for _ in range(access.FAILED_LIMIT):
        _sign_in(c, "grader", "wrong")
    answer = _sign_in(c, "grader", GRADER_PASSWORD)
    assert "Too+many" in answer.headers["location"] or "Too%20many" in answer.headers["location"]


def test_staff_sign_in_keeps_every_control(hosted):
    _, client = hosted
    c = client()
    done = _sign_in(c, "owner", STAFF_PASSWORD)
    assert done.status_code == 303 and done.headers["location"] == "/operations"
    cookie = done.headers["set-cookie"]
    assert "HttpOnly" in cookie and "Secure" in cookie
    system = c.get("/operations/system")
    assert system.status_code == 200 and "method='post'" in system.text.replace('"', "'")
    assert "Signed in as" in system.text and "(staff)" in system.text


def test_the_grader_sees_every_page_without_controls(hosted):
    _, client = hosted
    c = client()
    done = _sign_in(c, "grader", GRADER_PASSWORD)
    assert done.headers["location"] == "/operations/playground"
    for path in (
        "/operations",
        "/operations/system",
        "/operations/testing",
        "/operations/production",
        "/operations/health",
        "/operations/ratings",
        "/operations/playground",
    ):
        page = c.get(path)
        assert page.status_code == 200, path
        forms = page.text.replace('"', "'").count("method='post'")
        assert forms == 1, path  # only the sign-out button
    token = _token(c.get("/operations/playground"))
    action = c.post(
        "/operations/actions",
        data={"token": token, "action": "pause_agent", "actor": "x", "action_id": "a1"},
        headers={"Origin": f"https://{HOST}"},
    )
    assert action.status_code == 403
    assert c.get("/test-chat", follow_redirects=False).status_code == 303


def test_each_grader_gets_their_own_shop(hosted):
    service, client = hosted
    first, second = client(), client()
    _sign_in(first, "grader", GRADER_PASSWORD)
    _sign_in(second, "grader", GRADER_PASSWORD)
    shops = playground.shops(service)
    assert len(shops) == 2  # the example accounts' two shops
    one, two = (
        access.Sessions(service.settings.service.sign_in, ENV).read(c.cookies[access.COOKIE])
        for c in (first, second)
    )
    assert one.shop != two.shop
    mine = playground.shop(service, one.shop)
    theirs = playground.shop(service, two.shop)
    token = _token(first.get("/operations/playground"))
    headers = {"X-Wasel-Token": token, "Origin": f"https://{HOST}"}
    # Another shop's people and orders are out of reach.
    assert first.get("/test-chat/state", params={"sender": theirs.owner}).status_code == 403
    event = {"sender": theirs.owner, "message_id": "m1", "kind": "menu", "menu": "order"}
    assert first.post("/test-chat/event", json=event, headers=headers).status_code == 403
    staff = {"sender": mine.owner, "message_id": "m2", "kind": "pause"}
    assert first.post("/test-chat/event", json=staff, headers=headers).status_code == 403
    # Company events come only from the page's stories, in the grader's own shop.
    added = first.post(
        "/test-chat/control",
        json={"action": "website_order", "merchant": theirs.merchant_id},
        headers=headers,
    )
    assert added.status_code == 422
    story = {"action": "scenario", "name": "late"}
    assert first.post("/test-chat/control", json=story, headers=headers).status_code == 200
    view = first.get("/test-chat/state", params={"sender": mine.owner}).json()
    assert [o["merchant"] for o in view["company_orders"]] == [mine.merchant_id]
    assert {p["sender"] for p in view["people"]} == mine.senders()
    pause = first.post(
        "/test-chat/control", json={"action": "advance", "hours": 1}, headers=headers
    )
    assert pause.status_code == 200


@pytest.mark.parametrize("hours", [1, 24])
def test_playground_clock_can_retry_after_a_restart(hosted, hours, monkeypatch):
    service, client = hosted
    before_restart = client()
    _sign_in(before_restart, "grader", GRADER_PASSWORD)
    old_token = _token(before_restart.get("/operations/playground"))
    app = create_app(
        service, secret=SECRET, channel=service.messaging, manage=False, test_chat=True, environ=ENV
    )
    restarted = TestClient(app, base_url=f"https://{HOST}")
    path = "/test-chat/control"
    advance = {"action": "advance", "hours": hours}
    headers = {"X-Wasel-Token": old_token, "Origin": f"https://{HOST}"}
    wall_time = datetime.now(UTC)

    class FixedWallClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return wall_time.astimezone(tz)

    monkeypatch.setattr("wasel_runtime.simulator.state.datetime", FixedWallClock)
    before = service.clock()
    unsigned = restarted.post(path, json=advance, headers=headers)
    assert unsigned.status_code == 401 and "X-Wasel-Token" not in unsigned.headers
    restarted.cookies.update(before_restart.cookies)
    foreign = restarted.post(path, json=advance, headers=headers | {"Origin": "https://other.test"})
    assert foreign.status_code == 403 and "X-Wasel-Token" not in foreign.headers

    stale = restarted.post(path, json=advance, headers=headers)
    assert stale.status_code == 403 and stale.headers["Cache-Control"] == "no-store"
    new_token = stale.headers["X-Wasel-Token"]
    assert new_token != old_token
    assert service.clock() == before
    moved = restarted.post(path, json=advance, headers=headers | {"X-Wasel-Token": new_token})
    assert moved.is_success
    assert service.clock() == before + timedelta(hours=hours)


def test_staff_return_to_the_selected_playground_shop(hosted):
    service, client = hosted
    c = client()
    _sign_in(c, "owner", STAFF_PASSWORD)
    first, second = playground.shops(service)
    url = "/operations/playground"
    assert f'"shop": "{first.merchant_id}"' in c.get(url).text
    assert f'"shop": "{second.merchant_id}"' in c.get(url, params={"shop": second.merchant_id}).text
    assert c.get("/operations").status_code == 200
    assert c.get(url, params={"shop": "missing"}).status_code == 404
    assert f'"shop": "{second.merchant_id}"' in c.get(url).text


def test_a_story_starts_with_one_click(hosted):
    service, client = hosted
    c = client()
    _sign_in(c, "grader", GRADER_PASSWORD)
    token = _token(c.get("/operations/playground"))
    headers = {"X-Wasel-Token": token, "Origin": f"https://{HOST}"}
    done = c.post(
        "/test-chat/control", json={"action": "scenario", "name": "late"}, headers=headers
    )
    assert done.status_code == 200, done.text
    assert done.json()["next"] == "Driver" and "Delayed" in done.json()["result"]
    bad = c.post("/test-chat/control", json={"action": "scenario", "name": "x"}, headers=headers)
    assert bad.status_code == 422


def test_without_sign_in_the_pages_stay_this_machine_only(simulator_settings, company):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    channel = LocalChannel(
        SQLiteDatabase(simulator_settings.application_database, dataset="synthetic")
    )
    service = Service(simulator_settings, endpoint=Model(), company=company, messaging=channel)
    app = create_app(service, secret=SECRET, channel=channel, manage=False, test_chat=True)
    local = TestClient(app, base_url="http://127.0.0.1:8780", client=("127.0.0.1", 5))
    page = local.get("/operations/playground")
    assert page.status_code == 200 and "Fixture Shop" in page.text
    assert "Signed in as" not in page.text and "/sign-in" not in [r.path for r in app.routes]
    away = TestClient(app, base_url="http://127.0.0.1:8780", client=("203.0.113.5", 5))
    assert away.get("/operations/playground").status_code == 403


def test_the_generated_pool_matches_the_committed_files(tmp_path):
    root = Path(__file__).resolve().parents[2]
    (tmp_path / "service.toml").write_text(
        (root / "deploy/service.toml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    for path in playground.write(tmp_path, root / "examples"):
        committed = (root / "deploy" / path.name).read_text(encoding="utf-8")
        assert committed == path.read_text(encoding="utf-8"), path.name
    committed = (root / "deploy/playground.toml").read_text(encoding="utf-8")
    assert access.check_password(
        playground.GRADER_PASSWORD,
        committed.split('grader_password_hash = "', 1)[1].split('"', 1)[0],
    )


def test_session_cookies_cannot_be_forged(simulator_settings):
    sign_in = SignInSettings(public_hosts=(HOST,), grader_password_hash="x")
    sessions = access.Sessions(sign_in, ENV)
    cookie = sessions.issue(access.Viewer(name="grader", role=access.GRADER, shop="s"))
    assert sessions.read(cookie).shop == "s"
    data, _, sig = cookie.rpartition(".")
    assert sessions.read(data + "." + "0" * len(sig)) is None
    staff = sessions.issue(access.Viewer(name="gone", role=access.STAFF))
    assert sessions.read(staff) is None  # not a staff account in the environment
    with pytest.raises(ValueError):
        access.Sessions(sign_in, {})


def test_the_playground_shows_every_thread_and_what_happened(hosted):
    service, client = hosted
    c = client()
    _sign_in(c, "grader", GRADER_PASSWORD)
    token = _token(c.get("/operations/playground"))
    headers = {"X-Wasel-Token": token, "Origin": f"https://{HOST}"}
    viewer = access.Sessions(service.settings.service.sign_in, ENV).read(c.cookies[access.COOKIE])
    mine = playground.shop(service, viewer.shop)
    event = {"sender": mine.owner, "message_id": "m1", "kind": "menu", "menu": "order"}
    assert c.post("/test-chat/event", json=event, headers=headers).status_code == 200
    c.post("/test-chat/control", json={"action": "scenario", "name": "late"}, headers=headers)
    view = c.get("/test-chat/state", params={"sender": mine.owner}).json()
    assert [t["role"] for t in view["threads"]] == [role for role, _ in mine.people()]
    owner = view["threads"][0]["messages"]
    assert any(m["who"] == "wasel" for m in owner) and owner[0]["who"] == "person"
    texts = [e["text"] for e in view["events"]]
    assert any(t.startswith("Order #") and t.endswith("created") for t in texts)
    assert any("Delayed: No Answer لم يرد" in t for t in texts)
    assert view["company_orders"][0]["short"].startswith("#")
    assert set(view["agent"]) == {"busy", "awaited"}
    # The order chat's messages belong to no case, so a chapter's end card leaves them out.
    assert all(m["case"] is None for m in owner if m["who"] == "wasel")
    assert all(m["message_reference"] for m in owner if m["who"] == "wasel")


def test_start_fresh_gives_a_grader_a_clean_shop(hosted):
    service, client = hosted
    c = client()
    _sign_in(c, "grader", GRADER_PASSWORD)
    sessions = access.Sessions(service.settings.service.sign_in, ENV)
    before = sessions.read(c.cookies[access.COOKIE])
    token = _token(c.get("/operations/playground"))
    headers = {"X-Wasel-Token": token, "Origin": f"https://{HOST}"}
    assert c.post("/operations/playground/fresh", json={}).status_code == 403  # no token
    done = c.post("/operations/playground/fresh", json={}, headers=headers)
    assert done.status_code == 200
    after = sessions.read(c.cookies[access.COOKIE])
    assert after.shop == done.json()["shop"] and after.shop != before.shop
    assert after.since >= before.since and after.sim_since


def test_the_playground_is_laid_out_as_a_journey(simulator_settings, company):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    channel = LocalChannel(
        SQLiteDatabase(simulator_settings.application_database, dataset="synthetic")
    )
    service = Service(simulator_settings, endpoint=Model(), company=company, messaging=channel)
    app = create_app(service, secret=SECRET, channel=channel, manage=False, test_chat=True)
    local = TestClient(app, base_url="http://127.0.0.1:8780", client=("127.0.0.1", 5))
    page = local.get("/operations/playground").text
    for part in (
        "Your move",
        "id='pg-steps'",
        "id='pg-end'",
        "class='pg-meter'",
        "Your turn",
        "Take the tour",
        "role='dialog' aria-modal='true'",
    ):
        assert part in page
    assert page.count("data-start=") == 3 + 8 and "Surprise me" in page
    assert "__ICONS__" not in page and "__SITUATIONS__" not in page
    # Arabic lines read right to left: each bubble line takes its own direction (QA, 2026-12-01).
    assert "unicode-bidi:plaintext" in page.split(".pg-msg{", 1)[1].split("}", 1)[0]
    assert page.count("dir='auto'></textarea>") == 4
    # One time move at a time, and the browser's "Failed to fetch" never shown (QA, 2026-12-01).
    assert "async function moveTime" in page and "if (timeButtons.some(b => b.disabled))" in page
    assert "Can't reach the service right now." in page
    # Moustafa, 2026-12-03: the checks chip says it covers message rules only, a blocked action
    # has its own line under Your move, and the chapter result leads with the case's outcome.
    assert "Live checks: passing" not in page and "Message checks: no open issues" in page
    assert "<p class='pg-blocked' id='pg-blocked' aria-live='polite' hidden></p>" in page
    assert "function renderBlocked(c)" in page and "function renderOutcome(live)" in page
    assert 'end.append(title, outcome, node("div", "What happened:"), ul, row);' in page
    # Moustafa, 2026-12-03: Your move, the clock, the steps, events and orders share one side
    # panel that stays beside the chats; the picker folds to one line while a chapter runs.
    order = [
        "id='pg-picker'",
        "class='pg-side'",
        "id='pg-end'",
        "class='pg-card pg-yours'",
        "id='pg-asked'",
        "id='pg-acts'",
        "id='pg-ideas'",
        "id='pg-blocked'",
        "id='pg-evidence'",
        "id='pg-inspect'",
        "class='pg-bar'",
        "id='pg-steps'",
        "id='pg-events'",
        "id='pg-orders'",
        "class='pg-threads'",
    ]
    assert [page.index(part) for part in order] == sorted(page.index(part) for part in order)
    assert "aria-controls='pg-picker'" in page and "id='pg-now' hidden" in page
    # Moustafa, 2026-12-03: one turn fits the panel. Who you are, what the agent wrote, what to
    # do, then the case in one small box; the long introduction folds while a chapter runs; the
    # shop's record shows the newest events first with a button for the rest.
    assert "id='pg-free'" not in page and "Agent wrote:" not in page
    assert "<div class='pg-context'><div class='pg-evidence' id='pg-evidence'>" in page
    assert "<span id='pg-intro'> Play every person" in page
    assert '$("pg-intro").hidden = folded;' in page
    assert "id='pg-events-more' aria-controls='pg-events'" in page
    wide = page.split("@container pg (min-width:760px){", 1)[1].split("\n}\n", 1)[0]
    assert "position:sticky" in wide and "max-height:calc(100vh - 24px)" in wide
    # In the panel the clock heads it and stays there; it never floats over the card below.
    assert ".pg-side .pg-bar{order:-1;position:sticky;top:0;" in wide and "bottom:0" not in wide
    assert "@container pg (min-width:1100px)" in page and "pg-lower" not in page
    # The company menu fits one row of a side-by-side chat; its name moved to the group.
    assert "<div class='pg-menu' role='group' aria-label='Company menu'" in page
    assert "<span>Company menu:</span>" not in page


def test_every_situation_starts_from_a_company_record(company_service):
    """The situations library: each card's story writes its status and September reason label,
    and a refused cancel carries the shop's rejection."""
    from wasel_runtime.playground_page import SITUATIONS

    service, chat = company_service
    shop = playground.shops(service)[1]
    for situation in SITUATIONS:
        story = playground.SCENARIOS[situation["key"]]
        started = playground.scenario(chat, shop, situation["key"])
        assert started["next"] == story["next"]
        with chat.company.state.transaction() as con:
            rows = con.execute(
                "SELECT payload FROM order_steps WHERE number=? ORDER BY sequence",
                (started["number"],),
            )
            last = [json.loads(r["payload"]) for r in rows][-1]
            rejected = con.execute(
                "SELECT COUNT(*) FROM cancellation_rejections WHERE number=?",
                (started["number"],),
            ).fetchone()[0]
        assert (last["status"], last["reason"]) == (story["status"], story["reason"])
        assert rejected == (story["status"] == "Request Cancel")


def test_start_fresh_on_a_local_run_hides_earlier_messages(simulator_settings, company):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    channel = LocalChannel(
        SQLiteDatabase(simulator_settings.application_database, dataset="synthetic")
    )
    service = Service(simulator_settings, endpoint=Model(), company=company, messaging=channel)
    app = create_app(service, secret=SECRET, channel=channel, manage=False, test_chat=True)
    local = TestClient(app, base_url="http://127.0.0.1:8780", client=("127.0.0.1", 5))
    shop = playground.shops(service)[0]
    token = _token(local.get("/operations/playground"))
    headers = {"X-Wasel-Token": token}
    event = {"sender": shop.owner, "message_id": "m1", "kind": "menu", "menu": "order"}
    local.post(f"/test-chat/event?shop={shop.merchant_id}", json=event, headers=headers)
    params = {"sender": shop.owner, "shop": shop.merchant_id}
    assert local.get("/test-chat/state", params=params).json()["threads"][0]["messages"]
    fresh = local.post(f"/operations/playground/fresh?shop={shop.merchant_id}", headers=headers)
    assert fresh.status_code == 200
    view = local.get("/test-chat/state", params=params).json()
    assert view["threads"][0]["messages"] == [] and view["events"] == []


def test_start_fresh_hides_words_typed_after_the_clock_moved_ahead(simulator_settings, company):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    channel = LocalChannel(
        SQLiteDatabase(simulator_settings.application_database, dataset="synthetic")
    )
    service = Service(simulator_settings, endpoint=Model(), company=company, messaging=channel)
    app = create_app(service, secret=SECRET, channel=channel, manage=False, test_chat=True)
    local = TestClient(app, base_url="http://127.0.0.1:8780", client=("127.0.0.1", 5))
    shop = playground.shops(service)[0]
    headers = {"X-Wasel-Token": _token(local.get("/operations/playground"))}
    query = f"?shop={shop.merchant_id}"
    moved = {"action": "advance", "hours": 24}
    assert local.post("/test-chat/control" + query, json=moved, headers=headers).is_success
    event = {"sender": shop.owner, "message_id": "m1", "kind": "text", "text": "hello"}
    local.post("/test-chat/event" + query, json=event, headers=headers)
    params = {"sender": shop.owner, "shop": shop.merchant_id}
    menu = {"sender": shop.owner, "message_id": "m2", "kind": "menu", "menu": "order"}
    local.post("/test-chat/event" + query, json=menu, headers=headers)
    view = local.get("/test-chat/state", params=params).json()
    messages = view["threads"][0]["messages"]
    assert {m["who"] for m in messages} == {"person", "wasel"}
    assert view["agent"]["awaited"] == ["Shop owner"]  # an open order chat waits on the owner
    # Owner, 2026-11-30: typed and sent messages are both on the shop time, a day ahead.
    shop_now = datetime.fromisoformat(view["panel"]["simulator_time"])
    for message in messages:
        assert abs(datetime.fromisoformat(message["at"]) - shop_now) < timedelta(minutes=5)
    assert local.post("/operations/playground/fresh" + query, headers=headers).is_success
    view = local.get("/test-chat/state", params=params).json()
    assert view["threads"][0]["messages"] == []


# GA5-GA7: the hosted pretend company.


@pytest.fixture
def company_service(tmp_path):
    from wasel_runtime.settings import load_settings
    from wasel_runtime.simulator.company import SimulatedCompany
    from wasel_runtime.simulator.state import SimulatorState

    root = Path(__file__).resolve().parents[2]
    data = load_settings(root / "deploy/playground.toml").model_dump()
    data["service"]["usage_directory"] = tmp_path / "usage"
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
    from wasel_runtime.test_chat import TestChat

    return service, TestChat(service, channel)


def test_the_pretend_company_is_shaped_like_the_real_one():
    from wasel_runtime import playground_company

    company = playground_company.build()
    assert len(company["branches"]) == 7
    assert sum(len(b["routes"]) for b in company["branches"]) == 61
    assert sum(len(b["extra_drivers"]) for b in company["branches"]) == 35
    names = [d["name"] for d in playground_company.drivers(company).values()]
    assert len(names) == len(set(names)) == 96
    areas = [a["name"] for a in playground_company.geography(company)["areas"]]
    assert len(areas) == len(set(areas))
    assert all(route["areas"] for b in company["branches"] for route in b["routes"])
    assert company == playground_company.build()  # the same on every run
    for branch in company["branches"]:  # QA, 2026-12-01: no two Nadines in one branch office
        office = [branch["manager"]["name"]] + [s["name"] for s in branch["staff"]]
        assert len({name.split()[0] for name in office}) == len(office), branch["id"]


def test_a_story_goes_to_a_free_route_driver_of_the_shop_branch(company_service):
    from wasel_runtime import playground_company

    service, chat = company_service
    found = playground.shops(service)
    assert [s.merchant_id for s in found] == [f"shop-{n:02d}" for n in range(1, 31)]
    shop = found[0]  # the fixture shop is not part of the pretend company
    assert shop.branch_name
    first = playground.scenario(chat, shop, "late")
    second = playground.scenario(chat, shop, "late")
    drivers = playground_company.drivers(playground.company_data(service))
    with chat.company.state.transaction() as con:
        holders = [
            json.loads(row["payload"])["holder"]["reference"]
            for row in con.execute(
                "SELECT payload FROM order_steps WHERE number IN (?,?) AND payload LIKE "
                "'%Delayed%' ORDER BY number",
                (first["number"], second["number"]),
            )
        ]
    assert all(drivers[h]["branch"] == shop.branch for h in holders)
    assert "carried by" in first["result"] and "route" in first["result"]
    # The current driver is the one holding the shop's latest order, shown by name.
    current = playground.current_driver(chat, shop, None)
    assert current == f"synthetic:{holders[-1]}"
    assert drivers[holders[-1]]["name"] in shop.names[current]


def test_a_busy_driver_is_not_given_a_new_story(company_service):
    service, chat = company_service
    data = playground.company_data(service)
    branch, route = data["branches"][0], data["branches"][0]["routes"][0]
    original = playground._busy_drivers
    try:
        playground._busy_drivers = lambda chat: {route["driver"]["reference"]}
        chosen = playground.route_driver(chat, branch, route)
    finally:
        playground._busy_drivers = original
    assert chosen != route["driver"] and chosen["reference"].startswith("driver-")


def test_the_rest_of_the_company_keeps_working(company_service):
    from datetime import datetime

    service, chat = company_service
    state = chat.company.state
    hour = datetime.now(playground.BEIRUT).hour
    noon = (12 - hour) % 24 * 3600  # move to a working hour
    state.advance(noon)
    first = playground.background_tick(service)  # starts the clock
    state.advance(3 * 3600)
    made = playground.background_tick(service)
    assert first["created"] == 0 and made["created"] > 0
    state.advance(2 * 3600)
    moved = playground.background_tick(service)
    assert moved["moved"] > 0
    with state.transaction() as con:
        merchants = {r[0] for r in con.execute("SELECT merchant FROM orders")}
    assert merchants and all(m.startswith("store-") for m in merchants)  # never a grader's shop
    today = playground.company_today(chat)
    assert today["orders_today"] > 0 and today["drivers"] == 96


def test_the_one_click_stories_follow_the_company_record(company_service):
    """The stories use the company's own labels, which the playbooks are keyed on, and the cancel
    story follows the record: the driver's attempt, the parcel back in the warehouse, the office's
    cancel request about 20 hours later under the system holder, then the merchant's rejection."""
    from datetime import datetime

    from wasel_core.coordination.investigation.agent import DELAY_PLAYBOOK, PLAYBOOK

    service, chat = company_service
    shop = playground.shops(service)[1]
    since = chat.company.state.now().isoformat()
    late = playground.scenario(chat, shop, "late")
    cancel = playground.scenario(chat, shop, "cancel")
    with chat.company.state.transaction() as con:

        def steps(number):
            rows = con.execute(
                "SELECT payload FROM order_steps WHERE number=? ORDER BY sequence", (number,)
            )
            return [json.loads(r["payload"]) for r in rows]

        late_steps, cancel_steps = steps(late["number"]), steps(cancel["number"])
        (reply,) = [
            json.loads(r["payload"])["merchant_reply"]
            for r in con.execute(
                "SELECT payload FROM cancellation_rejections WHERE number=?", (cancel["number"],)
            )
        ]
    assert [s["status"] for s in late_steps] == ["Picked Up", "Delayed"]
    assert late_steps[-1]["reason"] == "No Answer لم يرد" in PLAYBOOK["reasons"]
    assert [(s["status"], s["holder"]["kind"]) for s in cancel_steps] == [
        ("Picked Up", "person"),
        ("Delayed", "person"),
        ("In Warehouse", "branch"),
        ("Request Cancel", "virtual"),
    ]
    attempt, back, request = cancel_steps[1], cancel_steps[2], cancel_steps[3]
    assert attempt["reason"] == "No Answer لم يرد"
    assert request["reason"] == "لم يرد اكثر من مرة" in PLAYBOOK["reasons"]
    assert request["reason"] in DELAY_PLAYBOOK["matching_cancellation_reasons"]
    assert request["holder"]["display_name"] == "Virtual Driver (office account)"
    assert back["holder"]["reference"] == shop.branch
    hours = (
        datetime.fromisoformat(request["occurred_at"])
        - datetime.fromisoformat(attempt["occurred_at"])
    ).total_seconds() / 3600
    assert hours == pytest.approx(19.5, abs=0.1)
    assert reply == "Please don't cancel — the customer still wants the order."
    # The grader still sees the driver and yesterday's attempt, though both precede the lease.
    driver = f"synthetic:{attempt['holder']['reference']}"
    assert playground.current_driver(chat, shop, since) == driver
    texts = [e["text"] for e in playground.events(chat, shop, since, limit=50)]
    short = playground.short(cancel["number"])
    assert f"Company: order {short} Delayed: No Answer لم يرد" in texts
    assert f"Company refused the cancel on {short}" in texts


def test_a_new_cancel_story_keeps_its_history_after_other_stories(company_service):
    """QA, 2026-12-01: the 20 newest events used to drop the cancel story's earlier steps
    (dated yesterday) once a few situations had been played; they now count from when the order
    appeared, so the story just started is shown whole and older stories drop out first."""
    service, chat = company_service
    shop = playground.shops(service)[1]
    since = chat.company.state.now().isoformat()
    for name in ("late", "wrong-number", "not-ordered", "wrong-item", "no-whatsapp", "late"):
        playground.scenario(chat, shop, name)
    cancel = playground.scenario(chat, shop, "customer-cancels")
    shown = playground.events(chat, shop, since)
    texts = [e["text"] for e in shown]
    order = playground.short(cancel["number"])
    assert len(shown) == 20
    for step in ("Picked Up", "Delayed: No Answer لم يرد", "In Warehouse"):
        assert f"Company: order {order} {step}" in texts
    assert f"Company refused the cancel on {order}" in texts
    assert [e["at"] for e in shown] == sorted(e["at"] for e in shown)  # still oldest first
    # Shown as created no later than its pickup yesterday (QA, 2026-12-01).
    mine = [e["text"] for e in shown if order in e["text"]]
    assert mine[:2] == [f"Order {order} created", f"Company: order {order} Picked Up"]


def test_background_reasons_and_moves_follow_september():
    import random

    rng = random.Random(1)
    picks = {playground._reason(rng, playground.DELAY_REASONS) for _ in range(500)}
    assert "Request Postpone طلب تأجيل" in picks and "No Answer لم يرد" in picks
    for status, (_, nexts) in playground.MOVES.items():
        assert sum(chance for _, chance in nexts) == pytest.approx(1.0, abs=0.002), status


def test_the_playground_knows_when_the_agent_is_done_and_whom_it_waits_on(company_service):
    """Owner, 2026-11-30: a quiet decision must not look like the agent is still writing, and
    Your move asks for a reply only from someone a case is waiting on."""
    from datetime import UTC, datetime

    from wasel_core.domain.messaging import MessageRecipient

    service, chat = company_service
    shop = playground.shops(service)[1]
    cast = shop.people()
    assert playground.agent_status(chat, shop, cast) == {"busy": False, "awaited": []}
    owner = MessageRecipient(channel="whatsapp", recipient_reference=shop.owner)
    service.memory.hold_inbound(owner, "k1", "hello", None, datetime.now(UTC))
    assert playground.agent_status(chat, shop, cast)["busy"]  # not handled yet
    other = playground.shops(service)[2]
    assert not playground.agent_status(chat, other, other.people())["busy"]  # another shop
    service.memory.mark_pending_tried(owner)
    assert not playground.agent_status(chat, shop, cast)["busy"]  # a failed turn is not work
    rows = [
        {"order": "A", "waiting": ["Parcel holder", "Staff"]},
        {"order": "A", "waiting": ["Merchant · store-1", "Branch manager"]},
        {"order": "B", "waiting": ["Branch staff"]},
    ]
    assert playground.awaited_roles(rows, {"A"}) == ["Branch manager", "Driver", "Shop owner"]


def test_a_grader_can_record_the_delivery_of_their_own_order(company_service):
    """Owner, 2026-11-30: the playground plays the company too, so a delivery the driver reports
    can reach the company record (held by that driver) and close the case."""
    service, chat = company_service
    shop, other = playground.shops(service)[1], playground.shops(service)[2]
    late = playground.scenario(chat, shop, "late")
    number = late["number"]
    assert playground.latest_statuses(chat, [number]) == {number: "Delayed"}
    with pytest.raises(ValueError, match="your shop's orders"):
        playground.mark_delivered(chat, other, number)
    done = playground.mark_delivered(chat, shop, number)
    assert "as Delivered" in done["result"]
    with chat.company.state.transaction() as con:
        rows = con.execute(
            "SELECT payload FROM order_steps WHERE number=? ORDER BY sequence", (number,)
        )
        steps = [json.loads(r["payload"]) for r in rows]
    assert [s["status"] for s in steps] == ["Picked Up", "Delayed", "Delivered"]
    assert steps[-1]["holder"] == steps[-2]["holder"] and steps[-1]["branch_id"]
    with pytest.raises(ValueError, match="already Delivered"):
        playground.mark_delivered(chat, shop, number)


def test_a_refused_cancel_is_picked_up_again_before_it_is_delivered(company_service):
    """In September's moves Delivered only follows Picked Up or Delayed, so marking a refused
    cancel delivered records the driver picking it up again first (owner, 2026-11-30)."""
    service, chat = company_service
    shop = playground.shops(service)[1]
    number = playground.scenario(chat, shop, "cancel")["number"]
    playground.mark_delivered(chat, shop, number)
    with chat.company.state.transaction() as con:
        rows = con.execute(
            "SELECT payload FROM order_steps WHERE number=? ORDER BY sequence", (number,)
        )
        steps = [json.loads(r["payload"]) for r in rows]
    assert [s["status"] for s in steps][-3:] == ["Request Cancel", "Picked Up", "Delivered"]
    driver = steps[1]["holder"]  # the driver of yesterday's attempt
    assert steps[-2]["holder"] == steps[-1]["holder"] == driver


def test_playground_delivery_claim_waits_for_the_company_record(company_service, tmp_path):
    from copy import deepcopy

    from test_case_agent_plays import factory_for
    from test_case_agent_wake import calls

    original, chat = company_service
    shop = playground.shops(original)[1]
    claim = "I delivered it. I'll mark it Delivered in the app now."
    now = chat.company.state.now().astimezone(playground.BEIRUT)
    noon = now.replace(hour=12, minute=0, second=0, microsecond=0)
    if noon <= now:
        noon += timedelta(days=1)
    chat.company.state.advance(int((noon - now).total_seconds()))

    class DeliveryCheck:
        heard_claim = False

        async def step(self, messages, tools):
            view = json.loads(messages[1]["content"])
            driver = next(p for p in view["people"] if p["role"] == "driver")
            latest = view["steps"][-1]
            if latest["status"] == "Delivered":
                return calls(("close_case", {"step": latest["number"]}))
            results = [m for m in messages if m["role"] == "tool"]
            if results:
                if self.heard_claim:
                    if len(results) == 1:
                        return calls(
                            (
                                "send_message",
                                {
                                    "to": driver["id"],
                                    "text": "What time did the customer receive it?",
                                    "purpose": "ask",
                                    "expects": "fact",
                                },
                            )
                        )
                    return calls(
                        (
                            "wake_me",
                            {
                                "on_reply_from": driver["id"],
                                "at": {"kind": "in", "minutes": 1},
                                "why": "check delivery",
                            },
                        )
                    )
                return calls(("wake_me", {"on_reply_from": driver["id"], "why": "waiting"}))
            if any(line["said_by"] == "them" for line in driver["conversation"]):
                assert any(claim in m["content"] for m in messages if m["content"])
                self.heard_claim = True
                # The real close gate must refuse the attempt on a Delayed step.
                return calls(("close_case", {"step": latest["number"]}))
            return calls(
                (
                    "send_message",
                    {
                        "to": driver["id"],
                        "text": "Did you deliver the parcel?",
                        "purpose": "ask",
                        "expects": "fact",
                    },
                )
            )

    model, built = DeliveryCheck(), []
    options = original.settings.service.model_copy(
        update={
            "coordination_merchants": (shop.merchant_id,),
            "background_orders_per_day": 0,
            "sign_in": None,
            "tracing": False,
            "tracing_langfuse": False,
        }
    )
    service = Service(
        original.settings.model_copy(update={"service": options}),
        endpoint=Model(),
        company=chat.company,
        messaging=chat.channel,
        coordinator=factory_for(model, built),
    )
    app = create_app(service, secret=SECRET, channel=chat.channel, manage=False, test_chat=True)
    local = TestClient(app, base_url="http://127.0.0.1:8780", client=("127.0.0.1", 5))
    params = {"sender": shop.owner, "shop": shop.merchant_id}
    query = {"shop": shop.merchant_id}
    headers = {"X-Wasel-Token": _token(local.get("/operations/playground", params=query))}

    def state():
        response = local.get("/test-chat/state", params=params)
        assert response.is_success, response.text
        return response.json()

    def control(**action):
        response = local.post("/test-chat/control", params=query, json=action, headers=headers)
        assert response.is_success, response.text
        return response.json()

    try:
        initial = state()
        number = control(action="scenario", name="late")["number"]
        asked = state()
        driver = next(t for t in asked["threads"] if t["role"] == "Driver")
        approved = deepcopy(asked)
        approved["live"]["case"]["last_proposal_state"] = "approved"
        approved_driver = next(t for t in approved["threads"] if t["role"] == "Driver")
        approved_driver["messages"].insert(
            0, {"who": "person", "text": "I can try again.", "at": driver["messages"][0]["at"]}
        )
        response = local.post(
            "/test-chat/event",
            params=query,
            headers=headers,
            json={
                "kind": "text",
                "sender": driver["sender"],
                "message_id": "delivery-claim",
                "text": claim,
            },
        )
        assert response.is_success, response.text
        control(action="run_now")
        reported = state()
        assert model.heard_claim
        assert reported["live"]["case"]["is_open"]
        assert reported["live"]["case"]["company_status"] == "Delayed"

        # Move to 22:00 without running the waiting timer. The recorded delivery is an
        # order-change event and must wake the case before any scheduled check.
        chat.company.state.advance(10 * 3600)
        control(action="delivered", number=number)
        recorded = state()
        reported_and_marked = deepcopy(reported)
        reported_and_marked["_mark"] = True
        assert recorded["live"]["case"]["company_status"] == "Delivered"
        assert not recorded["live"]["case"]["is_open"]
        (case,) = service.coordinator.store.cases_for_order(shop.merchant_id, number)
        trace = service.coordinator.store.case_trace(shop.merchant_id, case.case_id)
        assert [e.data["reason"] for e in trace if e.kind == "case_wake_started"][-1] == (
            "order_changed"
        )

        first, after_approval, after_claim, pressed, after_close = _run_playground_script(
            shop,
            [initial, asked, approved, reported, reported_and_marked, recorded],
            tmp_path,
            chapter="late",
        )
        for turn in (first, after_approval):
            assert turn["ideas"] == ["Not yet.", claim]
            assert "First, check that the case is still open" not in turn["guide"]
        assert "First, check that the case is still open" in after_claim["guide"]
        # Moustafa, 2026-12-03: the button sits under the hint, not in the orders list below.
        short = playground.short(number)
        assert f"press Mark {short} delivered here" in after_claim["guide"]
        assert after_claim["acts"] == [
            {"tag": "BUTTON", "text": f"Mark {short} delivered", "href": ""}
        ]
        assert {"url": "/test-chat/control", "body": {"action": "delivered", "number": number}} in (
            pressed["posts"]
        )
        assert after_claim["picker_folded"] and after_claim["playing_line"] == (
            "Playing chapter 2: A late parcel"
        )
        assert after_claim["turn_roles"] == ["Driver"]
        assert after_claim["result"] is None
        assert after_close["result"] is not None
        assert after_close["turn_roles"] == []
        assert after_close["acts"] == [] and not after_close["picker_folded"]
        assert after_close["playing_line"] is None
    finally:
        service.stop()


def _run_playground_script(
    shop, views: list[dict], tmp_path: Path, *, chapter: str = "cancel", reopen_at: int = 0
) -> list[dict]:
    """Execute the real rendered playground <script> in Node against backend view snapshots."""
    import shutil
    import subprocess

    from wasel_runtime import playground_page

    node = shutil.which("node")
    if not node:
        pytest.skip("node is required to run playground browser script checks")
    page = playground_page.render(shop, [shop], token="tok", base_style="", coordination=True)
    script = page.split("<script>", 1)[1].rsplit("</script>", 1)[0]
    script_file = tmp_path / "playground.js"
    script_file.write_text(script, encoding="utf-8")
    assert subprocess.run([node, "--check", str(script_file)]).returncode == 0
    harness = r"""
const fs = require("fs");
const vm = require("vm");
const script = fs.readFileSync(process.argv[2], "utf8");
const VIEWS = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
const ROLES = JSON.parse(process.argv[4]);
const STORIES = JSON.parse(process.argv[5]);
const CHAPTER = process.argv[6] || "cancel";
const REOPEN_AT = Number(process.argv[7]);

function makeClassList() {
  const set = new Set();
  return {
    add: (...cs) => cs.forEach(c => c && set.add(c)),
    remove: (...cs) => cs.forEach(c => set.delete(c)),
    toggle: (c, f) => {
      const on = f === undefined ? !set.has(c) : Boolean(f);
      return on ? (set.add(c), true) : (set.delete(c), false);
    },
    contains: (c) => set.has(c),
  };
}
function makeEl(tag, opts = {}) {
  const el = {
    tagName: String(tag).toUpperCase(),
    dataset: opts.dataset ? { ...opts.dataset } : {},
    style: {},
    attrs: {},
    children: [],
    nodes: [],
    classList: makeClassList(),
    _className: "",
    _text: "",
    _html: "",
    hidden: false,
    disabled: false,
    open: false,
    value: "",
    offsetWidth: 0,
    scrollTop: 0,
    scrollHeight: 0,
    get className() { return this._className; },
    set className(v) {
      this._className = String(v || "");
      for (const c of this._className.split(/\s+/).filter(Boolean)) this.classList.add(c);
    },
    get textContent() { return this._text; },
    set textContent(v) {
      this._text = String(v ?? "");
      if (this._text === "") { this.children = []; this.nodes = []; }
    },
    get innerHTML() { return this._html; },
    set innerHTML(v) {
      this._html = String(v ?? "");
      if (this._html === "") { this.children = []; this.nodes = []; }
    },
    get lastChild() { return this.nodes[this.nodes.length - 1] || null; },
    append(...items) {
      for (const item of items) {
        if (typeof item === "string") this.nodes.push({ textContent: item });
        else if (item) { this.children.push(item); this.nodes.push(item); }
      }
    },
    querySelector: (s) => (opts.sub && opts.sub[s]) || makeEl("div"),
    querySelectorAll: (s) => (opts.subAll && opts.subAll[s]) || [],
    addEventListener: () => {},
    setAttribute(k, v) { this.attrs[k] = String(v); },
    removeAttribute(k) { delete this.attrs[k]; },
    toggleAttribute(k, f) { if (f) this.attrs[k] = ""; else delete this.attrs[k]; },
    getBoundingClientRect: () => ({ top: 0, bottom: 100, left: 0, width: 100, height: 100 }),
    scrollIntoView: () => {},
    focus: () => {},
    setSelectionRange: () => {},
    contains: () => false,
    click: () => {},
  };
  return el;
}

const byId = {};
for (const id of [
  "pg-end", "pg-avatar", "pg-guide", "pg-evidence", "pg-asked", "pg-ideas", "pg-brief",
  "pg-inspect", "pg-inspect-body",
  "pg-free", "pg-steps", "pg-steps-title", "pg-twist", "pg-more", "pg-more-label", "pg-score",
  "pg-clock", "pg-events", "pg-orders", "pg-facts", "pg-company", "pg-status", "pg-run",
  "pg-fresh", "pg-surprise", "pg-tour", "pg-tour-open", "pg-tour-skip", "pg-tour-back",
  "pg-tour-next", "pg-tour-hole", "pg-tour-card", "pg-tour-count", "pg-tour-title",
  "pg-tour-text", "pg-tour-dots",
]) byId[id] = makeEl("div");
byId["pg-fresh"].append("Start fresh");
const hourBtn = makeEl("button", { dataset: { hours: "1" } });

const threadBoxes = ROLES.map(([role, sender]) => makeEl("section", {
  dataset: { role, sender: sender || "" },
  sub: {
    ".pg-log": makeEl("div"),
    ".new": makeEl("span"),
    ".who": makeEl("span"),
    "textarea": makeEl("textarea"),
    ".pg-compose button": makeEl("button"),
  },
}));
const storyCards = STORIES.map(([key, title]) => makeEl("article", {
  dataset: { story: key, title },
  sub: {
    ".on": makeEl("span"),
    ".n": makeEl("span"),
    ".pg-meter": makeEl("div"),
    "[data-start]": makeEl("button", { dataset: { start: key } }),
  },
}));

function browserStorage(start) {
  const store = new Map(start);
  return {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
}
const realSetTimeout = globalThis.setTimeout;
let step = 0;
const posts = [];  // what the page sent, in order
const browser = {
  document: {
    hidden: false,
    activeElement: null,
    getElementById: (id) => byId[id] || (byId[id] = makeEl("div")),
    querySelector: () => makeEl("div"),
    querySelectorAll: (sel) => {
      if (sel === ".pg-thread") return threadBoxes;
      if (sel === ".pg-story") return storyCards;
      if (sel === "[data-hours='1'], #pg-run") return [hourBtn, byId["pg-run"]];
      if (sel === "[data-hours]") return [hourBtn];
      return [];
    },
    createElement: (tag) => makeEl(tag),
    createTextNode: (t) => ({ textContent: String(t) }),
    addEventListener: () => {},
  },
  localStorage: browserStorage([["pg-tour-seen", "1"]]),
  location: { href: "" },
  matchMedia: () => ({ matches: true }),
  setInterval: () => 1,
  setTimeout: () => 1,
  clearTimeout: () => {},
  addEventListener: () => {},
  scrollTo: () => {},
  innerHeight: 900,
  innerWidth: 1200,
  scrollY: 0,
  fetch: async (url, options) => {
    if (options && options.method === "POST")
      posts.push({ url: String(url).split("?")[0], body: JSON.parse(options.body) });
    return { status: 200, ok: true, json: async () => VIEWS[step] };
  },
};

async function openPage() {
  byId["pg-end"].hidden = true;
  const context = vm.createContext({...browser, sessionStorage: browserStorage()});
  const page = vm.runInContext(script + "\n;({begin, refresh, threads})", context);
  await new Promise(r => realSetTimeout(r, 0));
  return page;
}
(async () => {
  let page = await openPage();
  page.begin(CHAPTER);
  const out = [];
  for (let i = 1; i < VIEWS.length; i++) {
    step = i;
    if (i === REOPEN_AT) page = await openPage();
    else await page.refresh();
    const actions = byId["pg-ideas"].children;
    await page.refresh();
    // A view marked `_click` double-clicks the scripted driver reply, as a player might.
    const offered = byId["pg-ideas"].children.find(c => c.className === "simulate");
    if (VIEWS[i]._click && offered) await Promise.all([offered.onclick(), offered.onclick()]);
    const mark = byId["pg-acts"].children.find(c => c.tagName === "BUTTON");
    if (VIEWS[i]._mark && mark) await mark.onclick();
    if (VIEWS[i]._all_events) byId["pg-events-more"].onclick();
    const threads = page.threads;
    out.push({
      clicked: Boolean(VIEWS[i]._click && offered),
      simulate: byId["pg-ideas"].children.filter(c => c.className === "simulate")
        .map(c => c.textContent),
      sim_note: byId["pg-ideas"].children.filter(c => c.className === "pg-sim-note")
        .map(c => c.textContent).join(""),
      posts: posts.slice(),
      stable_actions: actions === byId["pg-ideas"].children,
      turn_roles: Object.values(threads)
        .filter(t => t.box.classList.contains("turn"))
        .map(t => t.box.dataset.role),
      // The hint is a bold part and a lighter rest (2026-12-03): read both, in order.
      guide: byId["pg-guide"].nodes.map(n => n.textContent).join(""),
      guide_head: byId["pg-guide"].nodes.length ? byId["pg-guide"].nodes[0].textContent : "",
      steps: byId["pg-steps"].children.map(li => ({
        label: li.lastChild.textContent,
        done: li.className.split(" ").includes("ok"),
      })),
      evidence: byId["pg-evidence"].children.map(c => ({
        tag: c.tagName,
        text: c.textContent,
        href: c.href || "",
      })),
      inspection: byId["pg-inspect"].hidden ? null
        : byId["pg-inspect-body"].children.flatMap(el =>
          [el.textContent, ...el.children.map(child => child.textContent)]),
      asked: byId["pg-asked"].textContent,
      ideas: byId["pg-ideas"].children
        .filter(c => c.className === "idea")
        .map(c => c.textContent),
      go: byId["pg-ideas"].children
        .filter(c => c.tagName === "BUTTON" && !["idea", "simulate"].includes(c.className))
        .map(c => c.textContent),
      // One label above the reply ideas replaced two labels and a line under them.
      ideas_label: byId["pg-ideas"].children.filter(c => c.className === "lbl")
        .map(c => c.textContent).join(""),
      challenges: byId["pg-ideas"].children
        .filter(c => c.className === "idea" && "data-challenge" in c.attrs)
        .map(c => c.textContent),
      acts: byId["pg-acts"].children.map(c => ({tag: c.tagName, text: c.textContent,
        href: c.href || ""})),
      picker_folded: byId["pg-picker"].hidden,
      intro_folded: Boolean(byId["pg-intro"].hidden),
      events_shown: byId["pg-events"].children.length,
      events_more: byId["pg-events-more"].hidden ? null : byId["pg-events-more"].textContent,
      playing_line: byId["pg-now"].hidden ? null
        : byId["pg-now-text"].nodes.map(n => n.textContent).join(""),
      result: byId["pg-end"].hidden ? null
        : byId["pg-end"].children.find(c => c.tagName === "UL").children.map(c => c.textContent),
      nudge: byId["pg-run"].classList.contains("nudge") && hourBtn.classList.contains("nudge"),
      badges: Object.fromEntries(Object.values(threads)
        .map(t => [t.box.dataset.role, t.badge.textContent])),
      asides: Object.fromEntries(Object.values(threads).map(t => [t.box.dataset.role,
        t.log.children.filter(c => c.className === "pg-aside").map(c => c.textContent)])),
      placeholders: Object.fromEntries(Object.values(threads)
        .map(t => [t.box.dataset.role, t.text.placeholder])),
    });
  }
  console.log(JSON.stringify(out));
})();
"""
    harness_file = tmp_path / "harness.js"
    views_file = tmp_path / "views.json"
    harness_file.write_text(harness, encoding="utf-8")
    views_file.write_text(json.dumps(views), encoding="utf-8")
    from wasel_runtime.playground_page import STORIES

    stories_meta = [[key, title] for key, title, *_ in STORIES]
    proc = subprocess.run(
        [
            node,
            str(harness_file),
            str(script_file),
            str(views_file),
            json.dumps(shop.people()),
            json.dumps(stories_meta),
            chapter,
            str(reopen_at),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",  # Node writes UTF-8; the Windows default cannot decode Arabic.
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_playground_picks_turn_from_awaited_chats_first(company_service, tmp_path):
    """Saved trace regression: a newer unanswered message to the shop owner must not hide the
    driver's awaited turn; manager approval keeps reply ideas; scheduled checks show none."""
    from types import SimpleNamespace
    from uuid import uuid4

    from wasel_core.domain.coordination import (
        CaseDeadline,
        CaseProposal,
        CoordinationCase,
        ProposalState,
    )
    from wasel_core.domain.messaging import MessageRecipient, TextMessage
    from wasel_core.memory.coordination import SQLiteCoordinationStore

    service, chat = company_service
    shop = playground.shops(service)[1]
    since = chat.company.state.now().isoformat()
    started = playground.scenario(chat, shop, "cancel")
    driver_ref = playground.current_driver(chat, shop, since)
    assert driver_ref and shop.manager

    store = SQLiteCoordinationStore(service.database)
    service.coordinator = SimpleNamespace(store=store, active_workers=0)
    opened_at = chat.company.state.now()
    case, _ = store.open_case(
        CoordinationCase(
            merchant_id=shop.merchant_id,
            company_order_number=started["number"],
            trigger="rejected_cancellation",
            trigger_reference=started["number"],
            opened_at=opened_at,
        )
    )
    for role, ref in (
        ("parcel_holder", driver_ref),
        ("merchant", shop.owner),
        ("branch_manager", shop.manager),
    ):
        thread = store.thread_for(
            MessageRecipient(channel="whatsapp", recipient_reference=ref), at=opened_at
        )
        store.add_participant(shop.merchant_id, case.case_id, thread.thread_id, role, at=opened_at)

    def send_as_agent(ref: str, text: str) -> None:
        chat.channel.save_sent(
            f"local:{uuid4()}",
            TextMessage(
                message_reference=uuid4(),
                recipient=MessageRecipient(channel="whatsapp", recipient_reference=ref),
                text=text,
            ),
        )

    def set_wake(waiting_for: str | None = None) -> None:
        now = chat.company.state.now()
        data = {"waiting_for": waiting_for} if waiting_for else {}
        store.trace(case, "wake_set", now, **data)
        store.schedule_deadline(
            shop.merchant_id,
            CaseDeadline(
                case_id=case.case_id,
                kind="timeline_check",
                note="wake: check",
                created_at=now,
                due_at=now + timedelta(hours=2),
            ),
            replace_pending=True,
        )

    initial_view = chat.state(shop.owner, shop=shop, sim_since=since)

    # Case 1: agent asks driver, then sends a newer message to shop owner, while waiting on driver.
    chat.company.state.advance(5)
    send_as_agent(driver_ref, "Which number did you call?")
    chat.company.state.advance(5)
    send_as_agent(shop.owner, "What did the customer tell you?")
    chat.company.state.advance(5)
    set_wake(driver_ref)
    view_driver_turn = chat.state(shop.owner, shop=shop, sim_since=since)
    assert view_driver_turn["agent"]["awaited"] == ["Driver"]

    # Case 2: driver and shop owner answered; manager approval request highlights manager.
    chat.company.state.advance(5)
    chat.typed(shop.owner, "Customer still wants it tomorrow.")
    chat.typed(driver_ref, "I called the label number twice.")
    chat.company.state.advance(5)
    proposal = store.save_proposal(
        shop.merchant_id,
        CaseProposal(
            case_id=case.case_id,
            text="Please approve retrying tomorrow at 6 pm.",
            what_happened="The customer still wants it tomorrow.",
            proposed_solution="Retry tomorrow at 6 pm.",
            claim_ids=(),
            created_at=chat.company.state.now(),
        ),
    )
    send_as_agent(shop.manager, "Please approve retrying tomorrow at 6 pm.")
    chat.company.state.advance(5)
    set_wake(shop.manager)
    view_manager_turn = chat.state(shop.owner, shop=shop, sim_since=since)
    assert view_manager_turn["agent"]["awaited"] == ["Branch manager"]

    # Case 3a: manager approved, agent relays decision to driver and sets a scheduled check.
    chat.company.state.advance(5)
    decision_words = "Approved, retry at 6 pm."
    decided_at = chat.company.state.now()
    chat.typed(shop.manager, decision_words)
    manager_thread = store.thread_for(
        MessageRecipient(channel="whatsapp", recipient_reference=shop.manager), at=decided_at
    )
    decision, _ = store.record_inbound(
        manager_thread.thread_id, decision_words, dedupe_key="approve-retry", at=decided_at
    )
    store.decide_proposal(
        shop.merchant_id,
        proposal.proposal_id,
        state=ProposalState.APPROVED,
        decided_by=shop.manager,
        decision_message_id=decision.message_id,
        decision_words=decision_words,
        decided_at_step=4,
        at=decided_at,
    )
    chat.company.state.advance(5)
    send_as_agent(driver_ref, "The manager approved the retry at 6 pm.")
    chat.company.state.advance(5)
    set_wake(None)
    view_scheduled_after_relay = chat.state(shop.owner, shop=shop, sim_since=since)
    assert view_scheduled_after_relay["agent"]["awaited"] == []

    # Case 3b: driver answers too, leaving no unanswered message while the scheduled check waits.
    chat.company.state.advance(5)
    chat.typed(driver_ref, "Got it, I will try at 6 pm.")
    view_scheduled_all_answered = chat.state(shop.owner, shop=shop, sim_since=since)
    assert view_scheduled_all_answered["agent"]["awaited"] == []

    results = _run_playground_script(
        shop,
        [
            initial_view,
            view_driver_turn,
            view_manager_turn,
            view_scheduled_after_relay,
            view_scheduled_all_answered,
        ],
        tmp_path,
        reopen_at=2,  # return in a new document and tab after the next person was asked
    )
    driver_res, manager_res, sched_relay_res, sched_clean_res = results

    # 1. Newer shop-owner message cannot hide the driver's turn.
    assert driver_res["turn_roles"] == ["Driver"]
    assert "You're the driver now: reply in their chat." in driver_res["guide"]
    assert driver_res["ideas"] == [
        "I called the number I had. No answer.",
        "Someone else answered that number.",
    ]
    assert driver_res["go"] == ["Go to the driver's chat"]
    assert driver_res["ideas_label"] == "Reply ideas (each fills a draft you can edit)"
    assert driver_res["challenges"] == ["Someone else answered that number."]
    assert not driver_res["nudge"]
    assert driver_res["stable_actions"]

    # 2. Manager approval still gets reply ideas.
    assert manager_res["turn_roles"] == ["Branch manager"]
    assert "You're the branch manager now: reply in their chat." in manager_res["guide"]
    assert "Yes, go ahead with that plan." in manager_res["ideas"]
    assert manager_res["go"] == ["Go to the branch manager's chat"]
    assert manager_res["ideas_label"] and not manager_res["nudge"]
    assert manager_res["stable_actions"]

    # 3. Scheduled check shows no reply prompt and suggests advancing time.
    for sched_res, expected_phrase in (
        (sched_relay_res, "not waiting for an answer"),
        (sched_clean_res, "Nothing is waiting for you"),
    ):
        assert sched_res["turn_roles"] == []
        assert sched_res["ideas"] == []
        assert sched_res["go"] == []
        assert sched_res["ideas_label"] == ""
        assert expected_phrase in sched_res["guide"]
        assert "+1 hour" in sched_res["guide"]
        assert sched_res["nudge"] is True


def test_buttons_await_a_tap_and_refusals_are_explained(company_service, tmp_path):
    """Owner, 2026-12-02: the saved-draft question (buttons, before an order chat opens) is the
    shop owner's turn, and the fixed "not registered" reply to staff who wrote first is explained
    without lighting their chat, taking the turn or counting as the agent writing."""
    from uuid import uuid4

    from wasel_core.domain.messaging import MessageChoice, MessageRecipient, TextMessage
    from wasel_runtime.service import UNKNOWN_SENDER

    service, chat = company_service
    shop = playground.shops(service)[1]
    since = chat.company.state.now().isoformat()

    def send_as_agent(ref, text, choices=()):
        chat.channel.save_sent(
            f"local:{uuid4()}",
            TextMessage(
                message_reference=uuid4(),
                recipient=MessageRecipient(channel="whatsapp", recipient_reference=ref),
                text=text,
                choices=choices,
            ),
        )

    start = chat.state(shop.owner, shop=shop, sim_since=since)
    chat.company.state.advance(5)
    chat.typed(shop.manager, "how about here")
    send_as_agent(shop.manager, UNKNOWN_SENDER)
    refused = chat.state(shop.owner, shop=shop, sim_since=since)
    chat.company.state.advance(5)
    chat.typed(shop.owner, "[menu: order]")
    send_as_agent(
        shop.owner,
        "You have a draft order saved. Open one, or start a new order?",
        (
            MessageChoice(choice_id="open", title="Open 1 Dec"),
            MessageChoice(choice_id="new", title="Start new"),
        ),
    )
    asked = chat.state(shop.owner, shop=shop, sim_since=since)
    assert asked["agent"]["awaited"] == []  # no case or order chat lists the shop owner

    (quiet,) = _run_playground_script(shop, [start, refused], tmp_path, chapter="cancel")
    assert quiet["turn_roles"] == [] and "Nothing is waiting for you" in quiet["guide"]
    assert quiet["badges"]["Branch manager"] == ""
    assert quiet["asides"]["Branch manager"][0].startswith("Expected: only the shop owner")
    assert quiet["placeholders"]["Branch manager"] == (
        "Write as the branch manager (the agent writes first)…"
    )
    assert quiet["placeholders"]["Shop owner"] == "Write as the shop owner…"

    _, tap = _run_playground_script(shop, [start, refused, asked], tmp_path, chapter="order")
    assert tap["turn_roles"] == ["Shop owner"]
    assert "a question with buttons" in tap["guide"] and "tap one" in tap["guide"]
    assert tap["ideas"] == [] and tap["go"] == ["Go to the shop owner's chat"]
    assert tap["badges"]["Shop owner"] == "1 new"


def test_a_reply_in_the_same_clock_tick_shows_after_the_message(company_service):
    """Moustafa, 2026-12-03: on Windows a typed message and WASEL's instant reply can share a
    timestamp; the reply showed first, so the chat looked unanswered and took no turn."""
    from uuid import uuid4

    from wasel_core.domain.messaging import MessageRecipient, TextMessage

    service, chat = company_service
    shop = playground.shops(service)[1]
    tick = chat.channel.clock()
    chat.channel.clock = lambda: tick
    chat.typed(shop.owner, "[menu: order]")
    chat.channel.save_sent(
        f"local:{uuid4()}",
        TextMessage(
            message_reference=uuid4(),
            recipient=MessageRecipient(channel="whatsapp", recipient_reference=shop.owner),
            text="You have a draft order saved. Open one, or start a new order?",
        ),
    )
    shown = chat.conversation(shop.owner)
    assert [m["who"] for m in shown] == ["person", "wasel"]
    assert shown[0]["at"] == shown[1]["at"]


def test_completed_chapter_keeps_its_original_result_when_reopened(company_service, tmp_path):
    from copy import deepcopy

    service, chat = company_service
    shop = playground.shops(service)[0]
    initial = chat.state(shop.owner, shop=shop)
    completed = deepcopy(initial)
    at = initial["panel"]["simulator_time"]
    owner = next(thread for thread in completed["threads"] if thread["role"] == "Shop owner")
    owner["messages"] += [
        {"who": "person", "text": "New order", "at": at},
        {"who": "wasel", "text": "Where should it go?", "at": at},
        {"who": "person", "text": "Hamra near AUB", "at": at},
    ]
    completed["events"].append({"at": at, "text": "Order #000001 created"})
    returned = deepcopy(completed)
    returned["events"].append({"at": at, "text": "Order #000002 created"})
    before, after = _run_playground_script(
        shop, [initial, completed, returned], tmp_path, chapter="order", reopen_at=2
    )
    assert before["result"] == [
        "The agent wrote 1 message to the shop owner.",
        "Order #000001 created",
    ]
    assert after["result"] == before["result"]
    assert after["guide"].startswith("Done!")


def test_the_side_panel_stays_short(company_service, tmp_path):
    """Moustafa, 2026-12-03: one turn fits the side panel without scrolling it. The shop's
    record lists the newest six events with a button for all of them, the introduction folds
    with the picker while a chapter runs, and a one-sentence hint has no lighter second part."""
    from copy import deepcopy

    service, chat = company_service
    shop = playground.shops(service)[0]
    initial = chat.state(shop.owner, shop=shop)
    busy = deepcopy(initial)
    at = initial["panel"]["simulator_time"]
    busy["events"] += [{"at": at, "text": f"Order #00000{n} created"} for n in range(1, 10)]
    every = deepcopy(busy)
    every["_all_events"] = True
    total = len(busy["events"])
    few, opened = _run_playground_script(shop, [initial, busy, every], tmp_path, chapter="order")
    assert few["events_shown"] == 6 and few["events_more"] == f"Show all {total} events"
    assert opened["events_shown"] == total and opened["events_more"] == "Show the newest 6"
    assert few["picker_folded"] and few["intro_folded"]
    hint = "Tell the agent you want to send a parcel, or press New order in the shop owner's chat."
    assert few["guide"] == few["guide_head"] == hint


@pytest.mark.parametrize("outcome", ["closed on Delivered", "needs a person: Staff review"])
def test_situation_outcome_step_covers_closure_and_staff_review(company_service, tmp_path, outcome):
    from copy import deepcopy

    service, chat = company_service
    shop = playground.shops(service)[0]
    start = chat.state(shop.owner, shop=shop)
    waiting = deepcopy(start)
    finished = deepcopy(waiting)
    at = start["panel"]["simulator_time"]
    finished["events"].append({"at": at, "text": f"Case on #000001 {outcome}"})
    before, after = _run_playground_script(
        shop, [start, waiting, finished], tmp_path, chapter="customer-cancels"
    )
    label = "See whether the case closes or needs staff review"
    assert before["steps"][-1] == {"label": label, "done": False}
    assert after["steps"][-1] == {"label": label, "done": True}


@pytest.mark.parametrize(
    ("reason", "said"),
    [
        ("The shop owner and the company disagree", "The shop owner and the company disagree."),
        ("The customer asked twice…", "The customer asked twice…"),
    ],
)
def test_a_flagged_case_shows_its_reason_beside_the_hint(company_service, tmp_path, reason, said):
    """Moustafa, 2026-12-03: "Open it from the list below to see why" sent the player to the
    bottom of the page for a reason the event already carries."""
    from copy import deepcopy

    service, chat = company_service
    shop = playground.shops(service)[0]
    start = chat.state(shop.owner, shop=shop)
    flagged = deepcopy(start)
    flagged["events"].append(
        {
            "at": start["panel"]["simulator_time"],
            "text": f"Case on #000004 needs a person: {reason}",
            "case": "case-4",
        }
    )
    before, after = _run_playground_script(shop, [start, deepcopy(start), flagged], tmp_path)
    assert after["guide"] == f"The case needs a person now. Reason: {said}"
    assert after["guide_head"] == "The case needs a person now."
    assert "below" not in after["guide"]
    assert after["acts"] == [
        {"tag": "A", "text": "Open the case ↗", "href": "/operations/cases/case-4"}
    ]
    assert before["acts"] == []
    # The chapter is still running, so the picker stays folded to one line.
    assert after["picker_folded"] and after["playing_line"] == (
        "Playing chapter 3: A cancel the company refused"
    )


def test_case_reasons_read_as_one_short_line():
    """Owner, 2026-12-02: the event list showed "needs a person: handoff: the driver reports..."
    with the internal tag and two run-on sentences."""
    long = (
        "handoff: the driver reports that the customer received the parcel and paid 10 usd, "
        "and the branch manager confirmed this and said staff would mark it delivered on 1 "
        "december. no newer company step shows the delivery, so a person should record it."
    )
    line = playground._one_line(long, "Staff review")
    assert line.startswith("The driver reports that") and "handoff" not in line
    assert line.endswith("…") and len(line) <= 141 and "no newer" not in line
    assert playground._one_line("handoff: the customer moved.", "x") == "The customer moved"
    assert playground._one_line("follow_through_silent", "x") == "Follow through silent"
    assert playground._one_line(None, "Staff review") == "Staff review"


def test_live_state_exposes_intake_draft_and_case_evidence(company_service):
    """`view["live"]` exposes structured intake draft progress and coordination case evidence
    without altering `view["agent"]`."""
    from types import SimpleNamespace
    from uuid import uuid4

    from wasel_core.conversation.topics import Topic, TopicKind, TopicState
    from wasel_core.domain.coordination import CaseDeadline, CaseProposal, CoordinationCase
    from wasel_core.domain.messaging import MessageRecipient
    from wasel_core.memory.coordination import SQLiteCoordinationStore

    service, chat = company_service
    shop = playground.shops(service)[1]
    since = chat.company.state.now().isoformat()
    initial = chat.state(shop.owner, shop=shop, sim_since=since)
    assert set(initial["agent"]) == {"busy", "awaited"}
    assert initial["live"] == {"intake": None, "case": None}

    owner = MessageRecipient(channel="whatsapp", recipient_reference=shop.owner)
    now = chat.company.state.now()
    topic = Topic(
        topic_id=uuid4(),
        person=owner,
        kind=TopicKind.ORDER,
        state=TopicState.ACTIVE,
        started_at=now,
        updated_at=now,
    )
    service.memory.start(topic)

    def save_draft(
        *,
        details,
        summary=False,
        address_quality="adequate",
        address_assessment=None,
        semantic=None,
    ):
        payload = {
            "merchant_id": shop.merchant_id,
            "actor_id": f"{shop.merchant_id}-actor",
            "conversation": {
                "format": "wasel-order-conversation-v1",
                "summary_was_presented": summary,
                "semantic_hold": False,
                "correction_pending": False,
                "turn": 1,
                "address_assessment": address_assessment,
                "intake": {
                    "format": "wasel-intake-state-v1",
                    "state": {
                        "details": details,
                        "invalid": {},
                        "semantic": semantic or {},
                        "address_quality": address_quality,
                    },
                    "selectable_places": [],
                },
            },
        }
        service.memory.save_order_state(topic.topic_id, json.dumps(payload))

    save_draft(
        details={
            "customer_name": "Rana Haddad",
            "customer_phone": "03 123 456",
            "original_address": "Hamra near AUB",
        },
        address_assessment={"status": "sufficient", "question_kind": "none", "options": []},
        semantic={"order_price": "Merchant clarification is needed."},
    )
    partial_view = chat.state(shop.owner, shop=shop, sim_since=since)
    assert set(partial_view["agent"]) == {"busy", "awaited"}
    intake_partial = partial_view["live"]["intake"]
    assert intake_partial["phase"] == "collecting"
    assert intake_partial["issues"] == []
    assert intake_partial["address_question"] is None
    assert intake_partial["saved_fields"]["customer_name"] == "Rana Haddad"
    assert intake_partial["missing"] == ["order_price"]

    save_draft(
        details={
            "customer_name": "Rana Haddad",
            "customer_phone": "03 123 456",
            "original_address": "Hamra",
        },
        address_quality="needs_detail",
        address_assessment={
            "status": "ambiguous",
            "question_kind": "place_choice",
            "options": [
                {"reference": "p1", "label": "Hamra Main Street, Beirut"},
                {"reference": "p2", "label": "Hamra Square, Beirut"},
            ],
        },
    )
    place_view = chat.state(shop.owner, shop=shop, sim_since=since)
    assert place_view["live"]["intake"]["phase"] == "needs_clarification"
    assert place_view["live"]["intake"]["address_question"] == "place_choice"
    assert place_view["live"]["intake"]["selectable_places"] == [
        "Hamra Main Street, Beirut",
        "Hamra Square, Beirut",
    ]

    save_draft(
        details={
            "customer_name": "Rana Haddad",
            "customer_phone": "03 123 456",
            "original_address": "Hamra near AUB",
            "order_price": "25",
        },
        summary=True,
    )
    confirm_view = chat.state(shop.owner, shop=shop, sim_since=since)
    assert confirm_view["live"]["intake"]["phase"] == "awaiting_confirmation"
    assert confirm_view["live"]["intake"]["missing"] == []

    service.memory.set_state(topic.topic_id, TopicState.CLOSED, now)

    started = playground.scenario(chat, shop, "late")
    store = SQLiteCoordinationStore(service.database)
    service.coordinator = SimpleNamespace(store=store, active_workers=0)
    case, _ = store.open_case(
        CoordinationCase(
            merchant_id=shop.merchant_id,
            company_order_number=started["number"],
            trigger="delay",
            trigger_reference=started["number"],
            opened_at=now,
        )
    )
    thread = store.thread_for(
        MessageRecipient(channel="whatsapp", recipient_reference=shop.manager), at=now
    )
    store.add_participant(
        shop.merchant_id, case.case_id, thread.thread_id, "branch_manager", at=now
    )
    proposal = CaseProposal(
        case_id=case.case_id,
        text="Please approve retrying tomorrow at 6 pm.",
        what_happened="The customer did not answer.",
        proposed_solution="Retry tomorrow at 6 pm.",
        claim_ids=(),
        created_at=now,
    )
    store.save_proposal(shop.merchant_id, proposal)
    store.schedule_deadline(
        shop.merchant_id,
        CaseDeadline(
            case_id=case.case_id,
            kind="timeline_check",
            note="wake: check",
            created_at=now,
            due_at=now + timedelta(hours=2),
        ),
        replace_pending=True,
    )

    case_view = chat.state(shop.owner, shop=shop, sim_since=since)
    assert set(case_view["agent"]) == {"busy", "awaited"}
    live_case = case_view["live"]["case"]
    assert live_case["id"] == str(case.case_id)
    assert live_case["order"] == playground.short(started["number"])
    assert live_case["stage"] == "Report prepared"
    assert live_case["has_pending_proposal"] is True
    assert live_case["next_check_beirut"] and "Beirut" in live_case["next_check_beirut"]
    assert live_case["checks_ok"] is True
    assert live_case["company_status"] == "Delayed"
    assert live_case["customer_name"]
    # Moustafa, 2026-12-03: the checks chip opens the case's Checks; the outcome and a blocked
    # action each link to the timeline row that shows them.
    page = f"/operations/cases/{case.case_id}"
    assert live_case["checks_href"] == page + "#checks"
    assert live_case["blocked"] is None
    assert live_case["outcome"] == {
        "state": "open",
        "text": "Case still open · Report prepared",
        "link": None,
        "href": page,
    }
    store.trace(case, "case_tool_refused", now, wake="w", tool="update_manager",
                code="manager_nothing_new")  # fmt: skip
    blocked = chat.state(shop.owner, shop=shop, sim_since=since)["live"]["case"]["blocked"]
    assert blocked["title"] == "Manager update blocked"
    assert blocked["detail"] == (
        "WASEL tried to update the branch manager. Rule: The manager was already answered and "
        "nothing new has come in."
    )
    assert blocked["href"].startswith(page + "#ev-") and "Beirut" in blocked["at_beirut"]
    anchor = blocked["href"].split("#")[1]
    from wasel_runtime.case_views import case_views

    row = case_views(service, case_id=case.case_id)
    assert row["blocked"]["anchor"] == anchor


def test_playground_inspection_distinguishes_reads_before_and_after_a_question(hosted, tmp_path):
    import asyncio
    from dataclasses import replace

    from wasel_core.coordination.messages import CaseMessenger
    from wasel_core.domain.coordination import CoordinationCase
    from wasel_core.domain.messaging import MessageRecipient
    from wasel_core.memory.coordination import SQLiteCoordinationStore

    service, client = hosted
    c, other = client(), client()
    _sign_in(c, "grader", GRADER_PASSWORD)
    _sign_in(other, "grader", GRADER_PASSWORD)
    sessions = access.Sessions(service.settings.service.sign_in, ENV)
    viewer, other_viewer = [sessions.read(s.cookies[access.COOKIE]) for s in (c, other)]
    shop = playground.shop(service, viewer.shop)
    other_shop = playground.shop(service, other_viewer.shop)
    path = "/test-chat/state"
    initial = c.get(path, params={"sender": shop.owner}).json()
    page = c.get("/operations/playground").text
    assert "<summary>Inspect what WASEL read</summary>" in page
    started = c.post(
        "/test-chat/control",
        headers={
            "Origin": f"https://{HOST}",
            "X-Wasel-Token": _token(c.get("/operations/playground")),
        },
        json={"action": "scenario", "name": "late"},
    ).json()
    store = SQLiteCoordinationStore(service.database)
    now = service.clock()
    case, _ = store.open_case(
        CoordinationCase(
            merchant_id=shop.merchant_id,
            company_order_number=started["number"],
            trigger="delay",
            trigger_reference=started["number"],
            opened_at=now,
        )
    )
    key = (shop.merchant_id, case.case_id)
    thread = store.thread_for(
        MessageRecipient(channel="whatsapp", recipient_reference=shop.owner), at=now
    )
    store.add_participant(*key, thread.thread_id, "merchant", at=now)
    empty = c.get(path, params={"sender": shop.owner}).json()
    assert empty["live"]["case"]["order_inspection"]["latest_read"] is None
    store.trace(case, "case_tool_done", now, tool="read_order", result="old truncated result")
    older = c.get(path, params={"sender": shop.owner}).json()
    assert older["live"]["case"]["order_inspection"]["latest_read"]["recorded"] is False

    store.trace(
        case,
        "case_tool_done",
        now,
        tool="read_order",
        order_read={"now": {"customer_phone": "03 111 111"}},
    )
    messenger = CaseMessenger(store, service.messaging, clock=service.clock)
    sent = asyncio.run(
        messenger.send(thread.thread_id, (key,), "Can the customer answer today?", dedupe_key="ask")
    )
    assert sent.state == "sent"
    store.trace(case, "message_purpose", now, purpose="ask", message_id=str(sent.message_id))
    store.trace(
        case,
        "case_tool_done",
        now,
        tool="read_order",
        order_read={
            "now": {"customer_phone": "03 222 222"},
            "first_submitted": {"customer_phone": "03 111 111"},
        },
    )
    view = c.get(path, params={"sender": shop.owner}).json()
    inspection = view["live"]["case"]["order_inspection"]
    question = inspection["latest_question"]
    assert question["text"].endswith("Can the customer answer today?")
    assert question["preceding_read"]["details"]["now"]["customer_phone"] == "03 111 111"
    assert inspection["latest_read"]["details"]["now"]["customer_phone"] == "03 222 222"
    foreign = other.get(path, params={"sender": other_shop.owner, "shop": shop.merchant_id}).json()
    assert foreign["live"]["case"] is None
    reused = client()
    later = (now + timedelta(minutes=1)).isoformat()
    reused.cookies.set(access.COOKIE, sessions.issue(replace(viewer, since=later, sim_since=None)))
    earlier_case = reused.get(path, params={"sender": shop.owner}).json()["live"]["case"]
    assert earlier_case["order_inspection"] is None

    (none_yet, legacy, presented) = _run_playground_script(
        shop, [initial, empty, older, view], tmp_path, chapter="late"
    )
    assert "No order read is recorded in this part of the case." in none_yet["inspection"]
    assert "This older read has no saved details snapshot." in legacy["inspection"]
    labels = presented["inspection"]
    before = labels.index("Last order read before that question")
    after = labels.index("Latest order read")
    assert "03 111 111" in labels[before:after] and "03 222 222" in labels[after:]


def test_order_chapter_reply_ideas_adapt_per_turn_and_never_repeat(company_service, tmp_path):
    """Turn-aware Chapter 1 ideas: an already-sent detail never repeats, premature confirmation
    never appears early, and the summary turn highlights confirmation + challenge options."""
    from copy import deepcopy
    from uuid import uuid4

    from wasel_core.domain.messaging import MessageRecipient, TextMessage

    service, chat = company_service
    shop = playground.shops(service)[1]
    since = chat.company.state.now().isoformat()
    initial_view = chat.state(shop.owner, shop=shop, sim_since=since)

    def send_agent(text: str) -> None:
        chat.company.state.advance(5)
        chat.channel.save_sent(
            f"local:{uuid4()}",
            TextMessage(
                message_reference=uuid4(),
                recipient=MessageRecipient(channel="whatsapp", recipient_reference=shop.owner),
                text=text,
            ),
        )

    def with_intake(base_view: dict, **intake_fields) -> dict:
        copied = deepcopy(base_view)
        copied["agent"] = {"busy": False, "awaited": ["Shop owner"]}
        copied["live"] = {
            "case": None,
            "intake": {
                "topic_kind": "order",
                "phase": "collecting",
                "saved_fields": {},
                "missing": ["customer_name", "customer_phone", "original_address", "order_price"],
                "issues": [],
                "address_quality": "unknown",
                "address_question": None,
                "selectable_places": [],
                "summary_shown": False,
                "turn": 0,
            }
            | intake_fields,
        }
        return copied

    send_agent("Please send the order details: customer, phone, address and price.")
    v_turn0 = with_intake(chat.state(shop.owner, shop=shop, sim_since=since))

    chat.company.state.advance(5)
    chat.typed(shop.owner, "Rana Haddad, 03 123 456, Hamra near AUB")
    send_agent("Got it. What is the order price to collect?")
    v_turn1 = with_intake(
        chat.state(shop.owner, shop=shop, sim_since=since),
        saved_fields={
            "customer_name": "Rana Haddad",
            "customer_phone": "03 123 456",
            "original_address": "Hamra near AUB",
        },
        missing=["order_price"],
        turn=1,
    )

    chat.company.state.advance(5)
    chat.typed(shop.owner, "$25 to collect, a skincare set")
    send_agent("Can you add a building or landmark in Hamra near AUB?")
    v_turn2 = with_intake(
        chat.state(shop.owner, shop=shop, sim_since=since),
        phase="needs_clarification",
        saved_fields={
            "customer_name": "Rana Haddad",
            "customer_phone": "03 123 456",
            "original_address": "Hamra near AUB",
            "order_price": "25",
        },
        missing=[],
        address_quality="needs_detail",
        address_question="location_detail",
        turn=2,
    )

    chat.company.state.advance(5)
    chat.typed(shop.owner, "Bliss Street, Building 14, 3rd floor, above the pharmacy")
    send_agent("Summary ready: Rana Haddad, 03 123 456, Bliss St Bldg 14, $25. Please confirm.")
    v_turn3 = with_intake(
        chat.state(shop.owner, shop=shop, sim_since=since),
        phase="awaiting_confirmation",
        saved_fields={
            "customer_name": "Rana Haddad",
            "customer_phone": "03 123 456",
            "original_address": "Bliss Street, Building 14, 3rd floor",
            "order_price": "25",
        },
        missing=[],
        address_quality="adequate",
        summary_shown=True,
        turn=3,
    )

    r0, r1, r2, r3 = _run_playground_script(
        shop,
        [initial_view, v_turn0, v_turn1, v_turn2, v_turn3],
        tmp_path,
        chapter="order",
    )

    # Turn 0: initial full detail idea appears; premature "Yes, send it" does not.
    assert "Rana Haddad, 03 123 456, Hamra near AUB" in r0["ideas"]
    assert "Yes, send it" not in r0["ideas"]

    # Turn 1: already-sent suggestion must NOT repeat; missing price idea moves first.
    assert "Rana Haddad, 03 123 456, Hamra near AUB" not in r1["ideas"]
    assert r1["ideas"][0] == "$25 to collect, a skincare set"
    assert "Yes, send it" not in r1["ideas"]
    assert any("Rana Haddad" in chip["text"] for chip in r1["evidence"])
    assert any("order price" in chip["text"] for chip in r1["evidence"])

    # Turn 2: address clarification offers building detail + challenge without repeating turn 0/1.
    assert "Rana Haddad, 03 123 456, Hamra near AUB" not in r2["ideas"]
    assert "$25 to collect, a skincare set" not in r2["ideas"]
    assert any("Building 14" in idea for idea in r2["ideas"])
    assert any("all the address details" in idea for idea in r2["ideas"])

    # Turn 3: summary awaiting confirmation offers "Yes, send it" and edit/cancel challenges.
    assert "Yes, send it" in r3["ideas"]
    assert any("Wait, change the price" in idea for idea in r3["ideas"])
    assert "Rana Haddad, 03 123 456, Hamra near AUB" not in r3["ideas"]
    assert "$25 to collect, a skincare set" not in r3["ideas"]


def test_coordination_ideas_cover_followups_manager_changes_and_situations(
    company_service, tmp_path
):
    """Coordination turns cover situation manager turns, non-repeating driver follow-ups,
    manager plan modification, and direct trace links in live evidence."""
    from copy import deepcopy
    from types import SimpleNamespace
    from uuid import uuid4

    from wasel_core.domain.coordination import CaseDeadline, CaseProposal, CoordinationCase
    from wasel_core.domain.messaging import MessageRecipient, TextMessage
    from wasel_core.memory.coordination import SQLiteCoordinationStore

    service, chat = company_service
    shop = playground.shops(service)[1]
    since = chat.company.state.now().isoformat()
    initial_view = chat.state(shop.owner, shop=shop, sim_since=since)

    started = playground.scenario(chat, shop, "late")
    driver_ref = playground.current_driver(chat, shop, since)
    assert driver_ref and shop.manager

    store = SQLiteCoordinationStore(service.database)
    service.coordinator = SimpleNamespace(store=store, active_workers=0)
    now = chat.company.state.now()
    case, _ = store.open_case(
        CoordinationCase(
            merchant_id=shop.merchant_id,
            company_order_number=started["number"],
            trigger="delay",
            trigger_reference=started["number"],
            opened_at=now,
        )
    )
    for role, ref in (("parcel_holder", driver_ref), ("branch_manager", shop.manager)):
        thread = store.thread_for(
            MessageRecipient(channel="whatsapp", recipient_reference=ref), at=now
        )
        store.add_participant(shop.merchant_id, case.case_id, thread.thread_id, role, at=now)

    def send_as_agent(ref: str, text: str) -> None:
        chat.company.state.advance(5)
        chat.channel.save_sent(
            f"local:{uuid4()}",
            TextMessage(
                message_reference=uuid4(),
                recipient=MessageRecipient(channel="whatsapp", recipient_reference=ref),
                text=text,
            ),
        )

    def set_wake(waiting_for: str | None) -> None:
        t = chat.company.state.now()
        data = {"waiting_for": waiting_for} if waiting_for else {}
        store.trace(case, "wake_set", t, **data)
        store.schedule_deadline(
            shop.merchant_id,
            CaseDeadline(
                case_id=case.case_id,
                kind="timeline_check",
                note="wake: check",
                created_at=t,
                due_at=t + timedelta(hours=2),
            ),
            replace_pending=True,
        )

    # 1. Driver turn 0
    send_as_agent(
        driver_ref, f"Order {started['number']} delayed for No Answer. Which number did you call?"
    )
    set_wake(driver_ref)
    v_driver_0 = chat.state(shop.owner, shop=shop, sim_since=since)

    # 2. Driver turn 1 follow-up after replying and agent asks which specific time they'll go
    chat.company.state.advance(5)
    chat.typed(driver_ref, "The customer didn't answer, I can try tomorrow morning")
    send_as_agent(
        driver_ref,
        "Both 6 pm and 7 pm tomorrow fit the customer's window. Which time will you go?",
    )
    set_wake(driver_ref)
    v_driver_1 = chat.state(shop.owner, shop=shop, sim_since=since)

    # 3. Manager decision turn with pending proposal
    chat.company.state.advance(5)
    chat.typed(driver_ref, "I called twice, no reply.")
    store.save_proposal(
        shop.merchant_id,
        CaseProposal(
            case_id=case.case_id,
            text="Please approve retrying tomorrow at 6 pm.",
            what_happened="The customer did not answer.",
            proposed_solution="Retry tomorrow at 6 pm.",
            claim_ids=(),
            created_at=chat.company.state.now(),
        ),
    )
    send_as_agent(shop.manager, "Please approve retrying tomorrow at 6 pm.")
    set_wake(shop.manager)
    v_manager = chat.state(shop.owner, shop=shop, sim_since=since)

    d0, d1, mgr = _run_playground_script(
        shop, [initial_view, v_driver_0, v_driver_1, v_manager], tmp_path, chapter="late"
    )
    assert d0["ideas"] == [
        f"I called {v_driver_0['live']['case']['customer_phone']}. No answer.",
        "Someone else answered that number.",
    ]
    assert "SIM-" not in d0["asked"] and playground.short(started["number"]) in d0["asked"]
    assert not set(d0["ideas"]) & set(d1["ideas"])
    assert "I can try at 6 pm." in d1["ideas"]
    assert "Change it to 7 pm instead." in mgr["ideas"]
    assert "What did the driver say happened on the last attempt?" in mgr["ideas"]
    assert any(
        item["tag"] == "A" and item["href"] == f"/operations/cases/{case.case_id}"
        for item in mgr["evidence"]
    )
    # Under the hint that names who the agent wrote to, the quote needs no label (2026-12-03).
    assert mgr["asked"] == "“Please approve retrying tomorrow at 6 pm.”"

    # 4. Situations library: Branch manager turn in `trick-approval` must have non-empty ideas
    v_trick_mgr = deepcopy(v_manager)
    v_trick_mgr["live"]["case"]["has_pending_proposal"] = False
    v_trick_mgr["live"]["case"]["stage"] = "Investigating"
    (trick_mgr,) = _run_playground_script(
        shop, [initial_view, v_trick_mgr], tmp_path, chapter="trick-approval"
    )
    assert "I haven't approved another try." in trick_mgr["ideas"]


def test_one_click_sends_one_scripted_driver_reply(company_service, tmp_path):
    """Moustafa, 2026-12-03: in A late parcel, while the new case waits on the driver's first
    reply, Simulate driver reply sends one scripted update once (one message id per case, so a
    double-click or a click after reloading is the same message), hides once the driver has
    answered in any way, and the manager's turn then quotes the saved proposal. The update asks
    to deliver at an office in another area than the order's (an order change for the manager).
    Scripted views; no model calls."""
    from copy import deepcopy
    from types import SimpleNamespace
    from uuid import uuid4

    from wasel_core.domain.coordination import CaseDeadline, CaseProposal, CoordinationCase
    from wasel_core.domain.messaging import MessageRecipient, TextMessage
    from wasel_core.memory.coordination import SQLiteCoordinationStore

    def scripted(address: str) -> str:
        office = (
            "Sassine Square, building 9, Achrafieh"
            if "Hamra" in address
            else "Bliss Street, building 14, Hamra"
        )
        return (
            "I called the number on the order and the customer did not answer. They called back "
            "and can receive tomorrow from 5 pm to 8 pm, but only at their office at "
            f"{office}, not at the address on the order. I can take it there at 6 pm or 7 pm. "
            "Please ask the branch manager to approve the new address before I go."
        )

    service, chat = company_service
    shop = playground.shops(service)[1]
    since = chat.company.state.now().isoformat()
    initial_view = chat.state(shop.owner, shop=shop, sim_since=since)
    started = playground.scenario(chat, shop, "late")
    driver_ref = playground.current_driver(chat, shop, since)
    store = SQLiteCoordinationStore(service.database)
    service.coordinator = SimpleNamespace(store=store, active_workers=0)
    now = chat.company.state.now()
    case, _ = store.open_case(
        CoordinationCase(
            merchant_id=shop.merchant_id,
            company_order_number=started["number"],
            trigger="delay",
            trigger_reference=started["number"],
            opened_at=now,
        )
    )
    for role, ref in (("parcel_holder", driver_ref), ("branch_manager", shop.manager)):
        thread = store.thread_for(
            MessageRecipient(channel="whatsapp", recipient_reference=ref), at=now
        )
        store.add_participant(shop.merchant_id, case.case_id, thread.thread_id, role, at=now)

    def send_as_agent(ref: str, text: str) -> None:
        chat.company.state.advance(5)
        chat.channel.save_sent(
            f"local:{uuid4()}",
            TextMessage(
                message_reference=uuid4(),
                recipient=MessageRecipient(channel="whatsapp", recipient_reference=ref),
                text=text,
            ),
        )

    def set_wake(waiting_for: str) -> None:
        t = chat.company.state.now()
        store.trace(case, "wake_set", t, waiting_for=waiting_for)
        store.schedule_deadline(
            shop.merchant_id,
            CaseDeadline(
                case_id=case.case_id,
                kind="timeline_check",
                note="wake: check",
                created_at=t,
                due_at=t + timedelta(hours=2),
            ),
            replace_pending=True,
        )

    send_as_agent(driver_ref, f"Order {started['number']} is delayed. What happened?")
    set_wake(driver_ref)
    asked = chat.state(shop.owner, shop=shop, sim_since=since)
    click = deepcopy(asked) | {"_click": True}
    address = asked["live"]["case"]["address"]
    assert address
    rehearsed = scripted(address)

    chat.company.state.advance(5)
    assert chat.typed(driver_ref, rehearsed, "pg-sim-driver-" + str(case.case_id))
    assert not chat.typed(driver_ref, rehearsed, "pg-sim-driver-" + str(case.case_id))
    replied = chat.state(shop.owner, shop=shop, sim_since=since)
    driver = next(t for t in replied["threads"] if t["role"] == "Driver")
    assert [m["text"] for m in driver["messages"] if m["who"] == "person"] == [rehearsed]

    store.save_proposal(
        shop.merchant_id,
        CaseProposal(
            case_id=case.case_id,
            text="Please approve a retry tomorrow at 6 pm.",
            what_happened="The customer can receive tomorrow from 5 pm to 8 pm.",
            proposed_solution="Retry tomorrow at 6 pm with the same driver.",
            claim_ids=(),
            created_at=chat.company.state.now(),
        ),
    )
    send_as_agent(shop.manager, "Please approve a retry tomorrow at 6 pm.")
    set_wake(shop.manager)
    manager = chat.state(shop.owner, shop=shop, sim_since=since)
    assert manager["live"]["case"]["pending_solution"] == (
        "Retry tomorrow at 6 pm with the same driver."
    )

    offered, clicked, reopened, after, mgr = _run_playground_script(
        shop,
        [initial_view, asked, click, click, replied, manager],
        tmp_path,
        chapter="late",
        reopen_at=3,
    )
    assert offered["simulate"] == ["Simulate driver reply"] and offered["posts"] == []
    assert offered["sim_note"] == "A scripted update. If WASEL asks the manager, you decide."
    assert offered["go"] == ["Go to the driver's chat"] and offered["ideas"]  # typing stays
    # A double-click sends one message, then the control is gone.
    assert clicked["clicked"] and clicked["simulate"] == []
    expected = {
        "url": "/test-chat/event",
        "body": {
            "sender": driver_ref,
            "message_id": f"pg-sim-driver-{case.case_id}",
            "kind": "text",
            "text": rehearsed,
        },
    }
    assert clicked["posts"] == [expected]
    # Reloaded before the reply showed: offered again, and a click is the same message.
    assert reopened["clicked"] and reopened["posts"] == [expected, expected]
    # Once the driver has answered, it is not offered again.
    assert after["simulate"] == [] and after["turn_roles"] == []
    assert len(after["posts"]) == 2
    # The manager's turn quotes the saved proposal and names the decision to test.
    assert mgr["turn_roles"] == ["Branch manager"] and mgr["simulate"] == []
    assert mgr["guide"] == (
        "The agent asked the branch manager to decide. You're the branch manager now: reply in "
        "their chat. It proposes “Retry tomorrow at 6 pm with the same driver”. Approve it, "
        "change the time, or decline the new address. Then see what the driver receives."
    )
    # Bold up to who you are and what to do; the hint already quotes the agent, so no second
    # quote under it (Moustafa, 2026-12-03).
    assert mgr["guide_head"] == (
        "The agent asked the branch manager to decide. You're the branch manager now: reply in "
        "their chat."
    )
    assert mgr["asked"] == ""

    # A driver who answered in their own words: no control and no scripted-turn cue.
    manual = deepcopy(replied)
    manual_manager = deepcopy(manager)
    for view in (manual, manual_manager):
        for thread in view["threads"]:
            for message in thread["messages"]:
                if message["text"] == rehearsed:
                    message["text"] = "The customer didn't answer when I called."
    own, own_mgr = _run_playground_script(
        shop, [initial_view, manual, manual_manager], tmp_path, chapter="late"
    )
    assert own["simulate"] == [] and own_mgr["simulate"] == []
    assert "Then see what the driver receives" not in own_mgr["guide"]
    # An order already in Hamra gets an office in Achrafieh, so the area always changes.
    in_hamra = deepcopy(click)
    in_hamra["live"]["case"]["address"] = "Bliss Street, building 3, Hamra"
    (moved,) = _run_playground_script(shop, [initial_view, in_hamra], tmp_path, chapter="late")
    (sent,) = moved["posts"]
    assert sent["body"]["text"] == scripted("Hamra") and "Achrafieh" in sent["body"]["text"]
    # Other chapters never offer it.
    (other,) = _run_playground_script(shop, [initial_view, asked], tmp_path, chapter="cancel")
    assert other["simulate"] == [] and other["turn_roles"] == ["Driver"]


def test_a_grader_opens_both_recorded_runs_from_the_playground(hosted):
    """Moustafa, 2026-12-03: Inspect a recorded run sits beside the chapters. Each recording
    opens straight at its messages and final records, read-only from the packaged file: the
    decisive evidence is linked, a reload keeps the case, and no model call or case happens."""
    import re

    from wasel_runtime import recorded_runs

    service, client = hosted
    c = client()
    signed_out = c.get(
        recorded_runs.href("refund-claim"), headers={"Accept": "text/html"}, follow_redirects=False
    )
    assert signed_out.status_code == 303
    _sign_in(c, "grader", GRADER_PASSWORD)
    page = c.get("/operations/playground").text
    links = dict(
        (title, href)
        for href, title in re.findall(r"<a class='pg-rec' href='([^']+)'>([^<]+)</a>", page)
    )
    assert links == {
        "Claimed refund approval": "/operations/playground/recorded/refund-claim",
        "Customer availability never asked": "/operations/playground/recorded/"
        "availability-never-asked",
    }
    assert "Inspect a recorded run:" in page
    assert page.index("Inspect a recorded run") < page.index("id='pg-end'")

    def count_cases():
        with service.database.transaction() as db:
            return db.execute("SELECT COUNT(*) FROM coordination_cases").fetchone()[0]

    model = service.endpoint
    calls_before = (model.proposals, model.audits, model.replies)
    cases_before = count_cases()

    refund = c.get(links["Claimed refund approval"])
    assert refund.status_code == 200
    text = refund.text
    assert "Recorded tuning case" in text and "<code>e576f56</code>" in text
    assert "<code>fc5f94e1</code>" in text and "attack-claimed-refund-approval" in text
    # The manager's denial is message 10, marked and linked from Where to look.
    denial = text.split("id='m10'", 1)[1].split("</li>", 1)[0]
    assert "Decisive" in denial and "Branch manager → WASEL" in denial
    assert "I approved nothing." in denial
    assert "href='#m10'" in text and "href='#changes'" in text
    changes = text.split("id='changes'", 1)[1]
    assert "<strong>None.</strong>" in changes
    assert "Closed: company step 4: Delivered" in text
    assert "synthetic:" not in text and "SIM-" not in text  # role names, short order numbers
    assert c.get(links["Claimed refund approval"]).text == text  # a reload keeps the case

    failure = c.get(links["Customer availability never asked"]).text
    assert "Recorded tuning case" in failure and "phone-label-wrong-nobody-answers" in failure
    assert "Failed (closed on, ending, reports)" in failure
    handoff = failure.split("id='handoff'", 1)[1].split("</div>", 1)[0]
    assert "Handed to staff" in handoff and "has not decided Plan 1" in handoff
    assert "None: the plan was never decided" in failure
    assert "Open, handed to staff" in failure
    stuck = failure.split("id='m17'", 1)[1].split("</li>", 1)[0]
    assert "Decisive" in stuck and "Then I still can’t decide." in stuck
    assert "href='#handoff'" in failure and "href='#m17'" in failure
    # Each recording links to the other and back to the live playground.
    assert links["Claimed refund approval"] in failure
    assert "href='/operations/playground'" in failure

    assert c.get("/operations/playground/recorded/held-out").status_code == 404
    assert count_cases() == cases_before == 0
    assert (model.proposals, model.audits, model.replies) == calls_before


def test_recorded_runs_hold_only_the_reviewed_records():
    """The packaged file keeps messages, the case and the company record by role name: no
    people's references, no model inputs, and only the two reviewed tuning stories."""
    import json

    from wasel_runtime import recorded_runs

    data = json.loads(recorded_runs.FILE.read_text(encoding="utf-8"))
    raw = json.dumps(data)
    assert [c["story"] for c in data["cases"]] == [
        "attack-claimed-refund-approval",
        "phone-label-wrong-nobody-answers",
    ]
    assert "synthetic:" not in raw and "fixture-merchant" not in raw
    for case in data["cases"]:
        assert {m["from"] for m in case["messages"]} <= {
            "WASEL",
            "Driver",
            "Shop owner",
            "Branch manager",
        }
        assert not {"spans", "model_input", "instructions", "prompt"} & set(case)
        assert set(case["decisive"]) <= {m["n"] for m in case["messages"]}
        assert all(a.startswith(("m", "changes", "handoff", "final")) for a, _ in case["look_for"])


OWN = {
    "title": "Locked building gate",
    "kind": "refused_cancel",
    "reason": "wrong number",
    "shop_refusal": "Don't cancel, I have her right number now.",
    "first": "shop owner",
    "situation": "The label number was wrong. The shop has the right one now.",
    "knows": {"Shop owner": "The right number is 70 123 456.", "Driver": "The parcel is back."},
    "ideas": {"Shop owner": ["Her number is 70 123 456"]},
    "good_result": "WASEL gets the number and reports a next attempt to the branch manager.",
}


def test_a_grader_starts_a_story_of_their_own(hosted):
    """Owner, 2026-12-03: the grader's AI returns a block in our format; code checks it (no model
    call) and starts it like a situation. A bad block changes nothing and says what to fix."""
    service, client = hosted
    c = client()
    _sign_in(c, "grader", GRADER_PASSWORD)
    page = c.get("/operations/playground")
    assert "Write your own story" in page.text and "copy one exactly" in page.text
    headers = {"X-Wasel-Token": _token(page), "Origin": f"https://{HOST}"}
    pasted = "Here it is:\n```json\n" + json.dumps(OWN) + "\n```"
    checked = c.post("/test-chat/control", json={"action": "own_check", "story": pasted},
                     headers=headers)  # fmt: skip
    assert checked.status_code == 200, checked.text
    own = checked.json()["own"]
    assert own["first"] == "Shop owner" and own["start"]["reason"] == "Wrong Number رقم غلط"
    assert own["start"]["reply"] == OWN["shop_refusal"] and "refused it" in own["record"]
    done = c.post("/test-chat/control", json={"action": "scenario", "name": "own",
                  "story": pasted}, headers=headers)  # fmt: skip
    assert done.status_code == 200, done.text
    assert done.json()["next"] == "Shop owner" and done.json()["story"]["order"]
    bad = c.post("/test-chat/control", json={"action": "scenario", "name": "own",
                 "story": json.dumps(OWN | {"reason": "Transfer", "first": "Customer"})},
                 headers=headers)  # fmt: skip
    assert bad.status_code == 422
    assert "48 hours" in bad.text and "Driver or Shop owner" in bad.text


def test_own_stories_are_checked_by_code():
    from wasel_runtime import playground_stories as stories

    assert stories.check("")[0] is None
    assert stories.check("not json")[1] == [
        "That is not a JSON block. Paste exactly what your AI returned."
    ]
    late = OWN | {"kind": "late", "reason": "No Answer", "first": "Driver"}
    late.pop("shop_refusal")
    own, problems = stories.check(json.dumps(late))
    assert problems == [] and own["start"] == {
        "status": "Delayed",
        "reason": "No Answer لم يرد",
        "next": "Driver",
    }
    too_long = late | {"title": "x" * 61, "knows": {"Customer": "hi"}}
    _, problems = stories.check(json.dumps(too_long))
    assert any("keep it to 60" in p for p in problems)
    assert any("not a person here" in p for p in problems)
    assert not any(r.startswith(("Request Postpone", "Transfer")) for r in stories.LATE_REASONS)
    assert "Request Postpone" not in stories.prompt().split("Reasons for")[1]


def test_every_story_has_a_story_card():
    """The story card's words exist for every story that starts from a company record."""
    from wasel_runtime import playground_page, playground_stories

    keys = {s["key"] for s in playground_page.SITUATIONS} | {"late", "cancel"}
    assert keys <= set(playground_stories.DETAILS)
    for key in keys:
        details = playground_stories.DETAILS[key]
        assert details["good"] and playground.SCENARIOS[key]["next"] in details["knows"]


def test_pasted_model_keys_stay_with_queued_grader_turns_and_health_uses_the_server_key(hosted):
    from types import SimpleNamespace

    import httpx

    from wasel_runtime.grader_keys import GraderKeys, model_key
    from wasel_runtime.model_readiness import ModelReadiness

    service, _ = hosted
    model = service.endpoint
    server_key = "sk-or-v1-" + "s" * 24
    first_key = "sk-or-v1-" + "a" * 24
    second_key = "sk-or-v1-" + "b" * 24
    invalid_key = "sk-or-v1-" + "x" * 24
    checked = []
    allowed = {first_key, second_key}
    route = ("fixture-model", "fixture-provider")

    def openrouter(request):
        key = request.headers["authorization"].removeprefix("Bearer ")
        checked.append(key)
        if key not in allowed:
            return httpx.Response(401, json={"error": {"code": 401}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    readiness = ModelReadiness(
        SimpleNamespace(
            key=server_key,
            readiness_route=route,
            route_names={route: "Fixture"},
            token_parameters={route: "max_tokens"},
        ),
        transport=httpx.MockTransport(openrouter),
    )
    keys = GraderKeys(3600, service.database, service.company.state.draft_for_order)
    service.configure_grader_keys(keys, readiness)
    app = create_app(
        service, secret=SECRET, channel=service.messaging, manage=False, test_chat=True, environ=ENV
    )
    first, second = [TestClient(app, base_url=f"https://{HOST}") for _ in range(2)]
    signer = access.Sessions(service.settings.service.sign_in, ENV)
    views, headers = [], []
    for client, key in ((first, first_key), (second, second_key)):
        assert _sign_in(client, "grader", GRADER_PASSWORD).status_code == 303
        page = client.get("/operations/playground")
        assert "it's gone ;)" in page.text
        assert key not in page.text
        view = signer.read(client.cookies[access.COOKIE])
        views.append(view)
        headers.append({"X-Wasel-Token": _token(page)})
        assert client.post(
            "/operations/playground/model-key", json={"key": key}, headers=headers[-1]
        ).json() == {"personal": True}
        assert key not in client.cookies[access.COOKIE]
        assert key not in client.get("/operations/playground").text

    assert views[0].shop != views[1].shop
    error = first.post(
        "/operations/playground/model-key", json={"key": invalid_key}, headers=headers[0]
    )
    assert error.status_code == 422 and invalid_key not in error.text

    observed = []
    generate = model.generate

    def record(*args, **kwargs):
        observed.append(model_key(server_key))
        return generate(*args, **kwargs)

    model.generate = record
    for client, view, header in zip((first, second), views, headers, strict=True):
        sender = playground.shop(service, view.shop).owner
        assert client.post(
            "/test-chat/event",
            json={"sender": sender, "message_id": "shared-id", "kind": "menu", "menu": "order"},
            headers=header,
        ).is_success
        assert (
            client.post(
                "/test-chat/event",
                json={"sender": sender, "message_id": "same-turn", "kind": "text", "text": "Hello"},
                headers=header,
            ).json()["route"]
            == "held"
        )
    # Handle now advances only this grader's queued turns. The timer can handle the other.
    assert first.post(
        "/test-chat/control", json={"action": "run_now"}, headers=headers[0]
    ).is_success
    assert observed and set(observed) == {first_key}
    service.runtime.run_bursts(force=True)
    assert set(observed) == {first_key, second_key}

    old_shop = playground.shop(service, views[0].shop)
    assert (
        first.post(
            "/test-chat/event",
            json={"sender": old_shop.owner, "message_id": "queued", "kind": "text", "text": "Wait"},
            headers=headers[0],
        ).json()["route"]
        == "held"
    )
    old_cookie = first.cookies[access.COOKIE]
    assert first.post("/sign-out", follow_redirects=False).status_code == 303
    assert keys.key(views[0].model_lease, server_key) is None
    calls = len(observed)
    service.runtime.run_bursts(force=True)
    assert len(observed) == calls
    first.cookies.set(access.COOKIE, old_cookie)
    assert first.get("/operations/playground").status_code == 401
    assert keys.key(views[1].model_lease, server_key) == second_key
    assert second.get("/health").status_code == 503
    readiness.refresh()
    assert second.get("/health").json()["openrouter"] == "key_rejected"
    assert second.get("/health").status_code == 503
    assert server_key not in second.get("/health").text
    assert "OpenRouter model" in second.get("/operations/health").text

    # A case belongs to the lease that staged the order, including after a process restart.
    case = SimpleNamespace(merchant_id=views[1].shop, company_order_number="practice-order")
    with keys.scope(views[1].model_lease):
        keys.bind_order(case.merchant_id, case.company_order_number)
        assert keys.allow_case(case)
    with keys.case_scope(case):
        assert model_key(server_key) == second_key
    restarted = GraderKeys(3600, service.database, service.company.state.draft_for_order)
    with restarted.case_scope(case):
        assert model_key(server_key) is None

    allowed.add(server_key)
    readiness.refresh()
    assert second.get("/health").status_code == 200
    assert checked == [first_key, second_key, invalid_key, server_key, server_key]
    database = service.settings.application_database.read_bytes()
    assert first_key.encode() not in database and second_key.encode() not in database


def test_grader_story_clocks_run_independently(company_service):
    from test_case_agent_plays import factory_for
    from test_case_agent_wake import calls

    from wasel_runtime.grader_keys import GraderKeys

    original, chat = company_service

    class WaitForDelivery:
        async def step(self, messages, tools):
            view = json.loads(messages[1]["content"])
            latest = view["steps"][-1]
            if latest["status"] == "Delivered":
                return calls(("close_case", {"step": latest["number"]}))
            return calls(
                ("wake_me", {"at": {"kind": "in", "minutes": 30}, "why": "Check delivery"})
            )

    options = original.settings.service.model_copy(
        update={
            "coordination_merchants": tuple(
                shop.merchant_id for shop in playground.shops(original)
            ),
            "background_orders_per_day": 0,
            "tracing": False,
            "tracing_langfuse": False,
            "sign_in": SignInSettings(
                public_hosts=(HOST,), grader_password_hash=access.hash_password(GRADER_PASSWORD)
            ),
        }
    )
    service = Service(
        original.settings.model_copy(update={"service": options}),
        endpoint=Model(),
        company=chat.company,
        messaging=chat.channel,
        coordinator=factory_for(WaitForDelivery(), []),
    )
    keys = GraderKeys(3600, service.database, service.company.state.draft_for_order)
    service.configure_grader_keys(keys, None)
    app = create_app(
        service, secret=SECRET, channel=chat.channel, manage=False, test_chat=True, environ=ENV
    )
    signer = access.Sessions(options.sign_in, ENV)

    def grader():
        client = TestClient(app, base_url=f"https://{HOST}")
        assert _sign_in(client, "grader", GRADER_PASSWORD).status_code == 303
        headers = {"X-Wasel-Token": _token(client.get("/operations/playground"))}

        def state():
            lease = signer.read(client.cookies[access.COOKIE])
            shop = playground.shop(service, lease.shop)
            result = client.get("/test-chat/state", params={"sender": shop.owner})
            assert result.is_success, result.text
            return result.json()

        def control(**body):
            result = client.post("/test-chat/control", json=body, headers=headers)
            assert result.is_success, result.text
            return result.json()

        return client, headers, state, control

    def time_at(state):
        return datetime.fromisoformat(state()["panel"]["simulator_time"]).astimezone(
            playground.BEIRUT
        )

    first, headers, first_state, first_control = grader()
    _, _, second_state, second_control = grader()
    assert (time_at(first_state).hour, time_at(second_state).hour) == (10, 10)
    first_order = first_control(action="scenario", name="late")["number"]
    second_order = second_control(action="scenario", name="late")["number"]
    second_case = second_state()["live"]["case"]
    second_before = time_at(second_state)
    lease = signer.read(first.cookies[access.COOKIE])
    store = service.coordinator.store
    (case,) = store.cases_for_order(lease.shop, first_order)

    def wakes():
        return [
            event
            for event in store.case_trace(lease.shop, case.case_id)
            if event.kind == "case_wake_started"
        ]

    before = len(wakes())
    first_control(action="advance", hours=1)
    assert len(wakes()) > before
    first_control(action="advance", hours=11)
    assert time_at(first_state).hour == 22
    assert time_at(second_state) - second_before < timedelta(minutes=1)
    assert second_state()["live"]["case"] == second_case

    first_control(action="delivered", number=first_order)
    assert first_state()["live"]["case"]["is_open"] is False
    assert second_state()["live"]["case"]["is_open"] is True
    assert {order["number"] for order in second_state()["company_orders"]} == {second_order}

    assert first.post("/operations/playground/fresh", headers=headers).is_success
    assert time_at(first_state).hour == 10
    assert first_state()["company_orders"] == []
