"""Synthetic retained business evidence across corrections, restarts and task cleanup."""

import json
import sqlite3

import pytest
from test_intake_submission import connected as connected_fixture
from test_intake_submission import flow as flow_fixture
from test_single_order_intake import apply, approve, ready

from wasel_core.conversation.topics import Topic, TopicKind, TopicState
from wasel_core.domain.order_history import ConfirmedOrderHistory
from wasel_core.domain.order_review import ReviewKey
from wasel_core.domain.records import utc_now
from wasel_core.memory.database import SCHEMA_VERSION, SQLiteDatabase
from wasel_core.memory.errors import MemoryConflict, MemoryUnavailable
from wasel_core.memory.order_history import SQLiteOrderHistory
from wasel_core.memory.topics import SQLiteTopicMemory

connected = connected_fixture
flow = flow_fixture


def corrected(flow):
    original = ready(flow)
    apply(
        flow,
        text="Correct the customer name to Revised Customer.",
        changes=[("customer_name", "Revised Customer", "correction")],
    )
    return original, flow.review()


def test_exact_changes_summaries_sources_and_submission_survive_close(connected, database):
    original, latest = corrected(connected)
    # A fresh conversation restores the draft without losing its first summary.
    saved = json.loads(json.dumps(connected.save()))
    restored = flow_fixture.__wrapped__()
    restored.conversation_id = connected.conversation_id
    restored.reviewer = connected.reviewer
    restored.submitter = connected.submitter
    restored.history_store = connected.history_store
    restored.semantic_reviewer = connected.semantic_reviewer
    restored.load(saved)
    connected = restored
    memory = SQLiteTopicMemory(database)
    topic = Topic(
        topic_id=connected.conversation_id,
        person=connected.recipient,
        kind=TopicKind.ORDER,
        state=TopicState.ACTIVE,
        started_at=utc_now(),
        updated_at=utc_now(),
    )
    memory.start(topic)
    memory.save_order_state(topic.topic_id, json.dumps(saved))
    approve(connected)
    memory.set_state(topic.topic_id, TopicState.CLOSED, utc_now())
    assert memory.order_state(topic.topic_id) is None
    reopened = SQLiteOrderHistory(SQLiteDatabase(database.path, dataset="synthetic"))
    timeline = reopened.timeline(connected.key)
    (history,) = timeline["confirmations"]
    assert history.complete
    assert [s.message for s in history.summaries] == [original.summary, latest.summary]
    names = [c for c in history.changes if c.field == "customer_name"]
    assert [(c.before, c.after) for c in names] == [
        (None, "Synthetic Customer"),
        ("Synthetic Customer", "Revised Customer"),
    ]
    source = next(s for s in history.sources if s.message_id == names[-1].evidence[0].message_id)
    assert source.text == names[-1].evidence[0].excerpt
    assert names[-1].applied_at >= source.received_at
    assert history.confirmation == connected.review().confirmation
    assert history.reply == connected.review().reply
    assert (
        next(s for s in history.sources if s.message_id == history.approval_message_id).text
        == "proceed"
    )
    assert timeline["submission_history_reference"] == history.reference
    assert timeline["submission"].result.company_order_number
    # Only needed merchant sources, no provider payloads, diagnostics or agent transcript.
    assert len(history.sources) == 3
    assert set(history.model_dump()) == {
        "key",
        "conversation_id",
        "actor_id",
        "changes",
        "sources",
        "summaries",
        "confirmation",
        "reply",
        "approval_message_id",
        "complete",
    }


@pytest.mark.parametrize("background", [False, True])
def test_history_outage_prevents_all_handoff(connected, monkeypatch, background):
    enqueued = []
    if background:
        connected.confirmed_handler = lambda *args: enqueued.append(args)
    ready(connected)

    def unavailable(history):
        raise MemoryUnavailable("scripted history outage")

    monkeypatch.setattr(connected.history_store, "save", unavailable)
    with pytest.raises(MemoryUnavailable, match="history outage"):
        approve(connected)
    assert not enqueued and not connected.confirmed_saved
    assert not connected.submission_started
    assert not connected.review().confirmation_usable
    connected.submitter.creation.execute_prepared.assert_not_awaited()


def test_archive_exists_before_background_enqueue(connected):
    observed = []

    def enqueue(key, language):
        observed.extend(connected.history_store.load(key))
        assert connected.history_store.timeline(key)["submission"] is None

    connected.confirmed_handler = enqueue
    ready(connected)
    approve(connected)
    assert len(observed) == 1 and connected.confirmed_saved
    connected.submitter.creation.execute_prepared.assert_not_awaited()


def test_missing_store_cannot_silently_submit(connected):
    connected.history_store = None
    ready(connected)
    with pytest.raises(ValueError, match="Durable history"):
        approve(connected)
    connected.submitter.creation.execute_prepared.assert_not_awaited()


def test_idempotent_immutable_archive_and_merchant_isolation(connected, database):
    ready(connected)
    approve(connected)
    store = connected.history_store
    (history,) = store.load(connected.key)
    assert store.save(history) == history
    assert len(store.load(connected.key)) == 1
    other = ReviewKey(merchant_id="another-merchant", draft_id=connected.key.draft_id)
    assert store.load(other) == ()
    assert store.timeline(other)["submission"] is None
    changed = ConfirmedOrderHistory.model_validate(history.model_dump() | {"complete": False})
    with pytest.raises(MemoryConflict):
        store.save(changed)
    with pytest.raises(MemoryConflict):
        with database.transaction(write=True) as con:
            con.execute("UPDATE order_history SET payload=payload")


