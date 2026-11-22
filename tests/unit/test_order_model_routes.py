"""K1/K2 order model route chain: retry a rate-limited route once, then the next route; never
call a route that fails our checks. Stand-in calls only; no network."""

import pytest

from wasel_runtime.intake_turn import LAST_RESORT, ROUTES, Endpoint, TechnicalFailure


class Chain(Endpoint):
    def __init__(self, outcomes, refused=(), **kwargs):
        super().__init__("key", None, True, routes=ROUTES, **kwargs)
        self.outcomes, self.refused, self.calls, self.pauses = list(outcomes), refused, [], []
        self.pause = self.pauses.append

    def verify(self, model=None, provider=None, *, audit=False):
        if provider in self.refused:
            raise ValueError(
                "Selected route is not listed for zero-data-retention; no call allowed."
            )
        self.verified_at[(model, provider, audit)] = 10**12

    def _generate(self, messages, model, provider, **options):
        self.calls.append(provider)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return {"content": outcome}, {"route": provider}


def call(endpoint):
    return endpoint.generate([], proposal=True, timeout=5)


RATE = TechnicalFailure("Model request failed (HTTP 429). rate-limited upstream")
DOWN = TechnicalFailure("Model request failed (HTTP 503).")


def test_a_rate_limited_route_is_retried_once_after_a_pause():
    endpoint = Chain([RATE, "ok"])
    message, usage = call(endpoint)
    assert message == {"content": "ok"} and endpoint.calls == ["openai", "openai"]
    assert (
        endpoint.pauses == [3]
        and "openai: Model request failed (HTTP 429)" in usage["route_failures"][0]
    )


def test_after_the_retry_the_next_region_is_used():
    endpoint = Chain([RATE, RATE, "ok"])
    assert call(endpoint)[0] == {"content": "ok"}
    assert endpoint.calls == ["openai", "openai", "azure"]


def test_other_failures_move_on_without_waiting():
    endpoint = Chain([DOWN, "ok"])
    call(endpoint)
    assert endpoint.calls == ["openai", "azure"] and endpoint.pauses == []


def test_a_route_that_fails_our_checks_is_never_called():
    endpoint = Chain(["ok"], refused=("openai",))
    _, usage = call(endpoint)
    assert endpoint.calls == ["azure"] and "not usable" in usage["route_failures"][0]


def test_when_every_route_fails_the_turn_gets_one_technical_failure():
    endpoint = Chain([DOWN, DOWN, DOWN, DOWN])
    with pytest.raises(TechnicalFailure, match="All model routes failed"):
        call(endpoint)
    assert endpoint.calls == ["openai", "azure", "azure/eu", "azure/us"]


def test_the_last_resort_is_tried_only_when_turned_on():
    off = Chain([DOWN, DOWN, DOWN, DOWN])
    assert LAST_RESORT not in off.routes
    on = Chain([DOWN, DOWN, DOWN, DOWN, "haiku"], last_resort=LAST_RESORT)
    assert call(on)[0] == {"content": "haiku"} and on.calls[-1] == LAST_RESORT[1]


def test_the_startup_check_passes_on_the_first_usable_route():
    """SV42: one route marked unavailable never stops the service from starting."""
    endpoint = Chain([], refused=(ROUTES[0][1],))
    assert endpoint.verify_any() == ROUTES[1]


def test_the_startup_check_fails_with_every_reason_when_no_route_works():
    endpoint = Chain([], refused=tuple(provider for _, provider in ROUTES))
    with pytest.raises(TechnicalFailure, match="No order-model route is usable") as error:
        endpoint.verify_any()
    assert all(provider in str(error.value) for _, provider in ROUTES)


TRIMMED = {
    "address_evidence",
    "address_quality",
    "place_evidence",
    "place_presentation",
    "place_reference",
}


class _Sent(Exception):
    pass


class Captured(Endpoint):
    """The real request builder with the HTTP call replaced; returns the body it would send."""

    def __init__(self):
        super().__init__("key", None, True)
        self.verified_at[(self.model, self.provider, False)] = 10**12
        self.route_names[(self.model, self.provider)] = self.provider

    def send(self, monkeypatch, **options):
        import wasel_runtime.intake_turn as module

        bodies = []

        class Budget:
            def reserve(self, *args, **kwargs):
                return "attempt"

            def elapsed(self, *args):
                pass

        class Client:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def post(self, url, *, json, headers):
                bodies.append(json)
                raise _Sent

        self.budget = Budget()
        monkeypatch.setattr(module.httpx, "Client", Client)
        with pytest.raises(_Sent):
            self.generate([{"role": "system", "content": ""}], proposal=True, timeout=5, **options)
        return bodies[0]


def fields(body):
    return set(body["tools"][0]["function"]["parameters"]["properties"])


def test_collection_mode_sends_the_form_without_address_or_place_fields(monkeypatch):
    body = Captured().send(monkeypatch, intake_only=True)
    assert len(body["tools"]) == 1 and not fields(body) & TRIMMED and "changes" in fields(body)
    assert body["tools"][0]["function"]["parameters"]["required"] == ["changes"]


def test_the_full_chat_keeps_the_address_and_place_fields(monkeypatch):
    assert TRIMMED <= fields(Captured().send(monkeypatch))


def test_order_collection_tool_describes_when_to_send_the_summary(monkeypatch):
    body = Captured().send(monkeypatch, intake_only=True)
    rule = body["tools"][0]["function"]["parameters"]["properties"]["intent"]["description"]
    assert "name, phone, address and amount" in rule
    assert "more is coming" in rule
    assert "explicit current merchant statement that order entry is done" not in rule
