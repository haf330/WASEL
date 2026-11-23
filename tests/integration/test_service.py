"""SV1 single service: one object runs the order chat, the background worker and the result
path on one database. Scripted model transport, the local simulator and recorded messaging;
real front door, order turn, review, submission and SQLite. No model or provider calls."""

import json
import sqlite3
import sys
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
from wasel_runtime.operations import Operations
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
    ("parcel_service", "normal", "it is a normal parcel", "normal parcel"),  # SV24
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
        # OC6: asked to apply the completion rule, this scripted merchant is still adding
        # (it finishes with "That is all.").
        checked = "completion_check" in raw
        if checked:
            raw = json.loads(messages[1]["content"])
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
        if checked:
            answer |= {"intent": "continue", "intent_evidence": cite}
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
    # OC6: the details complete the order, so the reading is asked once to apply the
    # completion rule; this scripted merchant answers that more is coming.
    assert world.model.proposals == 2 and world.sent()[-1] == "Noted. Anything else?"
    world.say("That is all.")
    summary = world.sent()[-1]  # SV35: the summary is the last message; it asks itself
    assert "Customer: Rana Khoury" in summary and "20 USD" in summary
    assert summary.endswith("Confirm these details to proceed, or tell us what to correct.")
    assert world.model.audits == 1  # A2: the second-model review is on
    shown = len(world.sent())
    world.say("Yes")
    assert len(world.sent()) == shown  # NC8: one message, when the company has the order
    assert world.service.memory.active(MERCHANT) is None
    assert world.service.health()["jobs"] == {"queued": 1}
    world.service.work_once()
    assert world.sent()[-1].startswith("New order\n\nYour order is confirmed. Order number: ")
    assert world.service.health()["jobs"] == {"done": 1}
    sent = len(world.sent())
    world.service.work_once()
    assert len(world.sent()) == sent  # nothing is created or sent twice


def test_collection_reader_and_reviewer_receive_the_same_completion_rule(world):
    prompts = {}
    generate = world.model.generate

    def capture(messages, *, proposal, audit=False, **kwargs):
        if proposal or audit:
            prompts["review" if audit else "read"] = messages[0]["content"]
        return generate(messages, proposal=proposal, audit=audit, **kwargs)

    world.model.generate = capture
    world.send(menu=TopicKind.ORDER)
    world.say(*(text for _, _, text, _ in DETAILS))
    world.say("That is all.")
    for phase in ("read", "review"):
        assert "more is coming" in prompts[phase]
        assert "finished only for explicit natural completion" not in prompts[phase]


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
    assert "Customer: Rana Khoury" in world.sent()[-1]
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
    assert "Customer: Rana Khoury" in world.sent()[-1] and world.model.audits == 0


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
    assert "Order number: " in world.sent()[-1]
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
        while "Order number" not in world.sent()[-1] and time.monotonic() < deadline:
            time.sleep(0.02)
        assert "Order number: " in world.sent()[-1]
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
    assert "Order number: " in shown and '"jobs": {"done": 1}' in shown
    assert world.model.proposals == 4  # one is OC6's completion check; nothing after /quit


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
    operations = Operations(world.service)

    def order():
        world.send(menu=TopicKind.ORDER)
        world.say(*(text for _, _, text, _ in DETAILS))
        world.say("That is all.")
        world.say("Yes")
        world.service.work_once()

    # TM3: off by default, so the first order is not routed and costs nothing.
    assert world.service.geography_on() is False
    order()
    assert seen == []
    switch = {"actor": "Owner", "target": "geography"}
    assert operations.act(action_id="g1", action="geography_on", **switch)["result"] == "done"
    order()
    assert seen == [snapshot]
    assert operations.act(action_id="g2", action="geography_on", **switch)["result"].startswith(
        "refused"
    )
    operations.act(action_id="g3", action="geography_off", **switch)
    order()
    assert seen == [snapshot]
    assert "Order number: " in world.sent()[-1]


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


def test_a_rejected_repair_answer_gets_one_correction(world):
    """K4: the review's repair step returns an invalid answer once; the model is told why and
    its corrected answer is used, so the turn does not fail."""
    world.send(menu=TopicKind.ORDER)
    world.say(*(text for _, _, text, _ in DETAILS))
    original, seen, audits = world.model.generate, [], []

    def scripted(messages, *, proposal, audit=False, **kwargs):
        raw = json.loads(messages[-1]["content"])
        if audit and not audits:
            audits.append(1)  # the first review finds a problem, so a repair runs
            return {
                "content": report(raw.get("request", raw), "customer_name").model_dump_json()
            }, {}
        if proposal and ("semantic_request" in raw or "validation_error" in raw):
            seen.append(raw)
            answer = {"changes": [], "response_language": "en"}
            if "semantic_request" in raw:
                answer["intent"] = "finished"  # no quote given: rejected
            call = {"id": "r", "function": {"name": "propose_order_changes"}}
            call["function"]["arguments"] = json.dumps(answer)
            return {"tool_calls": [call]}, {}
        return original(messages, proposal=proposal, audit=audit, **kwargs)

    world.model.generate = scripted
    world.say("That is all.")
    assert len(seen) == 2 and "intent_evidence" in json.dumps(seen[1]["validation_error"])
    assert world.service.memory.turn_failures() == []


