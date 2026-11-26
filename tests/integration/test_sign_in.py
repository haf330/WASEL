"""GA1-GA4 (owner, 2026-11-25): sign-in for the hosted service, the grader's view-only pages
and the playground's own shop per grader. Scripted model answers, the local simulator and real
SQLite; no model or provider calls."""

import json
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
    # A website order lands in the grader's shop whatever merchant is asked for.
    added = first.post(
        "/test-chat/control",
        json={"action": "website_order", "merchant": theirs.merchant_id},
        headers=headers,
    )
    assert added.status_code == 200 and mine.merchant_id in added.json()["result"]
    view = first.get("/test-chat/state", params={"sender": mine.owner}).json()
    assert [o["merchant"] for o in view["company_orders"]] == [mine.merchant_id]
    assert {p["sender"] for p in view["people"]} == mine.senders()
    pause = first.post(
        "/test-chat/control", json={"action": "advance", "hours": 1}, headers=headers
    )
    assert pause.status_code == 200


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
    base = json.loads((root / "examples/accounts.json").read_text(encoding="utf-8"))
    accounts = json.loads((root / "deploy/playground-accounts.json").read_text(encoding="utf-8"))
    assert accounts == playground.pool_accounts(base)
    service = (root / "deploy/service.toml").read_text(encoding="utf-8")
    committed = (root / "deploy/playground.toml").read_text(encoding="utf-8")
    assert committed == playground.pool_settings(service)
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
    assert any("Delayed: The driver could not reach the customer" in t for t in texts)
    assert view["company_orders"][0]["short"].startswith("#")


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
