"""Start the service with simulated models, for the release's browser and load tests.

Run inside the built runtime image (the release workflow mounts this folder read-only):

    python /release/simulated_serve.py --settings /app/deploy/playground.toml serve --auto-init

Every model call stays inside the process. Order turns and readiness use synthetic keys.
The case agent and reply router run on their real code with an HTTP transport that answers
"provider unavailable". The container receives no real model keys.
"""

import os
import sys

import httpx

from wasel_runtime import model_readiness, serve
from wasel_runtime.__main__ import main
from wasel_runtime.grader_keys import model_key
from wasel_runtime.intake_turn import TechnicalFailure

DEMO_KEY = "simulated-no-network"
PERSONAL_KEY = "sk-or-v1-release-browser-fixture"
REJECT_DEMO = os.environ.get("WASEL_RELEASE_REJECT_DEMO_KEY") == "1"
os.environ["OPENROUTER_API_KEY"] = DEMO_KEY


def _unavailable(request: httpx.Request) -> httpx.Response:
    return httpx.Response(503, json={"error": {"message": "simulated provider (release tests)"}})


OFFLINE = httpx.MockTransport(_unavailable)


def _accepts(key: str | None) -> bool:
    return key == PERSONAL_KEY or (key == DEMO_KEY and not REJECT_DEMO)


def _probe(request: httpx.Request) -> httpx.Response:
    key = request.headers["Authorization"].removeprefix("Bearer ")
    if not _accepts(key):
        return httpx.Response(401, json={"error": {"code": 401}})
    return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})


class SimulatedReadiness(model_readiness.ModelReadiness):
    def __init__(self, endpoint):
        super().__init__(endpoint, transport=httpx.MockTransport(_probe))


class SimulatedModel:
    """Checks the session's selected key and replies without external calls."""

    key = DEMO_KEY
    readiness_route = ("fixture-model", "fixture-provider")
    route_names = {readiness_route: "Fixture Provider"}
    token_parameters = {readiness_route: "max_tokens"}

    def generate(self, messages, *, proposal, **kwargs):
        key = model_key(self.key)
        if not _accepts(key):
            raise TechnicalFailure("Simulated model request failed (HTTP 401).")
        if proposal:
            call = {
                "id": "fixture-proposal",
                "function": {
                    "name": "propose_order_changes",
                    "arguments": '{"changes":[],"response_language":"en"}',
                },
            }
            return {"tool_calls": [call]}, {}
        reply = "Who is receiving the parcel?" if key == PERSONAL_KEY else "ok"
        return {"content": reply}, {}

    def verify_any(self):
        return None


serve.live_endpoint = lambda settings, credentials_file=None: SimulatedModel()
serve.live_geography = lambda settings, credentials_file=None: None
serve.pickup_factory = lambda settings: None
model_readiness.ModelReadiness = SimulatedReadiness


def _coordinator(settings):
    from wasel_runtime.case_agent_model import live_case_coordinator

    options = settings.service
    if options.coordination_model_settings is None:
        return None
    return lambda store, messaging, company, policy, clock: live_case_coordinator(
        store,
        messaging,
        company,
        policy,
        options.coordination_model_settings,
        actor_reference=options.coordination_actor,
        clock=clock,
        transport=OFFLINE,
    )


serve.coordinator_factory = _coordinator

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
