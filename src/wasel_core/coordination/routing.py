"""One bounded model decision for M17; Python validates every case and exact span."""

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, ValidationError

from wasel_core.domain.coordination import CaseTrigger, CoordinationCase
from wasel_core.domain.order_references import (
    names_order,
    names_order_outside,
    simulator_order_label,
)
from wasel_core.domain.records import Record, Text
from wasel_core.geography.execution import (
    DependencyFailure,
    EvaluationContext,
    GeographicLimits,
    LimitReached,
    UsageAllowance,
)
from wasel_core.geography.tool_loop import GeographicReasoningModel

INSTRUCTIONS = Path(__file__).with_name("routing_instructions.md").read_text(encoding="utf-8")
PROMPT_VERSION = "coordination-routing:" + hashlib.sha256(INSTRUCTIONS.encode()).hexdigest()[:12]


class SpanChoice(Record):
    case_id: UUID
    order_number: Text
    exact_words: Text
    source: Literal["current", "held"] = "current"


class RoutingDecision(Record):
    unclear: bool
    spans: tuple[SpanChoice, ...] = Field(max_length=8)


@dataclass(frozen=True)
class AssignedSpan:
    case: CoordinationCase
    exact_words: str
    source: Literal["current", "held"]


_ISSUE_WORDS = {
    CaseTrigger.REJECTED_CANCELLATION: (
        r"cancel",
        r"cancell",
        r"إلغاء",
        r"الغاء",
        r"لغو",
        r"يلغ",
        r"إلغ",
    ),
    CaseTrigger.DELAY: (r"delay", r"late", r"تأخير", r"تاخير", r"تأخر", r"متأخر"),
    CaseTrigger.LATE_LIMIT: (r"late", r"overdue", r"متأخر", r"تأخير", r"تاخير"),
    CaseTrigger.NO_ACTION_LIMIT: (
        r"no action",
        r"nothing changed",
        r"no update",
        r"ما تغير",
        r"بدون تغيير",
    ),
}


def names_unlisted_order(text: str, numbers: set[str], *, simulated: bool = False) -> bool:
    """A reply that refers to an order outside this person's open cases cannot be placed in
    one of them (same reference rules as the coordinator's contradiction check)."""
    return names_order_outside(text, numbers, simulated=simulated)


def _issue_named(case: CoordinationCase, words: str) -> bool:
    return any(re.search(pattern, words, re.IGNORECASE) for pattern in _ISSUE_WORDS[case.trigger])


@dataclass(frozen=True)
class OrderAnchors:
    """Trusted order names and positions in the specific outbound message being answered."""

    customer_names: dict[UUID, str]
    numbered_cases: dict[int, tuple[UUID, ...]]
    simulated: bool = False

    def names(self, text, case, cases):
        if names_order(text, case.company_order_number, simulated=self.simulated):
            return True
        name = self.customer_names.get(case.case_id, "").strip()
        if (
            name
            and name != "-"
            and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, re.IGNORECASE)
        ):
            owners = {
                (c.merchant_id, c.company_order_number)
                for c in cases
                if self.customer_names.get(c.case_id, "").strip().casefold() == name.casefold()
            }
            if len(owners) == 1:
                return True
        return any(
            case.case_id in self.numbered_cases.get(int(n), ())
            and len(self.numbered_cases[int(n)]) == 1
            for n in re.findall(r"\((\d+)\)", text)
        )

    def ambiguous(self, text, cases):
        if self.simulated:
            by_label = {}
            for case in cases:
                label = simulator_order_label(case.company_order_number)
                if label:
                    by_label.setdefault(label, set()).add(
                        (case.merchant_id, case.company_order_number)
                    )
            if any(
                len(orders) > 1 and names_order(text, label) for label, orders in by_label.items()
            ):
                return True
        for name in set(self.customer_names.values()):
            name = name.strip()
            if not name or name == "-":
                continue
            if re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, re.IGNORECASE):
                owners = {
                    (c.merchant_id, c.company_order_number)
                    for c in cases
                    if self.customer_names.get(c.case_id, "").strip().casefold() == name.casefold()
                }
                if len(owners) > 1:
                    return True
        return any(
            len(self.numbered_cases.get(int(n), ())) != 1 for n in re.findall(r"\((\d+)\)", text)
        )


