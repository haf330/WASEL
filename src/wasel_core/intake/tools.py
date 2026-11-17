"""Read-only geographic tool arguments; the model owns conversational interpretation."""

import json
from copy import deepcopy

from pydantic import Field, model_validator

from wasel_core.domain.geographic_evidence import GeoEvidenceRequest
from wasel_core.intake.state import TOOL, Evidence, Proposal, Record


class AddressLookup(Record):
    query: str = Field(default="", max_length=1000)
    map_link: str = ""
    evidence: list[Evidence] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def one_input(self):
        if bool(self.query.strip()) == bool(self.map_link):
            raise ValueError("Supply a geographic query or a known map link")
        return self

    def request(self, intake, *, result_limit):
        intake.check_evidence(self.evidence)
        known_links = {str(p.map_link) for p in intake.presented_places.values() if p.map_link}
        if intake.details.get("map_link"):
            known_links.add(str(intake.details["map_link"]))
        if (
            self.map_link
            and self.map_link not in known_links
            and not any(self.map_link in e.excerpt for e in self.evidence)
        ):
            raise ValueError("Lookup link must come from merchant evidence or presented geography")
        return GeoEvidenceRequest(
            query=self.query or None,
            map_link=self.map_link or None,
            country_context=intake.account.defaults.delivery_country,
            result_limit=result_limit,
        )


LOOKUP_TOOL = {
    "type": "function",
    "function": {
        "name": "lookup_address",
        "description": (
            "Read geographic evidence to understand an address or answer a place question. "
            "No order mutation, destination selection, completion or approval. "
            "Search only necessary place/address text; cite relevant merchant excerpts."
        ),
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Necessary address/place query, or empty for a map link.",
                },
                "map_link": {
                    "type": "string",
                    "description": "Known merchant/presented map URL, or empty for a query.",
                },
                "evidence": deepcopy(
                    TOOL["function"]["parameters"]["properties"]["address_evidence"]
                ),
            },
            "required": ["query", "map_link", "evidence"],
        },
    },
}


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
