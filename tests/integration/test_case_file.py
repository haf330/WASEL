"""Loop rework step 2 (owner, 2026-11-28): the case file is rebuilt by code from saved records.

A case is played offline with today's points design and scripted models, then the file is built
from what it recorded. Scripted models check mechanics only; no agent uses the file yet.
"""

import asyncio

import investigation_support as tool
from test_investigation_points import WAIT, Models, on, opened, settle

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.coordination.case_file import build_case_file
from wasel_core.domain.accounts import AccountContextRequest
from wasel_core.domain.coordination import CaseProposal
from wasel_core.domain.logistics import CompanyOrderReadRequest
from wasel_core.domain.messaging import MessageSendResult, MessageStatus
from wasel_core.domain.records import utc_now


def history_of(play):
    context = asyncio.run(
        play.company.resolve_account_context(
            AccountContextRequest(
                actor_reference=tool.ACTOR, source_channel="whatsapp", merchant_id=tool.MERCHANT
            )
        )
    ).context
    request = CompanyOrderReadRequest(company_order_number=play.number, account_context=context)
    return asyncio.run(play.company.read_order_history(request)).history


def built(play, **kwargs):
    case = play.store.load_case(tool.MERCHANT, play.case_id)
    return build_case_file(play.store, case, history_of(play), play.company.state.now(), **kwargs)


def answered_case(tmp_path):
    models = Models()
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    models.queue("write_memory", {"updates": [settle("A1", 3, "called twice around 10am")]})
    models.queue("decide", WAIT)
    asyncio.run(play.reply("holder", "I called twice around 10am, no answer."))
    return play


def test_a_recorded_case_rebuilds_into_the_same_file_without_writing(tmp_path):
    play = answered_case(tmp_path)
    before = len(play.store.case_trace(tool.MERCHANT, play.case_id))
    first, second = built(play), built(play)
    assert first == second
    assert len(play.store.case_trace(tool.MERCHANT, play.case_id)) == before
    view = first.view()
    assert list(view)[:4] == ["order", "now", "changed_since_last_wake", "steps"]
    assert [s.status for s in first.steps] == ["Delayed", "Delayed", "Request Cancel"]
    assert all(s.at and s.ago for s in first.steps)
    assert first.usual_wait.startswith("The cancel request has been open")


def test_a_settled_point_becomes_a_fact_with_its_source(tmp_path):
    file = built(answered_case(tmp_path))
    fact = next(f for f in file.facts if f.id == "P-A1")
    assert fact.quote == "called twice around 10am"
    assert fact.said_by.startswith("driver")
    assert fact.message == 3


def test_questions_people_and_whole_conversations(tmp_path):
    file = built(answered_case(tmp_path))
    driver = next(p for p in file.people if p.role == "driver")
    assert driver.state == "they_wait_for_us" and driver.silent_for is None
    assert driver.unanswered_in_a_row == 0
    said = [line.said_by for line in driver.conversation]
    assert said[-1] == "them" and "WASEL" in said
    assert driver.conversation[-1].text == "I called twice around 10am, no answer."
    question = next(q for q in file.questions if "What happened?" in q.text)
    assert question.state == "answered" and question.reply == 3
    assert question.expects == "unknown"  # older messages recorded no purpose


def test_silence_and_the_pace_counter(tmp_path):
    models = Models()
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    play.company.state.advance(2 * 3600 + 600)
    file = built(play)
    driver = next(p for p in file.people if p.role == "driver")
    assert driver.state == "we_wait_for_them"
    assert driver.silent_for == "2 h 10 min"
    assert driver.unanswered_in_a_row >= 1
    assert any(t.person and t.person.startswith("driver") for t in file.timers)


def test_a_failed_message_is_not_waited_on_or_counted(tmp_path, monkeypatch):
    """Owner, 2026-12-01 (tuning run `4bbeb94d`): a message that failed to send was not received."""

    async def failed(self, request):
        return MessageSendResult(
            message_reference=request.message_reference,
            input_fingerprint=request.fingerprint(),
            status=MessageStatus.FAILED,
            recorded_at=utc_now(),
            reason="Synthetic delivery failure",
        )

    monkeypatch.setattr(RecordingMessagingAdapter, "send_text", failed)
    models = Models()
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    play.company.state.advance(2 * 3600)
    driver = next(p for p in built(play).people if p.role == "driver")
    assert driver.state == "not_contacted" and driver.silent_for is None
    assert driver.unanswered_in_a_row == 0 and driver.messages_today == 0
    assert driver.conversation[-1].send_state == "failed"


