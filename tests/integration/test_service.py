"""SV1 single service: one object runs the order chat, the background worker and the result
path on one database. Scripted model transport, the local simulator and recorded messaging;
real front door, order turn, review, submission and SQLite. No model or provider calls."""

import json
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from test_semantic_intake import report

from wasel_core.conversation.front_door import Incoming
from wasel_core.conversation.topics import BurstTimings, TopicKind
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.submissions import SQLiteSubmissions
from wasel_core.submission import OrderSubmitter
from wasel_runtime.service import UNKNOWN_SENDER, Service
from wasel_runtime.settings import ServiceSettings, load_settings
from wasel_runtime.simulator.submission import PreparedSimulatorCreation

MERCHANT = MessageRecipient(channel="whatsapp", recipient_reference="fixture-merchant-sender")
DETAILS = (
    ("customer_name", "Rana Khoury", "New order for Rana Khoury", "Rana Khoury"),
    ("customer_phone", "+12025550123", "her number is +12025550123", "+12025550123"),
    (
        "original_address",
        "Synthetic Area Alpha, building A",
        "Synthetic Area Alpha, building A",
        "Synthetic Area Alpha, building A",
    ),
    ("order_price", "20", "price 20 USD", "price 20 USD"),
)


def expand(value, shared, key):
    if isinstance(value, dict):
        if set(value) == {key}:
            return expand(shared[value[key]], shared, key)
        return {name: expand(item, shared, key) for name, item in value.items()}
    if isinstance(value, list):
        return [expand(item, shared, key) for item in value]
    return value


class Model:
    """Scripted model: answers by the newest merchant message; counts each kind of call."""

    def __init__(self):
        self.proposals = self.audits = self.replies = 0

    def generate(self, messages, *, proposal, audit=False, **kwargs):
        raw = json.loads(messages[-1]["content"])
        if audit:
            self.audits += 1
            return {"content": report(raw.get("request", raw)).model_dump_json()}, {}
        if not proposal:
            self.replies += 1
            return {"content": "Noted. Anything else?"}, {}
        self.proposals += 1
        context = expand(raw["request"], raw["shared_values"], raw["reference_key"])
        talk = context["conversation"]
        merchant = [m for m in talk if m["role"] == "merchant"]
        latest, answer = merchant[-1], {"changes": [], "response_language": "en"}
        cite = [{"message_id": latest["id"], "excerpt": latest["text"]}]
        if latest["text"] == "That is all.":
            answer |= {"intent": "finished", "intent_evidence": cite}
        elif latest["text"] == "Yes":
            summary = next(m["id"] for m in reversed(talk) if m["id"].startswith("summary-"))
            answer |= {
                "review_decision": "approve",
                "review_reference": summary.removeprefix("summary-"),
                "review_evidence": cite,
            }
        else:
            by_text = {m["text"]: m["id"] for m in merchant}
            answer["changes"] = [
                {
                    "field": field,
                    "value": value,
                    "kind": "addition",
                    "evidence": [{"message_id": by_text[text], "excerpt": excerpt}],
                }
                for field, value, text, excerpt in DETAILS
                if text in by_text
            ]
        call = {"id": "p", "function": {"name": "propose_order_changes"}}
        call["function"]["arguments"] = json.dumps(answer)
        return {"tool_calls": [call]}, {}


@pytest.fixture
def world(simulator_settings, company):
    SQLiteDatabase.initialize(simulator_settings.application_database, dataset="synthetic")
    w = SimpleNamespace(settings=simulator_settings, company=company, model=Model(), n=0)
    w.now = datetime(2026, 11, 16, 9, tzinfo=UTC)

    def clock():
        w.now += timedelta(milliseconds=1)
        return w.now

    def build(settings=None):
        w.service = Service(settings or w.settings, endpoint=w.model, company=company, clock=clock)
        return w.service

    def send(text="", person=MERCHANT, **fields):
        w.n += 1
        event = Incoming(person=person, text=text, dedupe_key=f"in-{w.n}", **fields)
        return w.service.receive(event)

    def say(*texts):
        """A burst of messages, handled as one turn."""
        for text in texts:
            assert send(text).route == "held"
        w.service.runtime.run_bursts(force=True)

    w.build, w.send, w.say = build, send, say
    w.sent = lambda: [m.text for m in w.service.messaging.messages]
    build()
    return w


def test_an_order_goes_from_first_message_to_company_result(world):
    assert world.send(menu=TopicKind.ORDER).route == "started"
    world.say(*(text for _, _, text, _ in DETAILS))
    assert world.model.proposals == 1 and world.sent()[-1] == "New order\nNoted. Anything else?"
    world.say("That is all.")
    summary, request = world.sent()[-2:]
    assert "Customer: Rana Khoury" in summary and "20 USD" in summary
    assert request == "New order\nPlease confirm the summary above or tell us what to correct."
    assert world.model.audits == 1  # A2: the second-model review is on
    world.say("Yes")
    assert world.sent()[-1] == (
        "New order\nYour order is saved. We will notify you when processing is complete."
    )
    assert world.service.memory.active(MERCHANT) is None
    assert world.service.health()["jobs"] == {"queued": 1}
    world.service.work_once()
    assert world.sent()[-1].startswith(
        "New order\nThe company confirmed your order. Official order number: "
    )
    assert world.service.health()["jobs"] == {"done": 1}
    sent = len(world.sent())
    world.service.work_once()
    assert len(world.sent()) == sent  # nothing is created or sent twice


