"""Read the operations case list and timeline from saved records only."""

import os
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing, nullcontext
from datetime import datetime
from decimal import Decimal
from hashlib import sha1
from urllib.parse import urlsplit

from wasel_core.coordination.timing import BEIRUT
from wasel_core.coordination.watching import is_cancellation
from wasel_core.domain.coordination import (
    WAITING_KINDS,
    CaseTraceEvent,
    CoordinationCase,
    InboundMessage,
    OutboundMessage,
    OutboundState,
    ProposalState,
)
from wasel_core.failures import REFUSAL_CODES
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_runtime import case_actions, controls, live_checks, ratings
from wasel_runtime.tracing import LANGFUSE_EU


def label(value):
    return str(value).replace("_", " ").capitalize()


def flag_text(reason) -> tuple[str, str | None]:
    """A case flag as a short chip and, for the agent's own words, the full reason.

    Coded reasons ("manager_silent") read as their label. A handoff in the agent's words (the
    investigator's "handoff: ...", the case agent's reason) can run to 300 characters, so the
    chip says "Staff handoff" and the reason is shown on hover and on the case page (Moustafa,
    2026-12-01: one flag filled the whole Open cases row)."""
    if not reason:
        return "Staff review", None
    if re.fullmatch(r"[a-z_]+", reason):
        return label(reason), None
    words = re.sub(r"^handoff:\s*", "", reason.strip(), flags=re.IGNORECASE)
    return "Staff handoff", (words[:1].upper() + words[1:]) or None


class _Snapshot:
    """Let the existing scoped store readers share the page's one SQLite snapshot."""

    def __init__(self, connection):
        self.connection = connection

    def transaction(self):
        return nullcontext(self.connection)


def _cost(events):
    # A scripted wake records an aggregate zero even when no provider reported a cost.
    total = Decimal(0)
    known = partial = False
    wake_costs = []
    for event in events:
        data = event.data
        if event.kind == "call":
            wake_costs.extend(m.get("reported_cost_usd") for m in data.get("model", []))
        elif event.kind == "wake_finished":
            amount = Decimal(data.get("reported_cost_usd") or "0")
            if amount or any(cost is not None for cost in wake_costs):
                total += (
                    amount
                    if data.get("reported_cost_usd") is not None
                    else sum(Decimal(cost) for cost in wake_costs if cost is not None)
                )
                known = True
            partial |= data.get("cost_known_for_all_calls") is False or None in wake_costs
            wake_costs.clear()
    for cost in wake_costs:
        if cost is not None:
            known = True
            total += Decimal(cost)
        else:
            partial = True
    return format(total, "f") if known else None, partial


def _report_arrival(db, proposal):
    """The first confirmed delivery of the report, including a staff mark or resend."""
    rows = db.execute(
        """SELECT coalesce(h.released_at, k.at, json_extract(m.payload,'$.send_result.recorded_at'))
           FROM coordination_messages original
           JOIN coordination_message_cases l ON l.message_id=original.message_id
           JOIN coordination_messages m ON m.thread_id=original.thread_id AND
                (m.message_id=original.message_id OR m.dedupe_key='resend:'||original.message_id)
           LEFT JOIN coordination_marked_sent k ON k.message_id=m.message_id
           LEFT JOIN topic_held h ON h.held_reference=json_extract(m.payload,
                                                          '$.send_result.provider_reference')
           WHERE l.case_id=? AND original.dedupe_key=? AND m.direction='outbound'
             AND (m.state='sent' OR k.at IS NOT NULL)
             AND (h.held_reference IS NULL OR h.released_at IS NOT NULL)""",
        (str(proposal.case_id), f"proposal:{proposal.proposal_id}"),
    )
    return min((datetime.fromisoformat(at) for (at,) in rows if at), default=None)


def _scheduled_plan_owners(db, trace, deadlines, proposals, roles, deliveries):
    """Use the recipient of a sent plan instruction when that wake scheduled a check."""
    if not proposals or proposals[-1].state not in (ProposalState.APPROVED, ProposalState.CHANGED):
        return []
    decided_at = proposals[-1].decided_at
    check_times = {
        d.created_at
        for d in deadlines
        if d.state == "pending" and d.kind == "timeline_check" and d.created_at >= decided_at
    }
    if not check_times:
        return []
    check_wakes = {
        event.data["wake"]
        for event in trace
        if event.recorded_at in check_times
        and event.data.get("wake")
        and (
            event.kind == "promise_watched"
            or (event.kind == "wake_set" and not event.data.get("waiting_for"))
        )
    }
    owners = {}
    for event in trace:
        data = event.data
        if (
            event.kind != "message_purpose"
            or data.get("purpose") != "instruct"
            or data.get("for_plan") != len(proposals)
            or data.get("wake") not in check_wakes
            or event.recorded_at < decided_at
        ):
            continue
        message_id = data.get("message_id")
        if message_id in deliveries and deliveries[message_id]["released_at"] is None:
            continue
        found = db.execute(
            "SELECT thread_id FROM coordination_messages WHERE message_id=? AND state='sent'",
            (message_id,),
        ).fetchone()
        if found and found[0] in roles:
            owners[roles[found[0]]] = None
    return list(owners)


