"""Monitoring and alerts (owner, 2026-11-22, plan M1–M6), on invented spans and cases whose
answers are known: the targets, the numbers sent to Grafana, the Grafana file and its loader, and
the operations page. Nothing here calls Grafana."""

import base64
import json
import re
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from uuid import uuid4

import httpx
import pytest
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from test_insights import Spans, proposal
from test_operations_case_views import NOW, saved  # noqa: F401  (fixture)
from test_service import MERCHANT, world  # noqa: F401  (fixture)

from wasel_runtime import grafana, monitoring, targets
from wasel_runtime.insights import load_spans

LATER = NOW + timedelta(minutes=30)
OTHER = MERCHANT.model_copy(update={"recipient_reference": "whatsapp:+96170000002"})


def by_key(lines):
    return {line["key"]: line for line in lines}


# Targets


def test_targets_count_bad_events_and_mark_too_few(tmp_path):
    path = tmp_path / "spans.sqlite3"
    spans = Spans(path)
    for n in range(10):  # 10 replies, 2 over 30 s: 20% against 5% allowed
        spans.add("burst_turn", 31_000 if n < 2 else 2_000, layer="conversation")
    for n in range(6):  # 6 model calls; one fell back and worked, one failed on every route
        root, trace = spans.add("agent_call", 5)
        model = {"trace": trace, "layer": "model_provider"}
        request, _ = spans.add(
            "model_request:decide", 5, parent=root, failure="x.y" if n == 0 else None, **model
        )
        for failed in (True, n == 0) if n in (0, 1) else (False,):  # each route: call and try
            failure = "x.y" if failed else None
            route, _ = spans.add("model_route", 5, parent=request, failure=failure, **model)
            call, _ = spans.add("model_call:decide", 5, parent=route, failure=failure, **model)
            spans.add("model_try", 5, parent=call, failure=failure, **model)
    geography, trace = spans.add("address_check", 5)  # a call with no route wrapper, one retry
    call, _ = spans.add("model_call:area", 5, trace=trace, parent=geography, layer="model_provider")
    spans.add("model_try", 5, trace=trace, parent=call, layer="model_provider", failure="x.y")
    spans.add("model_try", 5, trace=trace, parent=call, layer="model_provider")
    root, trace = spans.add("send", 5, layer="channel")
    spans.add("frinzo_send", 5, trace=trace, parent=root, layer="channel")  # the same send

    events = targets.span_events(load_spans(path, NOW - timedelta(hours=1), LATER))
    assert events["reply"].count(True) == 2 and len(events["reply"]) == 10
    assert events["model"] == [True, False, False, False, False, False, False]  # one per request
    assert events["send"] == [False]

    lines = by_key(targets.status(path, None, LATER))
    assert lines["reply"]["state"] == "missed" and lines["reply"]["bad"] == 2
    assert lines["model"]["state"] == "missed"  # 1 of 7 is 14%, over 2%
    assert lines["send"]["state"] == "too few" and lines["report"]["state"] == "too few"


def test_a_good_day_with_a_bad_hour_is_at_risk(tmp_path):
    path = tmp_path / "spans.sqlite3"
    spans = Spans(path)
    spans.at = int((LATER - timedelta(hours=20)).timestamp() * 1e9)
    for _ in range(400):
        spans.add("burst_turn", 1_000, layer="conversation")
    spans.at = int((LATER - timedelta(minutes=10)).timestamp() * 1e9)
    for n in range(10):  # the last hour: 8 of 10 slow (burn 16), the day: 8 of 410 (burn 0.4)
        spans.add("burst_turn", 40_000 if n < 8 else 1_000, layer="conversation")
    found = targets.windows(path, None, LATER)
    assert found["1h"]["reply"]["burn"] == 16.0 and found["24h"]["reply"]["burn"] < 1
    assert by_key(targets.status(path, None, LATER))["reply"]["state"] == "at risk"