def validate_decision(
    decision: RoutingDecision,
    current_text: str,
    cases: tuple[CoordinationCase, ...],
    held_text: str | None = None,
    anchors: OrderAnchors | None = None,
) -> tuple[AssignedSpan, ...] | None:
    """Reject unsupported, omitted or cross-case spans without asking the model again."""
    anchors = anchors or OrderAnchors({}, {})
    if anchors.ambiguous(current_text, cases):
        return None
    if decision.unclear or not decision.spans:
        return None
    by_id = {case.case_id: case for case in cases}
    if len(by_id) != len(cases) or len({span.case_id for span in decision.spans}) != len(
        decision.spans
    ):
        return None
    sources = {span.source for span in decision.spans}
    if len(sources) != 1 or ("held" in sources and held_text is None):
        return None
    source_text = held_text if "held" in sources else current_text
    assert source_text is not None
    if "held" in sources and anchors.simulated:
        numbers = {case.company_order_number for case in cases}
        if any(
            names_unlisted_order(text, numbers, simulated=True)
            for text in (current_text, source_text)
        ):
            return None
    source_anchors = (
        OrderAnchors(anchors.customer_names, {}, simulated=anchors.simulated)
        if "held" in sources
        else anchors
    )
    if source_anchors.ambiguous(source_text, cases):
        return None
    held_named_orders = (
        {
            case.company_order_number
            for case in cases
            if source_anchors.names(held_text, case, cases)
        }
        if held_text is not None and "held" in sources
        else set()
    )
    assigned = []
    for span in decision.spans:
        case = by_id.get(span.case_id)
        if (
            case is None
            or span.order_number != case.company_order_number
            or not span.exact_words.strip()
            or span.exact_words not in source_text
        ):
            return None
        # A later clarification must explicitly name the selected order in the new text
        # (M38). A current reply may be placed from its case's conversation (M117).
        if span.source == "held" and not anchors.names(current_text, case, cases):
            return None
        # A later bare order number cannot silently contradict the only order
        # explicitly named by the saved original reply.
        if span.source == "held" and len(held_named_orders) == 1:
            if case.company_order_number not in held_named_orders:
                return None
        same_order = [c for c in cases if c.company_order_number == case.company_order_number]
        if len({c.merchant_id for c in same_order}) > 1:
            # An order number cannot distinguish cases owned by different merchants.
            return None
        if len(same_order) > 1:
            issue_words = span.exact_words
            if span.source == "held":
                issue_words += " " + current_text
            matching = [c for c in same_order if _issue_named(c, issue_words)]
            if len(matching) != 1 or matching[0].case_id != case.case_id:
                return None
        assigned.append(AssignedSpan(case, span.exact_words, span.source))
    named_orders = {
        case.company_order_number
        for case in cases
        if source_anchors.names(source_text, case, cases)
    }
    if "current" in sources:
        # A reply naming orders goes exactly to the orders it names. One naming none can
        # go to one case only: nothing in it could justify splitting it (M117).
        if named_orders and named_orders != {item.case.company_order_number for item in assigned}:
            return None
        if not named_orders and len(assigned) != 1:
            return None
        if not named_orders:
            # The whole reply goes to that one case. The model's excerpt holds only the words
            # answering the case's latest question, so the rest would reach no case (Moustafa,
            # 2026-12-03: a driver with two open cases kept only "the number on the order" of a
            # reply that also gave the customer's window and asked for the manager).
            (only,) = assigned
            return (AssignedSpan(only.case, current_text, "current"),)
    for item in assigned:
        other_orders = {
            case.company_order_number
            for case in cases
            if case.company_order_number != item.case.company_order_number
            and source_anchors.names(item.exact_words, case, cases)
        }
        for other in other_orders:
            if not any(
                peer.case.company_order_number == other and peer.exact_words == item.exact_words
                for peer in assigned
            ):
                return None
    return tuple(assigned)


