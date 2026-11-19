"""M118 hybrid reply routing: the Decisions adapter and the choice path. No live calls."""

import asyncio
import json
from datetime import UTC, datetime

import httpx
import pytest

from wasel_core.coordination.routing import ReplyRouter
from wasel_core.domain.coordination import CaseTrigger, CoordinationCase
from wasel_core.geography.execution import DependencyFailure, EvaluationContext, GeographicLimits
from wasel_runtime.coordination_decisions import DECISIONS_MODEL, LiveDecisionsChooser

NOW = datetime(2026, 11, 15, 12, tzinfo=UTC)


def case(number):
    return CoordinationCase(
        merchant_id="synthetic-merchant",
        company_order_number=number,
        trigger=CaseTrigger.REJECTED_CANCELLATION,
        trigger_reference=f"synthetic:{number}",
        opened_at=NOW,
    )


class Allowance:
    def __init__(self):
        self.reserved = []

    def reserve(self, upper):
        self.reserved.append(upper)


def context():
    return EvaluationContext(GeographicLimits(), Allowance())


def decisions_reply(answers=None, **extra):
    return {
        "model": DECISIONS_MODEL + "-20261006",
        "provider": "OpenAI",
        "answers": answers
        or {"case_1": {"type": "noul", "noul": 0.95}, "case_2": {"type": "noul", "noul": 0.03}},
        "usage": {"input_tokens": 300, "output_tokens": 0, "cost": 0.00003},
        **extra,
    }


QUESTIONS = {
    "case_1": {"instructions": "Answers?", "true": "yes A", "false": "no"},
    "case_2": {"instructions": "Answers?", "true": "yes B", "false": "no"},
}


def transport(reply, status=200, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(json.loads(request.content))
        return httpx.Response(status, json=reply)

    return httpx.MockTransport(handler)


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "SYNTHETIC-TEST-KEY")


def test_the_adapter_asks_one_yes_no_question_per_case_and_reads_each():
    seen = []
    chooser = LiveDecisionsChooser(transport=transport(decisions_reply(), seen=seen))
    ctx = context()
    yes = asyncio.run(chooser.judge({"new_reply": "hi"}, QUESTIONS, ctx))
    assert yes == {"case_1": 0.95, "case_2": 0.03}
    body = seen[0]
    assert body["model"] == DECISIONS_MODEL
    assert body["provider"]["only"] == ["openai"] and body["provider"]["allow_fallbacks"] is False
    assert body["provider"]["data_collection"] == "deny" and "zdr" not in body["provider"]
    assert {q["type"] for q in body["questions"].values()} == {"noul"}
    assert body["questions"]["case_1"]["criteria"] == {"true": "yes A", "false": "no"}
    model_events = [e for e in ctx.events if e["kind"] == "model"]
    assert model_events and model_events[0]["reported_cost_usd"] == "0.00003"


@pytest.mark.parametrize(
    "reply,status",
    [
        ({"error": {"message": "No endpoints found", "code": 404}}, 404),
        (decisions_reply(model="openai/other-model"), 200),
        (decisions_reply(provider="Azure"), 200),
        (
            decisions_reply({"case_1": {"type": "refusal"}, "case_2": {"type": "noul", "noul": 0}}),
            200,
        ),
        (decisions_reply({"case_1": {"type": "noul", "noul": 0.9}}), 200),
    ],
)
def test_the_adapter_turns_bad_answers_into_failures(reply, status):
    chooser = LiveDecisionsChooser(transport=transport(reply, status))
    with pytest.raises(DependencyFailure):
        asyncio.run(chooser.judge({"new_reply": "hi"}, QUESTIONS, context()))


class Chooser:
    """Scripted judge: `yes` maps case keys to probabilities; missing keys are 0."""

    def __init__(self, yes=None, fail=False):
        self.yes, self.fail, self.calls = yes or {}, fail, []

    async def judge(self, state, questions, context):
        self.calls.append((state, questions))
        if self.fail:
            raise DependencyFailure("unsupported_provider_request")
        return {key: self.yes.get(key, 0.0) for key in questions}


