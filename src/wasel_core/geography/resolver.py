"""One bounded geographic evaluation, preserving existing public contracts."""

import asyncio
import hashlib
import json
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


class GeographicResolver:
    def __init__(
        self,
        model: GeographicReasoningModel,
        evidence: GeographicEvidenceProviderPort,
        *,
        limits: GeographicLimits | None = None,
        allowance: UsageAllowance | None = None,
        diagnostics: Callable[[dict], None] | None = None,
    ) -> None:
        self.model = model
        self.evidence = evidence
        self.limits = limits or GeographicLimits()
        self.allowance = allowance
        self.diagnostics = diagnostics

    async def resolve_geography(self, request: GeoResolutionRequest) -> GeoResolution:
        context = EvaluationContext(self.limits, self.allowance)
        token = active_evaluation.set(context)
        result = None
        diagnostic_failure = False
        try:
            async with asyncio.timeout(context.remaining()):
                result = await self._evaluate(request, context)
        except (DependencyFailure, TimeoutError) as error:
            code = error.code if isinstance(error, DependencyFailure) else "evaluation_timeout"
            context.record("failure", code=code)
            result = self._technical_result(request, context, code)
        finally:
            active_evaluation.reset(token)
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
        return result

    async def _evaluate(self, request: GeoResolutionRequest, context: EvaluationContext):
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
        # No full order, identities, contact numbers, prices or credentials reach the model.
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(geographic_input, ensure_ascii=False)},
        ]
        available = {"input:original_address"}
        if order.clarified_address:
            available.add("input:clarified_address")
        if request.company_geography:
            available.update(request.company_geography.source_references)
            available.update(a.reference for a in request.company_geography.areas)
        # Context holds a validated checkpoint, never an unvalidated model fragment.
        context.checkpoint = None
        looked_up: set[str] = set()
        while True:
            context.start_model()
            raw = await self.model.complete(messages, context)
            try:
                turn = ReasoningTurn.model_validate_json(raw)
                if turn.action == "finish":
                    result = self._result(request, turn.conclusion)
                    if not request.accepts_result(result):
                        raise ValueError("result_constraint_violation")
                    if not set(result.evidence_references) <= available:
                        raise ValueError("unknown_evidence_reference")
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
                    query=turn.query,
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
                if context.corrections >= self.limits.output_corrections:
                    raise DependencyFailure("invalid_model_output") from None
                context.corrections += 1
                # Only safe error codes/field names, never echoed values/raw completions.
                code = "invalid_model_output"
                if isinstance(error, ValidationError):
                    code += ":" + ",".join(str(e["type"]) for e in error.errors())[:200]
                messages.append({"role": "user", "content": code + "; correct your next action."})
                continue
            context.start_lookup()
            looked_up.add(evidence_request.fingerprint())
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
