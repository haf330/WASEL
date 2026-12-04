"""Transient single-order intake with evidenced proposals and code-owned validation."""

from __future__ import annotations

import json
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Literal
from uuid import uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    TypeAdapter,
    ValidationError,
)

from wasel_core.domain.accounts import AccountContext
from wasel_core.domain.address_assessment import AddressAssessmentRequest
from wasel_core.domain.geographic_evidence import GeoEvidenceFinding
from wasel_core.domain.geographic_resolution import CompanyGeoSnapshot
from wasel_core.domain.models import CanonicalOrderDraft
from wasel_core.domain.order_checking import OrderCheckRequest
from wasel_core.intake.grounding import (
    PARCEL_QUESTIONS,
    address_text,
    check_price_context,
    cited_currency,
    grounded_value,
    normalize_currency_price,
    price_correction,
)

FIELDS = tuple(
    n
    for n in CanonicalOrderDraft.model_fields
    if n
    not in {
        "draft_id",
        "merchant_id",
        "created_by",
        "entry_mode",
        "source_channel",
        "source_references",
        "created_at",
        "updated_at",
    }
)
REQUIRED = ("customer_name", "customer_phone", "original_address", "order_price")


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Evidence(Record):
    message_id: str
    excerpt: str = Field(min_length=1)


class Change(Record):
    field: str
    value: StrictStr | StrictInt | StrictBool | None
    kind: Literal["addition", "correction"]
    evidence: list[Evidence] = Field(min_length=1, max_length=8)


class Issue(Record):
    field: str
    explanation: str = Field(min_length=1, max_length=500)
    evidence: list[Evidence] = Field(min_length=1, max_length=8)


class Proposal(Record):
    changes: list[Change] = Field(max_length=25)
    issues: list[Issue] = Field(default_factory=list, max_length=20)
    unresolved_fields: list[str] = Field(default_factory=list, max_length=20)
    resolutions: list[Issue] = Field(default_factory=list, max_length=20)
    intent: Literal["continue", "finished", "cancel", "cancel_order", "unclear", "no_change"] = (
        Field(
            default="no_change",
            description=(
                "Entry progress, not whether this message was understood. finished requires an "
                "explicit current merchant statement that order entry is done. An initial order "
                "request, place question or candidate selection does not finish entry. Omit "
                "unchanged progress, including answers to previously requested missing fields. "
                "cancel_order only when changing an order already sent and the merchant asks to "
                "cancel the whole order; never for a new order."
            ),
        )
    )
    intent_evidence: list[Evidence] = Field(
        default_factory=list,
        description=(
            "Exact current merchant source for a completion/cancellation change; "
            "omit with unchanged intent."
        ),
    )
    address_quality: Literal["unknown", "needs_detail", "adequate", "no_more_detail"] = "unknown"
    address_evidence: list[Evidence] = Field(
        default_factory=list,
        description=(
            "Exact merchant address/selection source when changing adequacy; omit when unchanged."
        ),
    )
    address_statements: list[Evidence] = Field(default_factory=list, max_length=8)
    address_dialogue_kind: Literal["none", "place_question", "cannot_identify"] = "none"
    address_dialogue_evidence: list[Evidence] = Field(default_factory=list, max_length=8)
    review_decision: Literal["none", "approve", "unclear", "correction"] = "none"
    review_reference: str = ""
    review_evidence: list[Evidence] = Field(default_factory=list, max_length=8)
    response_language: Literal["en", "ar"] = "en"
    place_reference: str = Field(
        default="",
        description=(
            "Exact prior presented place reference when the merchant identifies it; "
            "empty string when unused, never null."
        ),
    )
    place_presentation: str = Field(
        default="",
        description=(
            "Matching prior presentation ID for place_reference; "
            "empty string when unused, never null."
        ),
    )
    place_evidence: list[Evidence] = Field(
        default_factory=list,
        max_length=8,
        description=(
            "Current merchant source quotes for place selection; "
            "empty array when unused, never null."
        ),
    )
    # SV44: the reply written with the reading. Code sends it only when every change above is
    # accepted exactly as proposed on an ordinary turn; otherwise it writes the reply anew.
    draft_reply: str = Field(
        default="",
        max_length=1200,
        description=(
            "The merchant-facing reply for this turn if every change above is saved exactly "
            "as proposed: one short natural message in response_language that acknowledges "
            "only these changes and asks for what is still missing or unclear. Never mention "
            "internal checks, reviews, tools or JSON. Empty when unsure."
        ),
    )