def _summary(
    case,
    trace,
    roles,
    replies,
    deadlines,
    proposals,
    commitments,
    unsent,
    held,
    report_arrival,
    threads_by_recipient,
    step_owners,
):
    stage = "Investigating"
    handoff = None
    waits = {}

    def waiting(thread, who, since):
        if str(thread) not in replies or since > replies[str(thread)]:
            old = waits.get(who)
            waits[who] = min(old, since) if old else since

    wake_recipients = {}
    for event in trace:
        data = event.data
        if event.kind == "wake_set":
            wake_recipients[event.recorded_at] = data.get("waiting_for")
        elif event.kind == "open_step":
            stage = label(data.get("stage", "investigating"))
        elif event.kind == "open_handoff":
            handoff = event.recorded_at if data.get("next_owner") == "staff" else None
        elif event.kind == "wake_finished" and data.get("status") == "waiting":
            handoff = None
        elif event.kind in ("open_asked", "confirmation_sent") and data.get("thread_id"):
            thread = data["thread_id"]
            waiting(
                thread,
                roles.get(thread, label(data.get("to") or data.get("role"))),
                event.recorded_at,
            )
    pending = [d for d in deadlines if d.state == "pending"]
    for d in pending:
        if d.kind == "timeline_check" and (d.note or "").startswith("wake:"):
            thread = threads_by_recipient.get(wake_recipients.get(d.created_at))
            if thread:
                waiting(thread, roles[thread], d.created_at)
        if d.kind in WAITING_KINDS and d.thread_id:
            waiting(d.thread_id, roles.get(str(d.thread_id), "Participant"), d.created_at)
    for commitment in commitments:
        if commitment.state == "awaiting":
            who = roles.get(str(commitment.thread_id), label(commitment.role))
            waiting(commitment.thread_id, who, commitment.asked_at)
    if proposals and proposals[-1].state == "pending":
        stage = "Report with manager" if report_arrival else "Report prepared"
        if report_arrival:
            waits.setdefault("Branch manager", report_arrival)
    if case.delay_watch and not proposals and not case.delay_report_required:
        stage = "Watching quietly" if case.delay_watch.quiet else "Watching agreed step"
    if step_owners and not waits:
        stage = "Watching agreed step"
    flags, flag_reason = [], None
    if case.flagged_at:
        chip, flag_reason = flag_text(case.flag_reason)
        flags.append(chip)
    if handoff and not case.flagged_at:
        flags.append("Staff handoff")
    if unsent:
        flags.append("Unsent message")
    if held:
        flags.append("Message held for delivery")
    next_check = min((d.due_at for d in pending), default=None)
    if waits and next_check is None:
        flags.append("No next check")
    if case.flagged_at or handoff or unsent:
        waits["Staff"] = min(t for t in (case.flagged_at, handoff, unsent) if t is not None)
    if held:
        waits["Delivery"] = min(held)
    if not case.is_open:
        waits.clear()
        flags.clear()
        next_check = None
    cost, partial = _cost(trace)
    return {
        "id": str(case.case_id),
        "order": case.company_order_number,
        "kind": "Delivery delay" if case.trigger == "delay" else label(case.trigger),
        "stage": "Closed" if case.closed_at else stage,
        "step_owners": step_owners if case.is_open and not waits else [],
        "waiting": list(waits),
        "since": min(waits.values(), default=None),
        "waiting_since": waits,
        "next_check": next_check,
        "flags": flags,
        "flag_reason": flag_reason if case.is_open else None,
        "needs_you": bool(flags) and case.is_open,
        "cost_usd": cost,
        "partial_cost": partial,
        "opened_at": case.opened_at,
    }


# Staff actions plan step 1: each staff action on the case, as the timeline shows it.
STAFF_EVENTS = {
    "staff_took_over": "Taken over by staff",
    "staff_handed_back": "Handed back to the agent",
    "staff_cleared_flag": "Flag cleared by staff",
    "staff_moved_check": "Next check moved by staff",
    "staff_closed": "Closed by staff",
    "staff_recorded_decision": "Manager decision recorded by staff",
    "staff_check_now": "Check now asked by staff",
}
# Step 2 (S10): a held staff message says plainly why it waits.
STAFF_WAITING = "Waiting: the merchant is placing an order"


def _staff_text(data) -> str:
    if data.get("note"):
        return "Note: " + data["note"]
    if data.get("flag"):
        return label(data["flag"])
    if data.get("new"):
        old, new = (datetime.fromisoformat(data[k]).astimezone(BEIRUT) for k in ("old", "new"))
        return f"{label(data.get('check', 'check'))}: {old:%d %b %H:%M} → {new:%d %b %H:%M} Beirut"
    if data.get("how"):
        how = "said by phone" if data["how"] == "phone" else "the manager's message"
        return f"{label(data.get('state', ''))}, {how}"
    return ""


