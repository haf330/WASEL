"""The case file: the case agent's working memory, built by code (loop rework step 2).

Owner-approved plan, 2026-11-28 (`latest/agent_loop_rework_plan.md` in the workspace). Built
fresh on every read from the saved records, so it can always be rebuilt and nothing in it is
the model's to keep: company steps, messages, trace events, proposals, commitments, deadlines
and participants. It is not yet used by any agent; today's investigator keeps its own view.

The new agent will write a few trace events of its own; older cases have none, and the file is
still built from what they recorded:

- `fact_recorded` {fact, text, message_id, quote, about?, known?}: a fact with the message it came
  from; `known` false when the reply only says they don't know. Older cases: each `point_update`
  settled with a quote becomes a fact.
- `fact_replaced` {fact, by}: the fact stays in the record but leaves the agent's view.
- `message_purpose` {message_id, purpose, expects, about?}: why a message went out, what reply it
  expects (`yes_no`, `fact`, `time`, `none`; older messages: `unknown`) and, for a question, what
  it wants to learn.
- `promise_watched` {person, step, quote, after_step, due?}: a promise WASEL watches until `due`.
- `reply_judged` {message_id, state, reply_id?}: the agent's reading of a reply against the
  question (`answered`, `not_answered`, `not_available`).
- `note_written` {text}: the agent's short note to itself; the latest one is shown.
- `manager_update` {plan, prompted}: an update sent to the manager while that plan waits;
  `prompted` when it answered the manager's own latest message.

Long-term memory here is facts only (owner): earlier cases on this order and each person's
language. No behaviour lessons.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from wasel_core.coordination.time_labels import (
    ago,
    duration,
    local,
    local_midnight,
    until,
    usual_wait,
)
from wasel_core.coordination.tools import STAFF_KEY, person_language
from wasel_core.domain.coordination import (
    CaseDeadline,
    CoordinationRole,
    DeadlineState,
    InboundMessage,
    OutboundMessage,
    OutboundState,
    ProposalState,
)
from wasel_core.domain.records import Record

DELAY_STATUSES = ("Delayed", "Delay")
# Owner, 2026-12-02 (run `eea5ffd6`): a reply that only says the person doesn't know is not a
# new fact, even when WASEL saved it as one; otherwise the no-new-fact limit never trips.
DOESNT_KNOW = re.compile(
    r"^\W*(no,?\s+)?(i\s+)?(still\s+)?(do\s*n[o']?t|did\s*n[o']?t|have\s*n[o']?t|"
    r"ha\s*ve\s+not|can\s*n?[o']?t|cannot|am\s+not\s+sure)\s+(know|ask|check|say|confirm|"
    r"tell|reach|find)",
    re.IGNORECASE,
)


def doesnt_know(quote: str | None) -> bool:
    """A short quote that opens by saying the person doesn't know or hasn't checked."""
    return bool(quote) and len(quote) <= 160 and bool(DOESNT_KNOW.match(quote.replace("’", "'")))


EXPECTS = ("yes_no", "fact", "time", "none", "unknown")
# Conversation budget (owner: whole conversation word for word, shortening only long cases).
CONVERSATION_CHARS = 60_000
# Plain names for people in the agent's view; never "parcel holder" (M146).
ROLE_NAMES = {
    "merchant": "merchant",
    "parcel_holder": "driver",
    "branch_manager": "Branch Manager",
    "branch_staff": "branch staff",
}


class Step(Record):
    number: int
    status: str
    reason: str | None = None
    detail: str | None = None
    holder: str
    at: str
    ago: str


class Line(Record):
    """One message in a person's conversation, numbered as in the whole case."""

    number: int
    said_by: Literal["them", "WASEL", "staff"]
    text: str
    at: str
    ago: str
    expects: str | None = None
    send_state: str | None = None
    reply_to: int | None = None


