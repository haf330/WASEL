"""Live model for the merchant pickup conversation, through one OpenRouter endpoint.

Uses its own settings file (`examples/pickup-luna.toml`), usage ledger and diagnostics,
separate from geography. No spending limit (owner P13); every call's upper bound is
still recorded in the ledger and every merchant turn in the diagnostics file.
"""

import json
import os
import sqlite3
from pathlib import Path

import httpx

from wasel_core.geography.execution import DependencyFailure, EvaluationContext
from wasel_core.pickup.conversation import PickupConversation, PickupTurn
from wasel_core.pickup.coordinator import PickupCoordinator
from wasel_runtime.geography.http import JsonHTTP
from wasel_runtime.geography.openrouter import OpenRouterModel
from wasel_runtime.geography.settings import GeoSettings, load_geo_settings
from wasel_runtime.geography.usage import UsageLedger


class LivePickupModel:
    def __init__(self, settings: GeoSettings, *, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self.endpoint = settings.candidates[0]
        self.transport = transport

    async def complete(self, messages: list[dict], context: EvaluationContext) -> str:
        key = os.environ.get("OPENROUTER_API_KEY")
        if not key:
            raise DependencyFailure("missing_credentials")
        async with httpx.AsyncClient(
            trust_env=False, follow_redirects=False, transport=self.transport
        ) as client:
            model = OpenRouterModel(
                JsonHTTP(client),
                key,
                self.endpoint,
                schema=PickupTurn.model_json_schema(),
                schema_name="pickup_turn",
            )
            return await model.complete(messages, context)


def live_conversation(
    coordinator: PickupCoordinator,
    settings_path: Path,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    diagnostics=None,
) -> PickupConversation:
    """A conversation using the live model; refuses unverified settings or no key."""
    settings = load_geo_settings(settings_path)
    if settings.pricing_checked_at is None or not settings.provider_terms_checked:
        raise ValueError("pickup model pricing and provider terms must be verified")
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

    return PickupConversation(
        coordinator,
        LivePickupModel(settings, transport=transport),
        limits=settings.limits,
        allowance=ledger,
        diagnostics=report,
    )