def _handover(row, events, hold, trace, messages, proposals):
    """Staff actions plan S9: the handover summary, from saved records only (no model)."""
    last_in = next((e for e in reversed(events) if e[1].endswith("→ WASEL")), None)
    last_out = next((e for e in reversed(events) if e[1].startswith("WASEL →")), None)
    questions = []
    for event in trace:
        if event.kind != "open_asked":
            continue
        answered = any(
            isinstance(m, InboundMessage)
            and str(m.thread_id) == event.data.get("thread_id")
            and m.received_at >= event.recorded_at
            for m in messages
        )
        if not answered:
            to = label(event.data.get("to") or "someone")
            questions.append(f"{to}: {event.data.get('about', '')}".rstrip(": "))
    proposal = proposals[-1] if proposals else None
    return {
        "by": hold["by"],
        "since": hold["since"],
        "stage": row["stage"],
        "waiting_since": row["waiting_since"],
        "last_in": last_in,
        "last_out": last_out,
        "open_questions": questions,
        "report": None if proposal is None else proposal.text,
        "report_state": None if proposal is None else label(proposal.state),
        "decision": None if proposal is None else proposal.decision_words,
        "next_check": row["next_check"],
    }


# What the case agent tried, by tool, for refused actions in the timeline and the playground
# (Moustafa, 2026-12-03: show what WASEL tried when a rule blocked it). Read from saved trace
# events only; nothing here changes what the agent does.
ACTIONS = {
    "send_message": ("Message", "send a message"),
    "report_plan": ("Report to the manager", "send a report to the branch manager"),
    "update_manager": ("Manager update", "update the branch manager"),
    "record_decision": ("Recording the decision", "record the manager's decision"),
    "watch_promise": ("Watching a promise", "watch a promised step"),
    "wake_me": ("Next check", "set its next check"),
    "hand_to_staff": ("Handoff to staff", "hand the case to staff"),
    "close_case": ("Closing the case", "close the case"),
    "record_fact": ("Recording a fact", "record a fact"),
    "write_note": ("Note", "write a note"),
}
# Trace kinds that show an action blocked or a check that could not run.
BLOCKED = (
    "case_tool_refused",
    "reader_rejected",
    "reader_failed",
    "case_wake_failed",
    "wake_failed",
    "deadline_blocked",
)
# Successful tool calls a player can see: a message, a close or a handoff.
SEEN_TOOLS = ("send_message", "report_plan", "update_manager", "close_case", "hand_to_staff")
COMPANY_READ = "company_read_failed"


def action_words(tool) -> tuple[str, str]:
    """(short name, what WASEL tried to do) for a case agent tool."""
    name = str(tool or "action")
    return ACTIONS.get(name, (label(name), "use " + label(name).lower()))


def blocked_row(event) -> tuple[str, str] | None:
    """(kind, text) of a timeline row for a refused tool call, a blocked or failed check, or the
    company record coming back; None for any other trace event."""
    kind, data = event.kind, event.data
    if kind == "case_tool_refused":
        code = str(data.get("code", ""))
        rule = REFUSAL_CODES.get(code, label(code))
        return f"Action blocked · {action_words(data.get('tool'))[0]}", f"{rule} ({code})"
    if kind == "reader_rejected":
        found = "; ".join(
            f"[{p.get('kind', 'problem')}] {p.get('why', '')}".strip()
            for p in data.get("problems") or []
        )
        text = f"Not sent. Draft: {data.get('draft', '')}".strip()
        if found:
            text += f"\nFound: {found}"
        return f"Draft blocked by the second reader · {action_words(data.get('tool'))[0]}", text
    if kind == "reader_failed":
        return (
            f"Draft held · {action_words(data.get('tool'))[0]}",
            "The second reader could not be reached; nothing was sent.",
        )
    if kind == "case_wake_failed":
        error = str(data.get("error", "error"))
        if error == COMPANY_READ:
            return "Wake failed · company record unreachable", "Nothing was sent."
        return "Wake failed", f"{label(error)}. Nothing more was done in this wake."
    if kind == "wake_failed":
        attempt = data.get("attempt")
        again = f" Trying again (attempt {attempt})." if attempt else ""
        if data.get("code") == COMPANY_READ:
            return "Wake failed · company record unreachable", "Nothing was sent." + again
        return "Wake failed", label(data.get("code", "failed")) + "." + again
    if kind == "deadline_blocked":
        return (
            "Check postponed · company record unreachable",
            f"{label(data.get('deadline', 'check'))} waits until the company record can be read.",
        )
    if kind == "company_back":
        return (
            "Recovered · company record readable again",
            "The agent carries on from what the record now shows.",
        )
    return None


def event_anchors(events) -> list[str]:
    """A stable id for each timeline row, from its time, kind and text, so a link from the
    playground still finds the row after newer rows arrive."""
    seen = Counter()
    anchors = []
    for at, kind, text in events:
        base = "ev-" + sha1(f"{at.isoformat()}|{kind}|{text}".encode()).hexdigest()[:10]
        seen[base] += 1
        anchors.append(base if seen[base] == 1 else f"{base}-{seen[base]}")
    return anchors