class Person(Record):
    id: str  # how tools name this person: their contact reference
    who: str
    role: str
    language: str | None
    state: Literal["not_contacted", "we_wait_for_them", "they_wait_for_us", "nothing_owed"]
    silent_for: str | None = None
    unanswered_in_a_row: int = 0
    replies_without_fact: int = 0
    # Owner, 2026-12-04 (decision B5): since the latest record step, they gave nothing usable:
    # silent past a reminder, or a reply saved as no help ("idk", "ma khassak", a refusal,
    # cursing, no step they can take). Code reads it from the saved facts and the pace.
    nothing_usable: bool = False
    messages_today: int = 0
    conversation: tuple[Line, ...] = ()
    earlier_messages_shortened: int = 0


class Fact(Record):
    id: str
    text: str
    said_by: str
    message: int | None
    quote: str | None
    at: str | None
    known: bool | None = None  # False: the reply only says they don't know
    no_help: bool | None = None  # True: the reply gives nothing usable for the next step


class Question(Record):
    message: int
    to: str
    text: str
    asked: str
    expects: str
    state: Literal["waiting", "answered", "not_answered", "not_available"]
    reply: int | None = None
    about: str | None = None


class Plan(Record):
    number: int
    state: Literal["proposed", "approved", "changed", "declined", "out_of_date"]
    text: str
    made: str
    decision_words: str | None = None
    decided: str | None = None
    changed_since: tuple[str, ...] = ()
    manager_updates: int = 0  # unprompted `manager_update` trace events for this plan
    # Owner, 2026-12-04 (action rules R4): what code needs to tell whether a decided plan
    # failed: the record step and message it was decided at, and whether a step watched after
    # the decision is past due.
    decided_at_step: int | None = None
    decision_message: int | None = None
    watched_step_overdue: bool = False


class Promise(Record):
    who: str
    words: str | None
    state: str
    asked: str


class Watch(Record):
    """The promise WASEL watches now (owner, 2026-12-02): `on` while it is not yet due and
    nothing new came in since it was set (no message from anyone, no new delay step)."""

    person: str
    who: str
    step: str
    due: str
    on: bool


class Timer(Record):
    """A pending timer and what it waits for (owner, 2026-12-04, action rules): `ended` says
    why it no longer fits, so a stale wait is never mistaken for the current one."""

    kind: str
    due: str
    when: str
    person: str | None = None
    waits_for: str | None = None
    ended: str | None = None


class Change(Record):
    at: str
    what: str


class CaseFile(Record):
    order: str
    now: str
    woken_because: str | None
    changed_since_last_wake: tuple[Change, ...]
    # Owner, 2026-12-04 (action rules R4): why code sees the delay as blocked, or None.
    blocked: str | None = None
    steps: tuple[Step, ...]
    usual_wait: str | None
    people: tuple[Person, ...]
    facts: tuple[Fact, ...]
    replaced_facts_hidden: int
    questions: tuple[Question, ...]
    plans: tuple[Plan, ...]
    promises: tuple[Promise, ...]
    timers: tuple[Timer, ...]
    watching: Watch | None = None
    # Record steps a customer-conditional step was already watched after (decision B1).
    conditional_checks: tuple[int, ...] = ()
    note: str | None
    note_written: str | None
    earlier_cases: tuple[str, ...]

    def view(self) -> dict:
        """What the agent reads, in the plan's order: now and why, what changed, then the file."""
        # Code's own bookkeeping for the gates stays out of the agent's view.
        return self.model_dump(
            mode="json",
            exclude_none=True,
            exclude={
                "conditional_checks": True,
                "plans": {
                    "__all__": {"decided_at_step", "decision_message", "watched_step_overdue"}
                },
            },
        )


def _role_name(role) -> str:
    return ROLE_NAMES.get(getattr(role, "value", role), str(role))


def _record_names(history) -> dict[str, str]:
    """Contact reference -> the name the company record gives that holder."""
    names = {}
    for step in history.steps:
        if step.holder.kind == "person" and step.holder.display_name:
            contact = history.holder_contact(step.sequence)
            if contact is not None:
                names[contact.recipient_reference] = step.holder.display_name
    return names


def _holder(step) -> str:
    holder = step.holder
    return holder.display_name or holder.reference or holder.kind


