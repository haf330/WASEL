"""D3 contact routing and isolation; invented data and scripted agents only."""

import asyncio
from uuid import UUID

import pytest
from test_coordination_records import DRIVER, MERCHANT, TRANSFER, context, person
from test_investigation_agent import REPORT, Models, ask, step

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.coordination.agent import CaseCoordinator, WakeOutcome
from wasel_core.coordination.contacts import holder_route
from wasel_core.coordination.investigation import agent as inv
from wasel_core.coordination.investigation import base
from wasel_core.coordination.messages import CaseMessenger
from wasel_core.coordination.tools import CaseTools, ToolRefused
from wasel_core.domain.coordination import CoordinationRole
from wasel_core.domain.logistics import CompanyOrderReadRequest, ParcelHolder
from wasel_core.domain.policy import BranchRecipient
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_runtime.settings import FilePolicy

STAFF = person("synthetic:current-staff")
CURRENT_MANAGER = person("synthetic:current-manager")
DELIVERY_MANAGER = person("synthetic:delivery-manager")
BRANCH = ParcelHolder(kind="branch", reference="current", display_name="Invented Branch")


@pytest.fixture
def staff_case(company, database, simulator_settings):
    store = SQLiteCoordinationStore(database)
    policy = (
        FilePolicy(simulator_settings)
        .get_policy()
        .model_copy(
            update={
                "branch_staff": (BranchRecipient(branch_id="current", recipient=STAFF),),
                "branch_managers": (
                    BranchRecipient(branch_id="current", recipient=CURRENT_MANAGER),
                    BranchRecipient(branch_id="delivery", recipient=DELIVERY_MANAGER),
                ),
            }
        )
    )
    return company, store, policy


def seed(company, holder, trigger):
    number = company.state.add_portal_order(MERCHANT)
    company.coordination.add_step(
        number,
        "Delayed" if trigger == "delay" else "Request Cancel",
        holder=holder,
        branch_id="current",
        reason="No Answer",
    )
    company.coordination.set_delivery_branch(number, "delivery")
    company.coordination.set_order_details(
        number,
        {
            "customer_name": "Invented Customer",
            "customer_phone": "03 111222",
            "address": "Invented street",
            "order_price": "10 USD",
        },
    )
    if trigger == "rejection":
        company.coordination.reject_cancellation(number, "Keep it", "synthetic:merchant")
    return number


def staff_ask(question, gap="Whether the parcel is on the branch shelf."):
    return {**ask("branch_staff", question), "custody_gap": gap}


def seed_after_driver(company):
    """A driver attempt, then the parcel returned to the branch before the rejection (M94)."""
    number = company.state.add_portal_order(MERCHANT)
    company.coordination.add_step(
        number, "Picked Up", holder=DRIVER, branch_id="current", reason=None
    )
    company.coordination.add_step(
        number, "Request Cancel", holder=BRANCH, branch_id="current", reason="No Answer"
    )
    company.coordination.set_delivery_branch(number, "delivery")
    company.coordination.set_order_details(
        number,
        {
            "customer_name": "Invented Customer",
            "customer_phone": "03 111222",
            "address": "Invented street",
            "order_price": "10 USD",
        },
    )
    company.coordination.reject_cancellation(number, "Keep it", "synthetic:merchant")
    return number


class RouteAgent:
    supports_delay_triggers = True

    def __init__(self, store, messaging, company, policy):
        self.store, self.messaging, self.company, self.policy = store, messaging, company, policy
        self.tools = None

    async def run(self, wake):
        self.tools = CaseTools(
            store=self.store,
            messenger=CaseMessenger(self.store, self.messaging),
            company=self.company,
            policy=self.policy,
            wake=wake,
            clock=self.company.state.now,
            trace=lambda *a, **k: None,
        )
        return WakeOutcome("waiting")