def latest_blocked(trace) -> int | None:
    """Index in `trace` of the latest blocked action or failed check that nothing visible
    followed: no message sent, close or handoff, no company record back, and no new wake."""
    latest = None
    for index, event in enumerate(trace):
        if event.kind in BLOCKED:
            latest = index
        elif event.kind in ("case_wake_started", "company_back") or (
            event.kind == "case_tool_done" and event.data.get("tool") in SEEN_TOOLS
        ):
            latest = None
    return latest


def _blocked(case, trace, marks, anchors) -> dict | None:
    """For the playground's Your move: the latest blocked action or failed check on an open
    case, when nothing a player can see has happened since, with its timeline row."""
    index = latest_blocked(trace) if case.is_open else None
    row = marks.get(("trace", index)) if index is not None else None
    if row is None:
        return None
    event = trace[index]
    name, tried = action_words(event.data.get("tool"))
    if event.kind == "case_tool_refused":
        code = str(event.data.get("code", ""))
        title = f"{name} blocked"
        detail = f"WASEL tried to {tried}. Rule: {REFUSAL_CODES.get(code, label(code))}"
    elif event.kind == "reader_rejected":
        why = " ".join(str(p.get("why", "")) for p in event.data.get("problems") or [])
        title = f"{name} blocked by the second reader"
        detail = f"WASEL tried to {tried}. Not sent: {why}".strip()
    elif event.kind == "reader_failed":
        title = f"{name} held"
        detail = f"WASEL tried to {tried}, but the second reader could not be reached."
    else:
        title, detail = row[1], row[2]
    return {
        "title": title,
        "detail": detail,
        "at": row[0],
        "anchor": anchors[id(row)],
        "kind": event.kind,
        "code": event.data.get("code"),
    }


# The Playground's live agent timeline (owner, 2026-12-04): a short, live view of what the case
# agent does, read from the same saved trace as the case page. Its steps and the problems it
# hits, never message text or minor detail (facts, notes' words, tool results).
WAKE_ENDS = {
    "waiting": ("Wake done · waiting", ""),
    "no_action": ("Wake done · nothing to do", ""),
    "staff": ("Wake done · handed to staff", "warn"),
    "step_cap": ("Wake stopped · step limit reached", "bad"),
    "failed": ("Wake failed", "bad"),
}
SHORT = 90  # characters for a step's one line of detail


def _short(text) -> str:
    words = " ".join(str(text or "").split())
    return words if len(words) <= SHORT else words[: SHORT - 1].rstrip() + "…"


def _local(value) -> str:
    """'04 Dec 14:05' in Beirut for an ISO time saved in the trace; the text itself otherwise."""
    try:
        return f"{datetime.fromisoformat(str(value)).astimezone(BEIRUT):%d %b %H:%M}"
    except ValueError:
        return str(value or "")


# Who a message went to, as the Playground's timeline says it (brief mode).
SENT_WORDS = {"ask": "Asked", "inform": "Told", "instruct": "Gave instructions to"}


def _wake_when(text, at) -> str | None:
    """A wake time saved as "Tuesday 15 December, 08:00" (Beirut) as ISO, its year taken from the
    event; None when the text is in another form."""
    try:
        found = datetime.strptime(str(text), "%A %d %B, %H:%M")
    except ValueError:
        return None
    local = at.astimezone(BEIRUT)
    when = found.replace(year=local.year, tzinfo=BEIRUT)
    if (local - when).days > 180:  # set in late December for early January
        when = when.replace(year=local.year + 1)
    return when.isoformat()


def _the(role) -> str:
    return "the " + str(role).lower() if role else "someone"