def build_case_file(
    store,
    case,
    history,
    now: datetime,
    *,
    woken_because: str | None = None,
    since: datetime | None = None,
    conversation_chars: int = CONVERSATION_CHARS,
    reachable=(),
) -> CaseFile:
    """Build the case file from saved records. `since` defaults to the last finished wake.

    `reachable` is (role, recipient) for people the case may contact; those not yet in the
    case appear as `not_contacted`."""
    merchant, case_id = case.merchant_id, case.case_id
    trace = store.case_trace(merchant, case_id)
    if since is None:
        finished = [e.recorded_at for e in trace if e.kind == "wake_finished"]
        since = finished[-1] if finished else None
    participants = {p.thread_id: p for p in store.participants(merchant, case_id)}
    messages = store.case_messages(merchant, case_id)
    number_of = {m.message_id: n for n, m in enumerate(messages, start=1)}
    by_number = dict(enumerate(messages, start=1))
    threads = {tid: store.load_thread(tid) for tid in participants}

    names = _record_names(history)

    def label(role, reference) -> str:
        # Owner, 2026-11-30: the agent sees people "as if this was the real system": a holder
        # in the company record by that name, otherwise by their contact.
        name = names.get(reference)
        return f"{_role_name(role)} {name}" if name else f"{_role_name(role)} ({reference})"

    def who(thread_id) -> str:
        return label(participants[thread_id].role, threads[thread_id].recipient.recipient_reference)

    def sent_at(message) -> datetime:
        return message.received_at if isinstance(message, InboundMessage) else message.claimed_at

    purposes = {e.data["message_id"]: e.data for e in trace if e.kind == "message_purpose"}
    judged = {e.data["message_id"]: e.data for e in trace if e.kind == "reply_judged"}
    # Replies a fact was saved from, replaced or not: they answered something (owner, 2026-12-01).
    # A reply whose only saved facts say they don't know gave nothing new (owner, 2026-12-02).
    recorded = [
        e.data.get("message_id")
        for e in trace
        if e.kind == "fact_recorded"
        and e.data.get("known", True) is not False
        and not doesnt_know(e.data.get("quote"))
    ]
    fact_sources = {_uuid(m) for m in recorded} - {None}
    # Replies saved as no help, or as only "don't know" (owner, 2026-12-04, decision B5).
    no_help_sources = {
        _uuid(e.data.get("message_id"))
        for e in trace
        if e.kind == "fact_recorded"
        and (
            e.data.get("no_help")
            or e.data.get("known") is False
            or doesnt_know(e.data.get("quote"))
        )
    } - {None}
    current_at = history.current_step.occurred_at if history.steps else None

    # Facts: the new agent's own records, or settled points with their quotes in older cases.
    facts: dict[str, Fact] = {}
    replaced: set[str] = set()
    for event in trace:
        data = event.data
        if event.kind == "fact_recorded":
            number = number_of.get(_uuid(data.get("message_id")))
            source = by_number.get(number)
            facts[data["fact"]] = Fact(
                id=data["fact"],
                text=data["text"],
                said_by=who(source.thread_id) if source else "company record",
                message=number,
                quote=data.get("quote"),
                at=local(sent_at(source)) if source else None,
                known=(
                    False if data.get("known") is False or doesnt_know(data.get("quote")) else None
                ),
                no_help=True if data.get("no_help") else None,
            )
        elif event.kind == "fact_replaced":
            replaced.add(data["fact"])
        elif event.kind == "point_update" and data.get("state") == "settled":
            number = data.get("message")
            source = by_number.get(number) if isinstance(number, int) else None
            if source is None or not data.get("quote"):
                continue
            fid = f"P-{data['point']}"
            facts.pop(fid, None)  # a newer answer to the same point replaces the older one
            facts[fid] = Fact(
                id=fid,
                text=f"{data['point']}: {data['quote']}",
                said_by=who(source.thread_id),
                message=number,
                quote=data["quote"],
                at=local(sent_at(source)),
            )

    # Questions and conversations, person by person.
    # A manager's "no" restarts nobody's pace (owner, 2026-12-02, run `eea5ffd6`: each decline
    # reopened the questions to the merchant and driver).
    decisions = [
        p.decided_at
        for p in store.case_proposals(merchant, case_id)
        if p.decided_at is not None and p.state != ProposalState.DECLINED
    ]
    step_times = [s.occurred_at for s in history.steps]
    # Owner, 2026-12-02 (run `b37c0254`): the manager asked WASEL to settle something before
    # deciding, but two "I don't know" replies had ended the questions to the one person who
    # could do it, so WASEL handed the case to staff. A manager message while their decision is
    # still open lifts that block once; a decision, a "no" included, does not.
    proposals = store.case_proposals(merchant, case_id)
    asked_by_manager = [
        m.received_at
        for m in messages
        if isinstance(m, InboundMessage)
        and participants[m.thread_id].role == CoordinationRole.BRANCH_MANAGER
        and any(
            p.state == ProposalState.PENDING and p.created_at < m.received_at for p in proposals
        )
    ]
    people, questions = [], []
    for thread_id, participant in participants.items():
        mine = [m for m in messages if m.thread_id == thread_id]
        lines = []
        quoted = {}
        for message in mine:
            n = number_of[message.message_id]
            if isinstance(message, InboundMessage):
                lines.append(
                    _line(
                        n,
                        "them",
                        message.text,
                        message.received_at,
                        now,
                        reply_to=quoted.get(message.reply_to),
                    )
                )
                continue
            if message.state == OutboundState.SENT and message.send_result is not None:
                reference = message.send_result.provider_reference
                if reference is not None:
                    quoted[reference] = n
            staff = message.dedupe_key.startswith(STAFF_KEY)
            purpose = purposes.get(str(message.message_id), {})
            expects = purpose.get("expects", "unknown")
            lines.append(
                _line(
                    n,
                    "staff" if staff else "WASEL",
                    message.request.text,
                    message.claimed_at,
                    now,
                    expects=expects,
                    send_state=str(message.state),
                )
            )
            if staff or expects == "none":
                continue
            reply = next(
                (
                    m
                    for m in mine
                    if isinstance(m, InboundMessage) and m.received_at > message.claimed_at
                ),
                None,
            )
            reading = judged.get(str(message.message_id))
            if reading:
                state = reading["state"]
                reply_number = number_of.get(_uuid(reading.get("reply_id")))
            elif reply is not None:
                state, reply_number = "answered", number_of[reply.message_id]
            else:
                state, reply_number = "waiting", None
            questions.append(
                Question(
                    message=n,
                    to=who(thread_id),
                    text=message.request.text,
                    asked=local(message.claimed_at),
                    expects=expects,
                    state=state,
                    reply=reply_number if state != "waiting" else None,
                    about=purpose.get("about") or None,
                )
            )
        people.append(
            _person(
                store,
                case,
                participant,
                threads[thread_id],
                who(thread_id),
                mine,
                lines,
                purposes,
                now,
                resets=(*decisions, *step_times),
                fact_sources=fact_sources,
                fact_resets=asked_by_manager,
                no_help_sources=no_help_sources,
                current_at=current_at,
            )
        )
    joined = {threads[tid].recipient.recipient_reference for tid in participants}
    for role, recipient in reachable:
        if recipient.recipient_reference in joined:
            continue
        joined.add(recipient.recipient_reference)
        people.append(
            Person(
                id=recipient.recipient_reference,
                who=label(role, recipient.recipient_reference),
                role=_role_name(role),
                language=None,
                state="not_contacted",
            )
        )
    cited = {f.message for k, f in facts.items() if k not in replaced and f.message}
    people = _shorten(people, cited, conversation_chars)
    # Owner, 2026-12-04 (play B replay): a step that waits on the customer, watched once, is no
    # help once its check passed on the same delay with nothing new from that person, even
    # when the agent never marked the reply itself as no help.
    if history.steps:
        current = history.current_step
        stale = {
            e.data.get("person")
            for e in trace
            if e.kind == "promise_watched"
            and e.data.get("depends_on_customer")
            and e.data.get("after_step") == current.sequence
            and e.data.get("due")
            and datetime.fromisoformat(e.data["due"]) <= now
            and not any(
                isinstance(m, InboundMessage)
                and m.received_at > e.recorded_at
                and threads.get(m.thread_id) is not None
                and threads[m.thread_id].recipient.recipient_reference == e.data.get("person")
                for m in messages
            )
        }
        people = [
            p.model_copy(update={"nothing_usable": True}) if p.id in stale else p for p in people
        ]
    plans = _plans(store, case, history, messages, trace, now)
    watching = _watching(trace, history, messages, people, now)

    return CaseFile(
        order=case.company_order_number,
        now=local(now),
        woken_because=woken_because,
        changed_since_last_wake=_changes(store, case, history, messages, number_of, who, since),
        steps=tuple(
            Step(
                number=s.sequence,
                status=s.status,
                reason=s.reason,
                detail=s.detail,
                holder=_holder(s),
                at=local(s.occurred_at),
                ago=ago(s.occurred_at, now),
            )
            for s in history.steps
        ),
        usual_wait=usual_wait(history.steps, now),
        people=tuple(people),
        facts=tuple(f for k, f in facts.items() if k not in replaced),
        replaced_facts_hidden=len(replaced & set(facts)),
        questions=tuple(questions),
        plans=plans,
        promises=tuple(
            Promise(
                who=who(c.thread_id) if c.thread_id in threads else _role_name(c.role),
                words=c.words,
                state=str(c.state),
                asked=local(c.asked_at),
            )
            for c in store.case_commitments(merchant, case_id)
        ),
        timers=tuple(
            Timer(
                kind=str(t.deadline.kind),
                due=local(t.deadline.due_at),
                when=until(t.deadline.due_at, now),
                person=who(t.deadline.thread_id) if t.deadline.thread_id in threads else None,
                waits_for=t.waits_for,
                ended=t.ended,
            )
            for t in timer_states(store, case, history, trace=trace, messages=messages, who=who)
        ),
        watching=watching,
        blocked=_blocked(history, people, plans, watching),
        conditional_checks=tuple(
            e.data["after_step"]
            for e in trace
            if e.kind == "promise_watched"
            and e.data.get("depends_on_customer")
            and isinstance(e.data.get("after_step"), int)
        ),
        note=_note(trace)[0],
        note_written=_note(trace)[1],
        earlier_cases=tuple(
            f"Opened {local(c.opened_at)} ({c.trigger}); "
            + (f"closed: {c.closure_reason or c.closed_by}" if c.closed_at else "still open")
            for c in store.cases_for_order(merchant, case.company_order_number)
            if c.case_id != case_id
        ),
    )


