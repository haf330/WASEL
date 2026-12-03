"""Start the service with simulated models, for the release's browser and load tests.

Run inside the built runtime image (the release workflow mounts this folder read-only):

    python /release/simulated_serve.py --settings /app/deploy/playground.toml serve --auto-init

Every model call stays inside the process: the order model is a stand-in that answers at once,
and the case agent and its reply router run on their real code with an HTTP transport that never
leaves the container and answers "provider unavailable". No real model key is given to the
container, so these tests can never make a paid call. Pages, sign-in, the test chat, the webhook,
case opening and the background company run as in production; the agent's own turns fail
safely, as they would during a provider outage.
"""

import os
import sys

import httpx

from wasel_runtime import serve
from wasel_runtime.__main__ import main

# A placeholder so the live builders start; the transport below never sends it anywhere.
os.environ.setdefault("OPENROUTER_API_KEY", "simulated-no-network")


def _unavailable(request: httpx.Request) -> httpx.Response:
    return httpx.Response(503, json={"error": {"message": "simulated provider (release tests)"}})


OFFLINE = httpx.MockTransport(_unavailable)


class SimulatedModel:
    """Answers every model call with a fixed reply; never reaches a provider."""

    def generate(self, *args, **kwargs):
        return {"content": "ok"}, {}

    def verify_any(self):
        return None


serve.live_endpoint = lambda settings, credentials_file=None: SimulatedModel()
serve.live_geography = lambda settings, credentials_file=None: None
serve.pickup_factory = lambda settings: None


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