def agent_steps(
    trace,
    *,
    opened_at=None,
    trigger=None,
    closed_at=None,
    closure=None,
    reader=True,
    people=None,
    brief=False,
    sent_to=None,
    reason_words=None,
):
    """The case agent's steps and problems, oldest first, from saved records only. Each row is
    {at, title, detail, tone}; tone is "bad" for a problem, "warn" for a handoff, "ok" for a
    close, "live" for a wake still running and "" otherwise. With `reader=False` a draft the
    second reader stopped is left out: the agent rewrites it, and the check working is not a
    problem (owner, 2026-12-04: "it would look bad for us"). The case page keeps every row.
    `people` maps a person's id to their role words ("Driver"), so no internal id shows.

    `brief` is the Playground's reading (Moustafa, 2026-12-04): the messages the agent sent are
    rows ("Asked the driver · <about>", never the text; `sent_to` maps a message id to role
    words); a refusal in a wake that still did that action is "Caught by a rule" (warn), not a
    problem; notes are left out and the next check is said on the "Wake done" row. A row may
    carry `when` (ISO), a time the page writes in its own format after the detail.
    `reason_words` maps a stored role in a wake reason ("parcel_holder") to the words for the
    person it is ("Driver" only when known); display only, the reason itself is unchanged."""
    rows = []
    sent_to = sent_to or {}

    def add(at, title, detail="", tone="", when=None):
        row = {"at": at, "title": title, "detail": _short(detail), "tone": tone}
        if when:
            row["when"] = when
        rows.append(row)

    done = {(e.data.get("wake"), e.data.get("tool")) for e in trace if e.kind == "case_tool_done"}
    last_said = None  # the latest message purpose, for the send it belongs to
    next_check = {}  # wake -> (detail, when) of its last "wake_set", said on "Wake done"

    if opened_at is not None:
        add(opened_at, "Case opened", label(trigger or "opened"))
    running = {}

    def settle():  # a wake that ended without its own end row (a crash, a resume) is not live
        for row in running.values():
            row["tone"] = ""
        running.clear()

    for event in trace:
        kind, data, at = event.kind, event.data, event.recorded_at
        if kind == "case_wake_started":
            settle()
            title = "Wake resumed" if data.get("resumed") else "Wake started"
            reason = str(data.get("reason") or "check")
            for role, says in (reason_words or {}).items():
                reason = reason.replace(role, says.lower().replace(" ", "_"))
            add(at, title, label(reason), "live")
            running[data.get("wake")] = rows[-1]
        elif kind == "wake_finished":
            started = running.pop(data.get("wake"), None)
            if started is not None:
                started["tone"] = ""
            outcome = str(data.get("outcome", ""))
            if outcome == "closed":  # the "Case closed" row says it
                continue
            title, tone = WAKE_ENDS.get(outcome, (f"Wake done · {label(outcome)}", ""))
            steps = data.get("steps")
            detail = f"{steps} step{'' if steps == 1 else 's'}" if steps else ""
            check, when = next_check.pop(data.get("wake"), ("", None))
            if check:
                detail = f"{detail} · {check}" if detail else check
            add(at, title, detail, tone, when)
        elif kind in ("case_tool_refused", "reader_rejected", "reader_failed"):
            name, tried = action_words(data.get("tool"))
            if kind == "case_tool_refused":
                code = str(data.get("code", ""))
                if not reader and code == "reader_rejected":
                    continue
                rule = REFUSAL_CODES.get(code, label(code))
                if brief and (data.get("wake"), data.get("tool")) in done:
                    add(at, f"Caught by a rule · {name}", rule, "warn")
                else:
                    add(at, f"Blocked · {name}", rule, "bad")
            elif kind == "reader_rejected":
                if not reader:
                    continue
                why = "; ".join(str(p.get("kind", "problem")) for p in data.get("problems") or [])
                add(at, f"Draft stopped by the second reader · {name}", label(why), "bad")
            else:
                add(at, f"Draft held · {name}", "The second reader could not be reached.", "bad")
        elif kind in ("case_wake_failed", "wake_failed", "deadline_blocked"):
            if kind != "deadline_blocked":
                settle()
            title, text = blocked_row(event)
            add(at, title, text, "bad")
        elif kind == "company_back":
            add(at, blocked_row(event)[0], "", "ok")
        elif kind == "plan_reported":
            plan = data.get("plan")
            add(at, f"Reported plan {plan} to the manager" if plan else "Reported to the manager")
        elif kind == "manager_update":
            add(at, "Updated the manager", f"Plan {data.get('plan')}" if data.get("plan") else "")
        elif kind == "message_purpose":
            last_said = data
        elif kind == "case_tool_done" and data.get("tool") == "record_decision":
            add(at, "Recorded the manager's decision")
        elif kind == "case_tool_done" and brief and data.get("tool") == "send_message":
            said = last_said or {}
            last_said = None
            if '"failed"' in str(data.get("result") or ""):
                continue
            who = _the(sent_to.get(str(said.get("message_id"))))
            verb = SENT_WORDS.get(str(said.get("purpose")), "Wrote to")
            add(at, f"{verb} {who}", said.get("about") or "")
        elif kind == "decision_change":
            add(at, "Manager changed the plan")
        elif kind == "promise_watched":
            person = data.get("person") or "someone"
            who = (people or {}).get(person) or label(person)
            if brief:
                add(at, f"Watching a promise · {who}", "check", when=data.get("due"))
            else:
                add(at, f"Watching a promise · {who}", "check " + _local(data.get("due")))
        elif kind == "wake_set":
            purpose = label(data.get("purpose") or "check")
            by = " (set by code)" if data.get("by") == "code" else ""
            when = data.get("wake_at") or ""
            if brief and data.get("wake"):
                iso = _wake_when(when, at)
                who = (people or {}).get(data.get("waiting_for"))
                text = f"waiting for {_the(who)} · " if who else ""
                next_check[data["wake"]] = (
                    (f"{text}next check", iso) if iso else (f"{text}next check {when}", None)
                )
                continue
            add(at, f"Next check set · {purpose}{by}", f"at {when}" if when else "")
        elif kind == "timer_ended":
            add(at, f"Timer ended · {label(data.get('purpose') or 'check')}")
        elif kind == "note_written":
            if not brief:
                add(at, "Wrote a note")
        elif kind == "handed_to_staff":
            add(at, "Handed to staff", data.get("reason", ""), "warn")
        elif kind == "safety_flag":
            add(at, "Safety flag", label(data.get("problem") or "problem"), "bad")
        elif kind == "staff_alarm":
            add(at, "Staff alarm", label(data.get("alarm") or "alarm"), "bad")
        elif kind in STAFF_EVENTS:
            add(at, STAFF_EVENTS[kind], "", "warn")
    if closed_at is not None:
        add(closed_at, "Case closed", closure or "", "ok")
    rows.sort(key=lambda row: row["at"])
    for row in rows:
        row["at"] = row["at"].isoformat()
    return rows