def _uuid(value):
    try:
        return UUID(str(value)) if value else None
    except ValueError:
        return None


def _line(number, by, text, at, now, *, expects=None, send_state=None, reply_to=None) -> Line:
    return Line(
        number=number,
        said_by=by,
        text=text,
        at=local(at),
        ago=ago(at, now),
        expects=expects,
        send_state=send_state if send_state not in (None, "sent") else None,
        reply_to=reply_to,
    )


def _person(
    store,
    case,
    participant,
    thread,
    name,
    mine,
    lines,
    purposes,
    now,
    resets,
    fact_sources=(),
    fact_resets=(),
    no_help_sources=(),
    current_at=None,
) -> Person:
    """A person's state and pace counters (owner, 2026-11-28: message-pace limits).

    `unanswered_in_a_row` counts WASEL's messages since their last reply, a new company step or
    a manager decision; `messages_today` counts WASEL's messages since local midnight.
    `replies_without_fact` counts their replies no fact was saved from ("I don't know", "I can't")
    since their last reply that gave one, a new company step, a manager decision or a manager
    message while their decision is open (`fact_resets`) (owner, 2026-12-01: a reply that answers
    nothing does not restart the pace).
    """
    # Owner, 2026-12-01 (tuning run `4bbeb94d`): a message that failed to send was not received,
    # so it neither counts toward the pace nor makes WASEL wait for a reply.
    mine = [
        m for m in mine if not (isinstance(m, OutboundMessage) and m.state == OutboundState.FAILED)
    ]
    ours = [
        m for m in mine if isinstance(m, OutboundMessage) and not m.dedupe_key.startswith(STAFF_KEY)
    ]
    theirs = [m for m in mine if isinstance(m, InboundMessage)]
    last_reply = theirs[-1].received_at if theirs else None
    floor = max([t for t in (last_reply, *resets) if t is not None and t <= now], default=None)
    in_a_row = sum(1 for m in ours if floor is None or m.claimed_at > floor)
    today = sum(1 for m in ours if m.claimed_at >= local_midnight(now))
    gave = [m.received_at for m in theirs if m.message_id in fact_sources]
    since = max(
        [t for t in (*gave, *resets, *fact_resets) if t is not None and t <= now], default=None
    )
    without_fact = sum(
        1
        for m in theirs
        if m.message_id not in fact_sources and (since is None or m.received_at > since)
    )
    if not mine:
        state, silent = "not_contacted", None
    elif isinstance(mine[-1], InboundMessage):
        state, silent = "they_wait_for_us", None
    else:
        expects = purposes.get(str(mine[-1].message_id), {}).get("expects", "unknown")
        if expects == "none":
            state, silent = "nothing_owed", None
        else:
            state, silent = "we_wait_for_them", duration(now - mine[-1].claimed_at)
    recent = [m for m in theirs if current_at is None or m.received_at > current_at]
    nothing_usable = bool(
        (recent and recent[-1].message_id in no_help_sources)
        or without_fact >= 2
        or (in_a_row >= 2 and state == "we_wait_for_them")
    )
    return Person(
        id=thread.recipient.recipient_reference,
        who=name,
        role=_role_name(participant.role),
        language=person_language(store, case, participant.role, thread),
        state=state,
        silent_for=silent,
        unanswered_in_a_row=in_a_row,
        replies_without_fact=without_fact,
        nothing_usable=nothing_usable,
        messages_today=today,
        conversation=tuple(lines),
    )