def portable_schema():
    """Inline Pydantic references and keep the portable function-schema subset."""
    schema = Proposal.model_json_schema()
    definitions = schema.get("$defs", {})
    allowed = {
        "type",
        "properties",
        "items",
        "enum",
        "required",
        "description",
        "minItems",
        "maxItems",
    }

    def convert(node):
        if isinstance(node, list):
            return [convert(item) for item in node]
        if not isinstance(node, dict):
            return node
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
        return result

    result = convert(schema)
    # These fields remain readable for old typed fixtures, not a live message taxonomy.
    for name in ("address_dialogue_kind", "address_dialogue_evidence", "address_statements"):
        result["properties"].pop(name, None)
    # Match the existing code-owned editable-field boundary in the model tool
    # itself. Assessment/readiness state must never become editable fields.
    for collection in ("changes", "issues"):
        result["properties"][collection]["items"]["properties"]["field"]["enum"] = list(FIELDS)
    result["properties"]["unresolved_fields"]["items"]["enum"] = list(FIELDS)
    result["properties"]["resolutions"]["items"]["properties"]["field"]["enum"] = [
        *FIELDS,
        "intent",
        "address_quality",
        "review_decision",
    ]
    result["properties"]["changes"]["items"]["properties"]["value"] = {
        "type": "string",
        "description": (
            "Normalized text: exact decimals; integer parcel_count; true/false for fragile; "
            "special_instructions in the merchant's own words. Weight is optional."
        ),
    }
    return result


TOOL = {
    "type": "function",
    "function": {
        "name": "propose_order_changes",
        "description": "Propose evidenced order details, intent and review interpretation.",
        "parameters": portable_schema(),
    },
}


def dump(value):
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


