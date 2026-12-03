"""Monitoring numbers for Grafana Cloud (owner, 2026-11-22, monitoring plan M1–M6).

The service turns its own records into numbers once a minute and sends them by OpenTelemetry,
the same standard that sends traces to Langfuse. Only counts and timings leave the machine, never
message text or names. Without the Grafana keys nothing is sent and the service runs as before.

- Counters and timings come from each finished step (span): steps by name, part and result,
  failures by catalog code, model cost and fallbacks.
- Gauges are read at each send: the heartbeat, workers, queues, "needs you", broken rules waiting
  for review, stuck cases, and the targets' burn (`targets`, the one definition of each target).
- `wasel_alerts_on` is 0 until the page's alerts switch (or, before any switch,
  `service.monitoring_alerts`) marks the service as really hosted;
  every alert rule in `deploy/grafana/monitoring.toml` requires it (plan M4).

`python -m wasel_runtime.monitoring grafana-load` puts the dashboard and alert rules from that
file into Grafana (plan M6).
"""

import base64
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from opentelemetry.metrics import CallbackOptions, Observation
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    MetricExporter,
    MetricReader,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor

log = logging.getLogger(__name__)

EVERY_SECONDS = 60
KEY_NAMES = ("GRAFANA_OTLP_ENDPOINT", "GRAFANA_INSTANCE_ID", "GRAFANA_OTLP_TOKEN")
LOAD_NAMES = ("GRAFANA_URL", "GRAFANA_SERVICE_TOKEN", "GRAFANA_ALERT_EMAIL")
SECONDS_BUCKETS = (0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 30, 60, 120, 300)
MAX_STEP_NAMES = 100  # keeps the number of series small (free plan: 10,000)
_NAME = re.compile(r"[a-z_]{1,40}")


def step_name(name: str, seen: set[str]) -> str:
    """A span's name as a metric label: the part before ':', and "other" past the cap."""
    base = name.split(":", 1)[0]
    if not _NAME.fullmatch(base):
        return "other"
    if base not in seen and len(seen) >= MAX_STEP_NAMES:
        return "other"
    seen.add(base)
    return base


class StepNumbers(SpanProcessor):
    """Counts each finished step. Never raises into the work being recorded."""

    def __init__(self, meter):
        self.stopped = False
        self._seen: set[str] = set()
        self._lock = threading.Lock()
        self.steps = meter.create_counter("wasel.steps", description="Finished steps")
        self.duration = meter.create_histogram(
            "wasel.step.duration", unit="s", description="Time each step took"
        )
        self.failures = meter.create_counter(
            "wasel.failures", description="Failed or refused steps by catalog code"
        )
        self.cost = meter.create_counter(
            "wasel.model.cost_usd", description="Model cost in US dollars"
        )
        self.fallbacks = meter.create_counter(
            "wasel.model.fallbacks", description="Model calls moved to another provider"
        )
        self.calls = meter.create_counter(
            "wasel.model.calls", description="Calls to one model provider, with every retry"
        )

    def on_start(self, span, parent_context=None) -> None:
        return None

    def on_end(self, span) -> None:
        if self.stopped:
            return
        try:
            self._record(span)
        except Exception:  # noqa: BLE001  numbers must never stop the work
            log.debug("step not counted", exc_info=True)

    def _record(self, span) -> None:
        attributes = dict(span.attributes or {})
        with self._lock:
            name = step_name(span.name, self._seen)
        layer = str(attributes.get("wasel.layer") or "unknown")
        result = str(attributes.get("wasel.result") or "ok")
        self.steps.add(1, {"step": name, "layer": layer, "result": result})
        if span.end_time and span.start_time:
            self.duration.record((span.end_time - span.start_time) / 1e9, {"step": name})
        code = attributes.get("wasel.failure.code")
        if code:
            self.failures.add(
                1, {"code": str(code), "who": str(attributes.get("wasel.failure.who") or "")}
            )
        provider = str(attributes.get("wasel.provider") or "unknown")
        if layer == "model_provider" and name == "model_call":
            # One provider's handling of one call, after its retries: the provider alert's
            # numbers, by provider (review 2026-11-22, finding 5).
            self.calls.add(1, {"provider": provider.casefold(), "result": result})
        cost = attributes.get("wasel.cost_usd")
        if cost is not None:
            try:
                value = float(cost)
            except (TypeError, ValueError):
                value = 0.0
            if value > 0:
                model = str(attributes.get("gen_ai.response.model") or "unknown")
                self.cost.add(value, {"model": model, "provider": provider})
        if attributes.get("wasel.fallback_from"):
            self.fallbacks.add(
                1, {"provider": provider, "from": str(attributes["wasel.fallback_from"])}
            )


