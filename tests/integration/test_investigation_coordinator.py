"""Shared coordination machinery, checked through the case investigator.

Replaces the tests that drove the same machinery through the removed tool-loop agent (owner,
2026-11-14): opening, silence and reminders, the manager's decision, failures and retries,
restarts, routing between two orders, cost records, settings and database upgrades. Models are
scripted.
"""

import asyncio
import json
import sqlite3

import investigation_support as tool
import pytest
from test_investigation_agent import REPORT, Models, ask, sent_to, started, step

from wasel_core.coordination.investigation import agent as inv
from wasel_core.coordination.investigation.agent import case_file_content
from wasel_core.domain.coordination import CoordinationRole
from wasel_core.geography.execution import DependencyFailure
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.errors import InvalidMemory
from wasel_runtime.settings import RuntimeSettings


class Failing:
    """A scripted model that fails a given number of times, then answers from `then`."""

    def __init__(self, failures, then):
        self.failures, self.then, self.seen = failures, then, []

    async def complete(self, messages, context):
        self.seen.append(case_file_content(messages))
        if self.failures:
            self.failures -= 1
            raise DependencyFailure("temporarily_unavailable", temporary=True)
        return await self.then.complete(messages, context)


def reported(tmp_path, models):
    """A case reported to the manager after both people answered."""
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("merchant", "Details are right."))
    models.queue("decide", step("report"))
    models.queue("write_report", REPORT)
    asyncio.run(play.reply("holder", "I called twice around 10am, no answer."))
    return play


@pytest.fixture
def models():
    return Models()


def kinds(play):
    return [event.kind for event in play._trace()]


# Opening


def test_a_rejection_opens_one_case_and_both_people_get_the_details_check(tmp_path, models):
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    claims = play.store.case_claims(tool.MERCHANT, play.case_id)
    assert [c.statement.text for c in claims] == [play.case["rejection"]]
    assert claims[0].role == CoordinationRole.MERCHANT
    [merchant] = sent_to(play, "Merchant")
    [holder] = sent_to(play, "Parcel holder")
    check = "Please check the order details"
    assert check in merchant and check in holder
    # The driver's language is not known yet, so the question also goes in Arabic.
    assert "What happened?" in holder and "ترجمة" in holder
    # The merchant's language is known from the rejection: only the driver's question is translated.
    assert [seen["text"] for seen in models.m["translate"].seen] == ["What happened?"]


def test_a_second_poll_opens_no_second_case(tmp_path, models):
    play = started(tmp_path, models, step("wait"))
    opened = asyncio.run(play._coordinator().poll_rejections(tool.MERCHANT))
    assert opened == ()


def test_no_branch_manager_flags_the_case_and_sends_no_report(tmp_path, models):
    play = tool.CasePlay(
        tool.find_case("no-answer-bad-hour"), tmp_path / "state", models.factory, "unstaffed"
    )
    models.queue("decide", step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait"))
    asyncio.run(play.open_case())
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("merchant", "Details are right."))
    models.queue("decide", step("report"))
    models.queue("write_report", REPORT)
    asyncio.run(play.reply("holder", "I called twice, no answer."))
    assert sent_to(play, "Branch Manager") == []
    assert "no_branch_manager" in play.status()


# Sharing


def test_the_managers_words_are_not_copied_to_the_merchant(tmp_path, models):
    play = reported(tmp_path, models)
    words = "please check with the customer whether tomorrow morning works"
    models.queue(
        "read_decision",
        {
            "kind": "task",
            "quote": words,
            "what_happens": None,
            "who_must_act": ["merchant"],
            "task": "Ask the merchant whether tomorrow morning works.",
            "question_to_manager": None,
        },
    )
    models.queue(
        "decide",
        step("tell", tell={"to": "merchant", "kind": "answer", "note": words}),
        step("wait"),
    )
    models.queue("write_message", {"text": f"The manager said: {words}.", "arabic_text": None})
    asyncio.run(play.reply("manager", words))
    assert "copies the manager's message" in models.m["decide"].seen[-1]["not_done"][0]
    assert not any(words in text for text in sent_to(play, "Merchant"))


