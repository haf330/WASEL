"""Read-only geographic arguments are source-bound and cannot mutate order state."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from wasel_core.domain.accounts import AccountContext
from wasel_core.intake.state import Intake
from wasel_core.intake.tools import AddressLookup


@pytest.fixture
def intake():
    raw = json.loads(Path("examples/order-checking/request.json").read_text())
    value = Intake(AccountContext.model_validate(raw["account_context"]))
    value.transcript.append({"id": "m1", "role": "merchant", "text": "Where is Fixture Tower?"})
    return value


def test_lookup_derives_country_and_preserves_partial_state(intake):
    lookup = AddressLookup(
        query="Fixture Tower", evidence=[{"message_id": "m1", "excerpt": "Fixture Tower"}]
    )
    request = lookup.request(intake, result_limit=3)
    assert request.country_context == intake.account.defaults.delivery_country
    assert request.query == "Fixture Tower" and not intake.details


def test_lookup_requires_real_source_before_dispatch(intake):
    lookup = AddressLookup(
        query="Fixture Tower", evidence=[{"message_id": "invented", "excerpt": "Fixture Tower"}]
    )
    with pytest.raises(ValueError):
        lookup.request(intake, result_limit=3)


def test_lookup_cannot_invent_a_map_link(intake):
    lookup = AddressLookup(
        map_link="https://maps.google.com/?cid=999",
        evidence=[{"message_id": "m1", "excerpt": "Fixture Tower"}],
    )
    with pytest.raises(ValueError, match="merchant evidence or presented geography"):
        lookup.request(intake, result_limit=3)


@pytest.mark.parametrize(
    "extra", [{"route_id": "invented"}, {"country_context": "FR"}, {"complete": True}]
)
def test_lookup_cannot_edit_country_order_or_routing(extra):
    with pytest.raises(ValidationError):
        AddressLookup.model_validate(
            {
                "query": "Fixture Tower",
                "evidence": [{"message_id": "m1", "excerpt": "Fixture Tower"}],
                **extra,
            }
        )


def proposal_body():
    return {
        "changes": [],
        "issues": [],
        "resolutions": [],
        "unresolved_fields": [],
        "intent": "no_change",
        "intent_evidence": [],
        "address_quality": "unknown",
        "address_evidence": [],
    }


def test_identical_repeated_proposals_validate_all_copies_before_one_action():
    from wasel_core.intake.tools import decode_proposal

    raw = json.dumps(proposal_body())
    counts = []
    value = decode_proposal(raw + "\n\n" + raw, on_repeated=counts.append)
    assert value.intent == "no_change" and not value.changes
    assert counts == [2]


def test_conflicting_proposals_and_untyped_numeric_values_are_not_normalized():
    from wasel_core.intake.tools import decode_proposal

    raw = json.dumps(proposal_body())
    conflict = json.dumps(proposal_body() | {"intent": "cancel"})
    with pytest.raises(ValueError):
        decode_proposal(raw + conflict)
    numeric = proposal_body() | {
        "changes": [
            {
                "field": "order_price",
                "value": 2.0,
                "kind": "addition",
                "evidence": [{"message_id": "m1", "excerpt": "2.0"}],
            }
        ]
    }
    with pytest.raises(ValidationError):
        decode_proposal(json.dumps(numeric))


@pytest.mark.parametrize("value", [None, []])
def test_proposal_decoder_rejects_non_text_without_dispatch(value):
    from wasel_core.intake.tools import decode_proposal

    with pytest.raises(ValueError, match="JSON text"):
        decode_proposal(value)


def test_minimal_proposal_preserves_state_and_legacy_dialogue_is_not_an_active_action():
    from wasel_core.intake.tools import decode_proposal

    value = decode_proposal('{"changes": []}')
    assert value.intent == "no_change" and value.address_quality == "unknown"
    with pytest.raises(ValueError, match="Undeclared"):
        decode_proposal('{"changes": [], "address_statements": []}')


@pytest.mark.parametrize(
    ("action", "value", "evidence"),
    [
        ("intent", "finished", "intent_evidence"),
        ("intent", "cancel", "intent_evidence"),
        ("address_quality", "needs_detail", "address_evidence"),
        ("review_decision", "approve", "review_evidence"),
        ("place_reference", "source-place", "place_evidence"),
    ],
)
def test_missing_conditional_evidence_identifies_the_action_before_dispatch(
    action, value, evidence
):
    from wasel_core.intake.tools import decode_proposal

    with pytest.raises(ValueError, match=evidence):
        decode_proposal(json.dumps({"changes": [], action: value}))


def test_an_unquoted_still_in_progress_is_read_as_no_change():
    """SV46: it changes nothing, so it is not a reason to refuse the reading."""
    from wasel_core.intake.tools import decode_proposal

    value = decode_proposal(json.dumps({"changes": [], "intent": "continue"}))
    assert value.intent == "no_change"