@dataclass
class Snapshot:
    """Gauge values read once per send and shared by every gauge, so one send costs one read."""

    read: Callable[[], dict]
    max_age: float = EVERY_SECONDS / 2
    _value: dict | None = field(default=None, repr=False)
    _at: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    failures: int = 0

    def get(self) -> dict:
        with self._lock:
            if self._value is None or time.monotonic() - self._at > self.max_age:
                try:
                    self._value = self.read()
                except Exception:  # noqa: BLE001  a failed read sends only the heartbeat
                    self.failures += 1
                    log.warning("monitoring numbers not read", exc_info=True)
                    self._value = {}
                self._at = time.monotonic()
            return self._value


def service_numbers(service) -> dict:
    """The gauge values for one send, from `/health`, the case list and the targets."""
    from wasel_runtime import live_checks, releases, spaces, targets
    from wasel_runtime.case_views import case_views

    health = service.health()
    workers = {
        "order_worker": health["worker_running"],
        "draft_timer": health["draft_timer_running"],
    }
    if service.door.bursts is not None:
        workers["burst_timer"] = health["burst_timer_running"]
    if service.coordinator is not None:
        workers["coordination"] = health["coordination_running"]
    errors = sum(
        health[key] is not None for key in ("worker_error", "timer_error", "coordination_error")
    ) + (getattr(service, "insights_error", None) is not None)
    numbers = {
        "workers": {name: int(bool(on)) for name, on in workers.items()},
        "errors": errors,
        "queues": {
            "burst_people": health["pending_burst_people"],
            "turn_workers": health["active_turn_workers"],
            "coordination_wakes": health["pending_coordination_wakes"],
            "unsent_messages": health["unsent_coordination_messages"],
            "held_by_staff": health["held_by_staff"],
        },
        "needs_you": None,
        "rule_broken_waiting": None,
        "stuck_cases": None,
        "targets": {},
        "rollback_suggested": None,
    }
    cases = service.settings.service.monitoring_case_alerts
    if service.coordinator is not None and cases:
        rows = case_views(service)
        quality = live_checks.quality(service)
        numbers |= {
            "needs_you": sum(bool(r["needs_you"]) for r in rows),
            "rule_broken_waiting": len(quality["waiting"]),
            "stuck_cases": stuck_cases(service),
        }
        numbers |= waits(rows, service.clock())
        numbers |= spaces.alert_numbers(service)
    if cases:
        watched = releases.watch(service)  # release plan R5: the 24-hour watch
        numbers["rollback_suggested"] = int(bool(watched and watched["reasons"]))
    if service.tracing is not None:
        numbers["targets"] = targets.windows(
            service.settings.span_store, service.settings.application_database, service.clock()
        )
    return numbers


def waits(rows: list[dict], now) -> dict:
    """The longest wait of an open case for a person (hours) and the most overdue agent check
    of a case that needs no person (minutes); 0 when none."""
    needs = [
        now - (r["waiting_since"].get("Staff") or r["since"] or r["opened_at"])
        for r in rows
        if r["needs_you"]
    ]
    late = [
        now - r["next_check"]
        for r in rows
        if not r["needs_you"] and r.get("next_check") and r["next_check"] < now
    ]
    return {
        "needs_you_oldest_hours": max(needs).total_seconds() / 3600 if needs else 0.0,
        "overdue_oldest_minutes": max(late).total_seconds() / 60 if late else 0.0,
    }


def stuck_cases(service) -> int:
    """Open cases whose agent stalled or whose wake failed (the Insights meaning of stuck)."""
    from wasel_core.domain.coordination import CoordinationCase
    from wasel_runtime.insights import STUCK

    with service.database.transaction() as db:
        cases = [
            CoordinationCase.model_validate_json(raw)
            for (raw,) in db.execute(
                "SELECT payload FROM coordination_cases WHERE closed_at IS NULL"
            )
        ]
    return sum(case.is_open and case.flag_reason in STUCK for case in cases)


def _burn(numbers: dict, window: str) -> float | None:
    rows = (numbers.get("targets") or {}).get(window) or {}
    found = [row["burn"] for row in rows.values() if row["enough"]]
    return max(found) if found else None