def _outcome(case, summary, marks, anchors) -> dict:
    """What actually happened to the case, as its records show it, with the row to open."""

    def linked(state, text, key, link):
        row = marks.get(key)
        return {
            "state": state,
            "text": text,
            "anchor": anchors[id(row)] if row else None,
            "link": link if row else None,
        }

    if not case.is_open:
        reason = case.closure_reason or "no reason recorded"
        step = re.fullmatch(r"company step (\d+): (.+)", reason)
        if step:
            text = f"Case closed on company step {step[1]} · {step[2]}"
            if ("step", int(step[1])) in marks:
                return linked("closed", text, ("step", int(step[1])), "View company step")
            return linked("closed", text, "closed", "View closure")
        return linked("closed", f"Case closed · {reason}", "closed", "View closure")
    if case.flagged_at:
        chip, words = flag_text(case.flag_reason)
        if words:
            return linked("staff", f"Handed to staff · {words}", "flag", "View handoff")
        return linked("staff", f"Needs a person · {chip}", "flag", "View flag")
    if summary.get("held"):
        return {"state": "staff", "text": "Held by staff", "anchor": None, "link": None}
    return {
        "state": "open",
        "text": f"Case still open · {summary['stage']}",
        "anchor": None,
        "link": None,
    }


def _timeline(store, case, roles, trace, proposals, deliveries, marks=None):
    """The case's events, oldest first. `marks`, when given, is filled with the rows the
    playground links to: ("trace", index), ("step", sequence), "closed" and "flag"."""
    marks = {} if marks is None else marks
    key = (case.merchant_id, case.case_id)
    events = []
    seen_steps = set()
    staff = {
        e.data.get("message_id"): e.data.get("by", "staff")
        for e in trace
        if e.kind in ("staff_sent", "staff_resent_report")
    }

    def add(at, kind, text, mark=None):
        row = (at, kind, text)
        events.append(row)
        if mark is not None:
            marks[mark] = row

    def company_step(step, fallback):
        sequence = step.get("sequence")
        if sequence in seen_steps:
            return
        seen_steps.add(sequence)
        holder = step.get("holder") or {}
        parts = [
            step.get("status"),
            step.get("reason"),
            step.get("detail"),
            holder.get("display_name") or holder.get("reference"),
        ]
        at = datetime.fromisoformat(step["occurred_at"]) if step.get("occurred_at") else fallback
        add(at, "Company step", " · ".join(str(p) for p in parts if p), ("step", sequence))

    add(case.opened_at, "Case opened", label(case.trigger))
    for trigger in store.case_triggers(*key):
        step = trigger.data.get("step")
        if step:
            company_step(step, trigger.occurred_at)
        else:
            add(trigger.occurred_at, "Company event", label(trigger.trigger))
    for message in store.case_messages(*key):
        role = roles.get(str(message.thread_id), "Participant")
        if isinstance(message, InboundMessage):
            add(message.received_at, role + " → WASEL", message.text)
        else:
            at = message.send_result.recorded_at if message.send_result else message.claimed_at
            delivery = deliveries.get(str(message.message_id))
            by = staff.get(str(message.message_id))
            sender = f"Staff ({by})" if by else "WASEL"
            if delivery:
                held = STAFF_WAITING if by else "Held for delivery"
                add(delivery["held_at"], f"{sender} → {role} · {held}", message.request.text)
                if delivery["released_at"]:
                    add(delivery["released_at"], "Message released", f"{sender} → {role}")
            else:
                add(at, f"{sender} → {role} · {label(message.state)}", message.request.text)
    for proposal in proposals:
        add(proposal.created_at, "Manager report prepared", proposal.text)
        if proposal.decided_at:
            how = ""
            if proposal.heard_by_phone:
                how = f" · said by phone, recorded by {proposal.recorded_by}"
            elif proposal.recorded_by:
                how = f" · recorded by {proposal.recorded_by}"
            add(
                proposal.decided_at,
                "Manager decision · " + label(proposal.state) + how,
                proposal.decision_words,
            )
    for index, event in enumerate(trace):
        kind, data, at = event.kind, event.data, event.recorded_at
        row = blocked_row(event)
        if row is not None:
            add(at, *row, ("trace", index))
        elif kind == "open_step":
            step = data.get("step", {})
            action = label(step.get("next", "Decision"))
            if step.get("next") == "ask":
                action = "Ask " + ", ".join(label(a["to"]) for a in step.get("ask", []))
            add(at, "Agent decision", action)
        elif kind == "open_result" and data.get("result") != "done":
            add(at, "Action refused", data.get("result", ""))
        elif kind == "open_check" and data.get("tool") == "order_steps":
            for step in (data.get("result") or {}).get("steps", []):
                company_step(step, at)
        elif kind == "open_handoff":
            add(at, "Handoff · " + label(data.get("next_owner", "staff")), data.get("issue", ""))
        elif kind == "manager_task":
            add(at, "Manager instruction", data.get("task", ""))
        elif kind == "decision_watch_started":
            add(at, "Agent decision", "Watch for the agreed company step.")
        elif kind == "decision_watch_seen":
            add(at, "Company step observed", f"Step {data.get('step_sequence', 'recorded')}")
        elif kind == "send_confirmed_by_staff":
            add(at, "Send confirmed by staff", label(data.get("how", "confirmed")))
        elif kind == "open_confirmation_read":
            add(at, "Details check", label(data.get("read", {}).get("status", "recorded")))
        elif kind in STAFF_EVENTS:
            add(at, STAFF_EVENTS[kind] + f" · {data.get('by', 'staff')}", _staff_text(data))
        elif kind == "check_after_hold":
            what = "flag raised" if data.get("result") == "flagged" else "dropped"
            add(at, "Missed check after hold", f"{label(data.get('check', 'check'))}: {what}")
        elif kind == "staff_decision_read" and data.get("read"):
            add(at, "Agent read the recorded decision", label(data["read"]))
    if case.flagged_at:
        add(case.flagged_at, "Flag", label(case.flag_reason or "Staff review"), "flag")
    if case.closed_at:
        add(case.closed_at, "Case closed", case.closure_reason, "closed")
    return sorted(events, key=lambda event: event[0])