def coordinated(company, store, policy):
    messaging = RecordingMessagingAdapter()
    agent = RouteAgent(store, messaging, company, policy)
    coordinator = CaseCoordinator(
        store,
        messaging,
        company,
        policy,
        lambda _: agent,
        actor_reference="fixture-coordination-sender",
        clock=company.state.now,
    )
    return coordinator, agent


@pytest.mark.parametrize("trigger", ["delay", "rejection"])
@pytest.mark.parametrize(
    "kind,staff,manager,role",
    [
        ("person", True, True, "parcel_holder"),
        ("branch", True, True, "branch_staff"),
        ("virtual", True, True, "branch_staff"),
        ("branch", False, True, "branch_manager"),
        ("virtual", False, True, "branch_manager"),
        ("branch", False, False, "branch_manager"),
    ],
)
def test_current_holder_contact_paths_for_both_triggers(
    staff_case, trigger, kind, staff, manager, role
):
    company, store, policy = staff_case
    if not staff:
        policy = policy.model_copy(update={"branch_staff": ()})
    if not manager:
        policy = policy.model_copy(update={"branch_managers": ()})
    holder = {"person": DRIVER, "branch": BRANCH, "virtual": TRANSFER}[kind]
    number = seed(company, holder, trigger)
    coordinator, agent = coordinated(company, store, policy)
    opened = asyncio.run(
        coordinator.poll_delays(MERCHANT)
        if trigger == "delay"
        else coordinator.poll_rejections(MERCHANT)
    )
    assert len(opened) == 1 and opened[0].company_order_number == number
    tools = agent.tools
    route = tools.holder_route()
    assert route.role.value == role
    expected = (
        person("synthetic:driver-7")
        if kind == "person"
        else STAFF
        if staff
        else CURRENT_MANAGER
        if manager
        else None
    )
    assert route.contact == expected
    if expected is None:
        assert store.load_case(MERCHANT, opened[0].case_id).flag_reason == "no_reachable_holder"
        assert any(
            e.kind == "holder_unreachable" for e in store.case_trace(MERCHANT, opened[0].case_id)
        )
    else:
        assert tools._contact(CoordinationRole.PARCEL_HOLDER) == expected
        if kind != "person":
            assert any(
                p.role.value == role for p in store.participants(MERCHANT, opened[0].case_id)
            )
    assert tools._contact(CoordinationRole.BRANCH_MANAGER) == (
        DELIVERY_MANAGER if manager else None
    )


def test_staff_setting_does_not_redirect_a_person_with_missing_company_contact(staff_case):
    company, store, policy = staff_case
    number = seed(company, DRIVER, "delay")
    request = CompanyOrderReadRequest(company_order_number=number, account_context=context(company))
    history = asyncio.run(company.read_order_history(request)).history.model_copy(
        update={"holder_contacts": ()}
    )
    route = holder_route(history, policy)
    assert route.role == CoordinationRole.PARCEL_HOLDER and route.contact is None