# Each alert rule's value worked out from the service's own numbers, without Grafana (the alert
# drill and the Weekly review). None: the rule needs Grafana's history (rates over time).
LOCAL = {
    "service-stopped": lambda n: 0,
    "worker-stopped": lambda n: (
        sum(v == 0 for v in n.get("workers", {}).values()) + n.get("errors", 0)
    ),
    "provider-failing": lambda n: None,
    "spend-spike": lambda n: None,
    "rule-broken": lambda n: n.get("rule_broken_waiting"),
    "target-fast-burn": lambda n: _burn(n, "1h"),
    "consider-going-back": lambda n: n.get("rollback_suggested"),
    "needs-you-waiting": lambda n: n.get("needs_you_oldest_hours"),
    "checks-overdue": lambda n: n.get("overdue_oldest_minutes"),
    "target-burning": lambda n: _burn(n, "6h"),
    "quality-drift": lambda n: n.get("quality_drift"),
    "judge-trust": lambda n: None if n.get("judge_trust") is None else 0.9 - n["judge_trust"],
    "case-mix-moved": lambda n: n.get("untuned_kind_share"),
    "cost-per-solved": lambda n: n.get("cost_over_target_days"),
    "target-missed": lambda n: _burn(n, "24h"),
    "cases-stuck": lambda n: n.get("stuck_cases"),
    "messages-unsent": lambda n: (n.get("queues") or {}).get("unsent_messages"),
}


HISTORY = ("provider-failing", "spend-spike")  # rates over time: only Grafana has them


def local_alerts(numbers: dict, spec: dict | None = None) -> list[dict]:
    """Every alert rule in `deploy/grafana/monitoring.toml`, checked against the service's
    numbers now: its value, threshold and whether it would fire (ignoring the `for` wait and the
    alerts switch). Rules that need Grafana's history say so."""
    from wasel_runtime import grafana, metrics

    spec = spec or grafana.load()
    found = []
    for alert in spec.get("alert", []):
        value = LOCAL.get(alert["key"], lambda n: None)(numbers)
        found.append(
            {
                "key": alert["key"],
                "when": alert["when"],
                "summary": alert["summary"],
                "value": value,
                "above": alert["above"],
                "firing": value is not None and value > alert["above"],
                "local": value is not None,
                "grafana_only": alert["key"] in HISTORY,
                "check_first": metrics.alert_description(alert["key"]),
            }
        )
    return found


def add_gauges(meter, snapshot: Snapshot, *, alerts_on) -> None:
    """`alerts_on` is a bool or a function read at each send (the page's alerts switch)."""

    def gauge(name, description, values):
        def observe(_options: CallbackOptions):
            return [Observation(v, a) for v, a in values(snapshot.get())]

        meter.create_observable_gauge(name, callbacks=[observe], description=description)

    gauge("wasel.up", "1 while the service runs (the heartbeat)", lambda _: [(1, {})])
    gauge(
        "wasel.alerts_on",
        "1 when the service is really hosted",
        lambda _: [(int(bool(alerts_on() if callable(alerts_on) else alerts_on)), {})],
    )
    gauge(
        "wasel.worker_running",
        "1 when a worker or timer runs",
        lambda n: [(v, {"worker": k}) for k, v in n.get("workers", {}).items()],
    )
    gauge(
        "wasel.service_errors",
        "Workers or timers stopped by an error",
        lambda n: [(n["errors"], {})] if "errors" in n else [],
    )
    gauge(
        "wasel.queue",
        "Work waiting or in progress",
        lambda n: [(v, {"queue": k}) for k, v in n.get("queues", {}).items()],
    )
    for key, description in (
        ("needs_you", "Cases that need a person"),
        ("rule_broken_waiting", "Open cases whose broken message rule waits for review"),
        ("stuck_cases", "Open cases stuck (agent stalled or wake failed)"),
        ("rollback_suggested", "1 when the release watch suggests going back"),
        ("needs_you_oldest_hours", "Hours the longest-waiting case has waited for a person"),
        ("overdue_oldest_minutes", "Minutes the most overdue agent check is late"),
        ("quality_drift", "1 when the judge sample or fix held is 10 points below the release"),
        ("judge_trust", "The judge's last measured agreement with hand grades"),
        ("untuned_kind_share", "The week's largest share of a case kind not in tuning"),
        ("cost_over_target_days", "Days in a row with cost per solved case over target"),
    ):
        gauge(
            f"wasel.{key}",
            description,
            lambda n, key=key: [(n[key], {})] if n.get(key) is not None else [],
        )
    gauge(
        "wasel.target_events",
        "Events a target is judged on",
        lambda n: [
            (row["events"], {"target": t, "window": w})
            for w, rows in n.get("targets", {}).items()
            for t, row in rows.items()
        ],
    )
    gauge(
        "wasel.target_burn",
        "Bad share over the allowed share; only with enough events",
        lambda n: [
            (row["burn"], {"target": t, "window": w})
            for w, rows in n.get("targets", {}).items()
            for t, row in rows.items()
            if row["enough"]
        ],
    )