def test_the_new_agents_own_records(tmp_path):
    play = answered_case(tmp_path)
    case = play.store.load_case(tool.MERCHANT, play.case_id)
    now = play.company.state.now()
    messages = play.store.case_messages(tool.MERCHANT, play.case_id)
    reply, question = messages[2], messages[1]
    trace = play.store.trace
    trace(
        case,
        "fact_recorded",
        now,
        fact="F1",
        text="Driver called at 10",
        message_id=str(reply.message_id),
        quote="called twice",
    )
    trace(
        case,
        "fact_recorded",
        now,
        fact="F2",
        text="Parcel is with the driver",
        message_id=str(reply.message_id),
    )
    trace(case, "fact_replaced", now, fact="F2", by="F3")
    trace(
        case,
        "message_purpose",
        now,
        message_id=str(question.message_id),
        purpose="ask",
        expects="fact",
    )
    trace(
        case,
        "reply_judged",
        now,
        message_id=str(question.message_id),
        state="not_answered",
        reply_id=str(reply.message_id),
    )
    trace(case, "note_written", now, text="Waiting for the merchant on the customer's hours.")
    file = built(play)
    ids = [f.id for f in file.facts]
    assert "F1" in ids and "F2" not in ids and file.replaced_facts_hidden == 1
    q = next(q for q in file.questions if q.message == 2)
    assert q.expects == "fact" and q.state == "not_answered" and q.reply == 3
    assert file.note == "Waiting for the merchant on the customer's hours."
    assert file.note_written


def test_a_message_that_needs_no_reply_is_not_waited_on(tmp_path):
    models = Models()
    play = opened(tmp_path, models, on("A1", "parcel_holder", "What happened?"), WAIT)
    case = play.store.load_case(tool.MERCHANT, play.case_id)
    to_driver = next(q for q in built(play).questions if q.to.startswith("driver"))
    message = play.store.case_messages(tool.MERCHANT, play.case_id)[to_driver.message - 1]
    play.store.trace(
        case,
        "message_purpose",
        play.company.state.now(),
        message_id=str(message.message_id),
        purpose="inform",
        expects="none",
    )
    file = built(play)
    driver = next(p for p in file.people if p.role == "driver")
    assert driver.state == "nothing_owed" and driver.silent_for is None
    assert all(not q.to.startswith("driver") for q in file.questions)


def test_a_pending_plan_goes_out_of_date_when_the_record_moves(tmp_path):
    play = answered_case(tmp_path)
    now = play.company.state.now()
    play.store.save_proposal(
        tool.MERCHANT,
        CaseProposal(
            case_id=play.case_id,
            text="Report.",
            what_happened="Invented.",
            proposed_solution="Try again after 5 pm today.",
            claim_ids=(),
            created_at=now,
        ),
    )
    assert built(play).plans[0].state == "proposed"
    play.company.state.advance(600)
    play.company.coordination.add_step(play.number, "In Warehouse", holder=tool.HOLDERS["line"])
    plan = built(play).plans[0]
    assert plan.state == "out_of_date" and plan.changed_since[0].endswith("In Warehouse")
    # Tuning run 3 (2026-11-30): telling the manager what changed brings the plan up to date.
    case = play.store.load_case(tool.MERCHANT, play.case_id)
    play.company.state.advance(60)
    play.store.trace(case, "manager_update", play.company.state.now(), plan=1, why="moved")
    assert built(play).plans[0].state == "proposed"


def test_what_changed_since_the_last_wake(tmp_path):
    play = answered_case(tmp_path)
    finished = [
        e.recorded_at
        for e in play.store.case_trace(tool.MERCHANT, play.case_id)
        if e.kind == "wake_finished"
    ]
    file = built(play, since=finished[-1])
    assert not any("wrote" in c.what for c in file.changed_since_last_wake)
    early = built(play, since=finished[0])
    assert any("driver" in c.what and "wrote" in c.what for c in early.changed_since_last_wake)


def test_only_long_cases_are_shortened_and_cited_messages_stay(tmp_path):
    play = answered_case(tmp_path)
    full = built(play)
    short = built(play, conversation_chars=10)
    assert sum(p.earlier_messages_shortened for p in full.people) == 0
    kept = {line.number for p in short.people for line in p.conversation}
    assert 3 in kept  # cited by the settled fact
