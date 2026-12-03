"""Cancellable bounded JSON transport. No redirects, proxy environment or hidden retries."""

import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import nullcontext
from decimal import Decimal
from urllib.parse import urlsplit

import httpx

from wasel_core import tracing
from wasel_core.failures import MAP_SERVICE
from wasel_core.geography.execution import DependencyFailure, EvaluationContext

ALLOWED_ORIGINS = {
    "https://openrouter.ai",
    "https://places.googleapis.com",
    "https://maps.googleapis.com",
    "https://mapstools.googleapis.com",
}
MAX_RESPONSE_BYTES = 1_000_000


class JsonHTTP:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        before_request: Callable[[str, str], None] | None = None,
    ) -> None:
        self.client = client
        self.before_request = before_request

    async def request(
        self,
        method: str,
        url: str,
        *,
        context: EvaluationContext,
        timeout: float,
        upper_usd: Decimal,
        headers: dict | None = None,
        body: dict | None = None,
        params: dict | None = None,
        reported_cost: Callable[[dict], Decimal | None] | None = None,
    ) -> dict:
        parts = urlsplit(url)
        if (
            f"{parts.scheme}://{parts.netloc}" not in ALLOWED_ORIGINS
            or parts.username
            or parts.password
            or parts.fragment
        ):
            raise ValueError("unapproved_provider_origin")
        allowance = context.allowance
        if allowance is None:
            raise ValueError("a shared usage allowance is required before network dispatch")
        if self.before_request is not None:
            self.before_request(method, url)
        try:
            reservation = allowance.reserve(upper_usd)
        except (OSError, sqlite3.Error):
            raise DependencyFailure("usage_ledger_unavailable") from None
        timeout = min(timeout, context.remaining())
        if parts.hostname != "openrouter.ai":
            context.evidence_http_requests += 1
        started = time.monotonic()
        # Tracing 2c: map-service calls are their own step; a model call's HTTP status goes on
        # its try (step 2b). Query parameters are never recorded (they can carry keys).
        traced = (
            tracing.step(
                f"http:{parts.hostname}",
                layer="geography",
                **{"http.request.method": method, "url.path": parts.path},
            )
            if parts.hostname != "openrouter.ai"
            else nullcontext(tracing.current())
        )
        with traced as span:
            try:
                reply = await self._send(
                    span,
                    method,
                    url,
                    parts,
                    context,
                    timeout,
                    upper_usd,
                    headers,
                    body,
                    params,
                    started,
                )
                if reported_cost is not None and reservation is not None:
                    actual = reported_cost(reply)
                    if actual is not None:
                        try:
                            allowance.settle(reservation, actual)
                        except (OSError, sqlite3.Error):
                            raise DependencyFailure("usage_ledger_unavailable") from None
                return reply
            except DependencyFailure as failure:
                if parts.hostname != "openrouter.ai" and failure.code in MAP_SERVICE:
                    tracing.fail(span, failure, code=MAP_SERVICE[failure.code])
                raise

    async def _send(
        self, span, method, url, parts, context, timeout, upper_usd, headers, body, params, started
    ) -> dict:
        try:
            async with self.client.stream(
                method,
                url,
                headers=headers,
                json=body,
                params=params,
                timeout=timeout,
                follow_redirects=False,
            ) as response:
                span.set_attribute("http.response.status_code", response.status_code)
                if response.status_code in (408, 429, 500, 502, 503, 504):
                    raise DependencyFailure("temporarily_unavailable", temporary=True)
                if 300 <= response.status_code < 400:
                    raise DependencyFailure("provider_redirect_refused")
                if response.status_code in (401, 403):
                    raise DependencyFailure("provider_access_denied")
                if response.status_code >= 400:
                    raise DependencyFailure("unsupported_provider_request")
                buffer = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=65536):
                    buffer.extend(chunk)
                    if len(buffer) > MAX_RESPONSE_BYTES:
                        raise DependencyFailure("provider_response_too_large")
                try:
                    value = json.loads(buffer)
                except (ValueError, UnicodeDecodeError):
                    raise DependencyFailure("invalid_provider_json") from None
                if not isinstance(value, dict):
                    raise DependencyFailure("invalid_provider_shape")
                return value
        except httpx.RequestError:
            raise DependencyFailure("temporarily_unavailable", temporary=True) from None
        finally:
            context.record(
                "http",
                provider=parts.hostname,
                elapsed_seconds=time.monotonic() - started,
                reserved_upper_usd=str(upper_usd),
            )