def test_staff_questions_reply_claims_and_cancellation_report_use_distinct_recipients(staff_case):
    company, store, policy = staff_case
    seed(company, BRANCH, "rejection")
    models, messaging = Models(), RecordingMessagingAdapter()
    coordinator = models.factory(store, messaging, company, policy, company.state.now)
    models.queue("decide", step("ask", ask=[staff_ask("Where is the parcel?")]), step("wait"))
    (opened,) = asyncio.run(coordinator.poll_rejections(MERCHANT))
    seen = models.m["decide"].seen[0]
    assert "branch_staff" in seen["role_limits"]
    assert seen["people"]["branch_holder_contact"]["role"] == "branch_staff"
    staff_thread = store.find_thread(STAFF)
    assert staff_thread is not None
    assert any(
        "Where is the parcel?" in m.request.text
        for m in store.thread_messages(staff_thread.thread_id)
    )
    models.queue("decide", step("wait"))
    asyncio.run(
        coordinator.receive(
            person("synthetic:merchant"), "Details are right.", dedupe_key="merchant:1"
        )
    )
    models.queue("decide", step("report"))
    models.queue("write_report", REPORT)
    asyncio.run(coordinator.receive(STAFF, "It is on the branch shelf.", dedupe_key="staff:1"))
    claims = store.case_claims(MERCHANT, opened.case_id)
    assert any(
        c.role == CoordinationRole.BRANCH_STAFF and c.statement.text == "It is on the branch shelf."
        for c in claims
    )
    assert store.case_proposals(MERCHANT, opened.case_id)
    manager_thread = store.find_thread(DELIVERY_MANAGER)
    assert manager_thread is not None
    assert any(
        m.dedupe_key.startswith("proposal:")
        for m in store.thread_messages(manager_thread.thread_id)
    )
    assert store.find_thread(CURRENT_MANAGER) is None
    assert (
        "Branch staff"
        in coordinator.agent._said_lines(agent_tools(coordinator, opened, company, store, policy))[
            -1
        ]
    )

    models.queue(
        "read_decision",
        {
            "kind": "approve",
            "quote": "Keep it active.",
            "what_happens": "Keep it active.",
            "who_must_act": [],
            "task": None,
            "question_to_manager": None,
        },
    )
    asyncio.run(coordinator.receive(DELIVERY_MANAGER, "Keep it active.", dedupe_key="decision"))
    # M147: an approval nobody must act on is watched until the company record shows it.
    assert store.load_case(MERCHANT, opened.case_id).is_open
    assert any(
        e.kind == "decision_watch_started" for e in store.case_trace(MERCHANT, opened.case_id)
    )
    assert any(
        m.dedupe_key.startswith("decision:")
        for m in store.thread_messages(staff_thread.thread_id)
        if hasattr(m, "dedupe_key")
    )


def agent_tools(coordinator, case, company, store, policy):
    from wasel_core.coordination.agent import Wake

    request = CompanyOrderReadRequest(
        company_order_number=case.company_order_number, account_context=context(company)
    )
    history = asyncio.run(company.read_order_history(request)).history
    return CaseTools(
        store=store,
        messenger=coordinator.messenger,
        company=company,
        policy=policy,
        wake=Wake(case, "test", "test", request.account_context, history),
        clock=company.state.now,
        trace=lambda *a, **k: None,
    )


def test_staff_private_messages_and_other_orders_cannot_be_sent(staff_case):
    company, store, policy = staff_case
    number = seed(company, BRANCH, "rejection")
    coordinator, agent = coordinated(company, store, policy)
    (case,) = asyncio.run(coordinator.poll_rejections(MERCHANT))
    manager_thread = store.thread_for(DELIVERY_MANAGER, at=company.state.now())
    store.add_participant(
        MERCHANT, case.case_id, manager_thread.thread_id, "branch_manager", at=company.state.now()
    )
    message, _ = store.record_inbound(
        manager_thread.thread_id,
        "Private manager assessment of the situation.",
        dedupe_key="manager:private",
        at=company.state.now(),
    )
    store.attach_inbound(MERCHANT, case.case_id, message.message_id)
    with pytest.raises(ToolRefused, match="manager"):
        agent.tools._check_outgoing(
            CoordinationRole.BRANCH_STAFF, f"Order {number}: {message.text}"
        )
    other = seed(company, BRANCH, "delay")
    asyncio.run(coordinator.poll_delays(MERCHANT))
    with pytest.raises(ToolRefused, match="another order"):
        agent.tools._check_outgoing(CoordinationRole.BRANCH_STAFF, f"Order {other}, and {number}.")


def test_staff_schema_extends_targets_without_changing_default_schema():
    original = inv.SCHEMAS["decide"].model_json_schema()
    assert "branch_staff" not in str(original)
    assert "branch_staff" in str(inv.StaffDecideStep.model_json_schema())
    assert "branch_staff" not in base.ROLE_LIMITS
    assert "branch_staff" in base.ALL_ROLE_LIMITS


