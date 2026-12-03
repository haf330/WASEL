"""Bounded OpenRouter probes for hosted readiness and the grader's pasted key."""

import threading
import time

import httpx

CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
INTERVAL_SECONDS = 120


class ModelReadiness:
    def __init__(self, endpoint, *, transport=None):
        self.endpoint = endpoint
        self.transport = transport
        self._lock = threading.Lock()
        self._checked = None
        self._status = "checking"

    def probe(self, key: str | None) -> str:
        if not key:
            return "missing_key"
        # Startup already selected a route with supported settings and prices.
        model, provider = self.endpoint.readiness_route
        try:
            with httpx.Client(
                timeout=8, trust_env=False, follow_redirects=False, transport=self.transport
            ) as client:
                response = client.post(
                    CHAT_URL,
                    headers={"Authorization": f"Bearer {key}"},
                    json={
                        "model": model,
                        "provider": {
                            "order": [self.endpoint.route_names[(model, provider)]],
                            "allow_fallbacks": False,
                        },
                        self.endpoint.token_parameters[(model, provider)]: 32,
                        "messages": [{"role": "user", "content": "Reply OK."}],
                    },
                )
                try:
                    data = response.json()
                except ValueError:
                    data = {}
                error = data.get("error") if isinstance(data, dict) else None
                code = str(error.get("code", "")) if isinstance(error, dict) else ""
                status = response.status_code
                if status in (401, 403) or code in ("401", "403"):
                    return "key_rejected"
                if status == 402 or code == "402":
                    return "credits_needed"
                choices = data.get("choices") if isinstance(data, dict) else None
                if status == 200 and not error and isinstance(choices, list) and choices:
                    choice = choices[0]
                    if isinstance(choice, dict) and isinstance(choice.get("message"), dict):
                        if not choice.get("error") and choice.get("finish_reason") != "error":
                            return "ready"
        except httpx.HTTPError:
            pass
        return "provider_unavailable"

    def refresh(self) -> None:
        status = self.probe(self.endpoint.key)
        with self._lock:
            self._status = status
            self._checked = time.monotonic()

    def status(self) -> str:
        with self._lock:
            if (
                self._checked is not None
                and time.monotonic() - self._checked > 2 * INTERVAL_SECONDS
            ):
                return "check_stale"
            return self._status
