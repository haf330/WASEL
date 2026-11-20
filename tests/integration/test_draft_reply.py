"""SV44 (step 3, option A): the reading's drafted reply is sent only on a plain turn, when the
code saved exactly what the reading proposed; otherwise the reply gets its own call, as
before. Scripted model transport; real intake and order-turn code. No model calls."""

import json
from types import SimpleNamespace

from test_single_order_intake import flow as intake_flow

from wasel_core.intake.semantic import audit_request
from wasel_core.intake.state import Proposal
from wasel_runtime.intake_turn import run_turn

flow = intake_flow
DRAFT = "Thanks, I have the customer's name. Please send her phone number and the address."
WRITTEN = "Thanks. What is the customer's phone number and address?"


class Scripted:
    """Proposes the given changes, citing the current message, with an optional draft."""

    def __init__(self, changes, draft=DRAFT):
        self.changes, self.draft, self.calls = changes, draft, []

    def generate(self, messages, *, proposal, audit=False, **kwargs):
        self.calls.append("review" if audit else "proposal" if proposal else "reply")
        if not proposal:
            return {"content": WRITTEN}, {}
        # The conversation is the first user message; later ones are tool feedback.
        talk = talk_messages(json.loads(messages[1]["content"]))
        latest = [m for m in talk if m["role"] == "merchant"][-1]
        answer = {
            "changes": [
                {
                    "field": field,
                    "value": value,
                    "kind": "addition",
                    "evidence": [{"message_id": latest["id"], "excerpt": excerpt}],
                }
                for field, value, excerpt in self.changes
            ],
            "response_language": "en",
            "draft_reply": self.draft,
        }
        call = {"id": "p", "function": {"name": "propose_order_changes"}}
        call["function"]["arguments"] = json.dumps(answer)
        return {"tool_calls": [call]}, {}


def talk_messages(payload):
    from test_service import expand

    if "request" in payload:
        payload = expand(payload["request"], payload["shared_values"], payload["reference_key"])
    return payload["conversation"]


def host(flow, endpoint):
    return SimpleNamespace(
        intake_only=True,
        routing_runtime=None,
        endpoint=endpoint,
        conversation=lambda session: flow,
        view=lambda session: flow.snapshot(),
    )


def last_reply(state):
    return state["transcript"][-1]["text"]


def test_a_plain_turn_sends_the_draft_without_a_second_call(flow):
    endpoint = Scripted([("customer_name", "Rana Khoury", "Rana Khoury")])
    state = run_turn(host(flow, endpoint), flow.intake, "The customer is Rana Khoury")
    assert not state["last_error"] and state["details"]["customer_name"] == "Rana Khoury"
    assert endpoint.calls == ["proposal"] and last_reply(state) == DRAFT
    assert flow.intake.trace[-1]["reply_from_draft"]


def test_without_a_draft_the_reply_gets_its_own_call(flow):
    endpoint = Scripted([("customer_name", "Rana Khoury", "Rana Khoury")], draft=" ")
    state = run_turn(host(flow, endpoint), flow.intake, "The customer is Rana Khoury")
    assert endpoint.calls == ["proposal", "reply"] and last_reply(state) == WRITTEN


def test_a_refused_change_gets_a_reply_written_from_the_result(flow):
    endpoint = Scripted(
        [("customer_name", "Rana Khoury", "Rana Khoury"), ("parcel_count", "0", "0")]
    )
    state = run_turn(host(flow, endpoint), flow.intake, "The customer is Rana Khoury, 0 parcels")
    assert "parcel_count" not in state["details"]
    assert endpoint.calls[-1] == "reply" and last_reply(state) == WRITTEN
    # SV45: why the reading was refused is kept with the turn.
    (reason,) = flow.intake.trace[-1]["refused_readings"]
    assert any(item["field"] == "parcel_count" for item in reason)


def test_the_review_never_sees_the_drafted_reply(flow):
    proposal = Proposal(changes=[], draft_reply=DRAFT)
    request = audit_request(flow.intake, proposal, None, [])
    assert "draft_reply" not in request["proposal"] and DRAFT not in json.dumps(request)


class Listing(Scripted):
    """Also lists fields in unresolved_fields, as the live model does for missing ones."""

    def __init__(self, changes, unresolved):
        super().__init__(changes)
        self.unresolved = unresolved

    def generate(self, messages, *, proposal, audit=False, **kwargs):
        message, usage = super().generate(messages, proposal=proposal, audit=audit, **kwargs)
        if proposal and not audit:
            arguments = json.loads(message["tool_calls"][0]["function"]["arguments"])
            arguments["unresolved_fields"] = self.unresolved
            message["tool_calls"][0]["function"]["arguments"] = json.dumps(arguments)
        return message, usage


def test_listing_only_missing_fields_still_sends_the_draft(flow):
    """SV49: the live model lists what is still missing; that is not a conflict."""
    endpoint = Listing([("customer_name", "Rana Khoury", "Rana Khoury")], ["customer_phone"])
    state = run_turn(host(flow, endpoint), flow.intake, "The customer is Rana Khoury")
    assert endpoint.calls == ["proposal"] and last_reply(state) == DRAFT


def test_listing_a_saved_field_gets_a_reply_written_from_the_result(flow):
    endpoint = Listing([("customer_name", "Rana Khoury", "Rana Khoury")], ["customer_name"])
    state = run_turn(host(flow, endpoint), flow.intake, "The customer is Rana Khoury")
    assert endpoint.calls[-1] == "reply" and last_reply(state) == WRITTEN


def test_the_order_chat_asks_for_the_collection_only_form(flow):
    """The host's `intake_only` reaches the model call, so the model gets the trimmed form."""
    seen = []

    class Recording(Scripted):
        def generate(self, messages, *, proposal, audit=False, **kwargs):
            seen.append((proposal, kwargs.get("intake_only", False)))
            return super().generate(messages, proposal=proposal, audit=audit, **kwargs)

    endpoint = Recording([("customer_name", "Rana Khoury", "Rana Khoury")])
    run_turn(host(flow, endpoint), flow.intake, "The customer is Rana Khoury")
    assert seen and all(intake_only for _, intake_only in seen)