# Silence and reminders


def test_silence_gets_a_written_reminder_and_a_reply_cancels_that_persons_deadlines(
    tmp_path, models
):
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    # M212: the driver has not written yet, so the reminder also comes in Arabic.
    models.queue(
        "write_message",
        {"text": "Just checking on our question.", "arabic_text": "تذكير بسؤالنا."},
    )
    play.wait_due(2)
    holder = sent_to(play, "Parcel holder")
    assert len(holder) == 2 and "Just checking on our question." in holder[-1]
    reminders = [seen for seen in models.m["write_message"].seen if seen.get("kind") == "reminder"]
    assert reminders and reminders[0]["to"] == "parcel_holder"
    assert "their_last_reply" not in reminders[0]  # silence: nothing they said to keep
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("holder", "I called twice, no answer."))
    driver = tool.person("driver")
    thread = play.store.find_thread(driver).thread_id
    pending = [
        d
        for d in play.store.case_deadlines(tool.MERCHANT, play.case_id)
        if d.thread_id == thread and d.state.value == "pending"
    ]
    assert pending == []


def test_a_reminder_falls_back_to_fixed_text_when_the_writer_fails(tmp_path, models):
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    models.m["write_message"] = Failing(9, models.m["write_message"])
    play.wait_due(2)
    holder = sent_to(play, "Parcel holder")
    assert len(holder) == 2 and play.number in holder[-1]


def test_a_full_silence_wakes_the_agent_and_lets_it_report(tmp_path, models):
    play = started(
        tmp_path,
        models,
        step("ask", ask=[ask("parcel_holder", "What happened?")]),
        step("wait"),
    )
    models.queue("write_message", {"text": "Reminder.", "arabic_text": None})
    play.wait_due(2)
    models.queue("decide", step("report"))
    models.queue("write_report", {**REPORT, "driver_account": "Unknown: the driver did not reply."})
    play.wait_due(23)
    assert models.m["decide"].seen[-1]["wake"]["reason"] == "no_answer"
    assert len(sent_to(play, "Branch Manager")) == 1


def test_a_silent_manager_gets_a_reminder_then_the_case_is_flagged(tmp_path, models):
    play = reported(tmp_path, models)
    models.queue("write_message", {"text": "A reminder about the report.", "arabic_text": None})
    play.wait_due(2)
    assert len(sent_to(play, "Branch Manager")) == 2
    play.wait_due(23)
    assert "flagged for a person" in play.status()
    assert play.store.load_case(tool.MERCHANT, play.case_id).is_open


# The manager's decision


def test_a_decline_is_recorded_as_the_managers_decision(tmp_path, models):
    play = reported(tmp_path, models)
    models.queue(
        "read_decision",
        {
            "kind": "decline",
            "quote": "no, do not redeliver",
            "what_happens": "Nothing changes.",
            "who_must_act": [],
            "task": None,
            "question_to_manager": None,
        },
    )
    asyncio.run(play.reply("manager", "no, do not redeliver"))
    [proposal] = play.store.case_proposals(tool.MERCHANT, play.case_id)
    assert proposal.state.value == "declined" and proposal.decision_words == "no, do not redeliver"


def test_an_unclear_manager_reply_gets_a_question_back(tmp_path, models):
    play = reported(tmp_path, models)
    models.queue(
        "read_decision",
        {"kind": "unclear", "question_to_manager": "Should the branch redeliver?"},
    )
    models.queue("write_message", {"text": "Should the branch redeliver?", "arabic_text": None})
    asyncio.run(play.reply("manager", "hmm"))
    assert "Should the branch redeliver?" in sent_to(play, "Branch Manager")[-1]
    assert play.store.load_case(tool.MERCHANT, play.case_id).is_open


# Failures, retries and restarts