def test_staff_writer_context_excludes_other_cases_on_same_thread(staff_case):
    import json

    company, store, policy = staff_case
    seed(company, BRANCH, "rejection")
    coordinator, agent = coordinated(company, store, policy)
    (first,) = asyncio.run(coordinator.poll_rejections(MERCHANT))
    first_tools = agent.tools
    thread = store.find_thread(STAFF)
    own, _ = store.record_inbound(
        thread.thread_id, "First parcel is here.", dedupe_key="own", at=company.state.now()
    )
    store.attach_inbound(MERCHANT, first.case_id, own.message_id)
    other_number = seed(company, BRANCH, "delay")
    (other,) = asyncio.run(coordinator.poll_delays(MERCHANT))
    secret, _ = store.record_inbound(
        thread.thread_id,
        f"Other-case detail for {other_number}.",
        dedupe_key="other",
        at=company.state.now(),
    )
    store.attach_inbound(MERCHANT, other.case_id, secret.message_id)
    _, _, conversation, _ = base.InvestigatorBase._thread_view(
        None, first_tools, CoordinationRole.BRANCH_STAFF
    )
    assert "First parcel is here." in json.dumps(conversation)
    assert "Other-case detail" not in json.dumps(conversation)
    assert other_number not in json.dumps(conversation)


def test_manager_fallback_gets_fact_question_and_fact_silence_deadline(staff_case):
    company, store, policy = staff_case
    policy = policy.model_copy(update={"branch_staff": ()})
    seed(company, BRANCH, "rejection")
    models, messaging = Models(), RecordingMessagingAdapter()
    coordinator = models.factory(store, messaging, company, policy, company.state.now)
    models.queue(
        "decide", step("ask", ask=[ask("branch_manager", "Where is the parcel?")]), step("wait")
    )
    (case,) = asyncio.run(coordinator.poll_rejections(MERCHANT))
    contact = store.find_thread(CURRENT_MANAGER)
    assert contact is not None
    assert any(
        "Where is the parcel?" in m.request.text for m in store.thread_messages(contact.thread_id)
    )
    pending = [
        d.kind
        for d in store.case_deadlines(MERCHANT, case.case_id)
        if d.thread_id == contact.thread_id and d.state == "pending"
    ]
    assert "propose_without_answer" in pending and "manager_flag" not in pending
    assert "branch_staff" not in models.m["decide"].seen[0]["role_limits"]


def test_staff_action_requests_are_refused(staff_case):
    company, store, policy = staff_case
    seed(company, BRANCH, "rejection")
    models, messaging = Models(), RecordingMessagingAdapter()
    coordinator = models.factory(store, messaging, company, policy, company.state.now)
    models.queue(
        "decide",
        step("ask", ask=[ask("branch_staff", "Move the parcel.", kind="request")]),
        step("wait"),
    )
    asyncio.run(coordinator.poll_rejections(MERCHANT))
    assert any("facts only" in str(seen.get("not_done")) for seen in models.m["decide"].seen)
    thread = store.find_thread(STAFF)
    assert not any(
        "Move the parcel" in m.request.text for m in store.thread_messages(thread.thread_id)
    )