def test_everything_is_in_one_application_database(world):
    with sqlite3.connect(world.settings.application_database) as con:
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master")}
    assert {"topics", "topic_pending", "order_reviews", "jobs", "order_history"} <= tables
    folder = world.settings.application_database.parent
    assert not list(folder.glob("*jobs*.sqlite3")) and not list(folder.glob("front-door*"))


def test_a_restart_in_the_middle_of_an_order_continues_it(world):
    world.send(menu=TopicKind.ORDER)
    world.say(*(text for _, _, text, _ in DETAILS))
    messages = world.service.messaging
    world.build().messaging = messages  # a new service object on the same database
    world.service.door.messaging = messages
    world.say("That is all.")
    assert "Customer: Rana Khoury" in world.sent()[-2]
    world.say("Yes")
    world.build()
    world.service.work_once()
    assert world.service.health()["jobs"] == {"done": 1}


def test_an_unknown_sender_gets_the_fixed_reply_and_nothing_starts(world):
    stranger = MessageRecipient(channel="whatsapp", recipient_reference="synthetic:stranger")
    assert world.send(person=stranger, menu=TopicKind.ORDER).route == "not_admitted"
    assert world.sent() == [UNKNOWN_SENDER]
    assert world.service.memory.active(stranger) is None
    world.send("hello", person=stranger)
    world.service.runtime.run_bursts(force=True)
    assert world.sent() == [UNKNOWN_SENDER] * 2 and world.model.proposals == 0


def test_review_can_be_turned_off_in_settings(world):
    options = ServiceSettings(semantic_review=False)
    world.build(world.settings.model_copy(update={"service": options}))
    world.send(menu=TopicKind.ORDER)
    world.say(*(text for _, _, text, _ in DETAILS))
    world.say("That is all.")
    assert "Customer: Rana Khoury" in world.sent()[-2] and world.model.audits == 0


def test_unknown_result_waits_before_the_single_lookup(world):
    service = world.service
    lost = PreparedSimulatorCreation(world.company.for_scenario("lost_reply"))
    service.jobs.submitter = OrderSubmitter(SQLiteSubmissions(service.database), lost)
    world.send(menu=TopicKind.ORDER)
    world.say(*(text for _, _, text, _ in DETAILS))
    world.say("That is all.")
    world.say("Yes")
    service.work_once()
    assert "We are checking and will message you." in world.sent()[-1]
    sent = len(world.sent())
    service.work_once()
    world.now += timedelta(seconds=59)
    service.work_once()
    assert len(world.sent()) == sent and service.health()["jobs"] == {"checking": 1}  # C1
    world.now += timedelta(seconds=2)
    service.work_once()
    assert "Official order number: " in world.sent()[-1]
    assert service.health()["jobs"] == {"done": 1}


def test_started_service_handles_a_chat_by_itself_and_stops_cleanly(world):
    fast = ServiceSettings(
        worker_seconds=0.05, bursts=BurstTimings(wait_seconds=0.05, longest_seconds=1)
    )
    service = Service(
        world.settings.model_copy(update={"service": fast}),
        endpoint=world.model,
        company=world.company,
    )
    world.service = service
    service.start()
    try:
        world.send(menu=TopicKind.ORDER)
        for step in ([text for _, _, text, _ in DETAILS], ["That is all."], ["Yes"]):
            before = len(world.sent())
            for text in step:
                world.send(text)
            deadline = time.monotonic() + 10
            while len(world.sent()) == before and time.monotonic() < deadline:
                time.sleep(0.02)
        deadline = time.monotonic() + 10
        while "Official order number" not in world.sent()[-1] and time.monotonic() < deadline:
            time.sleep(0.02)
        assert "Official order number: " in world.sent()[-1]
        health = service.health()
        assert health["worker_running"] and not health["worker_error"]
        assert not health["timer_error"] and not health["burst_errors"]
    finally:
        service.stop()
    assert not service.health()["worker_running"]


def test_service_settings_load_from_the_settings_file(tmp_path):
    from pathlib import Path

    text = Path("examples/simulator.toml").read_text(encoding="utf-8")
    for name in ("accounts", "scenarios", "geography"):
        (tmp_path / f"{name}.json").write_text(Path(f"examples/{name}.json").read_text())
    extra = (
        '\n[service]\nusage_directory = "usage"\nsemantic_review = false\n'
        'lookup_wait_seconds = 5\ngeography_settings = "routing.toml"\n'
        "[service.bursts]\nwait_seconds = 3\n"
    )
    (tmp_path / "service.toml").write_text(text + extra, encoding="utf-8")
    options = load_settings(tmp_path / "service.toml").service
    assert options.usage_directory == (tmp_path / "usage").resolve()
    assert not options.semantic_review and options.lookup_wait_seconds == 5
    assert options.bursts.wait_seconds == 3 and options.bursts.longest_seconds == 30
    assert options.geography_settings == (tmp_path / "routing.toml").resolve()


