"""Order proposal validation and normalization."""

import json

import pytest
from pydantic import ValidationError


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
