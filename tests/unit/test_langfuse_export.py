"""Tracing 2h (owner, 2026-11-20: Langfuse's free EU cloud): spans are sent to Langfuse over
OpenTelemetry HTTP only when both keys are set; a refused batch is counted, never raised."""

import base64
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from wasel_core import tracing
from wasel_runtime.tracing import configure, langfuse_exporter


class StandInLangfuse:
    """A local stand-in for Langfuse's OpenTelemetry endpoint."""

    def __init__(self, status=200, delays=()):
        self.requests, self.status, self.delays = [], status, list(delays)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if outer.delays:
                    time.sleep(outer.delays.pop(0))  # answers too late for this try
                outer.requests.append(
                    (self.path, {k.lower(): v for k, v in self.headers.items()}, body)
                )
                self.send_response(outer.status)
                self.end_headers()

            def log_message(self, *args):
                return None

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()


@pytest.fixture
def langfuse():
    stand_in = StandInLangfuse()
    yield stand_in
    stand_in.close()


def keys(url):
    return {
        "LANGFUSE_PUBLIC_KEY": "pk-lf-test",
        "LANGFUSE_SECRET_KEY": "sk-lf-test",
        "LANGFUSE_HOST": url,
    }


def test_nothing_is_sent_without_both_keys():
    assert langfuse_exporter({}) is None
    assert langfuse_exporter({"LANGFUSE_PUBLIC_KEY": "pk-lf-test"}) is None


def test_spans_go_to_langfuse_with_basic_auth_and_stay_in_the_local_store(tmp_path, langfuse):
    handle = configure(
        tmp_path / "spans.sqlite3",
        batch=False,
        record_content=True,
        export=langfuse_exporter(keys(langfuse.url), timeout=5),
    )
    try:
        with tracing.step("model_call:decide", layer="model_provider") as span:
            tracing.content(span, "input", "What happened?")
    finally:
        handle.stop()
    [(path, headers, body)] = langfuse.requests
    assert path == "/api/public/otel/v1/traces"
    expected = base64.b64encode(b"pk-lf-test:sk-lf-test").decode()
    assert headers["authorization"] == f"Basic {expected}"
    assert b"model_call:decide" in body and b"langfuse.observation.input" in body
    assert handle.store.recent()[0]["name"] == "model_call:decide"
    assert handle.export_failures == 0 and handle.recording_failures == 0


def test_a_refused_batch_is_counted_and_the_work_goes_on(tmp_path):
    refusing = StandInLangfuse(status=401)
    try:
        handle = configure(
            tmp_path / "spans.sqlite3",
            batch=False,
            export=langfuse_exporter(keys(refusing.url), timeout=2),
            export_pauses=(0.01, 0.01),
        )
        with tracing.step("turn", layer="conversation"):
            pass
        handle.stop()
    finally:
        refusing.close()
    assert handle.export_failures == 1 and handle.recording_failures == 0
    assert len(refusing.requests) == 3  # tried again twice before counting it
    assert handle.store.recent()[0]["name"] == "turn"


def test_a_batch_that_times_out_once_is_sent_again(tmp_path):
    """2026-11-29: a slow Langfuse answer used to lose the batch for good."""
    slow = StandInLangfuse(delays=[1.5])
    try:
        handle = configure(
            tmp_path / "spans.sqlite3",
            batch=False,
            export=langfuse_exporter(keys(slow.url), timeout=0.5),
            export_pauses=(0.01, 0.01),
        )
        with tracing.step("turn", layer="conversation"):
            pass
        handle.stop()
    finally:
        slow.close()
    assert handle.export_failures == 0 and handle.sender.retried == 1
    assert b"turn" in slow.requests[-1][2]


def test_serve_reads_only_the_langfuse_names_from_the_credentials_file(tmp_path, monkeypatch):
    from wasel_runtime.serve import LANGFUSE_NAMES, _load_names

    for name in (*LANGFUSE_NAMES, "OTHER_SECRET"):
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    env.write_text("LANGFUSE_PUBLIC_KEY=pk-lf-x\nLANGFUSE_SECRET_KEY='sk-lf-y'\nOTHER_SECRET=no\n")
    _load_names(env, LANGFUSE_NAMES)
    import os

    assert os.environ["LANGFUSE_PUBLIC_KEY"] == "pk-lf-x"
    assert os.environ["LANGFUSE_SECRET_KEY"] == "sk-lf-y"
    assert "OTHER_SECRET" not in os.environ
    for name in LANGFUSE_NAMES:
        monkeypatch.delenv(name, raising=False)
