"""CR15: recorded routing disclosure through the application order-turn reply seam.

Scripted model transport uses CR14's exact offending reply; real intake/review code runs.
This establishes a code boundary, not model-language quality.
"""

import json
from types import SimpleNamespace

import pytest
from test_semantic_intake import report
from test_single_order_intake import flow as intake_flow
from test_single_order_intake import proposed, ready, run

from wasel_runtime.intake_turn import run_turn

flow = intake_flow

DISCLOSURE = (
    "Your details have been saved. Geographic routing is unresolved in the available mapping. "
    "Please review the summary shown and confirm if it’s correct, "
    "or tell me what you’d like changed."
)


class RecordedReplyEndpoint:
    def __init__(self, language="en", reply_text=DISCLOSURE):
        self.language, self.reply_calls, self.reply_text = language, 0, reply_text

    def generate(self, messages, *, proposal, audit=False, **kwargs):
        if audit:
            request = json.loads(messages[-1]["content"])
            request = request.get("request", request)
            return {"content": report(request).model_dump_json()}, {}
        if proposal:
            return {
                "tool_calls": [
                    {
                        "id": "recorded-proposal",
                        "function": {
                            "name": "propose_order_changes",
                            "arguments": json.dumps(
                                {"changes": [], "response_language": self.language}
                            ),
                        },
                    }
                ]
            }, {}
        self.reply_calls += 1
        return {"content": self.reply_text}, {}


@pytest.mark.parametrize("language", ["en", "ar"])
def test_ready_summary_does_not_repeat_recorded_internal_routing_reply(flow, language):
    ready(flow)
    endpoint = RecordedReplyEndpoint(language)
    host = SimpleNamespace(
        intake_only=False,
        routing_runtime=None,
        endpoint=endpoint,
        conversation=lambda session: flow,
        view=lambda session: flow.snapshot(),
    )
    state = run_turn(host, flow.intake, "Those are all the details.")
    assert not state["last_error"]
    assert state["review"]["summary"]
    assert state["review"]["status"] == "awaiting_approval"
    assert "Geographic routing is unresolved" not in state["transcript"][-1]["text"]
    assert endpoint.reply_calls == 0
    assert state["transcript"][-1]["text"] == (
        "يرجى تأكيد الملخص أعلاه أو إخبارنا بما تريد تصحيحه."
        if language == "ar"
        else "Please confirm the summary above or tell us what to correct."
    )
    assert flow.review().checks.needs_operations_review
    assert state["review"]["confirmation"] is None


def host_for(flow, endpoint):
    return SimpleNamespace(
        intake_only=False,
        routing_runtime=None,
        endpoint=endpoint,
        conversation=lambda session: flow,
        view=lambda session: flow.snapshot(),
    )


def test_a_later_question_keeps_the_natural_reply_path(flow):
    ready(flow)
    summary = flow.review().summary
    flow.intake.transcript.append(
        {"id": "summary-" + str(summary.message_reference), "role": "agent", "text": summary.text}
    )
    answer = "The address you gave is shown in the summary. What would you like to correct?"
    endpoint = RecordedReplyEndpoint(reply_text=answer)
    state = run_turn(host_for(flow, endpoint), flow.intake, "Can I change the address?")
    assert not state["last_error"]
    assert endpoint.reply_calls == 1
    assert state["transcript"][-1]["text"] == answer
    assert state["review"]["confirmation"] is None


def test_insufficient_address_still_gets_a_natural_clarifying_question(flow):
    turn = flow.begin_turn("initial-address", "The delivery address is Beirut.")
    run(
        flow.apply(
            proposed(
                flow,
                changes=[("original_address", "Beirut", "addition")],
                intent="continue",
                quality="needs_detail",
            ),
            turn=turn,
        )
    )
    question = "Which part of Beirut, and what nearby landmark should the driver use?"
    endpoint = RecordedReplyEndpoint(reply_text=question)
    state = run_turn(host_for(flow, endpoint), flow.intake, "That is the address so far.")
    assert not state["last_error"]
    assert state["review"]["summary"] is None
    assert endpoint.reply_calls == 1
    assert state["transcript"][-1]["text"] == question
    assert state["address_quality"] == "needs_detail"
    assert flow.intake.address_challenged


@pytest.mark.parametrize("language", ["en", "ar"])
def test_address_review_notice_is_preserved_when_merchant_cannot_add_detail(flow, language):
    ready(flow)
    flow.intake.transcript.append(
        {"id": "address-question", "role": "agent", "text": "Can you give more location details?"}
    )
    flow.intake.address_challenged = True
    turn = flow.begin_turn("no-more-detail", "I cannot provide more location details.")
    run(flow.apply(proposed(flow, quality="no_more_detail"), turn=turn))
    endpoint = RecordedReplyEndpoint(language)
    state = run_turn(host_for(flow, endpoint), flow.intake, "Those are all the details.")
    assert not state["last_error"]
    assert state["review"]["status"] == "awaiting_approval"
    expected = (
        "العنوان ما زال غير مكتمل ويحتاج إلى مراجعة."
        if language == "ar"
        else ("The address is still incomplete and needs review.")
    )
    assert expected in state["transcript"][-1]["text"]
    assert endpoint.reply_calls == 0
    assert "Geographic routing" not in state["transcript"][-1]["text"]