def test_a_provider_outage_retries_then_flags_and_sends_nothing_new(tmp_path, models):
    play = tool.CasePlay(tool.find_case("no-answer-bad-hour"), tmp_path / "state", models.factory)
    models.m["decide"] = Failing(9, models.m["decide"])
    asyncio.run(play.open_case())
    assert "wake_failed" in kinds(play)
    assert (
        sent_to(play, "Parcel holder") == []
        and play.store.load_case(tool.MERCHANT, play.case_id).is_open
    )
    play.wait_due(0.25)
    play.wait_due(0.25)
    assert "wake_failed" in play.status()
    assert play.wait_due(5) == 0  # It stops retrying until something new happens.


def test_a_wake_that_fails_after_sending_does_not_send_twice_on_retry(tmp_path, models):
    play = tool.CasePlay(tool.find_case("no-answer-bad-hour"), tmp_path / "state", models.factory)
    question = step("ask", ask=[ask("parcel_holder", "What happened?")])
    models.queue("decide", question)
    script = models.m["decide"]

    class FailAfterFirst:
        def __init__(self):
            self.calls, self.seen = 0, script.seen

        async def complete(self, messages, context):
            self.calls += 1
            if self.calls == 2:
                raise DependencyFailure("temporarily_unavailable", temporary=True)
            return await script.complete(messages, context)

    models.m["decide"] = FailAfterFirst()
    models.m["decide"].replies = script.replies
    asyncio.run(play.open_case())
    assert len(sent_to(play, "Parcel holder")) == 1
    models.queue("decide", question, step("wait"))
    play.wait_due(0.25)
    assert len(sent_to(play, "Parcel holder")) == 1


def test_every_call_rebuilds_the_agent_and_the_case_carries_on(tmp_path, models):
    # The harness builds a new coordinator for each event, as after a restart.
    play = started(
        tmp_path, models, step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait")
    )
    models.queue("decide", step("wait"))
    asyncio.run(play.reply("holder", "I called twice, no answer."))
    seen = models.m["decide"].seen[-1]
    assert [q["id"] for q in seen["questions_asked"]] == ["Q1"] and seen["questions_asked"][0][
        "replied"
    ]


# Threads


def test_unknown_people_and_replies_after_closing_wake_nothing(tmp_path, models):
    play = reported(tmp_path, models)
    stranger = tool.MessageRecipient(channel="whatsapp", recipient_reference="synthetic:stranger")
    result = asyncio.run(play._coordinator().receive(stranger, "hello", dedupe_key="x"))
    assert result.status == "unknown_person"
    models.queue(
        "read_decision",
        {
            "kind": "decline",
            "quote": "I'll handle it myself",
            "what_happens": "The Branch Manager will handle it.",
            "who_must_act": [],
            "task": None,
            "question_to_manager": None,
        },
    )
    asyncio.run(play.reply("manager", "I'll handle it myself"))
    assert "closed" in play.status()
    calls = len(models.m["decide"].seen)
    assert asyncio.run(play.reply("merchant", "thanks")) == "no_open_case"
    assert len(models.m["decide"].seen) == calls


def test_two_open_orders_hold_a_reply_and_ask_which_order(tmp_path, models):
    # Choosing between two orders is the reply router's job; without one, the reply is held.
    play = tool.CasePlay(tool.find_case("no-answer-bad-hour"), tmp_path / "state", models.factory)
    play.add_second(tool.find_case("refused-really-postponed"))
    models.queue(
        "decide",
        step("ask", ask=[ask("merchant", "What did the customer say?")]),
        step("wait"),
        step("ask", ask=[ask("merchant", "What did the customer say?")]),
        step("wait"),
    )
    asyncio.run(play.open_case())
    assert len(play.case_ids) == 2
    decides = len(models.m["decide"].seen)
    status = asyncio.run(
        play._coordinator().receive(tool.person("merchant"), "they will be home", dedupe_key="r")
    )
    assert status.status == "which_order" and len(models.m["decide"].seen) == decides
    assert "which order" in sent_to(play, "Merchant")[-1].lower()