class SpanModel:
    def __init__(self):
        self.calls = 0

    async def complete(self, messages, context):
        self.calls += 1
        return json.dumps({"unclear": True, "spans": []})


def route(router, text, cases, **kwargs):
    return asyncio.run(router.route(text, cases, **kwargs))


def test_one_clear_yes_sends_the_whole_reply_to_that_case():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    chooser, spans = Chooser({"case_2": 0.9}), SpanModel()
    router = ReplyRouter(spans, chooser=chooser, allowance=Allowance())
    conversations = {second.case_id: [{"we_said": "Order SIM-B-1002: where is it?"}]}
    routed = route(router, "On the shelf", (first, second), conversations=conversations)
    assert [(r.case.case_id, r.exact_words) for r in routed] == [(second.case_id, "On the shelf")]
    assert spans.calls == 0
    state, questions = chooser.calls[0]
    assert set(questions) == {"case_1", "case_2"}
    assert "Order SIM-B-1002: where is it?" in questions["case_2"]["true"]
    assert state["this_persons_open_cases"]["case_2"]["our_latest_question"].endswith(
        "where is it?"
    )


@pytest.mark.parametrize(
    "yes",
    [
        {"case_1": 0.6},  # not a clear yes
        {"case_1": 0.9, "case_2": 0.85},  # two yeses
        {"case_1": 0.9, "case_2": 0.4},  # the other is not a clear no
        {},  # no yes at all
    ],
)
def test_anything_but_one_clear_yes_holds(yes):
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    router = ReplyRouter(SpanModel(), chooser=Chooser(yes), allowance=Allowance())
    assert route(router, "I went at noon", (first, second)) is None


def test_a_reply_naming_two_orders_and_a_held_clarification_use_the_span_model():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    chooser, spans = Chooser({"case_1": 0.9}), SpanModel()
    router = ReplyRouter(spans, chooser=chooser, allowance=Allowance())
    route(router, "SIM-A-1001 is ready; SIM-B-1002 should wait", (first, second))
    route(router, "Order SIM-A-1001", (first, second), held_text="it is ready")
    assert spans.calls == 2 and chooser.calls == []


def test_a_choice_naming_another_order_than_the_reply_is_refused_by_the_gate():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    router = ReplyRouter(SpanModel(), chooser=Chooser({"case_1": 0.9}), allowance=Allowance())
    assert route(router, "SIM-B-1002 is ready", (first, second)) is None


def test_a_failed_choice_call_holds_and_is_reported():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    reports = []
    router = ReplyRouter(
        SpanModel(),
        chooser=Chooser(fail=True),
        allowance=Allowance(),
        diagnostics=reports.append,
    )
    assert route(router, "I went at noon", (first, second)) is None
    assert reports[0]["status"] == "failed" and reports[0]["path"] == "choice"


def test_the_live_router_has_its_own_capped_settings(monkeypatch, tmp_path):
    import json
    import re
    from pathlib import Path

    from wasel_runtime.coordination_agent import ROUTER_MAX_OUTPUT_TOKENS, live_coordinator
    from wasel_runtime.geography.settings import load_geo_settings
    from wasel_runtime.geography.usage import UsageLedger

    # A private copy: CI has no local usage ledger, and no real key is needed to build it.
    text = (Path(__file__).parents[2] / "examples/coordination-decision.toml").read_text()
    for key, name in (("usage_ledger", "usage.sqlite3"), ("diagnostics_file", "diag.jsonl")):
        replacement = f"{key} = {json.dumps(str(tmp_path / name))}"
        text = re.sub(rf"(?m)^{key}\s*=.*$", lambda _, r=replacement: r, text)
    settings = tmp_path / "settings.toml"
    settings.write_text(text)
    loaded = load_geo_settings(settings)
    UsageLedger.initialize(loaded.usage_ledger, loaded.total_usage_usd)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-not-used")
    coordinator = live_coordinator(None, None, None, None, settings, actor_reference="test")
    router = coordinator.router
    # M124: Luna for every reply, three agreeing tries, no Decisions call.
    assert router.chooser is None and router.agreeing_tries == 3
    assert ROUTER_MAX_OUTPUT_TOKENS == 900
    assert all(e.max_output_tokens == ROUTER_MAX_OUTPUT_TOKENS for e in router.model.endpoints)
    assert all(e.reasoning_effort == "low" for e in router.model.endpoints)


