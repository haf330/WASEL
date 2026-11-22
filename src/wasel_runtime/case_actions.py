"""Staff actions on the case page, step 1: the ones that send nothing themselves.

Owner, 2026-11-22 (Moustafa's session, "Yes, all nine": staff actions plan S1–S9, M155):

- **Take over** (`case_take_over`): the agent takes no step on this case until it is handed back
  (S2: this case only). Replies are saved and show on the case; the case stays in "needs you"
  as "Held by staff (name)", and as "Held too long" after two hours.
- **Hand back** (`case_hand_back`, optional note): reminders that fell due during the hold are
  dropped and listed on the timeline; every other missed check runs as usual (owner, 2026-11-22,
  after the second review). Then one fresh agent check runs at once: a normal, paid agent wake
  that may send messages. The note is saved as what staff said, attributed to
  the typed name, not as a fact.
- **Clear a flag** (`case_clear_flag`).
- **Change the next check** (`case_next_check`): the earliest pending check moves to a future
  time within 7 days, typed in Beirut time (S6); a reminder moves together with its person's
  final check, and no moved check lands at night.
- **Close with a reason** (`case_close`): at least 10 characters; nothing is sent; pending checks
  are cancelled (S7).
- **Record the manager's decision** (`case_decide`): approve, change or decline the pending
  report, either by picking the manager's own message on the case or by typing words heard
  another way, such as by phone (M155: "said by phone, recorded by (name)"). The agent then wakes
  at once to tell people, or at hand back when the case is held.

Step 2, the actions that send or wake the agent (owner, 2026-11-22: S3, S4, S8, S10–S12):

- **Send as staff** (`case_send`): only while the case is taken over (S3), to one person on the
  case, as typed (line breaks kept, at most 1,000 characters). No reply reminder starts. It goes
  through the same sending as the agent's messages, so a merchant placing an order gets it when
  they finish (S10), and the result says so. Its key starts with `staff:`, so the message rules,
  "Quality on real cases" and ratings skip it, and the agent sees it as sent by staff.
- **Re-send the report** (`case_resend_report`): the pending report again, to the manager it went
  to, at most once an hour after its last send (S4). Refused while its first send is still listed
  as unsent (use "Resend once" there), and when it is out of date: a reply on the case or a
  company step after the report (S11, after re-reading the order). The manager's reminder and
  silence check start again.
- **Check now** (`case_check_now`): the agent looks at the case once, soon (a paid model call),
  through a scheduled wake like hand back. Refused while the case is held, while the agent is
  off, while a wake already waits, and within 10 minutes of the last check now (S12).

Every action is an operations action: recorded once with the typed name and the time (a name
is a record, not a sign-in), refused on a closed case, and applied under the case's lock so it
never runs at the same moment as an agent wake on that case.
"""

import asyncio
from contextlib import nullcontext
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from wasel_core.coordination.timing import BEIRUT, working_time
from wasel_core.coordination.tools import STAFF_KEY, schedule_silence
from wasel_core.domain.coordination import (
    CaseDeadline,
    CoordinationRole,
    DeadlineKind,
    DeadlineState,
    InboundMessage,
    OutboundMessage,
    OutboundState,
    ProposalState,
    WakeReason,
)
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_core.memory.errors import MemoryConflict, MemoryNotFound

HOLD = ("case_take_over", "case_hand_back")
SENDS = ("case_send", "case_resend_report", "case_check_now")  # step 2
ACTIONS = (*HOLD, "case_clear_flag", "case_next_check", "case_close", "case_decide", *SENDS)
HELD_TOO_LONG = timedelta(hours=2)  # owner, 2026-11-22 (revised from 3 hours the same day)
MOVE_LIMIT = timedelta(days=7)
# A person's reminder and the final check after it (M27): moved together.
PAIRED = (
    DeadlineKind.REMINDER,
    DeadlineKind.PROPOSE_WITHOUT_ANSWER,
    DeadlineKind.FOLLOW_THROUGH_SILENT,
    DeadlineKind.MANAGER_FLAG,
)
CLOSE_REASON = 10
MESSAGE_LIMIT = 1000
RESEND_GAP = timedelta(hours=1)  # S4
CHECK_GAP = timedelta(minutes=10)  # S12
DECISIONS = {
    "approve": ProposalState.APPROVED,
    "change": ProposalState.CHANGED,
    "decline": ProposalState.DECLINED,
}
LABELS = {
    "case_take_over": "Take over",
    "case_hand_back": "Hand back",
    "case_clear_flag": "Clear the flag",
    "case_next_check": "Change the next check",
    "case_close": "Close",
    "case_decide": "Record the manager's decision",
    "case_send": "Send as staff",
    "case_resend_report": "Re-send the report",
    "case_check_now": "Check now",
}


