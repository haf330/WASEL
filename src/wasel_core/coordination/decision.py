"""One model decision per wake for the investigation stage (M55).

Code prepares the case file first: it saves every reply as a claim, reads the order details and
compares phone numbers. The model then returns one decision: its thinking, its causes with the fact
that would settle each one, and what happens next. Code carries that out through the same checked
tools as the step loop, so every safety rule still applies. A refused decision goes back to the
model with the reason, a bounded number of times. Once a proposal exists the step loop takes over,
until the later stages are redesigned too.
"""

import hashlib
import json
from itertools import combinations
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError

from wasel_core.coordination.agent import ToolLoopAgent, WakeOutcome
from wasel_core.coordination.tools import MAX_QUESTIONS_PER_PERSON, AgentAction, ToolRefused
from wasel_core.domain.coordination import CauseState, CoordinationRole
from wasel_core.domain.records import Record
from wasel_core.geography.execution import DependencyFailure
from wasel_core.memory.coordination import names_order
from wasel_core.memory.database import MemoryConflict

_HERE = Path(__file__).parent
DECISION_INSTRUCTIONS = (
    (_HERE / "decision_instructions.md").read_text(encoding="utf-8")
    + "\n"
    + (_HERE / "cause_hints.md").read_text(encoding="utf-8")
)
DECISION_PROMPT_VERSION = (
    "coordination-decision:" + hashlib.sha256(DECISION_INSTRUCTIONS.encode()).hexdigest()[:12]
)
# The first decision plus room to correct refusals. Running out flags the case for a person.
MAX_DECISIONS_PER_WAKE = 4


class CauseEntry(Record):
    number: int | None = None
    description: str = Field(max_length=400)
    state: CauseState
    evidence: tuple[str, ...] = ()
    deciding_fact: str = Field(max_length=300)
    who_knows: CoordinationRole | None = None
    who_knows_holder_step: int | None = None
    fact_status: Literal["not_asked", "waiting", "answered", "cannot_be_learned"]


class Question(Record):
    role: CoordinationRole
    holder_step: int | None = None
    text: str = Field(max_length=1500)
    arabic_text: str | None = Field(default=None, max_length=1500)
    what_answer_changes: str = Field(max_length=400)


class ProposalDraft(Record):
    conclusion: Literal["best_explanation", "could_not_determine"]
    why_undetermined: str | None = Field(default=None, max_length=500)
    what_happened: str = Field(max_length=1500)
    proposed_solution: str = Field(max_length=800)
    conflicts: tuple[str, ...] = ()
    unknowns: tuple[str, ...] = ()
    what_was_checked: tuple[str, ...] = ()


class Closing(Record):
    reason: str = Field(max_length=500)
    step_sequence: int


class InvestigationDecision(Record):
    """Thinking comes first and has no length limit, so the model reasons before it commits."""

    thinking: str
    causes: tuple[CauseEntry, ...]
    next: Literal["ask", "propose", "wait", "close"]
    questions: tuple[Question, ...] = ()
    proposal: ProposalDraft | None = None
    closing: Closing | None = None
    wait_reason: str | None = Field(default=None, max_length=500)