def test_console_drives_an_order_to_its_result(world):
    import io

    from wasel_runtime.serve import ConsoleMessaging, console

    out = io.StringIO()
    world.service.messaging = world.service.door.messaging = ConsoleMessaging(out)
    lines = ["/order", *(text for _, _, text, _ in DETAILS), "/now", "That is all.", "/now"]
    console(
        world.service,
        [*lines, "Yes", "/now", "/now", "/health", "/quit", "ignored"],
        out,
        "fixture-merchant-sender",
    )
    shown = out.getvalue()
    assert "Please send the order details" in shown and "WASEL: New order" in shown
    assert "Official order number: " in shown and '"jobs": {"done": 1}' in shown
    assert world.model.proposals == 3  # nothing after /quit was sent


def test_real_geography_is_an_option_the_worker_uses(world):
    """SV8 (J1): a resolver with its own company reference reaches the background worker,
    which checks the order against that reference's snapshot. Stand-in resolver; no calls."""
    from wasel_core.domain.geo import GeoResolution
    from wasel_core.domain.geographic_resolution import CompanyGeoSnapshot
    from wasel_core.domain.records import utc_now

    snapshot = CompanyGeoSnapshot(
        source_references=("synthetic:mapping",),
        scope_description="Synthetic service check",
        coverage_complete=False,
        mapping_version="service-v1",
    )
    seen = []

    class Resolver:
        reference = SimpleNamespace(snapshot_for=lambda order: snapshot)

        async def resolve_with_context(self, request):
            seen.append(request.company_geography)
            result = GeoResolution(
                draft_id=request.order.draft_id,
                input_fingerprint=GeoResolution.fingerprint_for(
                    request.order, country_code=request.country_context
                ),
                evaluated_at=utc_now(),
                status="unresolved",
                reasons=("missing_mapping",),
                mapping_version="service-v1",
            )
            return result, request.company_geography

    world.service = Service(
        world.settings, endpoint=world.model, company=world.company, geography=Resolver()
    )
    world.send(menu=TopicKind.ORDER)
    world.say(*(text for _, _, text, _ in DETAILS))
    world.say("That is all.")
    world.say("Yes")
    world.service.work_once()
    assert seen == [snapshot]
    assert "Official order number: " in world.sent()[-1]


def test_geography_setting_is_off_by_default_and_needs_its_data(tmp_path, simulator_settings):
    from wasel_runtime.serve import live_geography

    assert simulator_settings.service.geography_settings is None
    assert live_geography(simulator_settings) is None
    routing = tmp_path / "routing.toml"
    routing.write_text(
        'routing_data = "missing.json"\ngeography_settings = "geo.toml"\n'
        "company_reference_processing_approved = true\n"
        'approval_source = "test"\n[policy]\ndual_service_group = "Beirut"\n',
        encoding="utf-8",
    )
    options = ServiceSettings(geography_settings=routing)
    with pytest.raises((OSError, ValueError)):
        live_geography(simulator_settings.model_copy(update={"service": options}))


def test_a_failed_turn_sends_a_fixed_apology_not_technical_text(world, caplog):
    """SV10: the merchant never receives an error line; the log and saved state keep it."""
    from wasel_runtime.order_task import TURN_FAILED

    world.send(menu=TopicKind.ORDER)
    original = world.model.generate

    def broken(messages, *, proposal, **kwargs):
        if proposal:
            return {"content": "not a tool call"}, {}  # no proposal: the turn fails
        return original(messages, proposal=proposal, **kwargs)

    world.model.generate = broken
    with caplog.at_level("WARNING", logger="wasel.order"):
        world.say("New order for Rana Khoury")
    assert world.sent()[-1].endswith("\n" + TURN_FAILED)
    assert not any("tool action" in text for text in world.sent())
    assert "Expected one tool action" in caplog.text
    topic = world.service.memory.active(MERCHANT)
    assert "Expected one tool action" in world.service.memory.order_state(topic.topic_id)
    world.model.generate = original
    world.say(*(text for _, _, text, _ in DETAILS))
    assert world.sent()[-1] == "New order\nNoted. Anything else?"  # the chat goes on


def test_a_refused_turn_sends_the_same_apology(world, caplog, monkeypatch):
    from wasel_runtime.order_host import OrderHost
    from wasel_runtime.order_task import TURN_FAILED

    world.send(menu=TopicKind.ORDER)

    def refuse(self, session, text, earlier=()):
        raise ValueError("Message/conversation limit reached. Export and start a new conversation.")

    monkeypatch.setattr(OrderHost, "turn", refuse)
    with caplog.at_level("WARNING", logger="wasel.order"):
        world.say("New order for Rana Khoury")
    assert world.sent()[-1].endswith("\n" + TURN_FAILED)
    assert "Export" not in world.sent()[-1] and "limit reached" in caplog.text