def test_reports_are_timed_from_the_last_answer_before_them(saved):  # noqa: F811
    fast = saved.case
    slow = saved.opened("ORDER-2")  # on the same thread as ORDER-1
    alone = saved.opened("ORDER-3")
    saved.store.add_participant(slow.merchant_id, slow.case_id, saved.thread,
                                "merchant", at=NOW)  # fmt: skip
    for case, minutes in ((slow, 60), (fast, 115)):
        message, _ = saved.store.record_inbound(
            saved.thread, "answer", dedupe_key=str(uuid4()), at=NOW + timedelta(minutes=minutes)
        )
        saved.store.attach_inbound(case.merchant_id, case.case_id, message.message_id)
    for case in (fast, slow):
        proposal(saved, case, "pending", None)  # made at NOW + 2 h
    # ORDER-2's own answer came an hour before its report: late, although ORDER-1's answer on
    # the same thread came 5 min before it (review 2026-11-22, finding 7).
    proposal(saved, alone, "pending", None)  # no answer before it: not counted
    found = targets.report_events(
        saved.service.settings.application_database, NOW, NOW + timedelta(hours=3)
    )
    assert sorted(found) == [False, True]


# Numbers sent to Grafana


class StandIn:
    """A local OpenTelemetry endpoint standing in for Grafana Cloud's."""

    def __init__(self, status=200):
        self.requests, self.status = [], status
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.requests.append(
                    (self.path, {k.lower(): v for k, v in self.headers.items()}, body)
                )
                self.send_response(outer.status)
                self.end_headers()

            def log_message(self, *args):
                return None

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()


def numbers(reader) -> dict:
    found = {}
    for resource in reader.get_metrics_data().resource_metrics:
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                found[metric.name] = metric
    return found


def points(metric) -> list:
    return list(metric.data.data_points)


def test_steps_and_gauges_become_numbers():
    reader = InMemoryMetricReader()
    read = {
        "workers": {"order_worker": 1, "coordination": 0},
        "errors": 0,
        "queues": {"unsent_messages": 2},
        "needs_you": 3,
        "rule_broken_waiting": 1,
        "stuck_cases": 0,
        "targets": {
            "1h": {"reply": {"events": 3, "enough": False}},
            "24h": {"reply": {"events": 9, "enough": True, "burn": 0.5}},
        },
    }
    found = monitoring.configure(lambda: read, alerts_on=False, reader=reader)
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(found.steps)
    tracer = tracer_provider.get_tracer("test")
    with tracer.start_as_current_span("model_call:decide") as span:
        span.set_attribute("wasel.layer", "model_provider")
        span.set_attribute("wasel.result", "failed")
        span.set_attribute("wasel.failure.code", "model_provider.timeout")
        span.set_attribute("wasel.provider", "azure")
        span.set_attribute("wasel.fallback_from", "openai")
        span.set_attribute("wasel.cost_usd", "0.012")
        span.set_attribute("gen_ai.response.model", "luna")
    got = numbers(reader)

    (step,) = points(got["wasel.steps"])
    assert dict(step.attributes) == {"step": "model_call", "layer": "model_provider",
                                     "result": "failed"}  # fmt: skip
    assert points(got["wasel.failures"])[0].attributes["code"] == "model_provider.timeout"
    assert points(got["wasel.model.cost_usd"])[0].value == pytest.approx(0.012)
    assert points(got["wasel.model.fallbacks"])[0].attributes["from"] == "openai"
    assert got["wasel.step.duration"].unit == "s"
    assert points(got["wasel.up"])[0].value == 1 and points(got["wasel.alerts_on"])[0].value == 0
    assert {p.attributes["worker"]: p.value for p in points(got["wasel.worker_running"])} == {
        "order_worker": 1,
        "coordination": 0,
    }
    assert points(got["wasel.needs_you"])[0].value == 3
    (burn,) = points(got["wasel.target_burn"])  # the 1h window has too few: not sent
    assert dict(burn.attributes) == {"target": "reply", "window": "24h"} and burn.value == 0.5
    assert len(points(got["wasel.target_events"])) == 2
    found.stop()


