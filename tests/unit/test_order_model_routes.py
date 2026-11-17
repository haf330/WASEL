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


def test_without_routes_the_old_main_and_backup_pair_is_unchanged():
    endpoint = Endpoint("key", None, True)
    assert endpoint.routes == ()


def test_the_startup_check_passes_on_the_first_usable_route():
    """SV42: one route marked unavailable never stops the service from starting."""
    endpoint = Chain([], refused=(ROUTES[0][1],))
    assert endpoint.verify_any() == ROUTES[1]


def test_the_startup_check_fails_with_every_reason_when_no_route_works():
    endpoint = Chain([], refused=tuple(provider for _, provider in ROUTES))
    with pytest.raises(TechnicalFailure, match="No order-model route is usable") as error:
        endpoint.verify_any()
    assert all(provider in str(error.value) for _, provider in ROUTES)