def _trace_links(service, case_id):
    path = service.settings.span_store
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        ids = db.execute(
            """SELECT trace_id FROM spans WHERE json_extract(attributes, '$."wasel.case"')=?
               GROUP BY trace_id ORDER BY max(start_ns) DESC""",
            (case_id,),
        ).fetchall()
    host = os.environ.get("LANGFUSE_HOST", LANGFUSE_EU).rstrip("/")
    remote = (
        service.tracing and service.tracing.sender and urlsplit(host).scheme in ("http", "https")
    )
    return [
        (tid, f"{host}/trace/{tid}" if remote else None)
        for (tid,) in ids
        if re.fullmatch("[0-9a-f]{32}", tid)
    ]


def _summary_traces(db):
    # One pass over open cases, leaving message bodies, model answers and company tool
    # results in SQLite. Only the detail page loads a case's full trace.
    result = defaultdict(list)
    for (payload,) in db.execute(
        """SELECT json_remove(t.payload,'$.data.result','$.data.step')
           FROM coordination_trace t JOIN coordination_cases c USING(case_id)
           WHERE c.closed_at IS NULL AND json_extract(t.payload,'$.kind') IN
           ('call','wake_finished','wake_set','open_step','open_handoff','open_asked',
            'confirmation_sent','message_purpose','promise_watched')
           ORDER BY t.sequence"""
    ):
        event = CaseTraceEvent.model_validate_json(payload)
        result[event.case_id].append(event)
    return result


def _deliveries(db, case_id):
    # The merchant outbox accepts a held message before it reaches the merchant.
    # Its original message reference still identifies the exact case(s).
    scope = "c.closed_at IS NULL AND h.released_at IS NULL" if case_id is None else "c.case_id=?"
    rows = db.execute(
        """SELECT l.case_id, l.message_id, h.held_at, h.released_at
           FROM topic_held h JOIN coordination_message_cases l
           ON l.message_id=json_extract(h.request,'$.message_reference')
           JOIN coordination_cases c USING(case_id) WHERE """
        + scope,
        () if case_id is None else (str(case_id),),
    )
    by_case = defaultdict(dict)
    for cid, mid, held, released in rows:
        by_case[cid][mid] = {
            "held_at": datetime.fromisoformat(held),
            "released_at": datetime.fromisoformat(released) if released else None,
        }
    return by_case


def _decision_choices(store, case, pending):
    """The decision form: whether the pending report reached the manager, and the manager's
    messages since it was prepared."""
    if pending is None or not case.is_open:
        return None
    if case_actions._report_thread(store, case, pending) is None:
        return {"sent": False, "messages": []}
    return {
        "sent": True,
        "messages": [
            {"id": str(m.message_id), "at": m.received_at, "text": m.text}
            for m in case_actions.manager_messages(store, case, pending)
        ],
    }


def _order_read_evidence(trace, messages) -> dict:
    """Order reads and the last delivered question in the recorded case event order."""
    sent = {
        str(m.message_id): m
        for m in messages
        if isinstance(m, OutboundMessage) and m.state == OutboundState.SENT
    }
    reads, question = None, None
    for event in trace:
        data = event.data
        at = event.recorded_at.astimezone(BEIRUT).strftime("%d %b %H:%M:%S Beirut")
        if event.kind == "case_tool_done" and data.get("tool") == "read_order":
            reads = {
                "at": at,
                "recorded": "order_read" in data,
                "details": data.get("order_read"),
            }
        elif event.kind == "message_purpose":
            message = sent.pop(data.get("message_id"), None)
            if message is not None and data.get("purpose") == "ask":
                question = {"at": at, "text": message.request.text, "preceding_read": reads}
    return {"latest_read": reads, "latest_question": question}


