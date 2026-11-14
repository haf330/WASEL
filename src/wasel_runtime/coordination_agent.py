"""Live model for the coordination agent, through one OpenRouter endpoint.

Uses its own settings file (`examples/coordination-luna.toml`), usage ledger and diagnostics. No
spending limit; every call's upper bound is recorded in the ledger, and every wake in the
diagnostics file and the case trace.
"""

import json
import os
import sqlite3
from pathlib import Path

import httpx

from wasel_core.coordination.agent import CaseCoordinator, ToolLoopAgent
from wasel_core.coordination.decision import (
    DECISION_INSTRUCTIONS,
    DecisionAgent,
    InvestigationDecision,
)
from wasel_core.coordination.review import BlindConclusion, Reviewer, ReviewVerdict
from wasel_core.coordination.routing import ReplyRouter, RoutingDecision
from wasel_core.coordination.tools import AgentAction
from wasel_core.geography.execution import DependencyFailure, EvaluationContext
from wasel_runtime.geography.http import JsonHTTP
from wasel_runtime.geography.openrouter import OpenRouterModel
from wasel_runtime.geography.settings import GeoSettings, load_geo_settings
from wasel_runtime.geography.usage import UsageLedger


class LiveCoordinationModel:
    def __init__(
        self,
        settings: GeoSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        schema: dict | None = None,
        schema_name: str = "coordination_action",
    ):
        # The first candidate is used; later ones are fallbacks while it stays temporarily
        # unavailable (owner, 2026-11-12: the same model through another provider, for
        # upstream rate limits).
        self.endpoints = settings.candidates
        self.endpoint = settings.candidates[0]
        self.transport = transport
        self.schema = schema or AgentAction.model_json_schema()
        self.schema_name = schema_name

    async def complete(self, messages: list[dict], context: EvaluationContext) -> str:
        key = os.environ.get("OPENROUTER_API_KEY")
        if not key:
            raise DependencyFailure("missing_credentials")
        async with httpx.AsyncClient(
            trust_env=False, follow_redirects=False, transport=self.transport
        ) as client:
            for number, endpoint in enumerate(self.endpoints):
                if number:
                    context.start_model()
                    context.record(
                        "model_fallback", model=endpoint.model, provider=endpoint.provider
                    )
                model = OpenRouterModel(
                    JsonHTTP(client),
                    key,
                    endpoint,
                    schema=self.schema,
                    schema_name=self.schema_name,
                )
                try:
                    return await model.complete(messages, context)
                except DependencyFailure as failure:
                    if not failure.temporary or number == len(self.endpoints) - 1:
                        raise
            raise DependencyFailure("temporarily_unavailable", temporary=True)


class SwitchingModel:
    """Picks the response schema from the prompt in use, so one agent can run both stages."""

    def __init__(self, decision_model, step_model):
        self.decision_model, self.step_model = decision_model, step_model

    async def complete(self, messages: list[dict], context: EvaluationContext) -> str:
        model = (
            self.decision_model
            if messages[0]["content"] == DECISION_INSTRUCTIONS
            else self.step_model
        )
        return await model.complete(messages, context)


def live_reviewer(settings, *, transport=None) -> Reviewer:
    """The reviewer's model (M61), with a response schema for each of its two calls."""
    return Reviewer(
        LiveCoordinationModel(
            settings,
            transport=transport,
            schema=BlindConclusion.model_json_schema(),
            schema_name="coordination_review_blind",
        ),
        LiveCoordinationModel(
            settings,
            transport=transport,
            schema=ReviewVerdict.model_json_schema(),
            schema_name="coordination_review_compare",
        ),
    )


def live_coordinator(
    store,
    messaging,
    company,
    policy,
    settings_path: Path,
    *,
    actor_reference: str,
    clock=None,
    transport: httpx.AsyncBaseTransport | None = None,
    diagnostics=None,
    agent_kind: str = "tool_loop",
    reviewer_settings_path: Path | None = None,
) -> CaseCoordinator:
    """A coordinator using the live model; refuses unverified settings or no key."""
    settings = load_geo_settings(settings_path)
    if settings.pricing_checked_at is None or not settings.provider_terms_checked:
        raise ValueError("coordination model pricing and provider terms must be verified")
    if not os.environ.get("OPENROUTER_API_KEY"):
        raise ValueError("missing_credentials: OPENROUTER_API_KEY required")
    ledger = UsageLedger(settings.usage_ledger, settings.total_usage_usd)

    def report(value):
        try:
            reserved = str(ledger.reserved_usd)
        except sqlite3.Error:
            raise OSError("usage_diagnostic_unavailable") from None
        value = value | {
            "requested_model": settings.candidates[0].model,
            "reserved_campaign_usd": reserved,
        }
        path = settings.diagnostics_file
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(value, ensure_ascii=False) + "\n")
        if diagnostics is not None:
            diagnostics(value)

    def agent(messenger):
        if agent_kind in ("decision", "reviewed"):
            reviewer = None
            if agent_kind == "reviewed":
                reviewer_settings = (
                    load_geo_settings(reviewer_settings_path)
                    if reviewer_settings_path
                    else settings
                )
                reviewer = live_reviewer(reviewer_settings, transport=transport)
            return DecisionAgent(
                store,
                messenger,
                company,
                policy,
                # Until a proposal exists; then the step loop runs with its own schema.
                SwitchingModel(
                    LiveCoordinationModel(
                        settings,
                        transport=transport,
                        schema=InvestigationDecision.model_json_schema(),
                        schema_name="coordination_decision",
                    ),
                    LiveCoordinationModel(settings, transport=transport),
                ),
                limits=settings.limits,
                allowance=ledger,
                diagnostics=report,
                reviewer=reviewer,
                **({"clock": clock} if clock else {}),
            )
        return ToolLoopAgent(
            store,
            messenger,
            company,
            policy,
            LiveCoordinationModel(settings, transport=transport),
            limits=settings.limits,
            allowance=ledger,
            diagnostics=report,
            **({"clock": clock} if clock else {}),
        )

    return CaseCoordinator(
        store,
        messaging,
        company,
        policy,
        agent,
        actor_reference=actor_reference,
        router=ReplyRouter(
            LiveCoordinationModel(
                settings,
                transport=transport,
                schema=RoutingDecision.model_json_schema(),
                schema_name="coordination_reply_route",
            ),
            limits=settings.limits,
            allowance=ledger,
            diagnostics=report,
        ),
        **({"clock": clock} if clock else {}),
    )
