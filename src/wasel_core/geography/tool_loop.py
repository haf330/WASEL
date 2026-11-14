"""Tool-loop geographic resolver: the model searches the company list and Google, then finishes.

The model works like a person matching an address by hand: it searches company area
labels as often as it needs, with its own spellings, and asks Google where landmarks
are. Code accepts a finish only for an area a company search returned, and takes the
route from the supplied company definition, never from the model.
"""

import asyncio
import hashlib
import json
import time
from collections.abc import Awaitable, Callable, Hashable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol

from pydantic import Field, ValidationError

from wasel_core.domain.enums import GeoResolutionReason as Reason
from wasel_core.domain.geo import GeoResolution
from wasel_core.domain.geographic_resolution import (
    CompanyGeoArea,
    CompanyGeoSnapshot,
    GeoResolutionRequest,
)
from wasel_core.domain.models import CanonicalOrderDraft
from wasel_core.domain.records import Record
from wasel_core.geography.company_search import CompanySearch
from wasel_core.geography.execution import (
    DependencyFailure,
    EvaluationContext,
    GeographicLimits,
    LimitReached,
    UsageAllowance,
    active_evaluation,
)

INSTRUCTIONS = Path(__file__).with_name("tool_loop_instructions.md").read_text(encoding="utf-8")
PROMPT_VERSION = "tool-loop:" + hashlib.sha256(INSTRUCTIONS.encode()).hexdigest()[:12]
UNRESOLVED_REASONS = {
    "town_or_region_only": Reason.INSUFFICIENT_ADDRESS,
    "no_locality": Reason.INSUFFICIENT_ADDRESS,
    "conflicting_places": Reason.CONFLICTING_EVIDENCE,
    "same_name_unclear": Reason.AMBIGUOUS_DESTINATION,
}


class GeographicReasoningModel(Protocol):
    async def complete(self, messages: list[dict], context: EvaluationContext) -> str:
        """Return one JSON action. Connector owns bounded temporary model retries."""
        ...


class LoopAction(Record):
    thought: str = Field(max_length=800)
    action: Literal["search_company", "google_place", "finish"]
    query: str | None = Field(default=None, max_length=200)
    locality: str | None = Field(default=None, max_length=100)
    status: Literal["resolved", "unresolved"] | None = None
    area: str | None = None
    partial_area: str | None = None
    unresolved_because: (
        Literal["town_or_region_only", "no_locality", "conflicting_places", "same_name_unclear"]
        | None
    ) = None
    reason: str | None = Field(default=None, max_length=500)


# Returns Google places for a text query; the provider reads limits from active_evaluation.
PlaceSearch = Callable[[str], Awaitable[list[dict]]]
# Builds the company definition, with its applicable assignment, for one searched area.
AreaDefinition = Callable[[CanonicalOrderDraft, Hashable], CompanyGeoArea]


def first_action(raw: str) -> tuple[LoopAction, bool]:
    """Parse the first JSON object; report whether anything followed it."""
    text = raw.strip()
    value, end = json.JSONDecoder().raw_decode(text)
    return LoopAction.model_validate(value), bool(text[end:].strip())


def finish_problem(action: LoopAction, seen: dict) -> str | None:
    if action.status is None:
        return "finish needs status resolved or unresolved"
    if action.status == "resolved" and action.area not in seen:
        return "area must be an exact label returned by search_company"
    if action.status == "unresolved" and action.area:
        return "use partial_area, not area, when unresolved"
    if action.status == "unresolved" and action.unresolved_because is None:
        return "unresolved needs unresolved_because"
    if action.partial_area and action.partial_area not in seen:
        return "partial_area must be an exact label returned by search_company"
    return None