class Refused(Exception):
    """The action does not apply to this case now; nothing changed."""


def _holds(db, case_id: str | None = None) -> dict:
    """Case id to the take-over row, for every case whose latest hold action is a take-over."""
    query = (
        "SELECT target, action, actor, at FROM operations_actions WHERE result='done' "
        "AND action IN (?,?)"
    )
    args: list = list(HOLD)
    if case_id is not None:
        query += " AND target=?"
        args.append(case_id)
    latest = {}
    for target, action, actor, at in db.execute(query + " ORDER BY sequence", args):
        latest[target] = (action, actor, at)
    return {
        target: {"by": actor, "since": datetime.fromisoformat(at)}
        for target, (action, actor, at) in latest.items()
        if action == "case_take_over"
    }


def holds(db) -> dict:
    return _holds(db)


def held(service, case_id) -> dict | None:
    """Who holds this case and since when, or None when the agent may act on it."""
    with service.database.transaction() as db:
        return _holds(db, str(case_id)).get(str(case_id))


def hold_flags(hold: dict | None, now: datetime) -> list[str]:
    if hold is None:
        return []
    flags = [f"Held by staff ({hold['by']})"]
    if now - hold["since"] >= HELD_TOO_LONG:
        flags.append("Held too long")
    return flags


def lock(service, action: str, target: str):
    """The case's lock, so an action waits for a wake already running on the case."""
    coordinator = service.coordinator
    if action not in ACTIONS or coordinator is None:
        return nullcontext()
    try:
        case_id = UUID(target)
    except ValueError:
        return nullcontext()
    return coordinator.case_locks.hold(str(case_id))


def _store(service) -> SQLiteCoordinationStore:
    coordinator = service.coordinator
    return (
        coordinator.store if coordinator is not None else SQLiteCoordinationStore(service.database)
    )


def _case(service, store, target):
    try:
        case_id = UUID(target)
    except ValueError:
        raise Refused("that is not a case") from None
    with service.database.transaction() as db:
        row = db.execute(
            "SELECT merchant_id FROM coordination_cases WHERE case_id=?", (str(case_id),)
        ).fetchone()
    if row is None:
        raise Refused("no such case")
    case = store.load_case(row["merchant_id"], case_id)
    if not case.is_open:
        raise Refused("the case is closed")
    return case


def apply(service, action, target, actor, detail=None, fields=None) -> str:
    """Apply one staff action on a case. Returns "done"; raises Refused with the reason."""
    store = _store(service)
    case = _case(service, store, target)
    now = service.clock()
    hold = held(service, case.case_id)
    fields = fields or {}
    if action == "case_take_over":
        if hold is not None:
            raise Refused(f"the case is already held by {hold['by']}")
        store.trace(case, "staff_took_over", now, by=actor)
        return "done"
    if action == "case_hand_back":
        if hold is None:
            raise Refused("the case is not held by staff")
        _hand_back(service, store, case, actor, detail, now)
        return "done"
    if action == "case_clear_flag":
        if case.flagged_at is None:
            raise Refused("the case has no flag to clear")
        store.clear_flag(case.merchant_id, case.case_id)
        store.trace(case, "staff_cleared_flag", now, by=actor, flag=case.flag_reason)
        return "done"
    if action == "case_next_check":
        coordinator = service.coordinator
        timings = coordinator.policy.coordination_timings if coordinator is not None else None
        _move_check(store, case, actor, detail, now, timings)
        return "done"
    if action == "case_close":
        reason = (detail or "").strip()
        if len(reason) < CLOSE_REASON:
            raise Refused(f"type a reason of at least {CLOSE_REASON} characters")
        store.close_case(
            case.merchant_id, case.case_id, closed_by=f"staff:{actor}", reason=reason, at=now
        )
        store.trace(case, "staff_closed", now, by=actor)
        return "done"
    if action == "case_decide":
        _decide(service, store, case, actor, fields, now, held_now=hold is not None)
        return "done"
    if action == "case_send":
        if hold is None:
            raise Refused("take over the case first")
        return _send(service, store, case, actor, fields, now)
    if action == "case_resend_report":
        return _resend_report(service, store, case, actor, now)
    if action == "case_check_now":
        if hold is not None:
            raise Refused("the case is held by staff; hand it back first")
        _check_now(service, store, case, actor, now)
        return "done"
    raise Refused("unknown case action")


