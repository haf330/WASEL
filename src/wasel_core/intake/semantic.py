"""Read-only semantic audit records, bound to the exact transient input."""

import hashlib
import json
from typing import Literal

from pydantic import Field

from wasel_core.intake.state import FIELDS, Evidence, Record

AUDIT_FIELDS = (*FIELDS, "intent", "address_quality", "review_decision")
# SV15: judgments the chat does not make when geography is deferred to later work.
DEFERRED_WITH_GEOGRAPHY = ("address_quality",)
# OC5 (owner, 2026-11-23; extends SV15): optional address detail the merchant simply did not
# give. With geography deferred, a finding that only notes its absence is kept, never held on.
OPTIONAL_ADDRESS_DETAIL = ("clarified_address", "map_link")


def holds(item, deferred) -> bool:
    """Does this finding hold the order? Not a deferred judgment, and not the bare absence
    of optional address detail when the address is checked later. A finding that quotes the
    merchant (a missed correction, two addresses) still holds."""
    if item.field in deferred:
        return False
    return not (
        deferred
        and item.field in OPTIONAL_ADDRESS_DETAIL
        and item.source == "absent"
        and not item.evidence
    )


class ReviewUnavailable(Exception):
    """Both bounded technical review routes failed; no semantic verdict exists."""


# Structured output may only name these (2026-11-16): an unknown name cannot be generated.
AuditFieldName = Literal[*AUDIT_FIELDS]


class AuditField(Record):
    # SV43: the explanation comes before the verdict in the answer the model writes, so the
    # verdict follows its own reasoning instead of preceding it (field order is the schema's).
    field: AuditFieldName
    source: Literal["merchant", "trusted_context", "tool", "absent"]
    evidence: list[Evidence] = Field(max_length=8)
    explanation: str = Field(min_length=1, max_length=500)
    verdict: Literal["supported", "contradicted", "uncertain"]


class AuditReport(Record):
    input_fingerprint: str
    fields: list[AuditField] = Field(min_length=1, max_length=40)
    omissions: list[AuditField] = Field(max_length=20)

    @property
    def findings(self):
        return [f for f in [*self.fields, *self.omissions] if f.verdict != "supported"]

    def check(self, request):
        if self.input_fingerprint != request["input_fingerprint"]:
            raise ValueError("Semantic review does not match the exact input")
        names = [f.field for f in self.fields]
        if len(names) != len(set(names)) or set(names) != set(AUDIT_FIELDS):
            raise ValueError("Semantic review must cover every field and conversation judgment")
        messages = {m["id"]: m["text"] for m in request["conversation"] if m["role"] == "merchant"}
        for item in [*self.fields, *self.omissions]:
            if item.field not in AUDIT_FIELDS:
                raise ValueError("Unknown semantic review field")
            if item.source == "merchant" and not item.evidence:
                raise ValueError("Merchant-supported finding needs source evidence")
            for ref in item.evidence:
                if ref.message_id not in messages or ref.excerpt not in messages[ref.message_id]:
                    raise ValueError("Semantic finding must quote the original merchant source")
        return self


def _changes(trace) -> list[dict]:
    """Each accepted revision as what changed, not a full state copy (owner, 2026-11-16).

    Every revision stays, with its tool result; only unchanged values are left out. The
    current full order is sent once as `candidate`.
    """
    before, out = {}, []
    for item in trace:
        state = item["result"].get("state", {})
        details, evidence = state.get("details", {}), state.get("evidence", {})
        changed = [
            {
                "field": name,
                "before": before.get(name),
                "after": details.get(name),
                "evidence": evidence.get(name),
            }
            for name in sorted(set(before) | set(details))
            if before.get(name) != details.get(name)
        ]
        out.append(
            {
                "revision": item["revision"],
                "intent": (item.get("proposal") or {}).get("intent"),
                "result": {k: v for k, v in item["result"].items() if k != "state"},
                "changes": changed,
                "issues": state.get("issues"),
                "complete": state.get("complete"),
                "cancelled": state.get("cancelled"),
            }
        )
        before = dict(details)
    return out


def audit_request(
    intake,
    proposal,
    review,
    semantic_history=(),
    *,
    address_assessment=None,
    outstanding=(),
    deferred=(),
):
    """The full conversation and current order, with derived history kept compact.

    Owner direction, 2026-11-16: never cut the merchant's words; send changes instead of
    repeated state copies, and only the latest review plus what it left unresolved.
    """
    state = intake.snapshot()
    history = list(semantic_history)
    payload = {
        "address_assessment": address_assessment,
        "conversation": intake.transcript,
        "candidate": {k: v for k, v in state.items() if k not in ("transcript", "trace")},
        "trusted_account": intake.account.model_dump(mode="json"),
        # SV44: the drafted reply is wording for the merchant, not an order judgment.
        "proposal": proposal.model_dump(mode="json", exclude={"draft_reply"}),
        "change_history": _changes(intake.trace),
        "prior_review": review.model_dump(mode="json") if review else None,
        "latest_semantic_review": history[-1] if history else None,
        "earlier_semantic_reviews": max(len(history) - 1, 0),
        "outstanding_findings": sorted(outstanding),
        "required_audit_fields": AUDIT_FIELDS,
    }
    if deferred:
        # Told to the reviewer; a finding on these is kept but does not hold the order.
        payload["checked_later_not_in_this_chat"] = sorted(deferred)
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return json.loads(encoded) | {"input_fingerprint": hashlib.sha256(encoded.encode()).hexdigest()}


def audit_schema(*, strict_objects=False):
    """Inline references into the portable structured-output schema subset."""
    schema = AuditReport.model_json_schema()
    definitions = schema.get("$defs", {})
    allowed = {"type", "properties", "items", "enum", "required", "description"}

    def convert(node):
        if not isinstance(node, dict):
            return [convert(item) for item in node] if isinstance(node, list) else node
        if "$ref" in node:
            return convert(definitions[node["$ref"].split("/")[-1]])
        result = {
            key: convert(value)
            for key, value in node.items()
            if key in allowed and key != "properties"
        }
        if "properties" in node:
            result["properties"] = {
                key: convert(value) for key, value in node["properties"].items()
            }
        if strict_objects and node.get("type") == "object":
            result["additionalProperties"] = False
        return result

    return convert(schema)
