"""Read the operations case list and timeline from saved records only."""

import os
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing, nullcontext
from datetime import datetime
from decimal import Decimal
from urllib.parse import urlsplit

from wasel_core.coordination.watching import is_cancellation
from wasel_core.domain.coordination import (
    WAITING_KINDS,
    CaseTraceEvent,
    CoordinationCase,
    InboundMessage,
)
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_runtime import controls, live_checks, ratings
from wasel_runtime.tracing import LANGFUSE_EU


def label(value):
    return str(value).replace("_", " ").capitalize()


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


def _summary(
    case, trace, roles, replies, deadlines, proposals, commitments, unsent, held, report_arrival
):
    stage = "Investigating"
    handoff = None
    waits = {}

    def waiting(thread, who, since):
        if str(thread) not in replies or since > replies[str(thread)]:
            old = waits.get(who)
            waits[who] = min(old, since) if old else since

    for event in trace:
        data = event.data
        if event.kind == "open_step":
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
        stage = "Watching agreed step"
    flags = []
    if case.flagged_at:
        flags.append(label(case.flag_reason or "Staff review"))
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
        "waiting": list(waits),
        "since": min(waits.values(), default=None),
        "waiting_since": waits,
        "next_check": next_check,
        "flags": flags,
        "needs_you": bool(flags) and case.is_open,
        "cost_usd": cost,
        "partial_cost": partial,
        "opened_at": case.opened_at,
    }


def _timeline(store, case, roles, trace, proposals, deliveries):
    key = (case.merchant_id, case.case_id)
    events = []
    seen_steps = set()

    def add(at, kind, text):
        events.append((at, kind, text))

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
        add(at, "Company step", " · ".join(str(p) for p in parts if p))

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
            if delivery:
                add(
                    delivery["held_at"], f"WASEL → {role} · Held for delivery", message.request.text
                )
                if delivery["released_at"]:
                    add(delivery["released_at"], "Message released", f"WASEL → {role}")
            else:
                add(at, f"WASEL → {role} · {label(message.state)}", message.request.text)
    for proposal in proposals:
        add(proposal.created_at, "Manager report prepared", proposal.text)
        if proposal.decided_at:
            add(
                proposal.decided_at,
                "Manager decision · " + label(proposal.state),
                proposal.decision_words,
            )
    for event in trace:
        kind, data, at = event.kind, event.data, event.recorded_at
        if kind == "open_step":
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
    if case.flagged_at:
        add(case.flagged_at, "Flag", label(case.flag_reason or "Staff review"))
    if case.closed_at:
        add(case.closed_at, "Case closed", case.closure_reason)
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
           ('call','wake_finished','open_step','open_handoff','open_asked','confirmation_sent')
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


def case_views(service, *, case_id=None, unsent=None):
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
            summary = _summary(
                case,
                trace,
                roles,
                replies,
                store.case_deadlines(*key),
                proposals,
                store.case_commitments(*key),
                min(unsent_since[case.case_id], default=None),
                [
                    item["held_at"]
                    for item in deliveries[str(case.case_id)].values()
                    if item["released_at"] is None
                ],
                report_arrival,
            )
            if is_cancellation(store, case):
                summary["kind"] = "Rejected cancellation"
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
                return summary | {
                    "events": _timeline(
                        store, case, roles, trace, proposals, deliveries[str(case_id)]
                    ),
                    "traces": _trace_links(service, str(case_id)),
                    "rating": ratings.for_case(service, str(case_id)),
                }
            rows.append(summary)
    if case_id is not None:
        return None
    return sorted(rows, key=lambda r: (not r["needs_you"], r["since"] or r["opened_at"], r["id"]))
