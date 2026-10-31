"""One bounded geographic evaluation, preserving existing public contracts."""

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime

from pydantic import ValidationError

from wasel_core.domain.enums import GeoResolutionReason as Reason
from wasel_core.domain.geo import GeoResolution
from wasel_core.domain.geographic_evidence import GeoEvidenceRequest
from wasel_core.domain.geographic_resolution import GeoResolutionRequest
from wasel_core.geography.execution import (
    DependencyFailure,
    EvaluationContext,
    GeographicLimits,
    UsageAllowance,
    active_evaluation,
)
from wasel_core.geography.reasoning import (
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    Conclusion,
    GeographicReasoningModel,
    ReasoningTurn,
)
from wasel_core.ports.geographic_evidence import GeographicEvidenceProviderPort

FLOOR_DETAIL = re.compile(
    r"(?i)\b(?:floor|floors|etage|étage)\b\s*[:#-]?\s*\w*"
    r"|\b(?:\d+(?:st|nd|rd|th)?|first|second|third|fourth)\s+floor\b"
    r"|(?:ال)?طابق\s*\w*|الدور\s*\w*"
)


def overlaps_floor_detail(source: str, excerpt: str) -> bool:
    spans = [match.span() for match in FLOOR_DETAIL.finditer(source)]
    return any(
        start < floor_end and floor_start < start + len(excerpt)
        for floor_start, floor_end in spans
        for start in (match.start() for match in re.finditer(re.escape(excerpt), source))
    )


def parse_reasoning_turn(raw: str, *, allow_initial_clue_prefix: bool = False):
    """Accept safe duplicates or discard a premature plan after initial clues."""
    try:
        return ReasoningTurn.model_validate_json(raw), False
    except ValidationError as original:
        decoder = json.JSONDecoder()
        rest = raw.strip()
        values = []
        try:
            while rest and len(values) < 8:
                value, offset = decoder.raw_decode(rest)
                values.append(value)
                rest = rest[offset:].lstrip()
        except ValueError:
            raise original from None
        if rest or len(values) < 2:
            raise original
        if all(value == values[0] for value in values[1:]):
            return ReasoningTurn.model_validate(values[0]), True
        if allow_initial_clue_prefix and len(values) <= 3:
            try:
                turns = [ReasoningTurn.model_validate(value) for value in values]
            except ValidationError:
                raise original from None
            actions = [turn.action for turn in turns]
            if actions in (["clues", "lookup"], ["clues", "lookup", "finish"]):
                return turns[0], "premature_actions"
        raise original