def test_a_reply_naming_an_order_outside_the_open_cases_holds_without_a_call():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    chooser, spans, reports = Chooser({"case_1": 0.9}), SpanModel(), []
    router = ReplyRouter(spans, chooser=chooser, allowance=Allowance(), diagnostics=reports.append)
    assert route(router, "SIM-C-1003 was delivered already", (first, second)) is None
    assert chooser.calls == [] and spans.calls == 0
    assert reports[0]["path"] == "unlisted_order" and reports[0]["status"] == "held"


class Sequence:
    """Scripted span model answering from a list, one answer per call."""

    def __init__(self, answers):
        self.answers, self.calls = list(answers), 0

    async def complete(self, messages, context):
        self.calls += 1
        return json.dumps(self.answers.pop(0))


def span(case_, words):
    return {
        "unclear": False,
        "spans": [
            {
                "case_id": str(case_.case_id),
                "order_number": case_.company_order_number,
                "exact_words": words,
                "source": "current",
            }
        ],
    }


def test_three_agreeing_tries_attach():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    text = "I went at noon"
    model = Sequence([span(first, text)] * 3)
    router = ReplyRouter(model, allowance=Allowance(), agreeing_tries=3)
    routed = route(router, text, (first, second))
    assert [r.case.case_id for r in routed] == [first.case_id] and model.calls == 3


def test_tries_that_disagree_hold():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    text = "I went at noon"
    model = Sequence([span(first, text), span(second, text), span(first, text)])
    router = ReplyRouter(model, allowance=Allowance(), agreeing_tries=3)
    assert route(router, text, (first, second)) is None


def test_one_unclear_try_holds_without_more_calls():
    first, second = case("SIM-A-1001"), case("SIM-B-1002")
    text = "I went at noon"
    model = Sequence([span(first, text), {"unclear": True, "spans": []}, span(first, text)])
    router = ReplyRouter(model, allowance=Allowance(), agreeing_tries=3)
    assert route(router, text, (first, second)) is None and model.calls == 2


def test_live_coordinator_diagnostics_writes_are_thread_safe(monkeypatch, tmp_path):
    import re
    import threading
    from pathlib import Path

    from wasel_runtime.coordination_agent import live_coordinator
    from wasel_runtime.geography.settings import load_geo_settings
    from wasel_runtime.geography.usage import UsageLedger

    text = (Path(__file__).parents[2] / "examples/coordination-decision.toml").read_text()
    for key, name in (("usage_ledger", "usage.sqlite3"), ("diagnostics_file", "diag.jsonl")):
        replacement = f"{key} = {json.dumps(str(tmp_path / name))}"
        text = re.sub(rf"(?m)^{key}\s*=.*$", lambda _, r=replacement: r, text)
    settings = tmp_path / "settings.toml"
    settings.write_text(text)
    loaded = load_geo_settings(settings)
    UsageLedger.initialize(loaded.usage_ledger, loaded.total_usage_usd)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-not-used")
    coordinator = live_coordinator(None, None, None, None, settings, actor_reference="test")
    try:
        threads = 8
        per_thread = 25
        barrier = threading.Barrier(threads, timeout=5)
        errors: list[BaseException] = []

        def writer(tid: int):
            try:
                barrier.wait()
                for idx in range(per_thread):
                    coordinator.router.diagnostics({"thread": tid, "idx": idx, "pad": "x" * 200})
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        workers = [threading.Thread(target=writer, args=(tid,)) for tid in range(threads)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=5)
        assert not errors
        lines = loaded.diagnostics_file.read_text(encoding="utf-8").splitlines()
        assert len(lines) == threads * per_thread
        parsed = [json.loads(line) for line in lines]
        assert {(row["thread"], row["idx"]) for row in parsed} == {
            (tid, idx) for tid in range(threads) for idx in range(per_thread)
        }
    finally:
        coordinator.close()