class ToolLoopResolver:
    def __init__(
        self,
        model: GeographicReasoningModel,
        places: PlaceSearch | None,
        company: CompanySearch,
        area_definition: AreaDefinition,
        *,
        limits: GeographicLimits | None = None,
        allowance: UsageAllowance | None = None,
        diagnostics: Callable[[dict], None] | None = None,
        attribution: Callable[[dict], None] | None = None,
        trace: Callable[[dict], None] | None = None,
        max_steps: int = 10,
    ) -> None:
        self.model = model
        self.places = places
        self.company = company
        self.area_definition = area_definition
        self.limits = limits or GeographicLimits()
        self.allowance = allowance
        self.diagnostics = diagnostics
        self.attribution = attribution
        self.trace = trace
        self.max_steps = max_steps

    def _trace(self, event):
        if self.trace is not None:
            try:
                self.trace(event)
            except Exception:
                # Optional inspection must never change the geographic result.
                pass

    async def resolve_geography(self, request: GeoResolutionRequest) -> GeoResolution:
        result, _ = await self.resolve_with_context(request)
        return result

    async def resolve_with_context(self, request: GeoResolutionRequest):
        """Return the result and the company snapshot that holds the chosen area."""
        context = EvaluationContext(self.limits, self.allowance)
        token = active_evaluation.set(context)
        snapshot = request.company_geography
        result = None
        diagnostic_failure = False
        try:
            async with asyncio.timeout(context.remaining()):
                result, snapshot = await self._evaluate(request, context)
        except (DependencyFailure, TimeoutError) as error:
            code = error.code if isinstance(error, DependencyFailure) else "evaluation_timeout"
            context.record("failure", code=code)
            self._trace({"kind": "failure", "code": code})
            unavailable = code in {
                "temporarily_unavailable",
                "model_timeout",
                "missing_credentials",
                "evaluation_timeout",
            }
            result = self._result(
                request,
                snapshot,
                status="failed",
                reasons=(Reason.PROVIDER_UNAVAILABLE if unavailable else Reason.LOOKUP_ERROR,),
            )
        finally:
            self._trace(
                {
                    "kind": "finished",
                    "result": result.model_dump(mode="json") if result is not None else None,
                    "evaluation_reference": context.reference,
                }
            )
            active_evaluation.reset(token)
            if self.attribution is not None and result is not None:
                self.attribution({"sources": list(context.source_attributions.values())})
            # Expected filesystem/serialization trouble must not change geography.
            if self.diagnostics is not None:
                report = {
                    "evaluation_reference": context.reference,
                    "prompt_version": PROMPT_VERSION,
                    "limits": self.limits.model_dump(mode="json"),
                    "elapsed_seconds": time.monotonic() - context.started,
                    "status": result.status.value if result else None,
                    "reasons": [r.value for r in result.reasons] if result else [],
                    "model_attempts": context.model_attempts,
                    "model_retries": context.model_retries,
                    "output_corrections": context.corrections,
                    "evidence_lookups": context.evidence_lookups,
                    "evidence_attempts": context.evidence_attempts,
                    "evidence_http_requests": context.evidence_http_requests,
                    "events": context.events,
                }
                try:
                    self.diagnostics(report)
                except OSError:
                    diagnostic_failure = True
            if diagnostic_failure:
                import warnings

                warnings.warn("geographic_diagnostic_write_failed", RuntimeWarning, stacklevel=2)
        return result, snapshot

    async def _evaluate(self, request: GeoResolutionRequest, context: EvaluationContext):
        snapshot = request.company_geography
        if snapshot is None:
            return self._result(
                request, snapshot, status="unresolved", reasons=(Reason.MISSING_MAPPING,)
            ), snapshot
        order = request.order
        address = {"address": order.original_address}
        if order.clarified_address:
            address["clarified_address"] = order.clarified_address
        instructions = INSTRUCTIONS
        if self.places is None:
            instructions += (
                "\nGoogle Places is disabled for this evaluation. Do not call google_place. "
                "Apply the same decision rules using the address, company searches and "
                "your geographic knowledge; leave uncertain destinations unresolved."
            )
        messages = [
            {"role": "system", "content": instructions},
            {"role": "user", "content": json.dumps(address, ensure_ascii=False)},
        ]
        seen = {}
        address_areas = {}
        place_references = []
        for _ in range(self.max_steps):
            context.start_model()
            raw = await self.model.complete(messages, context)
            try:
                action, extra = first_action(raw)
            except (ValueError, ValidationError):
                context.corrections += 1
                context.record("invalid_model_output")
                self._trace({"kind": "invalid_model_output"})
                if context.corrections > context.limits.output_corrections:
                    raise DependencyFailure("invalid_model_output") from None
                messages.append({"role": "assistant", "content": raw})
                observation = {"error": "Return one JSON object matching the schema."}
                messages.append({"role": "user", "content": json.dumps(observation)})
                continue
            # Keep only the first action; later objects guess at results not yet seen.
            messages.append({"role": "assistant", "content": action.model_dump_json()})
            step = action.model_dump(exclude_none=True)
            if extra:
                step["discarded_extra_output"] = True
                context.record("discarded_extra_output")
            context.record("tool_loop", action=action.action)
            if action.action == "search_company":
                hits = self.company.search(
                    action.query or "", limit=26, context=" ".join(address.values())
                )
                truncated = len(hits) > 25
                hits = hits[:25]
                locality_hits = (
                    self.company.search(
                        action.locality, limit=26, context=" ".join(address.values())
                    )
                    if action.locality
                    else []
                )
                for hit in [*hits, *locality_hits[:25]]:
                    seen[hit.area.label] = hit.area
                    if hit.address_specific:
                        address_areas[hit.area.label] = hit.area
                observation = {
                    "query": action.query,
                    "results": self._company_results(order, hits)
                    or (
                        "No company area matched. Retry the complete proper name without a "
                        "generic street/square type or town qualifier, keeping all words of "
                        "the proper name; try another spelling or script."
                    ),
                    "scope": (
                        "Assignments apply to this parcel service. matched_name explains the "
                        "retrieval: name_mention is only an exact alias inside your query, not "
                        "proof that a personal street name or landmark refers to that place. "
                        "legacy_group shows the broad region to distinguish same-name places "
                        "(an unqualified label in one region is not a default for another "
                        "region), while sharing a legacy_group (such as Beirut) does not make "
                        "one area a neighborhood inside another or define boundaries. "
                        "address_match marks specific address clues inside a searched parent "
                        "city/group. When an address pairs a stated town with a local street or "
                        "descent named after an adjacent area on another route, neither contains "
                        "the other; major highway corridors or containing districts are context."
                    ),
                }
                if action.locality:
                    observation["locality_context"] = action.locality
                    observation["locality_results"] = self._company_results(
                        order, locality_hits[:25]
                    )
                    if len(locality_hits) > 25:
                        observation["locality_truncated"] = True
                if truncated:
                    observation["truncated"] = True
                    observation["hint"] = "Search again with the town or district qualifier."
            elif action.action == "google_place":
                observation = await self._places(
                    action.query or "",
                    context,
                    place_references,
                    locality=action.locality,
                    order=order,
                )
            else:
                problem = finish_problem(action, seen)
                if (
                    problem is None
                    and action.status == "resolved"
                    and action.area not in address_areas
                ):
                    chosen = seen[action.area]
                    chosen_route = self._applicable_route(order, chosen)
                    alternatives = sorted(
                        area.label
                        for area in address_areas.values()
                        if chosen_route
                        and (
                            area.group == chosen.group
                            or self.company.represents_group(chosen, area.group)
                        )
                        and (route := self._applicable_route(order, area))
                        and route != chosen_route
                    )
                    if alternatives:
                        context.record("specificity_guard")
                        problem = (
                            "Resolve the more specific destination named inside this town/group: "
                            + ", ".join(alternatives)
                            + ". Its different route is NOT a conflicting_places conflict with "
                            "its own town. Choose the applicable neighborhood or public-place "
                            "area instead of the broad town or an unmentioned area. If the clue's "
                            "identity or relationship to the town is unclear, verify it with "
                            "google_place and the address clues before deciding."
                        )
                if problem is None:
                    self._trace({"kind": "tool_loop_step", **step})
                    return self._finish(request, snapshot, action, seen, place_references)
                observation = {"error": problem}
            self._trace({"kind": "tool_loop_step", **step, "observation": observation})
            messages.append(
                {"role": "user", "content": json.dumps(observation, ensure_ascii=False)}
            )
        context.record("tool_loop_steps_exhausted")
        return self._result(
            request, snapshot, status="unresolved", reasons=(Reason.EVALUATION_INCOMPLETE,)
        ), snapshot

    def _company_results(self, order, hits):
        results = []
        for hit in hits:
            route = self._applicable_route(order, hit.area)
            results.append(
                {
                    "area": hit.area.label,
                    "legacy_group": hit.area.group,
                    "branch": route[0] if route else None,
                    "route": route[1] if route else None,
                    "match": hit.match,
                    "matched_name": hit.matched_name,
                    "address_match": hit.address_specific,
                }
            )
        return results

    async def _places(self, query, context, place_references, *, locality=None, order):
        if self.places is None:
            return {"error": "Google Places is disabled; decide with what you have."}
        search_query = ", ".join(part.strip() for part in (query, locality or "") if part.strip())
        if len(search_query) > 200:
            return {"error": "Keep the combined query and locality within 200 characters."}
        try:
            context.start_lookup()
        except LimitReached as error:
            if error.code != "evidence_call_limit":
                raise
            return {"error": "Google limit reached; decide with what you have."}
        context.evidence_attempts += 1
        try:
            places = await self.places(search_query)
        except DependencyFailure as error:
            if isinstance(error, LimitReached) and error.code != "evidence_call_limit":
                raise
            # Google is optional evidence; the model may still decide from the company list.
            context.record("evidence_failure", code=error.code)
            return {"error": "Google is unavailable; decide with what you have."}
        for place in places:
            reference = place.pop("reference", None)
            if reference and reference not in place_references:
                place_references.append(reference)
        return {
            "query": query,
            "locality_context": locality,
            "places": places or [{"note": "no Google result"}],
            "company_context": {
                "query_name_matches": self._company_results(order, self.company.search(query)),
                "locality_name_matches": self._company_results(
                    order, self.company.search(locality or "")
                ),
                "scope": (
                    "Company name matches are routing context, not Google verification of "
                    "identities; search_company must return the chosen label before finishing. "
                    "A single-word name_mention inside a person's full name or landmark is not a "
                    "company destination. If the address states no separate town and Google "
                    "locates its street in the city of the matching company area, that area "
                    "applies. If the address states a town on one route and a local street or "
                    "descent named after an adjacent company area on another route, Google "
                    "placing the street or a nearby building in the stated town does not resolve "
                    "the route boundary between the two areas (conflicting_places); intercity "
                    "highway corridors (such as an airport road through another town) or "
                    "containing districts are context, not conflicts."
                ),
            },
            "scope": (
                (
                    "Search within the supplied locality. "
                    if locality
                    else "No locality context supplied: this search may find namesakes "
                    "anywhere in Lebanon. "
                )
                + "A remote namesake result in a distant region (such as a palace, square or "
                "town for a near/7ad/قرب reference) is an unlisted local namesake, never a "
                "conflicting_places conflict with an explicit locality. Establish the destination "
                "area; individual buildings or local businesses need not each appear on Google, "
                "and an unlocated local street does not invalidate a known town or neighborhood."
            ),
        }

    def _applicable_route(self, order, area):
        assignments = self.area_definition(order, area.key).assignments
        if len(assignments) == 1 and assignments[0].branch_id and assignments[0].route_id:
            return assignments[0].branch_id, assignments[0].route_id
        return None

    def _finish(self, request, snapshot, action, seen, place_references):
        chosen = action.area if action.status == "resolved" else action.partial_area
        if chosen is None:
            reason = UNRESOLVED_REASONS[action.unresolved_because]
            return self._result(request, snapshot, status="unresolved", reasons=(reason,)), snapshot
        area = self.area_definition(request.order, seen[chosen].key)
        if all(existing.reference != area.reference for existing in snapshot.areas):
            snapshot = snapshot.model_copy(update={"areas": (*snapshot.areas, area)})
        references = (area.reference, *place_references)
        if action.status == "unresolved":
            # The certain broad area is kept as locality; its route is not asserted.
            reason = UNRESOLVED_REASONS[action.unresolved_because]
            return self._result(
                request,
                snapshot,
                status="unresolved",
                reasons=(reason,),
                locality=chosen,
                evidence_references=references,
            ), snapshot
        if (
            len(area.assignments) != 1
            or not area.assignments[0].branch_id
            or not area.assignments[0].route_id
        ):
            # No single complete applicable assignment, such as an unknown parcel service.
            return self._result(
                request,
                snapshot,
                status="unresolved",
                reasons=(Reason.MISSING_MAPPING,),
                locality=chosen,
                evidence_references=references,
            ), snapshot
        assignment = area.assignments[0]
        return self._result(
            request,
            snapshot,
            status="resolved",
            locality=chosen,
            branch_id=assignment.branch_id,
            route_id=assignment.route_id,
            zone_id=assignment.zone_id,
            evidence_references=references,
        ), snapshot

    @staticmethod
    def _result(
        request: GeoResolutionRequest, snapshot: CompanyGeoSnapshot | None, **fields
    ) -> GeoResolution:
        return GeoResolution(
            draft_id=request.order.draft_id,
            input_fingerprint=GeoResolution.fingerprint_for(
                request.order, country_code=request.country_context
            ),
            evaluated_at=datetime.now(UTC),
            mapping_version=snapshot.mapping_version if snapshot else None,
            **fields,
        )