class ReplyRouter:
    def __init__(
        self,
        model: GeographicReasoningModel,
        *,
        limits: GeographicLimits | None = None,
        allowance: UsageAllowance | None = None,
        diagnostics: Callable[[dict], None] | None = None,
        agreeing_tries: int = 1,
    ) -> None:
        # M124: the span call runs this many times; a reply attaches only when every try
        # passes the code gate with the same cases.
        self.agreeing_tries = agreeing_tries
        self.model = model
        self.limits = limits or GeographicLimits()
        self.allowance = allowance
        self.diagnostics = diagnostics

    async def route(
        self,
        current_text: str,
        cases: tuple[CoordinationCase, ...],
        *,
        held_text: str | None = None,
        conversations: dict | None = None,
        anchors: OrderAnchors | None = None,
    ) -> tuple[AssignedSpan, ...] | None:
        """One structured call. A provider or validation failure means hold and ask."""
        anchors = anchors or OrderAnchors({}, {})
        context = EvaluationContext(self.limits, self.allowance)
        task = {
            "current_reply": current_text,
            "held_reply": held_text,
            "eligible_cases": [
                {
                    "case_id": str(case.case_id),
                    "order_number": case.company_order_number,
                    "issue": case.trigger.value,
                    "customer_name": anchors.customer_names.get(case.case_id),
                    "message_item_numbers": [
                        n for n, ids in anchors.numbered_cases.items() if case.case_id in ids
                    ],
                    # Only this person's own exchange on the case, oldest first (M117).
                    "conversation_with_this_person": list(
                        (conversations or {}).get(case.case_id, ())
                    ),
                }
                for case in cases
            ],
        }
        messages = [
            {"role": "system", "content": INSTRUCTIONS},
            {"role": "user", "content": json.dumps(task, ensure_ascii=False)},
        ]
        result = None
        status = "held"
        failure_code = None
        numbers = {c.company_order_number for c in cases}
        unlisted = held_text is None and names_unlisted_order(
            current_text, numbers, simulated=anchors.simulated
        )
        path = "unlisted_order" if unlisted else "spans"  # an unlisted order is held unasked
        try:
            if not unlisted:
                async with asyncio.timeout(context.remaining()):
                    context.start_model()
                    result = await self._agreeing_spans(
                        messages, current_text, cases, held_text, context, anchors
                    )
                    status = "assigned" if result is not None else "held"
        except (
            DependencyFailure,
            LimitReached,
            TimeoutError,
            ValidationError,
            ValueError,
        ) as error:
            status = "failed"
            failure_code = (
                error.code if isinstance(error, DependencyFailure) else type(error).__name__
            )
        if self.diagnostics is not None:
            try:
                self.diagnostics(
                    {
                        "operation": "coordination_reply_route",
                        "evaluation_reference": context.reference,
                        "prompt_version": PROMPT_VERSION,
                        "path": path,
                        "status": status,
                        "failure_code": failure_code,
                        "case_ids": [str(item.case.case_id) for item in result or ()],
                        "model_attempts": context.model_attempts,
                        "events": context.events,
                        "elapsed_seconds": time.monotonic() - context.started,
                    }
                )
            except OSError:
                pass
        return result

    async def _agreeing_spans(self, messages, current_text, cases, held_text, context, anchors):
        """Run the span call `agreeing_tries` times; keep the first result only if every
        try passed the gate with the same cases (M124)."""
        results = []
        for attempt in range(self.agreeing_tries):
            if attempt:
                context.start_model()
            raw = await self.model.complete(messages, context)
            decision = RoutingDecision.model_validate_json(raw)
            results.append(validate_decision(decision, current_text, cases, held_text, anchors))
            if results[-1] is None:
                return None
        chosen = {frozenset(item.case.case_id for item in result) for result in results}
        return results[0] if len(chosen) == 1 else None