def test_a_deferred_address_judgment_does_not_hold_the_summary(world):
    """SV15: with geography deferred (A1), the review's view on address quality is kept in the
    record but cannot block the summary; the reviewer is told the address is checked later."""
    original, seen = world.model.generate, []

    def reviewer_doubts_address(messages, *, proposal, audit=False, **kwargs):
        if audit:
            raw = json.loads(messages[-1]["content"])
            request = raw.get("request", raw)
            seen.append(request)
            return {"content": report(request, "address_quality").model_dump_json()}, {}
        return original(messages, proposal=proposal, audit=audit, **kwargs)

    world.model.generate = reviewer_doubts_address
    world.send(menu=TopicKind.ORDER)
    world.say(*(text for _, _, text, _ in DETAILS))
    world.say("That is all.")
    assert "Customer: Rana Khoury" in world.sent()[-1]  # the summary went out
    assert seen and seen[-1]["checked_later_not_in_this_chat"] == ["address_quality"]
    state = world.service.memory.order_state(world.service.memory.active(MERCHANT).topic_id)
    assert '"address_quality"' in state and '"contradicted"' in state  # still on record


def test_an_arabic_merchant_gets_the_summary_in_arabic_and_can_approve_it(world):
    """SV17: labels, heading and closing line follow the merchant's language; values are
    exactly as recorded; the Arabic summary is the one approved and kept."""
    original = world.model.generate

    def arabic(messages, *, proposal, **kwargs):
        reply, usage = original(messages, proposal=proposal, **kwargs)
        for call in reply.get("tool_calls") or []:
            answer = json.loads(call["function"]["arguments"])
            answer["response_language"] = "ar"
            call["function"]["arguments"] = json.dumps(answer)
        return reply, usage

    world.model.generate = arabic
    world.send(menu=TopicKind.ORDER)
    world.say(*(text for _, _, text, _ in DETAILS))
    world.say("That is all.")
    summary = world.sent()[-1]
    assert "فحوص شركة محاكاة · راجع هذا الطلب:" in summary and "ملخص الطلب الكامل" in summary
    assert "الزبون: Rana Khoury" in summary and "الهاتف: +12025550123" in summary
    assert "سعر الطلب (بدون رسوم التوصيل): 20 USD" in summary
    assert "Customer:" not in summary and "Review this order" not in summary
    assert summary.endswith("أكّد هذه التفاصيل للمتابعة، أو أخبرنا بما يجب تصحيحه.")
    world.say("Yes")
    world.service.work_once()
    assert "SIM-" in world.sent()[-1]  # approved and created from the Arabic summary


def test_four_details_make_the_summary_and_instructions_are_kept(world, monkeypatch):
    """TM1–TM2 (owner, 2026-11-18; supersedes SV24): name, phone, address and amount are
    enough; the parcel's size is never asked; the merchant's instructions are kept."""
    instruction = ("special_instructions", "call her before coming", "call her before coming")
    details = (*(d for d in DETAILS if d[0] != "parcel_service"), (*instruction, instruction[2]))
    monkeypatch.setattr(sys.modules[__name__], "DETAILS", details)
    world.send(menu=TopicKind.ORDER)
    world.say(*(text for _, _, text, _ in details))
    world.say("That is all.")
    summary = next(text for text in reversed(world.sent()) if "Customer: Rana Khoury" in text)
    assert "Special instructions: call her before coming" in summary
    assert "Parcel service" not in summary
    assert not any("bulky" in text.lower() for text in world.sent())


def test_a_plain_question_turn_sends_the_drafted_reply(world, monkeypatch):
    """SV44 in the service's own order chat: a turn that only adds the name, with the order
    still incomplete, sends the reading's draft without a separate reply call."""
    generate = world.model.generate

    def with_draft(messages, *, proposal, audit=False, **kwargs):
        message, usage = generate(messages, proposal=proposal, audit=audit, **kwargs)
        if proposal and not audit:
            arguments = json.loads(message["tool_calls"][0]["function"]["arguments"])
            arguments["draft_reply"] = "Thanks. What is the phone number?"
            message["tool_calls"][0]["function"]["arguments"] = json.dumps(arguments)
        return message, usage

    monkeypatch.setattr(world.model, "generate", with_draft)
    world.send(menu=TopicKind.ORDER)
    world.say(DETAILS[0][2])
    assert world.model.replies == 0
    assert world.sent()[-1].endswith("Thanks. What is the phone number?")
