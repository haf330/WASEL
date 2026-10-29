"""Address-only collection assessment; no complete order or routing authority."""

from typing import Annotated, Literal, Self

from pydantic import Field, HttpUrl, model_validator
from pydantic_core import PydanticCustomError

from wasel_core.domain.geo import CountryCode
from wasel_core.domain.records import Fingerprint, Record, Text, Timestamp


class PlaceOption(Record):
    reference: Text
    label: Annotated[str, Field(min_length=1, max_length=120)]


class AddressObservation(Record):
    message_id: Text
    excerpt: Text
    question_options: tuple[PlaceOption, ...] = ()


class AddressAssessmentRequest(Record):
    original_address: Text | None = None
    clarified_address: Text | None = None
    observations: tuple[AddressObservation, ...] = ()
    map_link: HttpUrl | None = None
    country_context: CountryCode | None

    @model_validator(mode="after")
    def require_address_input(self) -> Self:
        if not (
            self.original_address or self.clarified_address or self.map_link or self.observations
        ):
            raise ValueError("Address text or map link is required")
        return self


class AddressConclusion(Record):
    status: Literal["sufficient", "needs_detail", "ambiguous", "unavailable"]
    question_kind: Literal["none", "city", "confirm_place", "place_choice", "location_detail"] = (
        "none"
    )
    options: Annotated[tuple[PlaceOption, ...], Field(max_length=5)] = ()
    evidence_references: tuple[Text, ...] = ()

    @model_validator(mode="after")
    def check_question(self) -> Self:
        if self.status in ("sufficient", "unavailable"):
            if self.question_kind != "none" or self.options:
                raise PydanticCustomError(
                    "no_question_for_outcome", "No clarification question for this outcome"
                )
        elif self.question_kind == "none":
            raise PydanticCustomError(
                "question_required", "A clarification question kind is required"
            )
        if self.question_kind == "place_choice":
            if len(self.options) < 2 or len({o.reference for o in self.options}) != len(
                self.options
            ):
                raise PydanticCustomError(
                    "distinct_options_required", "Place choice requires distinct source options"
                )
        elif self.question_kind == "confirm_place":
            if len(self.options) != 1:
                raise PydanticCustomError(
                    "one_option_required", "Place confirmation requires one source option"
                )
        elif self.options:
            raise PydanticCustomError(
                "options_require_place_question", "Options belong only to a place-choice question"
            )
        if self.status == "sufficient" and not self.evidence_references:
            raise PydanticCustomError(
                "supporting_evidence_required", "Sufficient assessment requires supporting evidence"
            )
        return self


class AddressAssessmentResult(AddressConclusion):
    input_fingerprint: Fingerprint
    evaluated_at: Timestamp

    def matches_request(self, request: AddressAssessmentRequest) -> bool:
        return self.input_fingerprint == request.fingerprint()