def _shorten(people, cited, budget) -> list[Person]:
    """Drop the oldest uncited messages, person by person, only when the case is long."""

    def size(ps):
        return sum(len(line.text) + 60 for p in ps for line in p.conversation)

    people = list(people)
    while size(people) > budget:
        longest = max(range(len(people)), key=lambda i: len(people[i].conversation))
        person = people[longest]
        keep = list(person.conversation)
        drop = next((i for i, line in enumerate(keep[:-6]) if line.number not in cited), None)
        if drop is None:
            break
        del keep[drop]
        people[longest] = person.model_copy(
            update={
                "conversation": tuple(keep),
                "earlier_messages_shortened": person.earlier_messages_shortened + 1,
            }
        )
    return people


def _plans(store, case, history, messages, trace, now=None) -> tuple[Plan, ...]:
    plans = []
    proposals = store.case_proposals(case.merchant_id, case.case_id)
    for number, proposal in enumerate(proposals, start=1):
        state = {
            ProposalState.PENDING: "proposed",
            ProposalState.APPROVED: "approved",
            ProposalState.CHANGED: "changed",
            ProposalState.DECLINED: "declined",
        }[proposal.state]
        end = proposal.decided_at
        changed = [
            f"company step {s.sequence}: {s.status}"
            for s in history.steps
            if s.occurred_at > proposal.created_at and (end is None or s.occurred_at <= end)
        ] + [
            f"new message {n}"
            for n, m in enumerate(messages, start=1)
            if isinstance(m, InboundMessage)
            and m.received_at > proposal.created_at
            and (end is None or m.received_at < end)
            and m.message_id != proposal.decision_message_id
        ]
        later = number < len(proposals)
        # A manager update about this plan brings it up to date: only company steps after the
        # latest one make a pending plan out of date (tuning run 3, 2026-11-30: a second report
        # on an out-of-date plan hit the one-pending-proposal rule).
        told = max(
            (
                e.recorded_at
                for e in trace
                if e.kind == "manager_update" and e.data.get("plan") == number
            ),
            default=proposal.created_at,
        )
        stale = any(
            s.occurred_at > told and (end is None or s.occurred_at <= end) for s in history.steps
        )
        if state == "proposed" and (later or stale):
            state = "out_of_date"
        plans.append(
            Plan(
                number=number,
                state=state,
                text=proposal.proposed_solution,
                made=local(proposal.created_at),
                decision_words=proposal.decision_words,
                decided=local(proposal.decided_at) if proposal.decided_at else None,
                changed_since=tuple(changed),
                manager_updates=sum(
                    1
                    for e in trace
                    if e.kind == "manager_update"
                    and e.data.get("plan") == number
                    and not e.data.get("prompted")
                ),
                decided_at_step=proposal.decided_at_step,
                decision_message=next(
                    (
                        n
                        for n, m in enumerate(messages, start=1)
                        if m.message_id == proposal.decision_message_id
                    ),
                    None,
                ),
                watched_step_overdue=bool(
                    end is not None
                    and now is not None
                    and any(
                        e.kind == "promise_watched"
                        and e.recorded_at >= end
                        and e.data.get("due")
                        and datetime.fromisoformat(e.data["due"]) <= now
                        for e in trace
                    )
                ),
            )
        )
    return tuple(plans)