# Records and cost


def test_each_wake_records_its_outcome_cost_and_prompt_version(tmp_path, models):
    play = started(tmp_path, models, step("wait"))
    [finished] = [e for e in play._trace() if e.kind == "wake_finished"]
    assert finished.data["prompt_version"] == inv.PROMPT_VERSION
    assert finished.data["prompt_version"].startswith("coordination-investigation:")
    assert finished.data["reported_cost_usd"] == "0"


def test_the_trace_and_evidence_are_append_only(tmp_path, models):
    play = started(tmp_path, models, step("check", check="order_details"), step("wait"))
    path = tmp_path / "state" / "application.sqlite3"
    with SQLiteDatabase(path, dataset="synthetic").transaction() as con:
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            con.execute("UPDATE coordination_trace SET payload='{}'")
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            con.execute("UPDATE coordination_evidence SET payload='{}'")
    assert play.case_id is not None


@pytest.mark.parametrize("version", [7, 8, 10])
def test_older_coordination_databases_need_an_explicit_upgrade(tmp_path, version):
    path = tmp_path / f"v{version}.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic", version=version)
    with pytest.raises(InvalidMemory, match="explicit upgrade"):
        SQLiteDatabase(path, dataset="synthetic")
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    store = SQLiteCoordinationStore(SQLiteDatabase(path, dataset="synthetic"))
    assert store.order_numbers_except("none") == ()


def test_settings_refuse_duplicate_managers_and_bad_timings(simulator_settings):
    from pydantic import ValidationError

    manager = simulator_settings.branch_managers[0].model_dump()
    with pytest.raises(ValidationError, match="duplicate branch managers"):
        RuntimeSettings.model_validate(
            simulator_settings.model_dump() | {"branch_managers": [manager, manager]}
        )
    with pytest.raises(ValidationError):
        RuntimeSettings.model_validate(
            simulator_settings.model_dump() | {"coordination_timings": {"reminder_hours": 0}}
        )


def test_records_saved_with_the_old_role_name_still_load():
    assert CoordinationRole("driver") == CoordinationRole.PARCEL_HOLDER
    assert CoordinationRole.PARCEL_HOLDER.label == "person who held the parcel"
    with pytest.raises(ValueError):
        CoordinationRole("customer")


# The live coordinator


def test_the_live_coordinator_refuses_unverified_settings_or_no_key(tmp_path, monkeypatch):
    from wasel_runtime.coordination_agent import live_coordinator

    settings = tool.APP / "examples/coordination-decision.toml"
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(ValueError, match="missing_credentials"):
        live_coordinator(None, None, None, None, settings, actor_reference=tool.ACTOR)
    unverified = tmp_path / "unverified.toml"
    unverified.write_text(
        settings.read_text().replace(
            "provider_terms_checked = true", "provider_terms_checked = false"
        )
    )
    monkeypatch.setenv("OPENROUTER_API_KEY", "SECRET")
    with pytest.raises(ValueError, match="pricing and provider terms"):
        live_coordinator(None, None, None, None, unverified, actor_reference=tool.ACTOR)


def test_silence_after_being_asked_to_act_reaches_the_manager_without_a_model_call(
    tmp_path, models
):
    play = reported(tmp_path, models)
    models.queue(
        "read_decision",
        {
            "kind": "approve",
            "quote": "redeliver tomorrow",
            "what_happens": "The driver delivers tomorrow morning.",
            "who_must_act": ["parcel_holder"],
            "task": None,
            "question_to_manager": None,
        },
    )
    asyncio.run(play.reply("manager", "redeliver tomorrow"))
    assert "open" in play.status()
    calls = {name: len(script.seen) for name, script in models.m.items()}
    models.queue("write_message", {"text": "A reminder: will you do this?", "arabic_text": None})
    play.wait_due(2)
    play.wait_due(22)
    [record] = play.store.case_commitments(tool.MERCHANT, play.case_id)
    assert record.state == "no_answer"
    assert "flagged for a person (follow_through_silent)" in play.status()
    assert len(models.m["decide"].seen) == calls["decide"]