def test_provider_calls_are_counted_by_provider_so_one_failing_provider_shows():
    reader = InMemoryMetricReader()
    found = monitoring.configure(lambda: {}, alerts_on=False, reader=reader)
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(found.steps)
    tracer = tracer_provider.get_tracer("test")

    def call(provider, result, name="model_call:decide"):
        with tracer.start_as_current_span(name) as span:
            span.set_attribute("wasel.layer", "model_provider")
            span.set_attribute("wasel.result", result)
            span.set_attribute("wasel.provider", provider)

    for _ in range(6):
        call("azure", "failed")
    for n in range(94):
        call("OpenAI" if n % 2 else "openai", "ok")  # a reply's label may differ in case
    call("openai", "failed", name="model_try")  # a try inside a call is not another call
    got = {(dict(p.attributes)["provider"], dict(p.attributes)["result"]): p.value
           for p in points(numbers(reader)["wasel.model.calls"])}  # fmt: skip
    assert got == {("azure", "failed"): 6, ("openai", "ok"): 94}
    found.stop()


def test_the_alerts_gate_reads_the_latest_switch_value():
    assert grafana.GATE.startswith("last_over_time(wasel_alerts_on[")


def test_a_failed_read_still_sends_the_heartbeat():
    reader = InMemoryMetricReader()

    def broken():
        raise RuntimeError("storage locked")

    found = monitoring.configure(broken, alerts_on=True, reader=reader)
    got = numbers(reader)
    assert points(got["wasel.up"])[0].value == 1 and "wasel.needs_you" not in got
    assert found.snapshot.failures == 1
    found.stop()


def test_step_names_stay_few():
    seen: set[str] = set()
    assert monitoring.step_name("model_call:decide", seen) == "model_call"
    assert monitoring.step_name("Odd Name!", seen) == "other"
    for n in range(monitoring.MAX_STEP_NAMES):
        monitoring.step_name(f"step_{chr(97 + n % 26)}{chr(97 + n // 26)}", seen)
    assert monitoring.step_name("one_more", seen) == "other"


def test_numbers_reach_grafana_with_basic_auth_only_with_all_three_keys():
    assert monitoring.grafana_exporter({}) is None
    assert monitoring.grafana_exporter({"GRAFANA_OTLP_ENDPOINT": "https://x"}) is None
    stand_in = StandIn()
    try:
        exporter = monitoring.grafana_exporter(
            {
                "GRAFANA_OTLP_ENDPOINT": f"{stand_in.url}/otlp/",
                "GRAFANA_INSTANCE_ID": "123",
                "GRAFANA_OTLP_TOKEN": "token",
            },
            timeout=5,
        )
        found = monitoring.configure(lambda: {}, alerts_on=False, exporter=exporter)
        found.provider.force_flush(timeout_millis=5_000)
        found.stop()
    finally:
        stand_in.close()
    path, headers, body = stand_in.requests[0]
    assert path == "/otlp/v1/metrics"
    assert headers["authorization"] == "Basic " + base64.b64encode(b"123:token").decode()
    assert b"wasel.up" in body and found.send_failures == 0


def test_the_service_sends_nothing_without_keys_and_counts_failed_sends(saved, monkeypatch):  # noqa: F811
    for name in monitoring.KEY_NAMES:
        monkeypatch.delenv(name, raising=False)
    assert monitoring.for_service(saved.service) is None
    page = saved.client.get("/operations/system").text
    assert "Monitoring (Grafana)" in page
    assert "Targets, last 24 hours" in saved.client.get("/operations/health").text
    assert "off (no keys)" in page and "alerts off until the service is hosted" in page

    refusing = StandIn(status=400)  # Grafana refusing the numbers: counted, never raised
    try:
        found = monitoring.for_service(
            saved.service,
            {
                "GRAFANA_OTLP_ENDPOINT": refusing.url,
                "GRAFANA_INSTANCE_ID": "1",
                "GRAFANA_OTLP_TOKEN": "t",
            },
        )
        assert found is not None
        found.provider.force_flush(timeout_millis=5_000)
        assert found.send_failures >= 1
        read = found.snapshot.get()  # read from the real service
        assert found.snapshot.failures == 0 and read["workers"]["order_worker"] in (0, 1)
        found.stop()
    finally:
        refusing.close()


# The Grafana file and its loader