OUTCOME_STATUSES = ("Delivered", "Delivered & Return", "Canceled", "Cancel Confirmed", "Returned")


@dataclass(frozen=True)
class TimerState:
    deadline: CaseDeadline
    purpose: str  # reply, decision, promise or check
    waits_for: str
    ended: str | None = None


def timer_states(store, case, history, *, trace=None, messages=None, who=None):
    """Pending timers with what each waits for and, when that is over, why (owner, 2026-12-04).

    A reply wait ends when that person replies; a manager decision wait when the manager
    decides; a promise check when the record shows a new delay, attempt or holder; every timer
    when the record shows an outcome. Code reads these from the records alone."""
    merchant, case_id = case.merchant_id, case.case_id
    trace = trace if trace is not None else store.case_trace(merchant, case_id)
    messages = messages if messages is not None else store.case_messages(merchant, case_id)
    proposals = store.case_proposals(merchant, case_id)
    threads = {p.thread_id for p in store.participants(merchant, case_id)}

    def name(thread_id):
        if who is not None and thread_id in threads:
            return who(thread_id)
        return "them"

    by_id = {e.data.get("deadline"): e for e in trace if e.kind in ("wake_set", "promise_watched")}
    by_time = {e.recorded_at: e for e in trace if e.kind in ("wake_set", "promise_watched")}
    found = []
    for deadline in store.case_deadlines(merchant, case_id):
        if deadline.state != DeadlineState.PENDING or str(deadline.kind) == "wake":
            continue
        since = deadline.created_at
        event = by_id.get(str(deadline.deadline_id)) or by_time.get(since)
        note = deadline.note or ""
        later = [s for s in history.steps if s.occurred_at > since]
        outcome = next((s for s in later if s.status in OUTCOME_STATUSES), None)
        ended = f"the record shows {outcome.status}" if outcome else None
        if note.startswith("promise:") or (event and event.kind == "promise_watched"):
            purpose, waits_for = "promise", note.removeprefix("promise:").strip() or "a promise"
            start = next(
                (
                    s
                    for s in history.steps
                    if event is not None and s.sequence == event.data.get("after_step")
                ),
                None,
            )
            moved = next(
                (
                    s
                    for s in later
                    if s.status in DELAY_STATUSES
                    or (start is not None and _holder(s) != _holder(start))
                ),
                None,
            )
            if ended is None and moved is not None:
                ended = f"company step {moved.sequence}: {moved.status}, {_holder(moved)}"
        else:
            data = event.data if event is not None else {}
            purpose = data.get("purpose") or ("reply" if data.get("waiting_for") else "check")
            waits_for = data.get("why") or note.removeprefix("wake:").strip()
            person = data.get("waiting_for")
            if ended is None and purpose == "decision":
                decided = next(
                    (p for p in proposals if p.decided_at is not None and p.decided_at > since),
                    None,
                )
                if decided is not None:
                    ended = f"the manager decided ({decided.state})"
            if ended is None and purpose in ("reply", "decision") and person:
                replied = next(
                    (
                        m
                        for m in messages
                        if isinstance(m, InboundMessage)
                        and m.received_at > since
                        and m.thread_id in threads
                        and store.load_thread(m.thread_id).recipient.recipient_reference == person
                    ),
                    None,
                )
                if replied is not None and purpose == "reply":
                    ended = f"{name(replied.thread_id)} replied"
        found.append(
            TimerState(deadline=deadline, purpose=purpose, waits_for=waits_for[:200], ended=ended)
        )
    return tuple(found)