class GeographicResolver:
    def __init__(
        self,
        model: GeographicReasoningModel,
        evidence: GeographicEvidenceProviderPort,
        *,
        limits: GeographicLimits | None = None,
        allowance: UsageAllowance | None = None,
        diagnostics: Callable[[dict], None] | None = None,
        attribution: Callable[[dict], None] | None = None,
        trace: Callable[[dict], None] | None = None,
    ) -> None:
        self.model = model
        self.evidence = evidence
        self.limits = limits or GeographicLimits()
        self.allowance = allowance
        self.diagnostics = diagnostics
        self.attribution = attribution
        self.trace = trace

    def _trace(self, event):
        if self.trace is not None:
            try:
                self.trace(event)
            except Exception:
                # Optional inspection must never change the geographic result.
                pass

    async def resolve_geography(self, request: GeoResolutionRequest) -> GeoResolution:
        result, _ = await self._resolve(request, None)
        return result

    async def resolve_with_context(
        self, request: GeoResolutionRequest, company_search, *, clue_search=None
    ):
        """Return the result and the actual company snapshot used to validate it."""
        return await self._resolve(request, company_search, clue_search)

    async def _resolve(self, request, company_search, clue_search=None):
        context = EvaluationContext(self.limits, self.allowance)
        token = active_evaluation.set(context)
        context.company_request = request
        context.trace_google = self._trace
        result = None
        diagnostic_failure = False
        try:
            async with asyncio.timeout(context.remaining()):
                result = await self._evaluate(request, context, company_search, clue_search)
        except (DependencyFailure, TimeoutError) as error:
            code = error.code if isinstance(error, DependencyFailure) else "evaluation_timeout"
            context.record("failure", code=code)
            self._trace({"kind": "failure", "code": code})
            result = self._technical_result(context.company_request, context, code)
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
            # Programming errors/cancellation remain visible, including in sinks.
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
                # Warn with a fixed safe code, never a path/exception containing data.
                import warnings

                warnings.warn("geographic_diagnostic_write_failed", RuntimeWarning, stacklevel=2)
        return result, context.company_request.company_geography

    async def _evaluate(
        self, request: GeoResolutionRequest, context: EvaluationContext, company_search, clue_search
    ):
        order = request.order
        geographic_input = {
            "original_address": order.original_address,
            "clarified_address": order.clarified_address,
            "map_link": str(order.map_link) if order.map_link else None,
            "country_context": request.country_context,
            "company_geography": (
                request.company_geography.model_dump(mode="json")
                if request.company_geography
                else None
            ),
        }
        self._trace(
            {
                "kind": "started",
                "evaluation_reference": context.reference,
                "prompt_version": PROMPT_VERSION,
                "company_geography": geographic_input["company_geography"],
            }
        )
        # No full order, identities, contact numbers, prices or credentials reach the model.
        clue_instruction = (
            """
Return exactly ONE JSON object per response. Never output multiple JSON objects.
Your FIRST action must be action="clues" and provide clues as exact text excerpts
from the supplied address. Set query, map_link, and conclusion to null for this action.
Classify each excerpt as broad_area, specific_area, street, landmark, or other.
Use other for floors, apartments, recipient names and delivery instructions that do
not help identify the location. Keep all relevant city, area, street and landmark
context. Never invent or rewrite a clue; select its original_address or
clarified_address source. Code uses these excerpts for company searching and builds
the Google text query from all geographic excerpts together. On later actions use
clues=null. A candidate match does not establish geographic truth. For a resolved
finish, provide clue_relationships for area clues using their zero-based indices in
area_clue_matches. Classify each as same_area, broader_context, conflict or uncertain.
For a different or unmatched candidate, cite actual geographic finding references
supporting the relationship; an input or company candidate alone does not establish
the geographic relationship. A conflict or uncertain relationship cannot be treated
as resolved. Never claim a landmark location or relationship absent from the finding.
Reason over all evidence together; location wording and a single hit do not prove it.
"""
            if clue_search is not None
            else ""
        )
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT + clue_instruction},
            {"role": "user", "content": json.dumps(geographic_input, ensure_ascii=False)},
        ]
        available = {"input:original_address"}
        if order.clarified_address:
            available.add("input:clarified_address")
        if request.company_geography:
            available.update(request.company_geography.source_references)
            available.update(a.reference for a in request.company_geography.areas)
        if request.country_context:
            available.add("input:country_context")
        # Expose the exact input reference vocabulary. An instruction to cite
        # available IDs is unusable if those IDs are hidden from the model.
        messages[1]["content"] = json.dumps(
            geographic_input | {"available_evidence_references": sorted(available)},
            ensure_ascii=False,
        )
        # Context holds a validated checkpoint, never an unvalidated model fragment.
        context.checkpoint = None
        looked_up: set[str] = set()
        clues_ready = clue_search is None
        geographic_query = None
        area_clue_matches = []
        text_searched = False
        evidence_finding_refs = set()
        while True:
            context.start_model()
            raw = await self.model.complete(messages, context)
            try:
                turn, repeated = parse_reasoning_turn(
                    raw, allow_initial_clue_prefix=not clues_ready
                )
                if repeated:
                    raw = turn.model_dump_json()
                    self._trace(
                        {
                            "kind": "discarded_premature_actions"
                            if repeated == "premature_actions"
                            else "normalized_identical_actions"
                        }
                    )
                self._trace({"kind": "model_action", "action": turn.model_dump(mode="json")})
                if not clues_ready:
                    if turn.action != "clues" or turn.clues is None:
                        raise ValueError("address_clues_required")
                    for clue in turn.clues:
                        source = getattr(order, clue.source)
                        if not clue.text.strip() or source is None or clue.text not in source:
                            raise ValueError("address_clue_not_in_source")
                    relevant = [clue for clue in turn.clues if clue.kind != "other"]
                    if any(
                        overlaps_floor_detail(getattr(order, clue.source), clue.text)
                        for clue in relevant
                    ):
                        raise ValueError("non_geographic_floor_in_clue")
                    geographic_query = (
                        ", ".join(dict.fromkeys(clue.text for clue in relevant)) or None
                    )
                    if geographic_query and len(geographic_query) > 2000:
                        raise ValueError("address_clues_too_long")
                    areas = [
                        clue for clue in relevant if clue.kind in {"broad_area", "specific_area"}
                    ]
                    if len(areas) > 8 or any(
                        len(clue.text) > 160 or len(clue.text.split()) > 8 for clue in areas
                    ):
                        raise ValueError("address_clues_search_limit")
                    initial_refs = {area.reference for area in request.company_geography.areas}
                    snapshot, matches = clue_search(request, areas)
                    if len(matches) != len(areas):
                        raise ValueError("invalid_clue_search")
                    request = GeoResolutionRequest.model_validate(
                        request.model_dump() | {"company_geography": snapshot}
                    )
                    context.company_request = request
                    available.update(snapshot.source_references)
                    available.update(area.reference for area in snapshot.areas)
                    area_clue_matches = [
                        {
                            "index": index,
                            "clue": clue.model_dump(mode="json"),
                            "candidate_references": sorted(refs),
                        }
                        for index, (clue, refs) in enumerate(zip(areas, matches, strict=True))
                    ]
                    clues_ready = True
                    self._trace(
                        {
                            "kind": "address_clues",
                            "clues": [c.model_dump(mode="json") for c in turn.clues],
                            "area_clue_matches": area_clue_matches,
                            "company_geography": snapshot.model_dump(mode="json"),
                        }
                    )
                    messages.append({"role": "assistant", "content": raw})
                    messages.append(
                        {
                            "role": "user",
                            "content": json.dumps(
                                {
                                    "company_geography_after_clues": snapshot.model_dump(
                                        mode="json"
                                    ),
                                    "area_clue_matches": area_clue_matches,
                                    "available_evidence_references": sorted(available),
                                },
                                ensure_ascii=False,
                            ),
                        }
                    )
                    needs_evidence_now = not snapshot.areas or any(
                        not item["candidate_references"]
                        or bool(set(item["candidate_references"]) - initial_refs)
                        for item in area_clue_matches
                        if item["clue"]["kind"] == "specific_area"
                    )
                    if needs_evidence_now and geographic_query:
                        self._trace({"kind": "specific_clue_gate", "action": "lookup"})
                        turn = ReasoningTurn(action="lookup", query=geographic_query)
                        raw = turn.model_dump_json()
                    else:
                        continue
                if turn.action == "clues":
                    raise ValueError("duplicate_address_clues")
                if turn.action == "finish":
                    conclusion = self._complete_assignment(request, turn.conclusion)
                    result = self._result(request, conclusion)
                    if not request.accepts_result(result):
                        raise ValueError("result_constraint_violation")
                    if not set(result.evidence_references) <= available:
                        raise ValueError("unknown_evidence_reference")
                    selected_area_refs = {
                        area.reference
                        for area in (
                            request.company_geography.areas if request.company_geography else ()
                        )
                        if area.reference in result.evidence_references
                        and any(assignment.supports(result) for assignment in area.assignments)
                    }
                    relationships = {
                        item.clue_index: item for item in (turn.clue_relationships or ())
                    }
                    if (
                        len(relationships) != len(turn.clue_relationships or ())
                        or any(index >= len(area_clue_matches) for index in relationships)
                        or any(
                            not set(item.evidence_references) <= available
                            for item in relationships.values()
                        )
                    ):
                        raise ValueError("invalid_clue_relationships")
                    gate_details = []
                    for item in area_clue_matches:
                        refs = set(item["candidate_references"])
                        relationship = relationships.get(item["index"])
                        direct = bool(refs.intersection(selected_area_refs))
                        cited = set(relationship.evidence_references) if relationship else set()
                        supported = (
                            bool(cited & evidence_finding_refs)
                            and cited <= available
                            and cited <= set(result.evidence_references)
                        )
                        if relationship and relationship.relationship in {"conflict", "uncertain"}:
                            decision = relationship.relationship
                        elif direct:
                            decision = "direct_candidate"
                        elif (
                            relationship
                            and relationship.relationship in {"same_area", "broader_context"}
                            and supported
                        ):
                            decision = "evidence_linked_relationship"
                        else:
                            decision = "unsupported_relationship"
                        gate_details.append(
                            item
                            | {
                                "relationship": relationship.model_dump(mode="json")
                                if relationship
                                else None,
                                "decision": decision,
                            }
                        )
                    unsupported_specific = any(
                        item["decision"] in {"conflict", "uncertain", "unsupported_relationship"}
                        for item in gate_details
                    )
                    if clue_search is not None:
                        self._trace({"kind": "clue_relationship_gate", "clues": gate_details})
                    needs_evidence = unsupported_specific or (
                        request.company_geography is not None
                        and not request.company_geography.areas
                    )
                    if (
                        clue_search is not None
                        and needs_evidence
                        and geographic_query
                        and not text_searched
                    ):
                        self._trace({"kind": "specific_clue_gate", "action": "lookup"})
                        turn = ReasoningTurn(action="lookup", query=geographic_query)
                        raw = turn.model_dump_json()
                    elif result.status.value == "resolved" and unsupported_specific:
                        self._trace({"kind": "specific_clue_gate", "action": "unresolved"})
                        result = self._result(
                            request,
                            Conclusion(
                                status="unresolved",
                                country_code=result.country_code,
                                reasons=(Reason.AMBIGUOUS_DESTINATION,),
                            ),
                        )
                        context.checkpoint = result
                        return result
                    else:
                        context.checkpoint = result
                        return result
                if turn.conclusion is not None:
                    partial = self._result(request, turn.conclusion)
                    if partial.status.value == "resolved" or not request.accepts_result(partial):
                        raise ValueError("invalid_partial_checkpoint")
                    if not set(partial.evidence_references) <= available:
                        raise ValueError("unknown_evidence_reference")
                    context.checkpoint = partial
                evidence_request = GeoEvidenceRequest(
                    query=(
                        geographic_query
                        if clue_search is not None and turn.query is not None
                        else turn.query
                    ),
                    map_link=turn.map_link,
                    country_context=request.country_context,
                    result_limit=self.limits.findings,
                )
                if turn.map_link is not None and str(evidence_request.map_link) != (
                    str(order.map_link) if order.map_link else None
                ):
                    raise ValueError("lookup_link_must_equal_supplied_link")
                if evidence_request.fingerprint() in looked_up:
                    raise ValueError("duplicate_lookup_within_evaluation")
            except (ValidationError, ValueError) as error:
                # Only safe error codes/field names, never echoed values/raw completions.
                code = "invalid_model_output"
                if isinstance(error, ValidationError):
                    code += ":" + ",".join(str(e["type"]) for e in error.errors())[:200]
                elif str(error) in {
                    "result_constraint_violation",
                    "unknown_evidence_reference",
                    "invalid_partial_checkpoint",
                    "lookup_link_must_equal_supplied_link",
                    "duplicate_lookup_within_evaluation",
                    "address_clues_required",
                    "address_clue_not_in_source",
                    "address_clues_too_long",
                    "address_clues_search_limit",
                    "non_geographic_floor_in_clue",
                    "invalid_clue_search",
                    "duplicate_address_clues",
                    "invalid_clue_relationships",
                }:
                    code += ":" + str(error)
                self._trace({"kind": "invalid_action", "code": code})
                if context.corrections >= self.limits.output_corrections:
                    raise DependencyFailure("invalid_model_output") from None
                context.corrections += 1
                messages.append(
                    {
                        "role": "user",
                        "content": json.dumps(
                            {
                                "validation_error": code,
                                "available_evidence_references": sorted(available),
                                "instruction": "Use only available reference IDs.",
                            }
                        ),
                    }
                )
                continue
            messages.append({"role": "assistant", "content": raw})
            context.start_lookup()
            looked_up.add(evidence_request.fingerprint())
            if evidence_request.query is not None:
                text_searched = True
            try:
                async with asyncio.timeout(
                    context.remaining(
                        self.limits.evidence_seconds * (self.limits.evidence_retries + 1)
                    )
                ):
                    report = await self.evidence.lookup_evidence(evidence_request)
                if not report.matches_request(evidence_request):
                    raise DependencyFailure("invalid_evidence_binding")
                available.update(f.reference for f in report.findings)
                payload = report.model_dump(mode="json")
                self._trace(
                    {
                        "kind": "evidence_result",
                        "request": evidence_request.model_dump(mode="json"),
                        "status": report.status.value,
                        "reason": report.reason,
                        "findings": [f.model_dump(mode="json") for f in report.findings],
                        "sources": list(context.source_attributions.values()),
                    }
                )
                if company_search is not None and report.findings:
                    snapshot = company_search(request, report.findings)
                    evidence_finding_refs.update(finding.reference for finding in report.findings)
                    request = GeoResolutionRequest.model_validate(
                        request.model_dump() | {"company_geography": snapshot}
                    )
                    context.company_request = request
                    self._trace(
                        {
                            "kind": "company_research",
                            "company_geography": request.company_geography.model_dump(mode="json"),
                        }
                    )
                    available.update(request.company_geography.source_references)
                    available.update(a.reference for a in request.company_geography.areas)
                    payload = payload | {
                        "company_geography_after_evidence": request.company_geography.model_dump(
                            mode="json"
                        ),
                        "available_evidence_references": sorted(available),
                    }
                context.record(
                    "evidence",
                    status=report.status.value,
                    findings=len(report.findings),
                    provider="google" if report.provider == "google" else "other",
                )
            except (DependencyFailure, TimeoutError) as error:
                code = error.code if isinstance(error, DependencyFailure) else "evidence_timeout"
                context.record("evidence", status="failed", code=code)
                payload = {"status": "temporarily_unavailable", "reason": code, "findings": []}
                self._trace(
                    {
                        "kind": "evidence_result",
                        "request": evidence_request.model_dump(mode="json"),
                        "status": "temporarily_unavailable",
                        "reason": code,
                        "findings": [],
                        "sources": [],
                    }
                )
            # Evidence is explicitly untrusted input. It is not inserted as system text.
            messages.append(
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "evidence_request": evidence_request.model_dump(mode="json"),
                            "evidence": payload,
                        }
                    ),
                }
            )

    @staticmethod
    def _complete_assignment(request: GeoResolutionRequest, conclusion: Conclusion) -> Conclusion:
        """Fill missing routing IDs only for one cited area with one complete assignment."""
        snapshot = request.company_geography
        if conclusion.status.value != "resolved" or snapshot is None:
            return conclusion
        cited = [
            area for area in snapshot.areas if area.reference in conclusion.evidence_references
        ]
        if len(cited) != 1 or len(cited[0].assignments) != 1:
            return conclusion
        assignment = cited[0].assignments[0]
        if not assignment.branch_id or not assignment.route_id:
            return conclusion
        if any(
            getattr(conclusion, field) is not None
            and getattr(conclusion, field) != getattr(assignment, field)
            for field in ("branch_id", "route_id", "zone_id")
        ):
            return conclusion
        return conclusion.model_copy(
            update={
                "branch_id": conclusion.branch_id or assignment.branch_id,
                "route_id": conclusion.route_id or assignment.route_id,
            }
        )

    @staticmethod
    def _result(request: GeoResolutionRequest, conclusion: Conclusion) -> GeoResolution:
        return GeoResolution(
            draft_id=request.order.draft_id,
            input_fingerprint=GeoResolution.fingerprint_for(
                request.order, country_code=request.country_context
            ),
            evaluated_at=datetime.now(UTC),
            mapping_version=(
                request.company_geography.mapping_version if request.company_geography else None
            ),
            **conclusion.model_dump(),
        )

    def _technical_result(self, request, context, code):
        checkpoint = getattr(context, "checkpoint", None)
        if checkpoint is not None and code != "invalid_model_output":
            return checkpoint
        unavailable = code in {"temporarily_unavailable", "model_timeout", "missing_credentials"}
        partial = {}
        if checkpoint is not None:
            partial = {
                key: getattr(checkpoint, key)
                for key in (
                    "locality",
                    "country_code",
                    "branch_id",
                    "route_id",
                    "zone_id",
                    "evidence_references",
                )
            }
        return self._result(
            request,
            Conclusion(
                status="failed",
                reasons=(Reason.PROVIDER_UNAVAILABLE if unavailable else Reason.LOOKUP_ERROR,),
                **partial,
            ),
        )


def configuration_fingerprint(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
