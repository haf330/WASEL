"""Tracing step 1 (owner, 2026-11-20): every failure code in the app is named in one catalog."""

import re
from pathlib import Path

import pytest

from wasel_core.failures import CATALOG, LAYERS, NOT_FAILURES, RAW, Source, Who, classify

SRC = Path(__file__).resolve().parents[2] / "src"
TEXT = "\n".join(
    p.read_text(encoding="utf-8") for p in SRC.rglob("*.py") if p.name != "failures.py"
)
# Confirmed-order jobs stop only in the runtime; elsewhere `reason = "x" if` is another kind of
# reason (for one, the coordination agent's report reason `order_change`).
RUNTIME_TEXT = "\n".join(
    p.read_text(encoding="utf-8") for p in (SRC / "wasel_runtime").rglob("*.py")
)


def found(pattern, text=TEXT):
    return set(re.findall(pattern, text, flags=re.S))


RAW_IN_SOURCE = {
    Source.DEPENDENCY: found(r'DependencyFailure\(\s*"([a-z_]+)"'),
    Source.LIMIT: found(r'LimitReached\(\s*"([a-z_]+)"'),
    Source.CASE_FLAG: found(r'flag_case\([^)]*?reason="([a-z_]+)"')
    | found(r'flag_reason="([a-z_]+)"')
    | found(r'flag_case\([^)]*?reason=f"([a-z_]+):'),
    Source.WAKE: found(r'WakeOutcome\(\s*"(?:failed|stalled)",\s*"([a-z_]+)"')
    | found(r'self\._retry\([^)]*?"([a-z_]+)"'),
    Source.JOB_STOP: found(r'JobStopped\(\s*"([a-z_]+)"')
    | found(r'reason\s*=\s*"([a-z_]+)"\s+if', RUNTIME_TEXT),
    # M157: the coordination agent's refusal codes, given where a rule refuses an action.
    Source.REFUSAL: found(r'refuse\(\s*"([a-z_]+)"'),
    Source.EXCEPTION: found(
        r"(?m)^class (\w+)\("
        r"(?:Exception|RuntimeError|ValueError|DependencyFailure|LimitReached|MemoryFailure)\)"
    ),
}
# Base classes whose codes are mapped one by one, not as a class.
RAW_IN_SOURCE[Source.EXCEPTION] -= {"DependencyFailure", "LimitReached"} | set(NOT_FAILURES)


@pytest.mark.parametrize("source", list(RAW_IN_SOURCE))
def test_every_failure_code_in_the_app_has_a_catalog_name(source):
    assert RAW_IN_SOURCE[source], f"the scan found no {source} codes; the pattern is stale"
    missing = sorted(raw for raw in RAW_IN_SOURCE[source] if (source, raw) not in RAW)
    assert not missing, f"add these {source} codes to wasel_core.failures.RAW: {missing}"


def test_job_stop_reasons_on_the_operations_page_are_all_named():
    from wasel_runtime.operations import EXPLAIN

    assert {(Source.JOB_STOP, reason) for reason in EXPLAIN} <= set(RAW)


def test_every_send_failure_state_is_named():
    from wasel_core.domain.coordination import OutboundState

    for state in (OutboundState.FAILED, OutboundState.UNKNOWN):
        assert (Source.SEND, state.value) in RAW


def test_catalog_codes_are_layer_dot_reason_and_every_mapping_points_to_one():
    for code, failure in CATALOG.items():
        assert re.fullmatch(r"[a-z_]+\.[a-z_]+", code) and failure.layer in LAYERS
        assert failure.sentence.endswith(".") and isinstance(failure.who, Who)
    assert set(RAW.values()) <= set(CATALOG)


def test_classify_names_known_codes_and_never_drops_unknown_ones():
    assert classify("dependency", "model_timeout").code == "model_provider.timeout"
    assert classify(Source.CASE_FLAG, "handoff: driver unreachable").code == "case.handed_off"
    assert classify("dependency", "something_new").code == "unknown.unmapped"