def _watching(trace, history, messages, people, now) -> Watch | None:
    watched = [e for e in trace if e.kind == "promise_watched" and e.data.get("due")]
    if not watched:
        return None
    event = watched[-1]
    due = datetime.fromisoformat(event.data["due"])
    since = event.recorded_at
    news = any(isinstance(m, InboundMessage) and m.received_at > since for m in messages) or any(
        s.occurred_at > since and s.status in DELAY_STATUSES for s in history.steps
    )
    pid = event.data["person"]
    name = next((p.who for p in people if p.id == pid), pid)
    return Watch(
        person=pid,
        who=name,
        step=event.data.get("step", ""),
        due=local(due),
        on=due > now and not news,
    )


def _blocked(history, people, plans, watching) -> str | None:
    """Owner, 2026-12-04 (action rules R4, decisions B4 and B5): code sees a delay as blocked
    when the latest record step is still a delay, no plan is with the manager or in force, no
    agreed step is being watched, the driver gave nothing usable since that step, and the
    merchant, once asked, gave nothing usable either. A merchant not yet asked may still help.
    Whether a routine step will move the parcel stays the agent's judgement."""
    if not history.steps:
        return None
    current = history.current_step
    if current.status not in DELAY_STATUSES:
        return None
    if plans and plans[-1].state != "declined":
        return None
    if watching is not None and watching.on:
        return None
    driver = next((p for p in people if p.role == "driver"), None)
    if driver is None or driver.state == "not_contacted" or not driver.nothing_usable:
        return None
    merchant = next((p for p in people if p.role == "merchant"), None)
    if merchant is not None and (merchant.state == "not_contacted" or not merchant.nothing_usable):
        return None
    return (
        f"The record still shows step {current.sequence} ({current.status}). Since then "
        f"{driver.who} gave nothing usable"
        + (f", and so did {merchant.who}" if merchant is not None else "")
        + ". Nobody who can act has a workable step: report one plan now. Questions to them and "
        "plain waits are refused; if a routine step will move the parcel, watch it instead."
    )


