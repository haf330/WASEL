"""Decode source-evidenced order proposals."""

import json

from wasel_core.intake.state import TOOL, Proposal


def decode_proposal(raw, *, on_repeated=None):
    """Dispatch one proposal only after every complete JSON copy validates and agrees."""
    if not isinstance(raw, str):
        raise ValueError("Model proposal arguments must be JSON text")
    decoder = json.JSONDecoder()
    remaining, proposal, copies = raw.strip(), None, 0
    while remaining:
        value, end = decoder.raw_decode(remaining)
        if not isinstance(value, dict) or set(value) - set(
            TOOL["function"]["parameters"]["properties"]
        ):
            raise ValueError("Undeclared model proposal fields; no action applied")
        candidate = Proposal.model_validate(value)
        if candidate.intent == "continue" and not candidate.intent_evidence:
            # SV46 (owner, 2026-11-17): an unquoted "still in progress" finishes, cancels and
            # reopens nothing, so it is read as no change instead of refusing the reading.
            candidate = candidate.model_copy(update={"intent": "no_change"})
        for action, evidence, inactive in (
            ("intent", "intent_evidence", "no_change"),
            ("address_quality", "address_evidence", "unknown"),
            ("review_decision", "review_evidence", "none"),
            ("place_reference", "place_evidence", ""),
        ):
            if getattr(candidate, action) != inactive and not getattr(candidate, evidence):
                raise ValueError(
                    f"{evidence} requires exact merchant quotes when {action} changes; "
                    f"otherwise omit {action} and preserve its current state"
                )
        if proposal is not None and candidate != proposal:
            raise ValueError("Conflicting model proposal objects; no action applied")
        proposal, copies = candidate, copies + 1
        remaining = remaining[end:].lstrip()
    if proposal is None:
        raise ValueError("No model proposal object returned")
    if copies > 1 and on_repeated:
        on_repeated(copies)
    return proposal
