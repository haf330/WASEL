"""Read-only semantic audit records, bound to the exact transient input."""

import hashlib
import json
from typing import Literal

from pydantic import Field

from wasel_core.intake.state import FIELDS, Evidence, Record

AUDIT_FIELDS = (*FIELDS, "intent", "address_quality", "review_decision")


class ReviewUnavailable(Exception):
    """Both bounded technical review routes failed; no semantic verdict exists."""


class AuditField(Record):
    field: str
    verdict: Literal["supported", "contradicted", "uncertain"]
    source: Literal["merchant", "trusted_context", "tool", "absent"]
    evidence: list[Evidence] = Field(max_length=8)
    explanation: str = Field(min_length=1, max_length=500)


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


def audit_request(intake, proposal, review, semantic_history=(), *, address_assessment=None):
    """Copy full sources/results; derived model claims are not source truth."""
    state = intake.snapshot()
    payload = {
        "address_assessment": address_assessment,
        "conversation": intake.transcript,
        "candidate": {k: v for k, v in state.items() if k not in ("transcript", "trace")},
        "trusted_account": intake.account.model_dump(mode="json"),
        "proposal": proposal.model_dump(mode="json"),
        "tool_history": [
            {
                "revision": item["revision"],
                "proposal": item["proposal"],
                "result": {key: value for key, value in item["result"].items() if key != "state"},
                "state": {
                    key: value
                    for key, value in item["result"]["state"].items()
                    if key
                    in (
                        "details",
                        "evidence",
                        "issues",
                        "missing",
                        "complete",
                        "cancelled",
                        "address_quality",
                        "address_review",
                        "address_challenged",
                    )
                },
            }
            for item in intake.trace
        ],
        "prior_review": review.model_dump(mode="json") if review else None,
        "semantic_history": semantic_history,
        "required_audit_fields": AUDIT_FIELDS,
    }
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