def test_rejected_change_is_not_a_business_change_or_retained_source(connected):
    ready(connected)
    result = apply(
        connected,
        text="There are minus five parcels",
        changes=[("parcel_count", -5, "correction")],
    )
    assert result["rejected"]
    apply(
        connected,
        text="There are 2 parcels",
        changes=[("parcel_count", 2, "correction")],
    )
    approve(connected)
    (history,) = connected.history_store.load(connected.key)
    assert all(c.after != -5 for c in history.changes)
    assert all(s.text != "There are minus five parcels" for s in history.sources)


def test_legacy_checkpoint_is_explicitly_incomplete(connected):
    original, latest = corrected(connected)
    saved = connected.save()
    saved.pop("summary_history")
    saved.pop("history_complete")
    for entry in saved["intake"]["state"]["trace"]:
        entry.pop("applied_at", None)
    connected.load(saved)
    approve(connected)
    (history,) = connected.history_store.load(connected.key)
    assert not history.complete
    assert [s.message for s in history.summaries] == [latest.summary]
    assert original.summary not in [s.message for s in history.summaries]
    assert all(c.applied_at is None for c in history.changes)


def test_no_confirmed_archive_for_deleted_draft(connected, database):
    ready(connected)
    memory = SQLiteTopicMemory(database)
    now = utc_now()
    topic = Topic(
        topic_id=connected.conversation_id,
        person=connected.recipient,
        kind=TopicKind.ORDER,
        state=TopicState.ACTIVE,
        started_at=now,
        updated_at=now,
    )
    memory.start(topic)
    memory.save_draft(topic.topic_id, json.dumps(connected.save()), now)
    memory.delete_draft(topic.topic_id, now)
    assert memory.draft(topic.topic_id)["payload"] is None
    assert connected.history_store.load(connected.key) == ()


@pytest.mark.parametrize("damage", ["quote", "summary", "approval", "identity"])
def test_malformed_business_evidence_refused(connected, damage):
    ready(connected)
    approve(connected)
    (history,) = connected.history_store.load(connected.key)
    raw = history.model_dump(mode="json")
    if damage == "quote":
        raw["changes"][0]["evidence"][0]["excerpt"] = "not in the merchant message"
    elif damage == "summary":
        raw["summaries"][0]["message"]["text"] = "Different order"
    elif damage == "approval":
        raw["approval_message_id"] = "fixture"
    else:
        raw["key"]["merchant_id"] = "other"
    with pytest.raises(ValueError):
        ConfirmedOrderHistory.model_validate(raw)


def test_reconfirmation_keeps_each_archive(flow, database):
    flow.history_store = SQLiteOrderHistory(database)
    ready(flow)
    approve(flow)
    (first,) = flow.history_store.load(flow.key)
    apply(
        flow,
        text="Correct the customer name to Revised Customer.",
        changes=[("customer_name", "Revised Customer", "correction")],
    )
    approve(flow)
    earlier, later = flow.history_store.load(flow.key)
    assert earlier == first
    assert earlier.reference != later.reference
    assert earlier.summaries[-1].order.customer_name == "Synthetic Customer"
    assert later.summaries[-1].order.customer_name == "Revised Customer"
    assert len(later.summaries) == 2


def test_schema16_upgrade_preserves_existing_task_payload(tmp_path, flow):
    path = tmp_path / "upgrade.sqlite3"
    SQLiteDatabase.initialize(path, dataset="synthetic")
    memory = SQLiteTopicMemory(SQLiteDatabase(path, dataset="synthetic"))
    now = utc_now()
    topic = Topic(
        topic_id=flow.conversation_id,
        person=flow.recipient,
        kind=TopicKind.ORDER,
        state=TopicState.ACTIVE,
        started_at=now,
        updated_at=now,
    )
    memory.start(topic)
    memory.save_order_state(topic.topic_id, "synthetic existing checkpoint")
    with sqlite3.connect(path) as con:
        con.execute("DROP TABLE change_requests")
        con.execute("DROP TABLE ratings")
        con.execute("DROP TABLE releases")
        con.execute("DROP TABLE insights_weekly")
        con.execute("DROP TABLE evaluation_messages")
        con.execute("DROP TABLE evaluation_tries")
        con.execute("DROP TABLE evaluation_runs")
        con.execute("DROP TABLE coordination_marked_sent")
        con.execute("DROP TABLE order_history")
        con.execute("DROP TABLE frinzo_events")
        con.execute("DROP TABLE frinzo_sends")
        con.execute("DROP TABLE frinzo_apologies")
        con.execute("DROP TABLE company_connection_state")
        con.execute("DROP TABLE company_feed_gaps")
        con.execute("DROP TABLE company_feed_events")
        con.execute("DROP TABLE company_feed_positions")
        con.execute("DROP TABLE turn_failures")
        con.execute("ALTER TABLE topic_people DROP COLUMN team_since")
        con.execute("DROP TABLE operations_actions")
        con.execute("DROP TABLE staff_messages")
        con.execute("DROP TABLE staff_inbound")
        con.execute("ALTER TABLE topic_people DROP COLUMN staff_until")
        con.execute("DROP TABLE channel_sent")
        con.execute("DROP TABLE jobs")
        con.execute("DROP TABLE topic_pending")
        con.execute("ALTER TABLE topic_people DROP COLUMN skipped_reply")
        con.execute("DROP TABLE topic_results")
        con.execute("PRAGMA user_version=16")
    SQLiteDatabase.upgrade(path, dataset="synthetic")
    with sqlite3.connect(path) as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert con.execute("SELECT COUNT(*) FROM order_history").fetchone()[0] == 0

    assert memory.order_state(topic.topic_id) == "synthetic existing checkpoint"