def emitted_names() -> set[str]:
    """The Prometheus names Grafana gives WASEL's numbers."""
    reader = InMemoryMetricReader()
    found = monitoring.configure(
        lambda: {
            "workers": {"w": 1},
            "errors": 0,
            "queues": {"q": 0},
            "needs_you": 0,
            "rule_broken_waiting": 0,
            "stuck_cases": 0,
            "rollback_suggested": 0,
            "needs_you_oldest_hours": 0,
            "overdue_oldest_minutes": 0,
            "quality_drift": 0,
            "judge_trust": 0.9,
            "untuned_kind_share": 0,
            "cost_over_target_days": 0,
            "targets": {"1h": {"reply": {"events": 9, "enough": True, "burn": 1}}},
        },
        alerts_on=True,
        reader=reader,
    )
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(found.steps)
    with tracer_provider.get_tracer("t").start_as_current_span("s") as span:
        span.set_attribute("wasel.failure.code", "a.b")
        span.set_attribute("wasel.cost_usd", 1)
        span.set_attribute("wasel.fallback_from", "x")
    with tracer_provider.get_tracer("t").start_as_current_span("model_call:x") as span:
        span.set_attribute("wasel.layer", "model_provider")
    names = set()
    for metric in numbers(reader).values():
        base = metric.name.replace(".", "_") + ("_seconds" if metric.unit == "s" else "")
        kind = type(metric.data).__name__
        if kind == "Sum":
            names.add(base + "_total")
        elif kind == "Histogram":
            names |= {base + "_bucket", base + "_sum", base + "_count"}
        else:
            names.add(base)
    found.stop()
    return names


def test_the_file_uses_only_numbers_the_app_sends_and_gates_every_alert():
    spec = grafana.load()
    known = emitted_names()
    queries = [q["expr"] for p in spec["panel"] for q in p["queries"]]
    queries += [a["expr"] for a in spec["alert"]]
    used = {name for expr in queries for name in re.findall(r"\bwasel_[a-z_]+", expr)}
    assert used and used <= known, used - known
    rules = [grafana.rule(a, "prom") for a in spec["alert"]]
    assert all(r["data"][0]["model"]["expr"].endswith(f"and on() ({grafana.GATE})") for r in rules)
    assert {a["key"] for a in spec["alert"]} >= {
        "service-stopped",
        "worker-stopped",
        "provider-failing",
        "spend-spike",
        "rule-broken",
    }
    assert {a["when"] for a in spec["alert"]} == {"now", "daily"}


def test_loading_creates_then_updates_and_keeps_the_email_out_of_the_file(tmp_path):
    spec = grafana.load()
    assert "@" not in json.dumps(spec)
    seen = []

    def answer(request):
        seen.append((request.method, request.url.path))
        if request.url.path == "/api/datasources":
            return httpx.Response(200, json=[{"type": "prometheus", "name": "grafanacloud-x-prom",
                                              "uid": "prom-1"}])  # fmt: skip
        if request.url.path == "/api/folders":
            return httpx.Response(412, json={})
        if request.method == "PUT" and request.url.path.endswith(
            (grafana.CONTACT, grafana.MORNING)
        ):
            return httpx.Response(404, json={})
        body = json.loads(request.content or b"{}")
        if request.url.path.endswith("rule-groups/wasel"):
            assert all(r["data"][0]["datasourceUid"] == "prom-1" for r in body["rules"])
        if request.url.path == "/api/v1/provisioning/contact-points":
            assert body["settings"]["addresses"] == "owner@example.test"
        return httpx.Response(200, json={})

    with httpx.Client(base_url="https://grafana.test", transport=httpx.MockTransport(answer)) as c:
        done = grafana.send(c, spec, "owner@example.test")
    assert done[0] == "/api/folders: already there"
    assert ("POST", "/api/v1/provisioning/contact-points") in seen
    assert ("POST", "/api/v1/provisioning/mute-timings") in seen
    assert ("PUT", "/api/v1/provisioning/policies") in seen


def test_the_load_command_needs_its_keys_and_can_dry_run(tmp_path, monkeypatch, capsys):
    for name in grafana.NAMES:
        monkeypatch.delenv(name, raising=False)
    assert grafana.main(["grafana-load", "--credentials", str(tmp_path / "none")]) == 2
    assert grafana.main(["grafana-load", "--dry-run"]) == 0
    assert "/api/dashboards/db" in capsys.readouterr().out