def _hand_back(service, store, case, actor, note, now) -> None:
    # Owner, 2026-11-22 (second review, point 1): only a missed reminder is dropped, since it
    # would send a stale nudge. Every other missed check still moves the case on (propose without
    # an answer, tell the manager about silence, follow up a decided step, flag a silent manager,
    # the company-record check), so it stays due and runs as usual after hand back.
    for deadline in store.case_deadlines(case.merchant_id, case.case_id):
        if (
            deadline.state != DeadlineState.PENDING
            or deadline.due_at > now
            or deadline.kind != DeadlineKind.REMINDER
        ):
            continue
        store.cancel_deadline(case.merchant_id, deadline.deadline_id, at=now)
        store.trace(
            case,
            "check_after_hold",
            now,
            check=deadline.kind,
            result="dropped",
            due_at=deadline.due_at.isoformat(),
        )
    # One fresh check at once. A pending wake (a reply or event that came during the hold)
    # is kept as that check, with its own reason, so a reply is read as a reply.
    store.schedule_deadline(
        case.merchant_id,
        CaseDeadline(
            case_id=case.case_id,
            kind=DeadlineKind.WAKE,
            due_at=now,
            created_at=now,
            note=WakeReason.HANDED_BACK,
        ),
    )
    note = " ".join((note or "").split())[:500]
    store.trace(case, "staff_handed_back", now, by=actor, **({"note": note} if note else {}))


def _move_check(store, case, actor, typed, now, timings=None) -> None:
    try:
        local = datetime.fromisoformat((typed or "").strip())
    except ValueError:
        raise Refused("type the new time as date and time, Beirut time") from None
    due = (local if local.tzinfo else local.replace(tzinfo=BEIRUT)).astimezone(now.tzinfo)
    if due <= now:
        raise Refused("the new time must be in the future")
    if due > now + MOVE_LIMIT:
        raise Refused("the new time must be within 7 days")
    pending = [
        d
        for d in store.case_deadlines(case.merchant_id, case.case_id)
        if d.state == DeadlineState.PENDING
    ]
    if not pending:
        raise Refused("no check is scheduled on this case")
    earliest = min(pending, key=lambda d: d.due_at)
    # Second review, point 2: a reminder and the final check for the same person move together,
    # keeping their gap, so nobody is reported silent before being reminded.
    group = [earliest]
    if earliest.thread_id is not None and earliest.kind in PAIRED:
        group = [d for d in pending if d.thread_id == earliest.thread_id and d.kind in PAIRED]
    shift = due - earliest.due_at
    moved = []
    for deadline in sorted(group, key=lambda d: d.due_at):
        new = deadline.due_at + shift
        if timings is not None:
            new = working_time(new, timings)  # M142: nothing timed goes out at night
        try:
            store.move_deadline(case.merchant_id, deadline.deadline_id, due_at=new, at=now)
        except (MemoryConflict, MemoryNotFound) as error:
            raise Refused(str(error)) from None
        moved.append((deadline, new))
    for deadline, new in moved:
        store.trace(
            case,
            "staff_moved_check",
            now,
            by=actor,
            check=deadline.kind,
            old=deadline.due_at.isoformat(),
            new=new.isoformat(),
        )


def _report_thread(store, case, proposal):
    """The manager's thread the report went to, or None before it was sent."""
    for person in store.participants(case.merchant_id, case.case_id):
        if person.role != CoordinationRole.BRANCH_MANAGER:
            continue
        if store.outbound_by_key(person.thread_id, f"proposal:{proposal.proposal_id}"):
            return store.load_thread(person.thread_id)
    return None


