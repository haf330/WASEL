"""Check the saved evidence that lets a case-agent manager decision authorize a plan."""

import re

from wasel_core.coordination.investigation.actions import Refusal, refuse
from wasel_core.coordination.investigation.plan_authority import (
    DAY,
    PLAIN_YES,
    _clocks,
    _day,
    _normalized,
    earlier_plan_reply,
)
from wasel_core.coordination.messages import BANNER, _without_label
from wasel_core.domain.coordination import (
    InboundMessage,
    OutboundMessage,
    OutboundState,
    ProposalState,
)
from wasel_core.memory.coordination import resend_of

REPORT_QUESTION = "\n\nYour decision: "
DELEGATION = re.compile(
    r"(?:(?:ok(?:ay)?|yes)[ ,.!]+)?"
    r"(?:sort it out|handle it|take care of it|deal with it|figure it out)[.! ]*"
)
BARE_ASSENT = re.compile(r"(?:go ahead|proceed|do it)[.! ]*")
CHOICE = re.compile(r"\b(?:which|choose|pick|select|or|أي|اختر|اختار|أو|او)\b", re.IGNORECASE)
YES_NO_PAIR = re.compile(r"\b(?:yes or no|or not|approve or (?:decline|reject))\b", re.IGNORECASE)
# Owner, 2026-12-04 (play B replay): "Approve this attempt, or give another instruction" asks
# about one plan; the "or" opens the manager's own alternative, not a choice between plans.
OPEN_ALTERNATIVE = re.compile(
    r"\bor (?:give|tell|send|suggest|propose|share|let me know)\b[^?.!]*"
    r"\b(?:another|other|different|else|instead)\b[^?.!]*",
    re.IGNORECASE,
)
CONFIRMATION = re.compile(
    r"^(?:should|shall|can|could|would|do|does|will|is|are|may|please confirm|هل)\b",
    re.IGNORECASE,
)


def _body(message: OutboundMessage) -> str:
    return _without_label(message.request.text).removeprefix(BANNER + "\n").strip()


def _choice(question: str) -> bool:
    return bool(CHOICE.search(OPEN_ALTERNATIVE.sub("", YES_NO_PAIR.sub("", question))))


def _focused(prompt: OutboundMessage, proposal) -> bool:
    question = _body(prompt)
    solution = _normalized(proposal.proposed_solution)
    if not CONFIRMATION.match(question) or not question.endswith(("?", "؟")) or _choice(question):
        return False
    slots = [slot for _, slot in _clocks(solution)]
    wording = _normalized(question)
    if slots:
        first_day = DAY.search(solution)
        return [slot for _, slot in _clocks(wording)] == slots[:1] and (
            first_day is None
            or _day(wording, prompt.claimed_at) == _day(first_day.group(), proposal.created_at)
        )
    return solution.rstrip(".!?؟") in wording


def check_decision_reply(
    proposals, messages, *, number: int, decision: str, driver_names=()
) -> Refusal | None:
    """Require a fresh reply to a delivered prompt for the current saved proposal."""
    proposal = proposals[-1]
    reply = messages[number - 1]
    if not isinstance(reply, InboundMessage):
        return refuse("not_their_message", "The decision needs a message from the manager.")
    before = messages[: number - 1]
    if proposal.state in (ProposalState.CHANGED, ProposalState.APPROVED) and not any(
        m.message_id == proposal.decision_message_id for m in before
    ):
        return refuse(
            "plan_decided",
            "The manager already decided this plan; only a later reply from them changes it.",
        )
    if any(p.decision_message_id == reply.message_id for p in proposals[:-1]) or (
        not reply.reply_to
        and earlier_plan_reply(reply, proposal, proposals[:-1], before, driver_names)
    ):
        return refuse("decision_wrong_plan", "That reply belongs to an earlier plan.")

    report_key = f"proposal:{proposal.proposal_id}"
    update_prefix = f"details:{proposal.proposal_id}:"
    outbound = {
        m.message_id: m
        for m in before
        if isinstance(m, OutboundMessage) and m.thread_id == reply.thread_id
    }
    delivered = [
        (m, outbound.get(resend_of(m), m))
        for m in outbound.values()
        if m.state == OutboundState.SENT
    ]
    report = next(
        (sent for sent, original in reversed(delivered) if original.dedupe_key == report_key), None
    )
    if report is None:
        # Older case-agent reports used a wake key and kept the exact report body.
        if not any(old.text == proposal.text for old in proposals[:-1]):
            report = next(
                (
                    sent
                    for sent, original in reversed(delivered)
                    if original.dedupe_key.startswith("case:")
                    and original.claimed_at >= proposal.created_at
                    and _body(original) == proposal.text
                ),
                None,
            )
    if report is None:
        return refuse(
            "decision_wrong_plan", "This reply came before a delivered report for this plan."
        )

    updates = [
        sent for sent, original in delivered if original.dedupe_key.startswith(update_prefix)
    ]
    if reply.reply_to is not None:
        matching = [
            m
            for m in [report, *updates]
            if m.send_result is not None and m.send_result.provider_reference == reply.reply_to
        ]
        if not matching:
            return refuse(
                "decision_wrong_plan", "The quoted message does not ask about the current plan."
            )
        updates = [m for m in matching if m != report]

    words = _normalized(reply.text).strip()
    question = proposal.text.rsplit(REPORT_QUESTION, 1)[-1]
    # Owner, 2026-12-02 (run fa80d29f): "Ok, sort it out" to a report that asks about one plan
    # approves it, like a plain yes; it is unclear only where the report offered a choice. It
    # never declines or changes a plan.
    delegated = DELEGATION.fullmatch(words)
    if (delegated and decision != "approved") or (
        decision in ("approved", "changed")
        and (delegated or PLAIN_YES.fullmatch(words) or BARE_ASSENT.fullmatch(words))
        and _choice(question)
        and not (updates and _focused(updates[-1], proposal))
    ):
        return refuse(
            "decision_unclear",
            "Ask the manager to confirm one specific plan and wait for their answer.",
        )
    return None
