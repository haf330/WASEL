import asyncio
import json
from datetime import UTC, datetime

from wasel_core.coordination.routing import ReplyRouter, RoutingDecision, validate_decision
from wasel_core.domain.coordination import CaseTrigger, CoordinationCase
from wasel_core.geography.execution import DependencyFailure

NOW = datetime(2026, 11, 2, 12, tzinfo=UTC)


def case(number, trigger=CaseTrigger.REJECTED_CANCELLATION):
    return CoordinationCase(
        merchant_id="synthetic-merchant",
        company_order_number=number,
        trigger=trigger,
        trigger_reference=f"synthetic:{number}:{trigger}",
        opened_at=NOW,
    )


def choice(case_, words, source="current"):
    return {
        "case_id": str(case_.case_id),
        "order_number": case_.company_order_number,
        "exact_words": words,
        "source": source,
    }


def decide(*spans):
    return RoutingDecision.model_validate({"unclear": False, "spans": spans})


def test_separate_clauses_are_isolated_and_omission_is_held():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    text = "SIM-A-1001 is ready; SIM-B-1002 should wait"
    routed = validate_decision(
        decide(choice(first, "SIM-A-1001 is ready"), choice(second, "SIM-B-1002 should wait")),
        text,
        (first, second),
    )
    assert [item.exact_words for item in routed] == [
        "SIM-A-1001 is ready",
        "SIM-B-1002 should wait",
    ]
    assert (
        validate_decision(decide(choice(first, "SIM-A-1001 is ready")), text, (first, second))
        is None
    )
    assert (
        validate_decision(
            decide(choice(first, text), choice(second, "SIM-B-1002 should wait")),
            text,
            (first, second),
        )
        is None
    )


def test_explicit_shared_words_can_serve_both_orders():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    text = "Orders SIM-A-1001 and SIM-B-1002 are both ready"
    routed = validate_decision(
        decide(choice(first, text), choice(second, text)), text, (first, second)
    )
    assert len(routed) == 2
    assert (
        validate_decision(
            decide(choice(first, "both ready"), choice(second, "both ready")),
            "both ready",
            (first, second),
        )
        is None
    )


def test_same_order_needs_a_unique_issue_in_exact_words():
    cancel = case("SIM-A-1001")
    delay = case("SIM-A-1001", CaseTrigger.DELAY)
    assert (
        validate_decision(
            decide(choice(cancel, "SIM-A-1001 is fine")),
            "SIM-A-1001 is fine",
            (cancel, delay),
        )
        is None
    )
    chosen = validate_decision(
        decide(choice(delay, "SIM-A-1001 delay is over")),
        "SIM-A-1001 delay is over",
        (cancel, delay),
    )
    assert [item.case.case_id for item in chosen] == [delay.case_id]
    assert (
        validate_decision(
            decide(choice(cancel, "SIM-A-1001 cancel and delay")),
            "SIM-A-1001 cancel and delay",
            (cancel, delay),
        )
        is None
    )


def test_same_number_across_merchants_does_not_select_a_case():
    first = case("SIM-A-1001")
    second = case("SIM-A-1001").model_copy(update={"merchant_id": "another-merchant"})
    assert (
        validate_decision(
            decide(choice(first, "SIM-A-1001 cancel")),
            "SIM-A-1001 cancel",
            (first, second),
        )
        is None
    )


def test_a_reply_naming_no_order_can_go_to_one_case_only():
    """M117: a current reply may be placed from its case's conversation, never split."""
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    text = "I went at noon and nobody opened"
    chosen = validate_decision(decide(choice(first, text)), text, (first, second))
    assert [item.case.case_id for item in chosen] == [first.case_id]
    assert (
        validate_decision(
            decide(choice(first, "I went at noon"), choice(second, "nobody opened")),
            text,
            (first, second),
        )
        is None
    )


def test_a_reply_naming_one_order_cannot_go_to_another():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    text = "SIM-B-1002 is ready"
    assert validate_decision(decide(choice(first, text)), text, (first, second)) is None


def test_held_reply_needs_a_new_explicit_order_and_issue_if_needed():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    held = "it is ready"
    chosen = validate_decision(
        decide(choice(first, held, "held")),
        "Order SIM-A-1001",
        (first, second),
        held,
    )
    assert [item.case.case_id for item in chosen] == [first.case_id]
    assert (
        validate_decision(decide(choice(first, held, "held")), "yes", (first, second), held) is None
    )
    delay = case("SIM-A-1001", CaseTrigger.DELAY)
    assert (
        validate_decision(
            decide(choice(first, held, "held")),
            "Order SIM-A-1001",
            (first, delay),
            held,
        )
        is None
    )
    assert (
        validate_decision(
            decide(choice(first, "SIM-B-1002 is ready", "held")),
            "Order SIM-A-1001",
            (first, second),
            "SIM-B-1002 is ready",
        )
        is None
    )


class Script:
    def __init__(self, answer):
        self.answer = answer
        self.calls = 0

    async def complete(self, messages, context):
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return json.dumps(self.answer)


def test_one_model_call_and_failed_result_is_held():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    text = "SIM-A-1001 is ready; SIM-B-1002 should wait"
    model = Script({"unclear": False, "spans": [choice(first, "invented")]})
    assert asyncio.run(ReplyRouter(model).route(text, (first, second))) is None
    assert model.calls == 1
    outage = Script(DependencyFailure("provider_outage"))
    assert asyncio.run(ReplyRouter(outage).route(text, (first, second))) is None
    assert outage.calls == 1


def test_the_router_sees_each_cases_own_conversation():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    script = Script({"unclear": True, "spans": []})
    router = ReplyRouter(script)
    seen = []
    original = script.complete

    async def capture(messages, context):
        seen.append(messages)
        return await original(messages, context)

    script.complete = capture
    conversation = {first.case_id: [{"we_said": "Order SIM-A-1001: what happened?"}]}
    asyncio.run(router.route("I went at noon", (first, second), conversations=conversation))
    task = json.loads(seen[0][1]["content"])
    by_id = {c["case_id"]: c for c in task["eligible_cases"]}
    assert by_id[str(first.case_id)]["conversation_with_this_person"] == [
        {"we_said": "Order SIM-A-1001: what happened?"}
    ]
    assert by_id[str(second.case_id)]["conversation_with_this_person"] == []