class Intake:
    def __init__(
        self,
        account: AccountContext,
        *,
        require_weight: bool = False,
        defer_geography: bool = False,
        geography_context: Callable[[CanonicalOrderDraft], CompanyGeoSnapshot] | None = None,
        require_parcel_service: bool = False,
        editable_fields: tuple[str, ...] | None = None,
        allow_cancel_order: bool = False,
        replace_address: bool = False,
        clock=lambda: datetime.now(UTC),
    ):
        # Trusted operation context comes from the integration, never model output.
        # Order changes (AM6, AM11): a change chat edits only the six details a merchant gives
        # for a new order, and only it may read a request to cancel the whole order.
        self.editable_fields = tuple(editable_fields) if editable_fields is not None else FIELDS
        self.allow_cancel_order = allow_cancel_order
        self.cancel_order = False
        # A change chat moves the delivery: the new address replaces the company's one, and
        # the old one is shown beside it ("was: ...") instead of being preserved here.
        self.replace_address = replace_address
        self.defer_geography = defer_geography
        self.account = AccountContext.model_validate_json(account.model_dump_json())
        # Retain the old caller keyword; mandatory weight is superseded. Supplied
        # invalid weight still holds the draft through the existing invalid gate.
        # SV24 (owner, 2026-11-17): a host may require the parcel type so that areas with a
        # normal and a bulky route can be routed; "unknown" still counts as answered.
        self.required_fields = REQUIRED + (("parcel_service",) if require_parcel_service else ())
        self.geography_context = geography_context
        self.id = str(uuid4())
        self.clock = clock
        self.created = self.clock()
        self.updated = self.created
        self.interpretation_pending = False
        self.details = {}
        self.evidence = {}
        self.invalid = {}
        self.semantic = {}
        self.complete = False
        self.cancelled = False
        self.intent_unclear = False
        self.address_quality = "unknown"
        self.address_challenged = False
        self.address_evidence = []
        self.address_observations = []
        self.address_dialogue_kind = "none"
        self.presented_places = {}
        self.place_presentation = ""
        self.selectable_places = {}
        self.selectable_presentation = ""
        self.selected_place = None
        self.address_question_options = ()
        self.address_question_message_id = None
        # PE1: the accepted cited price correction; earlier stated prices are superseded.
        self.price_correction = None
        # MB1: merchant messages sent in a row and read as one turn (not saved between turns).
        self.current_messages = ()
        self.revision = 0
        self.transcript = []
        self.trace = []
        self.last_error = None
        self.history = []
        # OC4 (owner, 2026-11-23): the order's reply language, fixed at its first turn.
        self.reply_language = None
        self.draft = None
        self.check_request = None

    def present_places(self, findings, *, presentation_reference):
        """Trusted host records evidence it actually displays, not an accepted destination."""
        values = tuple(GeoEvidenceFinding.model_validate(f) for f in findings)
        if not presentation_reference or len(values) > 5:
            raise ValueError("A bounded place presentation reference is required")
        if len({f.reference for f in values}) != len(values):
            raise ValueError("Place references must be distinct")
        country = self.account.defaults.delivery_country
        if country and any(f.country_code != country for f in values):
            raise ValueError("Place presentation does not match the trusted country")
        self.presented_places = {f.reference: f for f in values}
        self.place_presentation = presentation_reference

    def _current(self):
        """The merchant messages of this turn: the latest, plus the rest of its burst."""
        latest = next(m["id"] for m in reversed(self.transcript) if m["role"] == "merchant")
        return {latest, *self.current_messages}

    def begin_place_turn(self):
        # Only evidence visible before this merchant message can be affirmed by it.
        self.selectable_places = dict(self.presented_places)
        self.selectable_presentation = self.place_presentation

    def _validate_place_selection(self, proposal):
        if not proposal.place_reference:
            if proposal.place_presentation or proposal.place_evidence:
                raise ValueError("Place evidence requires a selected reference")
            return None
        self.check_evidence(proposal.place_evidence)
        if not self._current() & {e.message_id for e in proposal.place_evidence}:
            raise ValueError("Place selection requires current merchant evidence")
        place = self.selectable_places.get(proposal.place_reference)
        if not place or proposal.place_presentation != self.selectable_presentation:
            raise ValueError("Place selection must match evidence presented before this turn")
        if not place.map_link:
            raise ValueError("Selected place has no supported location link")
        if any(
            c.field == "map_link" and str(c.value) != str(place.map_link) for c in proposal.changes
        ):
            raise ValueError("Selected place conflicts with the proposed location link")
        return place

    def address_input(self):
        if not any(
            self.details.get(f) for f in ("original_address", "clarified_address", "map_link")
        ):
            return None
        return AddressAssessmentRequest(
            original_address=self.details.get("original_address"),
            clarified_address=self.details.get("clarified_address"),
            map_link=self.details.get("map_link"),
            observations=tuple(self.address_observations),
            dialogue_kind=self.address_dialogue_kind,
            country_context=self.account.defaults.delivery_country,
        )

    def snapshot(self):
        missing = [
            f
            for f in self.required_fields
            if f not in self.details or self.details[f] is None or f in self.invalid
        ]
        issues = dict(self.semantic) | dict(self.invalid)
        if self.interpretation_pending:
            issues["interpretation"] = (
                "The latest merchant message was not processed successfully; "
                "do not use an older ready state."
            )
        if self.intent_unclear:
            issues["intent"] = "Clarify whether the merchant has finished or is still entering."
        if (
            not self.defer_geography
            and self.address_quality in ("unknown", "needs_detail")
            and self.details.get("original_address")
        ):
            issues["address_detail"] = (
                "Ask for useful destination detail within the city/town/area."
            )
        ready = not missing and not issues and self.complete and not self.cancelled
        self.draft = None
        self.check_request = None
        if ready:
            try:
                account = self.account
                values = self.details | {
                    "draft_id": self.id,
                    "merchant_id": account.merchant_id,
                    "created_by": account.actor_id,
                    "entry_mode": account.entry_mode,
                    "source_channel": "whatsapp",
                    "created_at": self.created,
                    "updated_at": self.updated,
                    "source_references": tuple(
                        dict.fromkeys(
                            r["message_id"] for refs in self.evidence.values() for r in refs
                        )
                    ),
                }
                self.draft = CanonicalOrderDraft.model_validate(
                    values,
                    context={
                        "phone_region": account.defaults.phone_region,
                        "default_currency": account.defaults.currency,
                    },
                )
            except ValidationError as error:
                ready = False
                for item in error.errors(include_input=False, include_context=False):
                    issues[".".join(map(str, item["loc"])) or "order"] = item["msg"]
            else:
                # This is trusted local configuration, not a merchant-editable field.
                # Context selection/configuration failures must not become questions
                # asking the merchant to repair company data.
                self.check_request = OrderCheckRequest(
                    order=self.draft,
                    account_context=account,
                    country_context=account.defaults.delivery_country,
                    company_geography=(
                        self.geography_context(self.draft) if self.geography_context else None
                    ),
                )
        status = (
            "cancelled"
            if self.cancelled
            else "ready_for_checking"
            if ready
            else "needs_details"
            if self.complete
            else "collecting"
        )
        return dump(
            {
                "session_id": self.id,
                "revision": self.revision,
                "details": self.details,
                "evidence": self.evidence,
                "issues": issues,
                "missing": missing,
                "required_fields": self.required_fields,
                "complete": self.complete,
                "cancelled": self.cancelled,
                "status": status,
                "address_quality": self.address_quality,
                "address_review": self.address_quality == "no_more_detail",
                "address_challenged": self.address_challenged,
                "address_observations": self.address_observations,
                "address_dialogue_kind": self.address_dialogue_kind,
                "presented_places": [
                    f.model_dump(mode="json") for f in self.presented_places.values()
                ],
                "place_presentation": self.place_presentation,
                "selected_place": self.selected_place,
                "defaults": self.account.defaults.model_dump(mode="json") | {"parcel_count": 1},
                "canonical_order": self.draft.model_dump(mode="json") if self.draft else None,
                "check_request": self.check_request.model_dump(mode="json")
                if self.check_request
                else None,
                "transcript": self.transcript,
                "trace": self.trace,
                "last_error": self.last_error,
            }
        )

    def check_evidence(self, refs):
        if not refs:
            raise ValueError("Invalid evidence: source evidence is required.")
        sources = []
        for ref in refs:
            messages = [m for m in self.transcript if m["id"] == ref.message_id]
            if len(messages) != 1 or messages[0]["role"] != "merchant":
                raise ValueError("Invalid evidence: quote needs one actual merchant source.")
            if ref.excerpt not in messages[0]["text"]:
                raise ValueError(
                    "Invalid evidence: Evidence must quote an actual message verbatim."
                )
            sources.append((messages[0]["text"], ref.excerpt))
        return sources

    def normalize(self, field, value):
        if field not in FIELDS:
            raise ValueError("Field is not editable by the agent.")
        if field not in self.editable_fields:
            raise ValueError("This detail cannot be changed here.")
        if value is None:
            if field in self.required_fields:
                raise ValueError("A required detail cannot be empty.")
            return None
        definition = CanonicalOrderDraft.model_fields[field]
        if field in ("customer_phone", "alternative_phone"):
            if not isinstance(value, str):
                raise ValueError("Phone must be text.")
            return CanonicalOrderDraft.normalize_phone(
                value, SimpleNamespace(context={"phone_region": self.account.defaults.phone_region})
            )
        if field in ("order_price", "weight_kg"):
            value = CanonicalOrderDraft.require_exact_amount(value)
        if field == "customer_name":
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Provide a nonempty customer name.")
            value = CanonicalOrderDraft.reject_numeric_name(value.strip())
        if field in (
            "original_address",
            "clarified_address",
            "parcel_description",
            "preferred_time_window",
            "special_instructions",
        ):
            if not isinstance(value, str):
                raise ValueError("Text is required.")
            value = CanonicalOrderDraft.reject_blank_text(value)
        if field == "parcel_count" and isinstance(value, str):
            if not value.isascii() or not value.isdigit():
                raise ValueError("Parcel count must be a positive integer.")
            value = int(value)
        if field == "fragile" and isinstance(value, str):
            if value not in ("true", "false"):
                raise ValueError("Fragile must be true or false.")
            value = value == "true"
        normalized = TypeAdapter(definition.rebuild_annotation()).validate_python(value)
        return dump(normalized)

    def _parcel_answer_contexts(self, evidence):
        """Only an actual preceding host question gives a bare yes/no meaning."""
        messages = {m["id"]: index for index, m in enumerate(self.transcript)}
        contexts = []
        for ref in evidence:
            index = messages[ref.message_id]
            previous = self.transcript[index - 1] if index else None
            contexts.append(
                bool(
                    previous
                    and previous["role"] in ("agent", "assistant")
                    and previous["text"].count("?") + previous["text"].count("؟") == 1
                    and any(
                        question.casefold() in previous["text"].casefold()
                        for question in PARCEL_QUESTIONS
                    )
                )
            )
        return contexts

    def order_state(self):
        """Settled order state, excluding conversation activity and processing gates."""
        return dump(
            {
                name: getattr(self, name)
                for name in (
                    "details",
                    "evidence",
                    "invalid",
                    "semantic",
                    "complete",
                    "cancelled",
                    "intent_unclear",
                    "address_quality",
                    "address_evidence",
                    "selected_place",
                )
            }
        )

    def preview(self, proposal: Proposal):
        """Run the same local validation on isolated state, without ports or a real mutation."""
        shadow = Intake(
            self.account,
            defer_geography=self.defer_geography,
            geography_context=self.geography_context,
        )
        for name in vars(shadow):
            value = getattr(self, name)
            setattr(shadow, name, value if callable(value) else deepcopy(value))
        return shadow.apply(proposal)

    def apply(self, proposal: Proposal):
        if self.cancelled:
            raise ValueError("This conversation is cancelled; start a new conversation.")
        # Shared interpretation references are atomic; field failures use field holds.
        if len({c.field for c in proposal.changes}) != len(proposal.changes):
            raise ValueError("A field can appear only once per proposal.")
        for item in [*proposal.issues, *proposal.resolutions]:
            self.check_evidence(item.evidence)
        if proposal.intent != "no_change":
            self.check_evidence(proposal.intent_evidence)
            if not self._current() & {r.message_id for r in proposal.intent_evidence}:
                raise ValueError("Intent changes need evidence from the current merchant message.")
        if proposal.review_decision != "none":
            self.check_evidence(proposal.review_evidence)
            if not self._current() & {r.message_id for r in proposal.review_evidence}:
                raise ValueError("Review interpretation requires current merchant evidence.")
        if proposal.address_quality != "unknown":
            self.check_evidence(proposal.address_evidence)
        if proposal.address_statements:
            self.check_evidence(proposal.address_statements)
        if proposal.address_dialogue_evidence or proposal.address_dialogue_kind != "none":
            self.check_evidence(proposal.address_dialogue_evidence)
        if proposal.address_dialogue_kind != "none":
            if not self._current() & {r.message_id for r in proposal.address_dialogue_evidence}:
                raise ValueError("Address dialogue requires current merchant evidence.")
        if any(f not in FIELDS for f in proposal.unresolved_fields):
            raise ValueError("Unresolved fields must be supported business fields.")
        if any(i.field not in FIELDS for i in proposal.issues):
            raise ValueError("Issue must name a supported business field.")
        selected = self._validate_place_selection(proposal)
        before = self.order_state()
        accepted, rejected = [], []
        self.address_dialogue_kind = proposal.address_dialogue_kind
        new_detail_issue = False
        if proposal.intent == "cancel_order" and not self.allow_cancel_order:
            raise ValueError("cancel_order is used only when changing an order already sent.")
        if proposal.intent in ("cancel", "cancel_order"):
            self.cancelled = True
            self.cancel_order = proposal.intent == "cancel_order"
            self.complete = False
        else:
            for change in proposal.changes:
                try:
                    if change.field in proposal.unresolved_fields:
                        raise ValueError("Merchant intent for this field remains unresolved.")
                    previous = self.details.get(change.field)
                    sources = self.check_evidence(change.evidence)
                    # OC7 (owner, 2026-11-23): a currency written with the cited price is the
                    # order's currency when neither the proposal nor the draft names one.
                    stated_currency = (
                        cited_currency(sources)
                        if change.field == "order_price"
                        and not any(c.field == "currency" for c in proposal.changes)
                        and self.details.get("currency") is None
                        else None
                    )
                    proposed_currency = stated_currency or next(
                        (c.value for c in proposal.changes if c.field == "currency"),
                        self.details.get("currency", self.account.defaults.currency),
                    )
                    if proposed_currency is None:
                        proposed_currency = self.account.defaults.currency
                    proposed_value = change.value
                    if change.field == "order_price":
                        proposed_value, proposal_currency = normalize_currency_price(
                            proposed_value, currency=proposed_currency
                        )
                        if proposed_currency is None:
                            proposed_currency = proposal_currency
                    normalized = self.normalize(change.field, proposed_value)
                    normalized = grounded_value(
                        change.field,
                        normalized,
                        sources,
                        currency=proposed_currency,
                        parcel_answer_contexts=self._parcel_answer_contexts(change.evidence)
                        if change.field == "parcel_service"
                        else (),
                        normalize_phone=lambda written, field=change.field: self.normalize(
                            field, written
                        ),
                    )
                    if change.field in ("original_address", "clarified_address"):
                        normalized = address_text(normalized)
                    if change.field == "order_price":
                        corrected = self.price_correction
                        if change.kind == "correction":
                            corrected = price_correction(
                                [e.model_dump() for e in change.evidence], self.transcript
                            )
                        check_price_context(
                            normalized,
                            self.transcript,
                            currency=proposed_currency,
                            correction=corrected,
                        )
                    if (
                        change.field == "clarified_address"
                        and previous
                        and normalized
                        and change.kind == "addition"
                        and normalized not in previous
                    ):
                        if previous not in normalized:
                            normalized = previous + "\n" + normalized
                    if (
                        previous is not None
                        and normalized != previous
                        and change.kind != "correction"
                        and change.field != "clarified_address"
                    ):
                        self.semantic[change.field] = (
                            "Different value supplied without an explicit correction; clarify."
                        )
                        raise ValueError(self.semantic[change.field])
                    # Never replace the preserved original destination once established.
                    if (
                        not self.replace_address
                        and change.field == "original_address"
                        and previous is not None
                        and normalized != previous
                    ):
                        raise ValueError(
                            "Preserve original_address; put the corrected full address "
                            "in clarified_address."
                        )
                    if normalized is None:
                        self.details.pop(change.field, None)
                    else:
                        self.details[change.field] = normalized
                    if change.field == "order_price":
                        self.price_correction = corrected
                        if stated_currency is not None:
                            self.details["currency"] = stated_currency
                            self.evidence["currency"] = [e.model_dump() for e in change.evidence]
                            self.invalid.pop("currency", None)
                    # Repeated values keep their accepted provenance; the proposal's
                    # fresh evidence remains available in the conversation trace.
                    if normalized != previous:
                        refs = [e.model_dump() for e in change.evidence]
                        self.evidence[change.field] = (
                            self.evidence.get(change.field, []) + refs
                            if change.field == "clarified_address" and change.kind == "addition"
                            else refs
                        )
                    self.invalid.pop(change.field, None)
                    if change.field not in proposal.unresolved_fields:
                        self.semantic.pop(change.field, None)
                    if (
                        change.field in ("original_address", "clarified_address", "map_link")
                        and normalized != previous
                    ):
                        self.address_quality = "unknown"
                        if selected is None:
                            self.selected_place = None
                    accepted.append(change.field)
                except (ValueError, ValidationError) as error:
                    # A rejected attempt gates the field, even if an old valid value remains.
                    reason = str(error).split("\n")[0][:300]
                    if change.field in FIELDS:
                        target = (
                            "clarified_address"
                            if change.field == "original_address"
                            and self.details.get("original_address")
                            else change.field
                        )
                        self.invalid[target] = reason
                    rejected.append({"field": change.field, "reason": reason})
            if selected is not None:
                location = str(selected.map_link)
                if self.details.get("map_link") != location:
                    self.details["map_link"] = location
                    self.address_quality = "unknown"
                    self.evidence["map_link"] = [e.model_dump() for e in proposal.place_evidence]
                    accepted.append("map_link")
                self.invalid.pop("map_link", None)
                if (
                    not self.selected_place
                    or self.selected_place["reference"] != selected.reference
                    or self.selected_place["map_link"] != location
                    or self.selected_place["presentation_reference"] != proposal.place_presentation
                ):
                    self.selected_place = selected.model_dump(mode="json") | {
                        "presentation_reference": proposal.place_presentation,
                        "merchant_evidence": [e.model_dump() for e in proposal.place_evidence],
                    }
            # Adequacy evidence and questions are conversation context. Only
            # explicitly asserted address statements can add delivery facts when
            # the model omitted a clarified_address mutation.
            refs = [
                e
                for c in proposal.changes
                if c.field in accepted
                and c.field in ("original_address", "clarified_address", "map_link")
                for e in c.evidence
            ]
            if proposal.address_quality in ("adequate", "needs_detail"):
                refs += proposal.address_evidence
            refs += proposal.address_dialogue_evidence
            entries = [(ref, False) for ref in refs] + [
                (ref, True) for ref in proposal.address_statements
            ]
            for ref, asserted in entries:
                if asserted:
                    try:
                        grounded_value("clarified_address", ref.excerpt, self.check_evidence([ref]))
                    except ValueError as error:
                        self.invalid["clarified_address"] = str(error)
                        rejected.append({"field": "clarified_address", "reason": str(error)})
                        continue
                # Structured source records can cite a whole JSON object. Keep
                # only its address field spans, never identities/prices/phones.
                excerpts = []
                try:
                    source_record = json.loads(ref.excerpt)
                except (ValueError, TypeError):
                    source_record = None
                if isinstance(source_record, dict):
                    excerpts = [
                        value
                        for field in ("original_address", "clarified_address", "map_link")
                        if isinstance(value := source_record.get(field), str)
                        and value in ref.excerpt
                    ]
                else:
                    excerpts = [ref.excerpt]
                for excerpt in dict.fromkeys(excerpts):
                    self._retain_address_observation(
                        ref.message_id, excerpt, accepted, asserted=asserted
                    )
            for resolution in proposal.resolutions:
                if resolution.field in FIELDS and resolution.field not in self.invalid:
                    self.semantic.pop(resolution.field, None)
            for issue in proposal.issues:
                self.semantic[issue.field] = issue.explanation
            for field in proposal.unresolved_fields:
                self.semantic.setdefault(field, "Merchant clarification is needed.")
            # Clear semantic issues only on an evidenced change, never by omission alone.
            if proposal.intent != "no_change":
                self.intent_unclear = proposal.intent == "unclear"
            if proposal.intent == "finished":
                self.complete = True
            elif proposal.intent == "continue":
                self.complete = False
            if proposal.address_quality == "no_more_detail" and not self.address_challenged:
                self.address_quality = "needs_detail"
                new_detail_issue = True
            elif proposal.address_quality != "unknown":
                if self.address_quality != proposal.address_quality:
                    self.address_evidence = [r.model_dump() for r in proposal.address_evidence]
                self.address_quality = proposal.address_quality
        if "order_price" in self.details and not any(
            c.field == "order_price" for c in proposal.changes
        ):
            try:
                check_price_context(
                    self.details["order_price"],
                    self.transcript,
                    currency=self.details.get("currency") or self.account.defaults.currency,
                    correction=self.price_correction,
                )
            except ValueError as error:
                self.invalid["order_price"] = str(error)
                rejected.append({"field": "order_price", "reason": str(error)})
        self.interpretation_pending = False
        if self.order_state() != before:
            self.updated = self.clock()
            self.revision += 1
        state = self.snapshot()
        outcome = {
            "accepted": accepted,
            "rejected": rejected,
            "address_fallback_refused": new_detail_issue,
            "state": {k: v for k, v in state.items() if k not in ("transcript", "trace")},
        }
        self.trace.append(
            {
                "revision": self.revision,
                "proposal": proposal.model_dump(),
                "result": outcome,
                "applied_at": datetime.now(UTC).isoformat(),
            }
        )
        return outcome

    def _retain_address_observation(self, message_id, excerpt, accepted, *, asserted=False):
        observation = {"message_id": message_id, "excerpt": excerpt}
        if message_id == self.address_question_message_id and self.address_question_options:
            observation["question_options"] = [
                o.model_dump(mode="json") for o in self.address_question_options
            ]
        if observation not in self.address_observations:
            self.address_observations.append(observation)
        if not asserted:
            return
        if not self.details.get("original_address"):
            self.details["original_address"] = excerpt
            self.evidence["original_address"] = [observation]
            if "original_address" not in accepted:
                accepted.append("original_address")
            return
        current = self.details.get("clarified_address", "")
        if excerpt not in current and excerpt not in self.details["original_address"]:
            self.details["clarified_address"] = "\n".join(filter(None, (current, excerpt)))
            self.evidence.setdefault("clarified_address", []).append(observation)
            if "clarified_address" not in accepted:
                accepted.append("clarified_address")

    # CR-4b: everything a resumed conversation needs; account and configuration come from the
    # host again, never from saved data.
    SAVED = (
        "id",
        "interpretation_pending",
        "details",
        "evidence",
        "invalid",
        "semantic",
        "complete",
        "cancelled",
        "cancel_order",
        "intent_unclear",
        "address_quality",
        "address_challenged",
        "address_evidence",
        "address_observations",
        "address_dialogue_kind",
        "place_presentation",
        "selectable_presentation",
        "selected_place",
        "address_question_message_id",
        "price_correction",
        "revision",
        "transcript",
        "trace",
        "last_error",
        "history",
        "reply_language",
    )

    def save(self) -> dict:
        """The conversation's state as JSON-ready data, to resume it later (drafts)."""
        return {
            "format": "wasel-intake-state-v1",
            "state": dump({name: getattr(self, name) for name in self.SAVED}),
            "created": self.created.isoformat(),
            "updated": self.updated.isoformat(),
            "address_question_options": dump(list(self.address_question_options)),
            "presented_places": [f.model_dump(mode="json") for f in self.presented_places.values()],
            "selectable_places": [
                f.model_dump(mode="json") for f in self.selectable_places.values()
            ],
        }

    def load(self, saved: dict) -> None:
        """Resume from `save()` on an instance built with the current account and settings."""
        if saved.get("format") != "wasel-intake-state-v1":
            raise ValueError("Unknown saved intake format.")
        for name, value in saved["state"].items():
            if name in self.SAVED:
                setattr(self, name, deepcopy(value))
        self.created = datetime.fromisoformat(saved["created"])
        self.updated = datetime.fromisoformat(saved["updated"])
        self.address_question_options = tuple(saved["address_question_options"])
        self.presented_places = {
            f.reference: f
            for f in (GeoEvidenceFinding.model_validate(v) for v in saved["presented_places"])
        }
        self.selectable_places = {
            f.reference: f
            for f in (GeoEvidenceFinding.model_validate(v) for v in saved["selectable_places"])
        }

    def export(self):
        return {
            "format": "wasel-single-order-intake-v1",
            "origin": "transient_intake_session",
            "prompt_version": "single-order-intake-v1",
            "snapshot": self.snapshot(),
            "acceptance_claim": False,
        }