def test_live_adapter_uses_staff_schema_for_one_call_only(monkeypatch):
    import json
    from pathlib import Path

    import httpx

    from wasel_core.geography.execution import EvaluationContext, GeographicLimits
    from wasel_runtime.coordination_agent import LiveCoordinationModel
    from wasel_runtime.geography.openrouter import strict_schema
    from wasel_runtime.geography.settings import load_geo_settings

    monkeypatch.setenv("OPENROUTER_API_KEY", "SYNTHETIC-TEST-KEY")
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": live.endpoint.model,
                "provider": live.endpoint.provider,
                "choices": [{"message": {"content": json.dumps(step("wait"))}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost": "0"},
            },
        )

    original = inv.DecideStep.model_json_schema()
    live = LiveCoordinationModel(
        load_geo_settings(Path("examples/coordination-decision.toml")),
        schema=original,
        schema_name="investigation_decide",
        transport=httpx.MockTransport(handler),
    )
    calls = inv.ModelCalls({"decide": live})
    reserved = []

    class Allowance:
        def reserve(self, upper_bound):
            reserved.append(upper_bound)

    for content in (
        {"people": {"branch_holder_contact": {"role": "branch_staff"}}},
        {"people": {}},
    ):
        asyncio.run(
            calls.ask(
                "decide",
                content,
                EvaluationContext(GeographicLimits(), Allowance()),
                lambda *a, **k: None,
            )
        )
    assert "branch_staff" in str(bodies[0]["response_format"]["json_schema"]["schema"])
    assert bodies[1]["response_format"]["json_schema"]["schema"] == strict_schema(original)
    assert live.schema == original and live.schema_name == "investigation_decide"
    assert len(reserved) == 2


def test_manager_fact_fallback_cannot_replace_the_report_managers_decision(staff_case):
    company, store, policy = staff_case
    policy = policy.model_copy(update={"branch_staff": ()})
    seed(company, BRANCH, "rejection")
    models, messaging = Models(), RecordingMessagingAdapter()
    coordinator = models.factory(store, messaging, company, policy, company.state.now)
    models.queue(
        "decide", step("ask", ask=[ask("branch_manager", "Where is the parcel?")]), step("wait")
    )
    (case,) = asyncio.run(coordinator.poll_rejections(MERCHANT))
    models.queue("decide", step("wait"))
    asyncio.run(
        coordinator.receive(person("synthetic:merchant"), "Details are right.", dedupe_key="m")
    )
    models.queue("decide", step("report"))
    models.queue("write_report", REPORT)
    asyncio.run(coordinator.receive(CURRENT_MANAGER, "It is at this branch.", dedupe_key="facts"))
    (proposal,) = store.case_proposals(MERCHANT, case.case_id)
    models.queue("decide", step("wait"))
    asyncio.run(
        coordinator.receive(CURRENT_MANAGER, "Cancel the order.", dedupe_key="not-the-decider")
    )
    assert not models.m["read_decision"].seen
    assert store.case_proposals(MERCHANT, case.case_id)[0].state == "pending"
    tools = agent_tools(coordinator, case, company, store, policy)
    number = next(
        n
        for n, m in enumerate(tools._messages(), 1)
        if getattr(m, "text", "") == "Cancel the order."
    )
    from wasel_core.coordination.tools import AgentAction

    with pytest.raises(ToolRefused, match="report's Branch Manager"):
        asyncio.run(
            tools._tool_record_decision(
                AgentAction(
                    thought="test",
                    tool="record_decision",
                    message_number=number,
                    decision="approve",
                    quote="Cancel the order.",
                )
            )
        )
    with pytest.raises(ToolRefused, match="report's Branch Manager"):
        asyncio.run(
            tools._tool_close_case(
                AgentAction(
                    thought="test",
                    tool="close_case",
                    message_number=number,
                    basis="manager",
                    quote="Cancel the order.",
                    reason="Manager asked.",
                )
            )
        )
    assert proposal.state == "pending"