def grafana_exporter(environ=None, *, timeout: float = 10):
    """An OpenTelemetry HTTP metric export to Grafana Cloud, or None while the three keys are not
    all set. The endpoint is the stack's OTLP gateway, for example
    `https://otlp-gateway-prod-eu-west-2.grafana.net/otlp`."""
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter

    environ = os.environ if environ is None else environ
    endpoint, instance, token = (environ.get(name) for name in KEY_NAMES)
    if not endpoint or not instance or not token:
        return None
    basic = base64.b64encode(f"{instance}:{token}".encode()).decode()
    return OTLPMetricExporter(
        endpoint=f"{endpoint.rstrip('/')}/v1/metrics",
        headers={"Authorization": f"Basic {basic}"},
        timeout=timeout,
    )


class CountingMetricExporter(MetricExporter):
    """Wraps the Grafana exporter: a failed send is counted, never raised."""

    def __init__(self, inner):
        super().__init__(
            preferred_temporality=inner._preferred_temporality,
            preferred_aggregation=inner._preferred_aggregation,
        )
        self.inner, self.failures = inner, 0

    def export(self, metrics_data, timeout_millis: float = 10_000, **kwargs):
        from opentelemetry.sdk.metrics.export import MetricExportResult

        try:
            outcome = self.inner.export(metrics_data, timeout_millis=timeout_millis, **kwargs)
        except Exception:  # noqa: BLE001  sending numbers must never stop the work
            outcome = MetricExportResult.FAILURE
        if outcome != MetricExportResult.SUCCESS:
            self.failures += 1
        return outcome

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return self.inner.force_flush(timeout_millis)

    def shutdown(self, timeout_millis: float = 30_000, **kwargs) -> None:
        self.inner.shutdown(timeout_millis=timeout_millis, **kwargs)


@dataclass
class Monitoring:
    provider: MeterProvider
    snapshot: Snapshot
    steps: StepNumbers
    sender: CountingMetricExporter | None = None

    @property
    def send_failures(self) -> int:
        return self.sender.failures if self.sender else 0

    def stop(self) -> None:
        self.steps.stopped = True
        self.provider.shutdown()


def configure(
    read: Callable[[], dict],
    *,
    alerts_on,
    exporter=None,
    reader: MetricReader | None = None,
    every_seconds: float = EVERY_SECONDS,
) -> Monitoring:
    """Numbers sent by `exporter` every `every_seconds`, or collected by `reader` (tests)."""
    sender = None
    if reader is None:
        sender = CountingMetricExporter(exporter)
        reader = PeriodicExportingMetricReader(sender, export_interval_millis=every_seconds * 1000)
    provider = MeterProvider(
        resource=Resource.create({"service.name": "wasel"}),
        metric_readers=[reader],
        views=[
            View(
                instrument_name="wasel.step.duration",
                aggregation=ExplicitBucketHistogramAggregation(SECONDS_BUCKETS),
            )
        ],
    )
    meter = provider.get_meter("wasel")
    snapshot = Snapshot(read)
    add_gauges(meter, snapshot, alerts_on=alerts_on)
    return Monitoring(provider, snapshot, StepNumbers(meter), sender)


def for_service(service, environ=None) -> Monitoring | None:
    """Start sending for a service when `monitoring_grafana` is on and the keys are set."""
    options = service.settings.service
    if not options.monitoring_grafana:
        return None
    from wasel_runtime import controls

    exporter = grafana_exporter(environ)
    if exporter is None:
        return None
    found = configure(
        lambda: service_numbers(service),
        alerts_on=lambda: controls.alerts_on(service),
        exporter=exporter,
    )
    if service.tracing is not None:
        service.tracing.provider.add_span_processor(found.steps)
    return found


if __name__ == "__main__":
    from wasel_runtime.grafana import main

    raise SystemExit(main())
