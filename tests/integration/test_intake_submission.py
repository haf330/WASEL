"""Connected invented messages and real SQLite/simulator; no NLP or delivery claim."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from test_order_reconciliation import identity
from test_order_submission import orders
from test_semantic_intake import report as audit_report
from test_single_order_intake import Geography, apply, approve, proposed, ready, run
from test_single_order_intake import flow as intake_flow

from wasel_core.checking import OrderChecker, OrderReviewer, ReviewRefused
from wasel_core.domain.messaging import MessageSendResult
from wasel_core.domain.records import utc_now
from wasel_core.intake.replies import submission_reply
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.errors import MemoryUnavailable
from wasel_core.memory.order_history import SQLiteOrderHistory
from wasel_core.memory.order_reviews import SQLiteOrderReviews
from wasel_core.memory.reconciliations import SQLiteReconciliations
from wasel_core.memory.submissions import SQLiteSubmissions
from wasel_core.reconciliation import OrderReconciler
from wasel_core.submission import OrderSubmitter
from wasel_runtime.simulator.submission import PreparedSimulatorCreation

flow = intake_flow


@pytest.fixture
def connected(flow, database, company):
    async def audit(request):
        return audit_report(request)

    flow.semantic_reviewer = audit
    flow.checker = OrderChecker(Geography(), company)
    flow.reviewer = OrderReviewer(SQLiteOrderReviews(database), flow.messaging)
    flow.history_store = SQLiteOrderHistory(database)
    flow.submitter = OrderSubmitter(SQLiteSubmissions(database), PreparedSimulatorCreation(company))
    flow.submitter.creation.execute_prepared = AsyncMock(
        wraps=flow.submitter.creation.execute_prepared
    )
    return flow


@pytest.mark.parametrize("language", ["en", "ar"])
def test_messages_grounding_checks_confirmation_submission_and_official_reply(
    connected, database, company, language
):
    flow = connected
    summary = ready(flow)
    assert summary.confirmation is None and not orders(company)
    assert len(flow.messaging.messages) == 1
    reference = str(summary.summary.message_reference)
    turn = flow.begin_turn("approval", "Yes, these details are correct")
    proposal = proposed(flow, decision="approve", reference=reference)
    proposal.response_language = language
    result = run(flow.apply(proposal, turn=turn))
    outcome = flow.submission_outcome
    assert outcome.status == "accepted" and outcome.persistence == "confirmed"
    number = orders(company)[0]["number"]
    assert outcome.result.company_order_number == number
    message = flow.messaging.messages[-1]
    assert message.text == submission_reply(outcome, language=language)
    assert number in message.text
    assert message.recipient == flow.recipient and message.conversation_id == flow.conversation_id
    assert len(flow.messaging.messages) == 2
    assert result["state"]["review"]["submission_status"] == "accepted"
    reopened = SQLiteDatabase(database.path, dataset="synthetic")
    assert SQLiteOrderReviews(reopened).load(flow.key).confirmation_usable
    repeated = run(
        OrderSubmitter(SQLiteSubmissions(reopened), flow.submitter.creation).submit(flow.key)
    )
    assert repeated == outcome
    run(flow.report(repeated, language=language))
    assert len(flow.messaging.messages) == 2
    assert flow.submitter.creation.execute_prepared.await_count == 1
    with pytest.raises(ReviewRefused, match="submission_started"):
        flow.begin_turn("late-edit", "Change the price")


@pytest.mark.parametrize("hold", ["stale_reference", "semantic", "correction", "incomplete"])
def test_held_confirmation_never_submits(connected, company, hold):
    flow = connected
    ready(flow)
    reference = str(flow.review().summary.message_reference)
    if hold == "semantic":

        async def contradicted(request):
            return audit_report(request, "fragile")

        flow.semantic_reviewer = contradicted
    if hold == "correction":
        apply(flow, text="Please correct that", decision="correction")
    if hold == "incomplete":
        apply(flow, text="There is more", intent="continue")
    apply(
        flow,
        decision="approve",
        reference=(str(uuid4()) if hold == "stale_reference" else reference),
    )
    assert flow.submission_outcome is None and not flow.submission_started
    assert not orders(company)
    assert flow.submitter.creation.execute_prepared.await_count == 0


@pytest.mark.parametrize(
    "scenario,status",
    [("rejected", "rejected"), ("definite_failure", "failed"), ("lost_reply", "unknown")],
)
@pytest.mark.parametrize("language", ["en", "ar"])
def test_nonacceptance_replies_do_not_invent_numbers_or_resend(
    connected, company, scenario, status, language
):
    flow = connected
    flow.submitter.creation.company = company.for_scenario(scenario)
    ready(flow)
    approve(flow)
    outcome = flow.submission_outcome
    assert outcome.status == status and outcome.result.company_order_number is None
    text = submission_reply(outcome, language=language)
    if status == "rejected":
        assert outcome.result.submission.reason in text
        assert all(issue.message in text for issue in outcome.result.issues)
    if status == "failed":
        assert ("without creating" if language == "en" else "لم يتم إنشاء") in text
    assert "Order number:" not in text and "رقم الطلب:" not in text
    count = len(flow.messaging.messages)
    run(flow.report(outcome))
    assert len(flow.messaging.messages) == count
    assert flow.submitter.creation.execute_prepared.await_count == 1


@pytest.mark.parametrize("send_status", ["failed", "unknown", "exception", "mismatched"])
def test_reply_failure_never_invalidates_confirmation_or_repeats_creation(
    connected, company, send_status
):
    flow = connected
    ready(flow)

    async def send(message):
        flow.messaging.messages.append(message)
        if send_status == "exception":
            raise OSError("Scripted lost send acknowledgement")
        return MessageSendResult(
            message_reference=uuid4() if send_status == "mismatched" else message.message_reference,
            input_fingerprint=message.fingerprint(),
            status="unknown" if send_status == "mismatched" else send_status,
            reason="Scripted outcome send failure",
            recorded_at=utc_now(),
        )

    flow.messaging.send_text = send
    if send_status in ("exception", "mismatched"):
        with pytest.raises((OSError, ValueError)):
            approve(flow)
    else:
        approve(flow)
    assert flow.review().confirmation_usable
    assert flow.submission_outcome.status == "accepted"
    assert len(orders(company)) == 1
    assert len(flow.messaging.messages) == 2
    run(flow.report(flow.submission_outcome))
    assert len(flow.messaging.messages) == 2
    assert flow.submitter.creation.execute_prepared.await_count == 1


def test_observed_acceptance_preserves_number_and_reports_unconfirmed_storage(
    connected, monkeypatch
):
    flow = connected

    def unavailable(*args):
        raise MemoryUnavailable("scripted storage outage")

    monkeypatch.setattr(flow.submitter.store, "finish", unavailable)
    ready(flow)
    approve(flow)
    outcome = flow.submission_outcome
    assert outcome.status == "accepted" and outcome.persistence == "unconfirmed"
    for language in ("en", "ar"):
        text = submission_reply(outcome, language=language)
        assert outcome.result.company_order_number in text
        assert ("unconfirmed" if language == "en" else "لم يتم تأكيد") in text


@pytest.mark.parametrize("language", ["en", "ar"])
def test_reconciliation_found_report_uses_official_number_without_resubmission(
    connected, database, company, language
):
    flow = connected
    flow.submitter.creation.company = company.for_scenario("lost_reply")
    ready(flow)
    approve(flow)
    outcome = run(
        OrderReconciler(SQLiteReconciliations(database), company, company).reconcile(
            flow.key, identity()
        )
    )
    assert outcome.status == "found"
    run(flow.report(outcome, language=language))
    assert orders(company)[0]["number"] in flow.messaging.messages[-1].text
    assert len(flow.messaging.messages) == 3
    assert flow.submitter.creation.execute_prepared.await_count == 1
    run(flow.report(outcome, language=language))
    assert len(flow.messaging.messages) == 3


def test_report_refuses_other_order_outcome(connected):
    flow = connected
    ready(flow)
    approve(flow)
    flow.key = flow.key.model_copy(update={"draft_id": uuid4()})
    with pytest.raises(ReviewRefused, match="outcome_review_mismatch"):
        run(flow.report(flow.submission_outcome))
    assert len(flow.messaging.messages) == 2


@pytest.mark.parametrize(
    "scenario,status",
    [
        ("delayed_visibility", "inconclusive"),
        ("unavailable", "temporarily_unavailable"),
        ("invalid_data", "invalid_company_data"),
        ("denied", "access_denied"),
        ("not_created", "not_created"),
    ],
)
def test_reconciliation_other_results_are_honest_and_never_resubmit(
    connected, database, company, scenario, status
):
    flow = connected
    flow.submitter.creation.company = company.for_scenario(
        "definite_failure"
        if scenario == "not_created"
        else "delayed_visibility"
        if scenario == "delayed_visibility"
        else "lost_reply"
    )
    if scenario == "not_created":
        execute = flow.submitter.creation.execute_prepared

        async def lost_report(journal):
            await execute(journal)
            return None

        flow.submitter.creation.execute_prepared = lost_report
    ready(flow)
    approve(flow)
    assert flow.submission_outcome.status == "unknown"
    if scenario == "denied":
        company.accounts.set_permissions("fixture-merchant-actor", (), False)
    lookup = (
        company.for_scenario(scenario) if scenario in ("unavailable", "invalid_data") else company
    )
    outcome = run(
        OrderReconciler(SQLiteReconciliations(database), company, lookup).reconcile(
            flow.key, identity()
        )
    )
    assert outcome.status == status
    count = len(orders(company))
    for language in ("en", "ar"):
        text = submission_reply(outcome, language=language)
        assert "Order number:" not in text and "رقم الطلب:" not in text
        if scenario == "not_created":
            assert outcome.result.reason in text
            assert ("not created" if language == "en" else "لم يُنشأ") in text
    run(flow.report(outcome))
    assert len(orders(company)) == count
    assert SQLiteSubmissions(database).load(flow.key).result.submission.status == "unknown"


def test_unfinished_submission_reply_after_interruption_never_dispatches_again(connected, database):
    from wasel_core.domain.submission import SubmissionOutcome

    flow = connected
    flow.submitter.creation.execute_prepared.side_effect = RuntimeError("Scripted interruption")
    ready(flow)
    with pytest.raises(RuntimeError, match="Scripted interruption"):
        approve(flow)
    outcome = SubmissionOutcome(execution=SQLiteSubmissions(database).load(flow.key))
    assert outcome.status == "unfinished"
    for language in ("en", "ar"):
        assert ("verified" if language == "en" else "التحقق") in submission_reply(
            outcome, language=language
        )
    run(flow.report(outcome))
    assert flow.submitter.creation.execute_prepared.await_count == 1
    assert flow.review().confirmation_usable
    with pytest.raises(ReviewRefused, match="submission_started"):
        flow.begin_turn("another", "try again")


def test_found_number_survives_local_case_conflict_and_unconfirmed_persistence(
    connected, database, company
):
    from wasel_core.domain.case_storage import OrderCaseKey, OrderCaseReplacement
    from wasel_core.domain.reconciliation import ReconciliationOutcome
    from wasel_core.memory.cases import SQLiteCaseStorage

    flow = connected
    flow.submitter.creation.company = company.for_scenario("lost_reply")
    ready(flow)
    approve(flow)

    async def lookup(request):
        storage = SQLiteCaseStorage(database)
        stored = (await storage.load_case(OrderCaseKey(**flow.key.model_dump()))).stored
        replacement = stored.case.model_validate(
            stored.case.model_dump() | {"updated_at": utc_now()}
        )
        await storage.replace_case(
            OrderCaseReplacement(case=replacement, expected_revision=stored.revision)
        )
        return await company.lookup_order(request)

    probe = AsyncMock()
    probe.lookup_order = lookup
    outcome = run(
        OrderReconciler(SQLiteReconciliations(database), company, probe).reconcile(
            flow.key, identity()
        )
    )
    assert outcome.status == "found" and outcome.case_application == "revision_conflict"
    for language in ("en", "ar"):
        text = submission_reply(outcome, language=language)
        assert outcome.company_order_number in text
        assert ("could not be updated" if language == "en" else "لم يتم تحديث") in text
        uncertain = ReconciliationOutcome(
            execution=outcome.execution, persistence="unconfirmed", warning="Scripted commit loss"
        )
        text = submission_reply(uncertain, language=language)
        assert outcome.company_order_number in text
        assert ("unconfirmed" if language == "en" else "لم يتم تأكيد") in text