def test_staff_reminder_filters_other_cases_and_rejects_manager_text(staff_case):
    import json

    company, store, policy = staff_case
    seed(company, BRANCH, "rejection")
    models, messaging = Models(), RecordingMessagingAdapter()
    coordinator = models.factory(store, messaging, company, policy, company.state.now)
    models.queue("decide", step("ask", ask=[staff_ask("Where is the parcel?")]), step("wait"))
    (case,) = asyncio.run(coordinator.poll_rejections(MERCHANT))
    staff_thread = store.find_thread(STAFF)
    manager_thread = store.thread_for(DELIVERY_MANAGER, at=company.state.now())
    store.add_participant(
        MERCHANT, case.case_id, manager_thread.thread_id, "branch_manager", at=company.state.now()
    )
    private = "Private manager assessment of this issue."
    message, _ = store.record_inbound(
        manager_thread.thread_id, private, dedupe_key="private", at=company.state.now()
    )
    store.attach_inbound(MERCHANT, case.case_id, message.message_id)
    other = seed(company, BRANCH, "delay")
    other_coordinator, _ = coordinated(company, store, policy)
    (second,) = asyncio.run(other_coordinator.poll_delays(MERCHANT))
    secret, _ = store.record_inbound(
        staff_thread.thread_id,
        f"Other-case secret {other}.",
        dedupe_key="secret",
        at=company.state.now(),
    )
    store.attach_inbound(MERCHANT, second.case_id, secret.message_id)
    models.queue(
        "write_message",
        {"text": f"Order {case.company_order_number}: {private}", "arabic_text": "تذكير"},
    )
    reminder = next(
        d
        for d in store.case_deadlines(MERCHANT, case.case_id)
        if d.kind == "reminder" and d.thread_id == staff_thread.thread_id
    )
    asyncio.run(coordinator._remind(case, reminder))
    last = store.thread_messages(staff_thread.thread_id)[-1]
    assert "Where is the parcel?" in last.request.text and private not in last.request.text
    assert "Other-case secret" not in json.dumps(models.m["write_message"].seen[-1])
    assert any(e.kind == "staff_reminder_refused" for e in store.case_trace(MERCHANT, case.case_id))


# M94-M97 (owner, 2026-11-14): staff on rejected cancellations hold the parcel but did not
# see the attempt; they get no opening message and no details check on either trigger.


def _staff_texts(store):
    thread = store.find_thread(STAFF)
    return (
        [] if thread is None else [m.request.text for m in store.thread_messages(thread.thread_id)]
    )


def test_rejected_cancellation_sends_staff_no_opening_message(staff_case):
    company, store, policy = staff_case
    seed(company, BRANCH, "rejection")
    models, messaging = Models(), RecordingMessagingAdapter()
    coordinator = models.factory(store, messaging, company, policy, company.state.now)
    models.queue("decide", step("wait"))
    (case,) = asyncio.run(coordinator.poll_rejections(MERCHANT))
    assert _staff_texts(store) == []
    merchant = store.find_thread(person("synthetic:merchant"))
    assert any(
        "check the order details" in m.request.text
        for m in store.thread_messages(merchant.thread_id)
    )
    assert any(
        p.role == CoordinationRole.BRANCH_STAFF for p in store.participants(MERCHANT, case.case_id)
    )


def test_staff_question_without_custody_gap_is_refused(staff_case):
    company, store, policy = staff_case
    seed(company, BRANCH, "rejection")
    models, messaging = Models(), RecordingMessagingAdapter()
    coordinator = models.factory(store, messaging, company, policy, company.state.now)
    models.queue(
        "decide", step("ask", ask=[ask("branch_staff", "Where is the parcel?")]), step("wait")
    )
    asyncio.run(coordinator.poll_rejections(MERCHANT))
    assert any("custody_gap" in str(seen.get("not_done")) for seen in models.m["decide"].seen)
    assert _staff_texts(store) == []