# D2a: rejection priority, without changing cancellation prompts or exposing delay triggers.


def test_rejection_joining_delay_case_runs_the_cancellation_investigator(tmp_path, models):
    play = tool.CasePlay(tool.find_case("no-answer-bad-hour"), tmp_path / "state", models.factory)
    # Simulate a backlog from before D4 enabled pure delays, then resume on current code.
    paused = play._coordinator()
    paused.agent.supports_delay_triggers = False
    delayed_cases = asyncio.run(paused.poll_delays(tool.MERCHANT))
    assert len({case.case_id for case in delayed_cases}) == 1
    delayed = delayed_cases[0]
    assert not models.m["decide"].seen
    models.queue("decide", step("ask", ask=[ask("parcel_holder", "What happened?")]), step("wait"))
    (joined,) = asyncio.run(play._coordinator().poll_rejections(tool.MERCHANT))
    assert joined.case_id == delayed.case_id
    play.case_id = joined.case_id
    seen = models.m["decide"].seen[0]
    assert seen["case"]["trigger"] == "rejected_cancellation"
    assert seen["opening_messages"]["from_the_merchant"] == play.case["rejection"]
    assert seen["messages"][0]["number"] == 0
    assert seen["messages"][0]["source"] == "cancellation_rejection"
    assert seen["messages"][0]["text"] == play.case["rejection"]
    assert "Delayed" in [s["status"] for s in seen["case"]["current_order"]["steps"]]
    assert "triggers" not in seen and "trigger_records" not in seen
    assert "sim-delay:" not in json.dumps(seen)
    assert any("What happened?" in text for text in sent_to(play, "Parcel holder"))
    # Storage retains the actual opening; routing and agent snapshots use cancellation mode.
    assert play.store.load_case(tool.MERCHANT, joined.case_id).trigger == "delay"
    case = play.store.load_case(tool.MERCHANT, joined.case_id)
    assert play._coordinator()._handling_case(case).trigger == "rejected_cancellation"
    models.queue("decide", step("wait"))
    assert asyncio.run(play.reply("holder", "I called twice.")) == ""
    assert models.m["decide"].seen[-1]["case"]["trigger"] == "rejected_cancellation"


def test_delay_joining_cancellation_case_keeps_the_cancellation_investigator(tmp_path, models):
    play = started(
        tmp_path,
        models,
        step("ask", ask=[ask("parcel_holder", "What happened?")]),
        step("wait"),
    )
    before = play.transcript()
    models.m["decide"].default = lambda _: step("wait")
    joined_cases = asyncio.run(play._coordinator().poll_delays(tool.MERCHANT))
    assert {case.case_id for case in joined_cases} == {play.case_id}
    seen = models.m["decide"].seen[-1]
    assert seen["case"]["trigger"] == "rejected_cancellation"
    assert seen["messages"][0]["source"] == "cancellation_rejection"
    assert "sim-delay:" not in json.dumps(seen)
    assert any("What happened?" in text for text in sent_to(play, "Parcel holder"))
    assert play.transcript() == before


def test_pure_delay_runs_with_its_own_card(tmp_path, models):
    play = tool.CasePlay(tool.find_case("no-answer-bad-hour"), tmp_path / "state", models.factory)
    models.queue("decide", step("ask", ask=[ask("parcel_holder", "What happened?")]))
    models.m["decide"].default = step("wait")
    delayed_cases = asyncio.run(play._coordinator().poll_delays(tool.MERCHANT))
    assert len({case.case_id for case in delayed_cases}) == 1
    seen = models.m["decide"].seen[0]
    assert seen["rules_card"] == "delay"
    assert "what_triggered_this_case" in seen["opening_messages"]
    assert not any(m.get("source") == "cancellation_rejection" for m in seen["messages"])
    assert any("What happened?" in text for text in sent_to(play, "Parcel holder"))