class DecisionAgent(ToolLoopAgent):
    prompt_version = DECISION_PROMPT_VERSION

    async def _loop(self, case, tools, context) -> WakeOutcome:
        if tools._proposal() is not None:
            # Later stages are not redesigned yet; the step loop and its prompt still run them.
            return await super()._loop(case, tools, context)
        # This agent's checks replace the step loop's conclusion check.
        tools.checked_conclusion = True
        facts = await self._prepare(case, tools)
        messages = [
            {"role": "system", "content": DECISION_INSTRUCTIONS},
            {"role": "user", "content": _encode(self._case_file(case, tools, facts))},
        ]
        for _ in range(MAX_DECISIONS_PER_WAKE):
            context.start_model()
            seen = len(context.events)
            raw = await self.model.complete(messages, context)
            cost = [e for e in context.events[seen:] if e.get("kind") == "model"]
            try:
                raw = raw.strip()
                decoded, end = json.JSONDecoder().raw_decode(raw)
                decision = InvestigationDecision.model_validate(decoded)
            except (ValueError, ValidationError):
                context.corrections += 1
                self._trace(case, "invalid_model_output", model=cost)
                if context.corrections > context.limits.output_corrections:
                    raise DependencyFailure("invalid_model_output") from None
                messages.append({"role": "assistant", "content": raw})
                error = {"error": "Return one JSON object matching the schema."}
                messages.append({"role": "user", "content": json.dumps(error)})
                continue
            problems = await self._carry_out(case, tools, decision)
            self._trace(
                case,
                "decision",
                decision=decision.model_dump(mode="json"),
                problems=problems,
                model=cost,
                # Text after the decision is ignored, but it is paid for, so it stays visible.
                ignored_after_decision=len(raw) - end,
                ignored_sample=raw[end : end + 400],
            )
            if tools.finished is not None:
                return WakeOutcome(tools.finished)
            # Each correction replaces the last, so repeats cannot outgrow the model's input limit.
            messages = [
                messages[0],
                {"role": "assistant", "content": decision.model_dump_json()},
                {
                    "role": "user",
                    "content": _encode(
                        {
                            "not_done": problems,
                            "note": (
                                "Causes you saved are in the case file by number: change them by "
                                "number. Errors may name internal tools: message_person is ask, "
                                "propose_to_manager is propose."
                            ),
                            "case_file": self._case_file(case, tools, facts),
                        }
                    ),
                },
            ]
        return WakeOutcome("stalled", "decision_limit")

    # Routine work code does before the model is called

    async def _prepare(self, case, tools) -> dict:
        tools.save_replies_as_claims()
        details = await self._run(
            case, tools, AgentAction(thought="code", tool="read_order_details")
        )
        earlier = await self._run(
            case, tools, AgentAction(thought="code", tool="read_earlier_cases")
        )
        await self._compare_phones(case, tools)
        return {"order_details": details, "earlier_cases": earlier["earlier_cases"]}

    async def _compare_phones(self, case, tools) -> None:
        """Compare each number someone gave with the others, so the model never does it by eye."""
        said = tools._said_phones()
        record = tools._record_phones(await tools._details())
        for first, second in combinations(dict.fromkeys([*record, *said]), 2):
            if first in record and second in record:
                # The record's own differences are already in the order details.
                continue
            if said.get(first) is not None and said.get(first) == said.get(second):
                continue
            action = AgentAction(
                thought="code", tool="compare_phones", first_value=first, second_value=second
            )
            await self._run(case, tools, action)

    async def _run(self, case, tools, action: AgentAction) -> dict:
        result = await tools.dispatch(action)
        self._trace(
            case,
            "tool_call",
            action=action.model_dump(mode="json", exclude_none=True),
            result=result,
        )
        return result

    def _case_file(self, case, tools, facts) -> dict:
        view = tools.observation()
        view.pop("your_latest_thinking", None)
        view["your_last_decision"] = self._last_decision(case)
        return view | facts

    def _last_decision(self, case) -> dict | None:
        """A new wake has no other memory of the model's reasoning and deciding facts."""
        for event in reversed(self.store.case_trace(case.merchant_id, case.case_id)):
            if event.kind == "decision":
                saved = event.data["decision"]
                return {"thinking": saved["thinking"], "causes": saved["causes"]}
        return None

    # Carrying out a decision

    async def _carry_out(self, case, tools, decision) -> list[str]:
        problems = await self._save_causes(case, tools, decision)
        if problems:
            return problems
        if decision.next == "ask":
            return await self._ask(case, tools, decision)
        if decision.next == "propose":
            return await self._propose(case, tools, decision)
        if decision.next == "close":
            if decision.closing is None:
                return ["closing is required to close the case."]
            return await self._attempt(
                case,
                tools,
                AgentAction(
                    thought="decision",
                    tool="close_case",
                    basis="company_step",
                    reason=decision.closing.reason,
                    step_sequence=decision.closing.step_sequence,
                ),
            )
        return await self._wait(case, tools, decision.wait_reason or "waiting for replies")

    async def _attempt(self, case, tools, action) -> list[str]:
        try:
            await self._run(case, tools, action)
        except (ToolRefused, MemoryConflict) as refusal:
            self._trace(
                case,
                "tool_call",
                action=action.model_dump(mode="json", exclude_none=True),
                result={"error": str(refusal)},
            )
            return [str(refusal)]
        return []

    async def _save_causes(self, case, tools, decision) -> list[str]:
        problems = []
        for cause in decision.causes:
            number = cause.number
            if number is None:
                # A repeat after a correction must not save the same cause twice.
                number = next(
                    (c.number for c in tools._causes() if c.description == cause.description),
                    None,
                )
            problems += await self._attempt(
                case,
                tools,
                AgentAction(
                    thought="decision",
                    tool="update_theory",
                    cause_number=number,
                    cause_description=cause.description,
                    cause_state=cause.state,
                    evidence_refs=cause.evidence,
                    note=f"Deciding fact: {cause.deciding_fact} ({cause.fact_status})"[:400],
                ),
            )
        return problems

    async def _ask(self, case, tools, decision) -> list[str]:
        if not decision.questions:
            return ["next is ask, but questions is empty."]
        problems = []
        for question in decision.questions:
            problems += await self._attempt(
                case,
                tools,
                AgentAction(
                    thought="decision",
                    tool="message_person",
                    role=question.role,
                    holder_step=question.holder_step,
                    text=_with_order_number(question.text, case.company_order_number),
                    arabic_text=question.arabic_text,
                    what_answer_changes=question.what_answer_changes,
                    # The step loop's thinking fields; this agent's thinking is in the decision.
                    established=(),
                    cause_tests=(),
                    does_not_fit=(),
                ),
            )
        if problems:
            return problems
        return await self._wait(case, tools, "questions sent")

    async def _wait(self, case, tools, reason) -> list[str]:
        return await self._attempt(
            case, tools, AgentAction(thought="decision", tool="wait", reason=reason)
        )

    async def _propose(self, case, tools, decision) -> list[str]:
        draft = decision.proposal
        if draft is None:
            return ["proposal is required to propose."]
        undetermined = (draft.why_undetermined or "").strip()
        if draft.conclusion == "could_not_determine" and not undetermined:
            return ["why_undetermined is required: say what conflicts and what would settle it."]
        if draft.conclusion == "best_explanation" and not any(
            cause.state == CauseState.SUPPORTED for cause in tools._causes()
        ):
            return ["best_explanation needs a supported cause. Otherwise use could_not_determine."]
        if tools.wake.reason != "no_answer" and not tools.checked_deciding_facts:
            tools.checked_deciding_facts = True
            unasked = _unasked_deciding_facts(tools, decision)
            if unasked:
                return [
                    "Nothing was sent. These deciding facts could still be asked: "
                    + "; ".join(unasked)
                    + ". Ask for them, or propose again if no answer could change the solution."
                ]
        return await self._attempt(
            case,
            tools,
            AgentAction(
                thought="decision",
                tool="propose_to_manager",
                could_not_determine=undetermined
                if draft.conclusion == "could_not_determine"
                else None,
                what_happened=draft.what_happened,
                proposed_solution=draft.proposed_solution,
                # Code cites everything anyone said, so the manager sees it all, correctly quoted.
                claim_numbers=tuple(range(1, len(tools._claims()) + 1)),
                conflicts=draft.conflicts,
                unknowns=draft.unknowns,
                what_was_checked=draft.what_was_checked,
                established=(),
                cause_tests=(),
                does_not_fit=(),
            ),
        )


def _unasked_deciding_facts(tools, decision) -> list[str]:
    """Open causes whose deciding fact someone reachable could still answer."""
    unasked = []
    for cause in decision.causes:
        if (
            cause.state != CauseState.OPEN
            or cause.fact_status != "not_asked"
            or cause.who_knows is None
        ):
            continue
        contact = tools._contact(cause.who_knows, cause.who_knows_holder_step)
        if contact is None:
            continue
        thread = tools.store.find_thread(contact)
        asked = tools._questions_asked(thread.thread_id) if thread is not None else 0
        if asked < MAX_QUESTIONS_PER_PERSON:
            unasked.append(f"{cause.deciding_fact} ({cause.who_knows.value})")
    return unasked


def _with_order_number(text: str, number: str) -> str:
    """Routine, so code adds it instead of refusing the question and paying for another call."""
    return text if names_order(text, number) else f"Order {number}: {text}"


def _encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)