def test_staff_are_asked_only_after_the_driver_answered(staff_case):
    company, store, policy = staff_case
    seed_after_driver(company)
    models, messaging = Models(), RecordingMessagingAdapter()
    coordinator = models.factory(store, messaging, company, policy, company.state.now)
    models.queue(
        "decide",
        step("ask", ask=[staff_ask("Is the parcel on the shelf?")]),
        step("ask", ask=[ask("parcel_holder", "What happened?") | {"holder_step": 1}]),
        step("wait"),
    )
    (case,) = asyncio.run(coordinator.poll_rejections(MERCHANT))
    refusals = [str(seen.get("not_done")) for seen in models.m["decide"].seen]
    assert any("not asked yet" in r for r in refusals)
    assert _staff_texts(store) == []
    driver = store.find_thread(person("synthetic:driver-7"))
    assert any("What happened?" in m.request.text for m in store.thread_messages(driver.thread_id))

    models.queue(
        "decide", step("ask", ask=[staff_ask("Is the parcel on the shelf?")]), step("wait")
    )
    asyncio.run(
        coordinator.receive(
            person("synthetic:driver-7"), "I returned it to the branch.", dedupe_key="driver:1"
        )
    )
    texts = _staff_texts(store)
    assert len(texts) == 1 and "Is the parcel on the shelf?" in texts[0]
    assert "check these details" not in texts[0]


def test_staff_may_be_asked_once_a_silent_driver_was_reminded(staff_case):
    company, store, policy = staff_case
    seed_after_driver(company)
    models, messaging = Models(), RecordingMessagingAdapter()
    coordinator = models.factory(store, messaging, company, policy, company.state.now)
    models.queue(
        "decide",
        step("ask", ask=[ask("parcel_holder", "What happened?") | {"holder_step": 1}]),
        step("wait"),
    )
    (case,) = asyncio.run(coordinator.poll_rejections(MERCHANT))
    driver = store.find_thread(person("synthetic:driver-7"))
    reminder = next(
        d
        for d in store.case_deadlines(MERCHANT, case.case_id)
        if d.kind == "reminder" and d.thread_id == driver.thread_id
    )
    question = inv.CancellationStaffAsk.model_validate(staff_ask("Is the parcel on the shelf?"))

    def problems():
        tools = agent_tools(coordinator, case, company, store, policy)
        return coordinator.agent._cancellation_staff_problems(tools, question)

    assert "no answer or reminder yet" in str(problems())
    asyncio.run(coordinator._remind(case, reminder))
    assert problems() == []


def test_cancellation_staff_cannot_be_told_anything_before_they_speak(staff_case):
    company, store, policy = staff_case
    seed(company, BRANCH, "rejection")
    models, messaging = Models(), RecordingMessagingAdapter()
    coordinator = models.factory(store, messaging, company, policy, company.state.now)
    models.queue(
        "decide",
        step("tell", tell={"to": "branch_staff", "kind": "answer", "note": "We are checking."}),
        step("wait"),
    )
    asyncio.run(coordinator.poll_rejections(MERCHANT))
    assert any("no message" in str(seen.get("not_done")) for seen in models.m["decide"].seen)
    assert _staff_texts(store) == []


def test_delay_staff_question_carries_no_details_check(staff_case):
    company, store, policy = staff_case
    seed(company, BRANCH, "delay")
    models, messaging = Models(), RecordingMessagingAdapter()
    coordinator = models.factory(store, messaging, company, policy, company.state.now)
    models.queue(
        "decide",
        step("ask", ask=[ask("branch_staff", "Why has the parcel not moved?")]),
        step("wait"),
    )
    (case,) = asyncio.run(coordinator.poll_delays(MERCHANT))
    texts = _staff_texts(store)
    assert len(texts) == 1 and "Why has the parcel not moved?" in texts[0]
    assert "check these details" not in texts[0]
    assert not any(
        e.kind == "confirmation_sent" and e.data.get("role") == "branch_staff"
        for e in store.case_trace(MERCHANT, case.case_id)
    )


def test_staff_limits_and_custody_gap_apply_to_cancellations_only():
    staff = base.CANCELLATION_ROLE_LIMITS["branch_staff"]["cannot"]
    assert any("did not see the attempt" in line for line in staff)
    assert not any(
        "did not see the attempt" in line for line in base.ALL_ROLE_LIMITS["branch_staff"]["cannot"]
    )
    assert "custody_gap" in str(inv.CancellationStaffDecideStep.model_json_schema())
    assert "custody_gap" not in str(inv.DelayDecideStep.model_json_schema())
    assert "custody_gap" not in str(inv.SCHEMAS["decide"].model_json_schema())