def _decide(service, store, case, actor, fields, now, *, held_now) -> None:
    state = DECISIONS.get(fields.get("decision", ""))
    if state is None:
        raise Refused("choose approve, change or decline")
    proposals = store.case_proposals(case.merchant_id, case.case_id)
    proposal = proposals[-1] if proposals else None
    if proposal is None or proposal.state != ProposalState.PENDING:
        raise Refused("no report is waiting for the manager's decision")
    thread = _report_thread(store, case, proposal)
    if thread is None:
        raise Refused("the report has not been sent to the manager yet")
    how = fields.get("how")
    message_id = None
    if how == "message":
        try:
            chosen = UUID(fields.get("message", ""))
        except ValueError:
            raise Refused("pick the manager's message") from None
        message = next(
            (
                m
                for m in store.case_messages(case.merchant_id, case.case_id)
                if isinstance(m, InboundMessage) and m.message_id == chosen
            ),
            None,
        )
        if message is None or message.thread_id != thread.thread_id:
            raise Refused("that is not a message from the manager the report went to")
        if message.received_at < proposal.created_at:
            raise Refused("that message came before the report")
        words, message_id = message.text.strip(), message.message_id
    elif how == "phone":
        words = " ".join((fields.get("words") or "").split())
        if len(words) < 3:
            raise Refused("type the manager's words as you heard them")
    else:
        raise Refused("pick the manager's message or type the words heard by phone")
    store.decide_proposal(
        case.merchant_id,
        proposal.proposal_id,
        state=state,
        decided_by=thread.recipient.recipient_reference,
        decision_message_id=message_id,
        decision_words=words[:2000],
        decided_at_step=case.last_seen_step,
        at=now,
        recorded_by=actor,
        heard_by_phone=how == "phone",
    )
    # As when the agent records it: the manager's checks end and the flag clears.
    store.cancel_deadlines(case.merchant_id, case.case_id, at=now, thread_id=thread.thread_id)
    store.clear_flag(case.merchant_id, case.case_id)
    store.trace(case, "staff_recorded_decision", now, by=actor, how=how, state=state.value)
    if not held_now:
        # Owner, 2026-11-22: the agent wakes at once to tell people; when held, at hand back.
        store.schedule_deadline(
            case.merchant_id,
            CaseDeadline(
                case_id=case.case_id,
                kind=DeadlineKind.WAKE,
                due_at=now,
                created_at=now,
                note=WakeReason.DECISION_RECORDED_BY_STAFF,
            ),
        )


def _local(at: datetime) -> str:
    return at.astimezone(BEIRUT).strftime("%H:%M")


def _coordinator(service):
    if service.coordinator is None:
        raise Refused("coordination is not running in this service")
    return service.coordinator


def _sent_result(sent: OutboundMessage) -> str:
    reference = sent.send_result.provider_reference if sent.send_result else None
    if reference and reference.startswith("held:"):
        return "done: waiting until the merchant finishes placing an order"  # S10
    if sent.state != OutboundState.SENT:
        return f"failed: the delivery is {sent.state}; it is listed under unsent messages"
    return "done"


def _send(service, store, case, actor, fields, now) -> str:
    """Send as staff (S3, S10): to one person on the case, as typed, no reply reminder."""
    text = (fields.get("text") or "").replace("\r\n", "\n").strip()
    if not text:
        raise Refused("type the message to send")
    if len(text) > MESSAGE_LIMIT:
        raise Refused(f"the message is {len(text)} characters; at most {MESSAGE_LIMIT}")
    people = {str(p.thread_id): p for p in store.participants(case.merchant_id, case.case_id)}
    person = people.get(fields.get("to") or "")
    if person is None:
        raise Refused("that person is not on this case")
    coordinator = _coordinator(service)
    sent = asyncio.run(
        coordinator.messenger.send(
            person.thread_id,
            ((case.merchant_id, case.case_id),),
            text,
            dedupe_key=f"{STAFF_KEY}send:{uuid4()}",
        )
    )
    store.trace(
        case, "staff_sent", now, by=actor, role=person.role.value, message_id=str(sent.message_id)
    )
    return _sent_result(sent)