def case_views(service, *, case_id=None, unsent=None, include_order_reads=False):
    """Return all open summaries, or one saved case including its chronological timeline."""
    if unsent is None:
        unsent = (
            service.unsent_coordination()
            if service.coordinator
            else (SQLiteCoordinationStore(service.database).unsent_outbound())
        )
    unsent_since = defaultdict(list)
    for item in unsent:
        for case in item.cases:
            unsent_since[case.case_id].append(item.message.claimed_at)
    where, args = ("closed_at IS NULL", ()) if case_id is None else ("case_id=?", (str(case_id),))
    rows = []
    with service.database.transaction() as db:
        store = SQLiteCoordinationStore(_Snapshot(db))
        holds = case_actions.holds(db)
        deliveries = _deliveries(db, case_id)
        summaries = _summary_traces(db) if case_id is None else {}
        for (raw,) in db.execute("SELECT payload FROM coordination_cases WHERE " + where, args):
            case = CoordinationCase.model_validate_json(raw)
            key = case.merchant_id, case.case_id
            participants = store.participants(*key)
            counts = Counter(p.role for p in participants)
            roles = {}
            for person in participants:
                who = label(person.role)
                if counts[person.role] > 1:
                    who += " · " + store.load_thread(person.thread_id).recipient.recipient_reference
                roles[str(person.thread_id)] = who
            trace = store.case_trace(*key) if case_id is not None else summaries[case.case_id]
            proposals = store.case_proposals(*key)
            report_arrival = (
                _report_arrival(db, proposals[-1])
                if proposals and proposals[-1].state == "pending"
                else None
            )
            replies = {}
            for thread, at in db.execute(
                """SELECT m.thread_id, json_extract(m.payload,'$.received_at')
                   FROM coordination_message_cases l JOIN coordination_messages m
                   ON l.message_id=m.message_id WHERE l.case_id=? AND m.direction='inbound'
                   ORDER BY m.sequence""",
                (str(case.case_id),),
            ):
                replies[thread] = datetime.fromisoformat(at)
            threads_by_recipient = {}
            if any(e.kind == "wake_set" and e.data.get("waiting_for") for e in trace):
                for person in participants:
                    thread = store.load_thread(person.thread_id)
                    threads_by_recipient[thread.recipient.recipient_reference] = str(
                        person.thread_id
                    )
            deadlines = store.case_deadlines(*key)
            case_deliveries = deliveries[str(case.case_id)]
            summary = _summary(
                case,
                trace,
                roles,
                replies,
                deadlines,
                proposals,
                store.case_commitments(*key),
                min(unsent_since[case.case_id], default=None),
                [
                    item["held_at"]
                    for item in case_deliveries.values()
                    if item["released_at"] is None
                ],
                report_arrival,
                threads_by_recipient,
                _scheduled_plan_owners(db, trace, deadlines, proposals, roles, case_deliveries),
            )
            if is_cancellation(store, case):
                summary["kind"] = "Rejected cancellation"
            # Staff actions plan S2: a case staff took over stays in "needs you" until handed back.
            hold = holds.get(str(case.case_id)) if case.is_open else None
            if hold is not None:
                summary["flags"].extend(case_actions.hold_flags(hold, service.clock()))
                summary["needs_you"] = True
            summary["held"] = hold
            # Release plan R2: the agent switched off (or not released) leaves the case to staff.
            off = controls.why_off(service, case.merchant_id) if service.coordinator else None
            if case.is_open and off:
                summary["flags"].append(off)
                summary["needs_you"] = True
            # Step 5 (owner, 2026-11-22): the scorecard's message rules on this real case.
            checked = live_checks.for_case(db, store, case)
            summary["checks"] = checked
            if case.is_open and checked["open_reasons"]:
                reads = ", ".join(b["reads"] for b in checked["open_reasons"])
                summary["flags"].append(f"Message broke a rule: {reads}")
                summary["needs_you"] = True
            if case_id is not None:
                marks = {}
                events = _timeline(store, case, roles, trace, proposals, case_deliveries, marks)
                anchors = dict(zip(map(id, events), event_anchors(events), strict=True))
                messages = store.case_messages(*key)
                if include_order_reads:
                    summary["order_inspection"] = _order_read_evidence(trace, messages)
                pending = proposals[-1] if proposals and proposals[-1].state == "pending" else None
                return summary | {
                    "events": events,
                    "traces": _trace_links(service, str(case_id)),
                    "rating": ratings.for_case(service, str(case_id)),
                    "is_open": case.is_open,
                    "flagged": case.flagged_at is not None,
                    "handover": None
                    if hold is None
                    else _handover(summary, events, hold, trace, messages, proposals),
                    "decision_choices": _decision_choices(store, case, pending),
                    # Step 2: who staff can write to, whether the report can be re-sent, and
                    # whether the agent may act (Check now).
                    "people": [
                        {"thread": str(p.thread_id), "who": roles[str(p.thread_id)]}
                        for p in participants
                    ],
                    "report_sent": pending is not None
                    and case_actions._report_thread(store, case, pending) is not None,
                    "agent_off": off if case.is_open else None,
                    "blocked": _blocked(case, trace, marks, anchors),
                    "outcome": _outcome(case, summary, marks, anchors),
                }
            rows.append(summary)
    if case_id is not None:
        return None
    return sorted(rows, key=lambda r: (not r["needs_you"], r["since"] or r["opened_at"], r["id"]))