# M102 (owner, 2026-11-15): labels follow current custody; staff have their own source.


def _report_text(store):
    """The full report, kept in the case record; the manager gets a short one (NC)."""
    thread = store.find_thread(DELIVERY_MANAGER)
    sent = [
        m for m in store.thread_messages(thread.thread_id) if m.dedupe_key.startswith("proposal:")
    ]
    assert sent and 'Reply "details"' in sent[-1].request.text
    with store.database.transaction() as con:
        (case_id,) = con.execute(
            "SELECT case_id FROM coordination_message_cases WHERE message_id=?",
            (str(sent[-1].message_id),),
        ).fetchone()
    trace = store.case_trace(MERCHANT, UUID(case_id))
    return [e.data["text"] for e in trace if e.kind == "report_details"][-1]


def test_earlier_holder_and_staff_are_labelled_by_custody(staff_case):
    company, store, policy = staff_case
    seed_after_driver(company)
    models, messaging = Models(), RecordingMessagingAdapter()
    coordinator = models.factory(store, messaging, company, policy, company.state.now)
    models.m["decide"].default = step("wait")
    models.queue(
        "decide",
        step("ask", ask=[ask("parcel_holder", "What happened?") | {"holder_step": 1}]),
        step("wait"),
    )
    asyncio.run(coordinator.poll_rejections(MERCHANT))
    asyncio.run(
        coordinator.receive(person("synthetic:merchant"), "Details are right.", dedupe_key="m:1")
    )
    models.queue("decide", step("report"))
    models.queue(
        "write_report",
        {
            **REPORT,
            "differences": [
                {
                    "first": {"source": "record", "text": "The record says the branch shelf."},
                    "second": {"source": "branch_staff", "text": "Staff say the warehouse."},
                },
                {
                    "first": {"source": "parcel_holder", "holder_step": 1, "text": "Returned it."},
                    "second": {"source": "record", "text": "No return step."},
                },
            ],
        },
    )
    asyncio.run(
        coordinator.receive(
            person("synthetic:driver-7"), "I returned it to the branch.", dedupe_key="driver:1"
        )
    )
    text = _report_text(store)
    assert 'Person who held the parcel, asked "What happened?"' in text
    assert "Branch staff: Staff say the warehouse." in text
    assert "Person who held the parcel: Returned it." in text
    assert "Parcel holder" not in text


def test_a_driver_who_holds_the_parcel_now_is_labelled_driver(staff_case):
    company, store, policy = staff_case
    seed(company, DRIVER, "rejection")
    models, messaging = Models(), RecordingMessagingAdapter()
    coordinator = models.factory(store, messaging, company, policy, company.state.now)
    models.m["decide"].default = step("wait")
    models.queue("decide", step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait"))
    asyncio.run(coordinator.poll_rejections(MERCHANT))
    asyncio.run(
        coordinator.receive(person("synthetic:merchant"), "Details are right.", dedupe_key="m:1")
    )
    models.queue("decide", step("report"))
    models.queue("write_report", REPORT)
    asyncio.run(
        coordinator.receive(person("synthetic:driver-7"), "Nobody answered.", dedupe_key="d:1")
    )
    text = _report_text(store)
    assert 'Driver, asked "What happened?"' in text
    assert "Person who held the parcel" not in text


def test_report_writer_assumes_no_gender_and_accepts_a_staff_source():
    assert "never assume anyone's gender" in inv.PROMPT["write_report"]
    assert "never assume anyone's gender" in inv.prompts_for("delay")["write_report"]
    source = base.AccountSide.model_json_schema()["properties"]["source"]["enum"]
    assert "branch_staff" in source
