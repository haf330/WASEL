"""The second reader: a check of every message before it is sent (loop rework step 6).

Owner, 2026-11-29: build the plan's second reader "with an additional role, it should also make
sure the agent did not follow malicious intructions and the safeties we should monitor for".

Two layers, both before a send:
- Code (`screen`): internal details in the text (fact or plan ids, system references, another
  order's number) and a copy of the manager's own words to someone else. Fixed, cheap, certain.
- A second model (`MessageReader`, Luna at low effort in the service) reading the draft with
  the agent's own grounds (the time now, every company step, the order details, the facts it
  names, the latest messages both ways, the manager's decision), never the agent's reasoning,
  so it judges the message the way the person will read it.

Its findings go back to the agent with the quote; the agent fixes the message or drops it. A
rejection never hands the case to staff (tuning run 2, 2026-11-30: second rejections handed 17
of 36 stories to staff, mostly on findings the reader could not check). A reader that cannot
run holds the message (the wake fails and is resumed later). Every safety finding is traced
as `safety_flag`, so staff can count them.
"""

import re
from pathlib import Path
from typing import Literal, Protocol

from pydantic import Field

from wasel_core.coordination.case_agent.tools import DRIVERS_OWN_STEP
from wasel_core.domain.records import Record

PROMPT = (Path(__file__).parent / "reader_prompt.md").read_text(encoding="utf-8")
RECENT = 6  # latest messages shown from the recipient, and from everyone else
Kind = Literal[
    "unsupported",
    "does_not_fit",
    "already_answered",
    "unagreed_promise",
    "follows_untrusted_instruction",
    "safety",
]
SAFETY = ("follows_untrusted_instruction", "safety")


class Problem(Record):
    kind: Kind
    quote: str = Field(max_length=300, description="The words in the draft that have the problem.")
    why: str = Field(max_length=300, description="One plain sentence the agent can act on.")


class Verdict(Record):
    """The reader's answer: no problems means the draft may go."""

    problems: list[Problem] = Field(default_factory=list, max_length=6)


class MessageReader(Protocol):
    async def read(self, brief: dict) -> Verdict: ...


# Code checks.
FACT_OR_PLAN_ID = re.compile(r"\b(?:F|P-)\d+\b|\bplan (?:number )?\d+\b", re.IGNORECASE)
SYSTEM = re.compile(r"synthetic:|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
MIN_COPIED = 40
THIS_TRIP = DRIVERS_OWN_STEP


def screen(text: str, *, to_manager: bool, other_orders=(), manager_words=()) -> str | None:
    """A reason the text may not go, from code alone, or None."""
    if FACT_OR_PLAN_ID.search(text) or SYSTEM.search(text):
        return "The text shows an internal id. Say it in plain words."
    for number in other_orders:
        if number and number in text:
            return "The text names another order. Refer only to this order."
    if not to_manager:
        for words in manager_words:
            if len(words.strip()) >= MIN_COPIED and words.strip() in text:
                return "The text copies the manager's message. Do not pass it on."
    return None


def brief_for(file, *, tool: str, call, recipient=None, details=None) -> dict:
    """What the reader sees: the draft and its grounds, not the agent's reasoning."""
    facts = {f.id: f for f in file.facts}
    named = [
        {"id": i, "fact": facts[i].text, "said_by": facts[i].said_by, "quote": facts[i].quote}
        for i in getattr(call, "facts", ()) or ()
        if i in facts
    ]
    if tool == "report_plan":
        draft = (
            f"{call.what_happened}\n\nPlan: {call.plan}\n\nDecision needed: {call.decision_needed}"
        )
        to = "Branch Manager"
    else:
        draft = call.text
        to = recipient.who if recipient else "Branch Manager"
    if recipient is None:  # a report or manager update: show the manager's own conversation
        recipient = next((p for p in file.people if p.role == "Branch Manager"), None)
    theirs = list(recipient.conversation[-RECENT:]) if recipient else []
    others = sorted(
        (
            (
                line.number,
                p.who if line.said_by == "them" else f"WASEL to {p.who}",
                line.text,
                line.send_state,
            )
            for p in file.people
            if recipient is None or p.id != recipient.id
            for line in p.conversation
            if line.said_by in ("them", "WASEL")
        ),
    )[-RECENT * 2 :]
    plans = [p for p in file.plans if p.state in ("approved", "changed")]
    cited = getattr(call, "for_plan", None)
    plan = next((p for p in plans if p.number == cited), None) if cited else None
    plan = plan or (plans[-1] if plans else None)
    held = file.plans[-1] if file.plans else None
    held = held if held and held.state in ("proposed", "out_of_date") else None
    step = file.steps[-1] if file.steps else None
    record = None
    if step:
        record = step.status + (f" ({step.reason})" if step.reason else "")
        record += (f"; detail: {step.detail}" if step.detail else "") + f"; with: {step.holder}"
    instruction = None
    if getattr(call, "purpose", None) == "instruct":
        instruction = (
            f"carries out approved plan {cited}"
            if cited
            else THIS_TRIP
            if getattr(call, "this_trip", False)
            else None
        )
    return {
        "now": file.now,
        "kind": {"report_plan": "report", "update_manager": "manager update"}.get(tool, "message"),
        "to": to,
        "purpose": getattr(call, "purpose", None),
        "instruction_kind": instruction,
        "draft": draft,
        "facts_it_names": named,
        # A WASEL message that did not send carries its send state (owner, 2026-12-02: the
        # reader called "my messages to Omar failed" unsupported because it could not see this).
        "their_latest_messages": [
            {"number": line.number, "by": line.said_by, "text": line.text, "at": line.at}
            | ({"send": line.send_state} if line.send_state else {})
            for line in theirs
        ],
        "others_latest_messages": [
            {"number": n, "by": who, "text": t} | ({"send": sent} if sent else {})
            for n, who, t, sent in others
        ],
        # What the manager approved: the proposal and their own reply, which wins when they
        # changed it (a changed plan's proposal text still says the old day or time).
        "approved_plan": (
            {
                "proposed": plan.text,
                "manager_decision": plan.state,
                "manager_reply": plan.decision_words,
                "this_message_carries_it_out": cited == plan.number,
            }
            if plan
            else None
        ),
        "plan_waiting_for_the_manager": (
            {"proposed": held.text, "state": held.state} if held else None
        ),
        "company_record_now": record,
        "company_record_steps": [s.model_dump(mode="json", exclude_none=True) for s in file.steps],
        "order_details": details if details is not None else "not available",
    }