def _resend_report(service, store, case, actor, now) -> str:
    """Re-send the report (S4, S11): the pending report again, only while it is current."""
    proposals = store.case_proposals(case.merchant_id, case.case_id)
    proposal = proposals[-1] if proposals else None
    if proposal is None or proposal.state != ProposalState.PENDING:
        raise Refused("no report is waiting for the manager")
    thread = _report_thread(store, case, proposal)
    if thread is None:
        raise Refused("the report has not been sent to the manager yet")
    original = store.outbound_by_key(thread.thread_id, f"proposal:{proposal.proposal_id}")
    if any(item.message.message_id == original.message_id for item in store.unsent_outbound()):
        raise Refused(
            "the report's first send is not confirmed: use Resend once under unsent messages"
        )
    again = f"{STAFF_KEY}report:{proposal.proposal_id}:"
    sends = [
        m
        for m in store.thread_messages(thread.thread_id)
        if isinstance(m, OutboundMessage)
        and (m.message_id == original.message_id or m.dedupe_key.startswith(again))
    ]
    last = max(m.claimed_at for m in sends)
    if now - last < RESEND_GAP:
        raise Refused(
            f"the report was sent at {_local(last)} Beirut; re-send after "
            f"{_local(last + RESEND_GAP)}"
        )
    newer = "Check now so the agent reports again"
    if any(
        isinstance(m, InboundMessage) and m.received_at > proposal.created_at
        for m in store.case_messages(case.merchant_id, case.case_id)
    ):
        raise Refused(f"the report is out of date (a newer reply): use {newer}")
    coordinator = _coordinator(service)
    history = asyncio.run(coordinator.company_history(case))
    if history is None:
        raise Refused("the company record could not be read; try again")
    if any(step.occurred_at > proposal.created_at for step in history.steps):
        raise Refused(f"the report is out of date (a newer company step): use {newer}")
    sent = asyncio.run(
        coordinator.messenger.send(
            thread.thread_id,
            ((case.merchant_id, case.case_id),),
            original.request.text,
            dedupe_key=f"{again}{len(sends)}",
        )
    )
    store.trace(case, "staff_resent_report", now, by=actor, message_id=str(sent.message_id))
    if sent.state == OutboundState.SENT:
        # As after a first send (G7): the manager's reminder and silence check start again.
        schedule_silence(
            store,
            coordinator.policy,
            case.merchant_id,
            case.case_id,
            CoordinationRole.BRANCH_MANAGER,
            thread.thread_id,
            now,
            restart=True,
        )
    return _sent_result(sent)


def agent_off(service, merchant_id) -> str | None:
    """Why the agent is not acting for this merchant, or None (release plan R2)."""
    if getattr(service, "settings", None) is None:
        return None  # a service without settings has no switches
    from wasel_runtime import controls

    return controls.why_off(service, merchant_id)


def _check_now(service, store, case, actor, now) -> None:
    """Check now (S8, S12): one scheduled agent wake, soon; never two at once."""
    off = agent_off(service, case.merchant_id)
    if off:
        raise Refused(off)
    if any(
        d.kind == DeadlineKind.WAKE and d.state == DeadlineState.PENDING
        for d in store.case_deadlines(case.merchant_id, case.case_id)
    ):
        raise Refused("a check is already waiting to run")
    earlier = [
        e.recorded_at
        for e in store.case_trace(case.merchant_id, case.case_id)
        if e.kind == "staff_check_now"
    ]
    if earlier and now - max(earlier) < CHECK_GAP:
        last = max(earlier)
        raise Refused(
            f"Check now ran at {_local(last)} Beirut; try again after {_local(last + CHECK_GAP)}"
        )
    store.schedule_deadline(
        case.merchant_id,
        CaseDeadline(
            case_id=case.case_id,
            kind=DeadlineKind.WAKE,
            due_at=now,
            created_at=now,
            note=WakeReason.CHECK_NOW,
        ),
    )
    store.trace(case, "staff_check_now", now, by=actor)


def manager_messages(store, case, proposal) -> list:
    """The manager's messages since the report, for the decision form's choices."""
    thread = _report_thread(store, case, proposal)
    if thread is None:
        return []
    return [
        m
        for m in store.case_messages(case.merchant_id, case.case_id)
        if isinstance(m, InboundMessage)
        and m.thread_id == thread.thread_id
        and m.received_at >= proposal.created_at
    ]