def _note(trace) -> tuple[str | None, str | None]:
    notes = [e for e in trace if e.kind == "note_written"]
    if not notes:
        return None, None
    return notes[-1].data["text"], local(notes[-1].recorded_at)


def _changes(store, case, history, messages, number_of, who, since) -> tuple[Change, ...]:
    """What happened since the agent last acted, oldest first."""
    if since is None:
        return (Change(at=local(case.opened_at), what="case opened"),)
    found: list[tuple[datetime, str]] = []
    for step in history.steps:
        if step.occurred_at > since:
            words = f"new company step {step.sequence}: {step.status}"
            found.append((step.occurred_at, words + (f" ({step.reason})" if step.reason else "")))
    for message in messages:
        if isinstance(message, InboundMessage) and message.received_at > since:
            found.append(
                (
                    message.received_at,
                    f"{who(message.thread_id)} wrote (message {number_of[message.message_id]})",
                )
            )
    for deadline in store.case_deadlines(case.merchant_id, case.case_id):
        fired = deadline.resolved_at
        if deadline.state == DeadlineState.FIRED and fired is not None and fired > since:
            found.append((fired, f"timer ran out: {deadline.kind}"))
    for proposal in store.case_proposals(case.merchant_id, case.case_id):
        if proposal.decided_at is not None and proposal.decided_at > since:
            found.append((proposal.decided_at, f"manager decision: {proposal.state}"))
    return tuple(Change(at=local(at), what=what) for at, what in sorted(found, key=lambda x: x[0]))


__all__ = ["CaseFile", "build_case_file"]
