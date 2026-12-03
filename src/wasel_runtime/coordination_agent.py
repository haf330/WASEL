"""Live models for the case investigator, through OpenRouter.

Uses its own settings file (`examples/coordination-decision.toml`), usage ledger and diagnostics.
No spending limit; every call's upper bound is recorded in the ledger, and every wake in the
diagnostics file and the case trace.
"""

import json
import os
import sqlite3
import threading
from copy import copy
from pathlib import Path

import httpx

from wasel_core import tracing
from wasel_core.coordination.agent import CaseCoordinator
from wasel_core.coordination.investigation.agent import (
    SCHEMAS,
    ModelCalls,
    investigation_coordinator,
)
from wasel_core.coordination.routing import ReplyRouter, RoutingDecision
from wasel_core.geography.execution import DependencyFailure, EvaluationContext
from wasel_runtime.geography.http import JsonHTTP
from wasel_runtime.geography.openrouter import OpenRouterModel, next_route_may_help
from wasel_runtime.geography.settings import GeoSettings, load_geo_settings
from wasel_runtime.geography.usage import UsageLedger
from wasel_runtime.grader_keys import model_key

# Span router cap: about three times the largest output seen in M123 (299 tokens).
ROUTER_MAX_OUTPUT_TOKENS = 900
ROUTER_AGREEING_TRIES = 3


def without_length_caps(value):
    """The schema sent to the provider, with each text's `maxLength` moved into its description.

    Strict providers enforce `maxLength` by stopping the text at the limit, mid-sentence: two
    driver requests ended "…tell us what you" and "…otherwise, let me." at exactly 160
    characters (2026-11-25). The limit stays in our own validation, which sends an over-long
    answer back to be shortened, so a person never gets a cut-off sentence."""
    if isinstance(value, list):
        return [without_length_caps(v) for v in value]
    if not isinstance(value, dict):
        return value
    value = {k: without_length_caps(v) for k, v in value.items()}
    limit = value.pop("maxLength", None)
    if limit is not None:
        rule = f"At most {limit} characters; end with a complete sentence."
        value["description"] = (
            f"{value['description']} {rule}" if value.get("description") else rule
        )
    return value


class LiveCoordinationModel:
    def __init__(
        self,
        settings: GeoSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        schema: dict,
        schema_name: str,
    ):
        # The first candidate is used; later ones are fallbacks when it fails on the provider's
        # side (owner, 2026-11-24: OpenAI, then Azure, then Claude Haiku; see
        # `next_route_may_help`).
        self.endpoints = settings.candidates
        self.endpoint = settings.candidates[0]
        self.transport = transport
        self.schema = without_length_caps(schema)
        self.schema_name = schema_name

    def with_schema(self, schema: dict, schema_name: str):
        """Per-call schema selection without changing another case's shared model instance."""
        selected = copy(self)
        selected.schema, selected.schema_name = without_length_caps(schema), schema_name
        return selected

    async def complete(self, messages: list[dict], context: EvaluationContext) -> str:
        key = os.environ.get("OPENROUTER_API_KEY", "")
        if not model_key(key):
            raise DependencyFailure("missing_credentials")
        with tracing.step(f"model_request:{self.schema_name}", layer="model_provider"):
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
                        # Tracing 2b: each provider route is a step; a fallback says from where.
                        with tracing.step(
                            "model_route",
                            layer="model_provider",
                            provider=endpoint.provider,
                            fallback_from=self.endpoints[number - 1].provider if number else None,
                        ) as route:
                            tracing.attempt(route, number + 1, of=len(self.endpoints))
                            return await model.complete(messages, context)
                    except DependencyFailure as failure:
                        if number == len(self.endpoints) - 1 or not next_route_may_help(failure):
                            raise
                raise DependencyFailure("temporarily_unavailable", temporary=True)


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
    allow_missing_key: bool = False,
) -> CaseCoordinator:
    """The case investigator on the live model; refuses unverified settings or no key."""
    settings = load_geo_settings(settings_path)
    if settings.pricing_checked_at is None or not settings.provider_terms_checked:
        raise ValueError("coordination model pricing and provider terms must be verified")
    if not allow_missing_key and not os.environ.get("OPENROUTER_API_KEY"):
        raise ValueError("missing_credentials: OPENROUTER_API_KEY required")
    ledger = UsageLedger(settings.usage_ledger, settings.total_usage_usd)
    report_lock = threading.Lock()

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
        with report_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as file:
                file.write(json.dumps(value, ensure_ascii=False) + "\n")
        if diagnostics is not None:
            diagnostics(value)

    # M156 (AM2): the memory writer only reads replies against a short point list, so it runs at
    # low reasoning like the router.
    low = settings.model_copy(
        update={
            "candidates": tuple(
                endpoint.model_copy(update={"reasoning_effort": "low"})
                for endpoint in settings.candidates
            )
        }
    )
    calls = ModelCalls(
        {
            name: LiveCoordinationModel(
                low if name == "write_memory" else settings,
                transport=transport,
                schema=schema.model_json_schema(),
                schema_name=f"investigation_{name}",
            )
            for name, schema in SCHEMAS.items()
        }
    )
    # The span router's answer is a short JSON object: its own output cap, with low
    # reasoning so the cap is not spent before the answer (M118). Reasoning counts toward it.
    router_settings = settings.model_copy(
        update={
            "candidates": tuple(
                endpoint.model_copy(
                    update={
                        "max_output_tokens": ROUTER_MAX_OUTPUT_TOKENS,
                        "reasoning_effort": "low",
                    }
                )
                for endpoint in settings.candidates
            )
        }
    )
    router = ReplyRouter(
        LiveCoordinationModel(
            router_settings,
            transport=transport,
            schema=RoutingDecision.model_json_schema(),
            schema_name="coordination_reply_route",
        ),
        # M124: Luna for every reply, three agreeing tries; no Decisions call.
        agreeing_tries=ROUTER_AGREEING_TRIES,
        limits=settings.limits,
        allowance=ledger,
        diagnostics=report,
    )
    return investigation_coordinator(
        store,
        messaging,
        company,
        policy,
        clock,
        actor_reference=actor_reference,
        calls=calls,
        limits=settings.limits,
        allowance=ledger,
        router=router,
        diagnostics=report,
    )
