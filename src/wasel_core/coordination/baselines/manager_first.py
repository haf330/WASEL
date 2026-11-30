"""Baseline A, "today's practice": every failed delivery goes straight to the Branch Manager.

Course baseline (owner, 2026-11-30: "Yes, build both"; workspace
`latest/baseline_design_2026-11-30.md`). Plain code, no model. It stands in for a branch without
WASEL: the record goes to the manager at once, nobody else is asked anything, the manager's reply
goes word for word to the driver who holds the parcel, and the case closes on the company record.
It uses the case agent's own actions (`Actions`), so the scorecard sees the same records: a
report, a decision, a message, a close. A manager reply that is not a decision (a question, "sort
it out") goes to staff, as nobody else would work the case.
"""

import re
from uuid import uuid4

from wasel_core.coordination.case_agent import tools as t
from wasel_core.coordination.case_agent.act import Actions
from wasel_core.coordination.case_agent.gates import OUTCOMES, Wake
from wasel_core.coordination.case_agent.wake import CaseWake, WakeResult
from wasel_core.geography.execution import DependencyFailure

VERSION = "baseline-manager-first:1"
QUESTION = "What should be done with this order? Your reply goes to the driver as you write it."
# A reply that asks for something or says the manager cannot decide is not a decision (fixed
# 2026-11-30 after the first check play relayed "I need the customer's new address first.").
NOT_A_DECISION = re.compile(
    r"\?|\bneed\b|\bfirst\b|\bcan['’]?t\b|\bcannot\b|\bdon['’]?t know\b|\bnot sure\b",
    re.IGNORECASE,
)


def _what_happened(file) -> str:
    lines = [
        f"Step {s.number}: {s.status}"
        + (f" ({s.reason})" if s.reason else "")
        + (f", {s.detail}" if s.detail else "")
        + f", with {s.holder}, {s.at}."
        for s in file.steps
    ]
    return f"Order {file.order}. The company record shows:\n" + "\n".join(lines)


def _driver(file):
    """The driver who holds the parcel by the latest step, else the first driver in the case."""
    drivers = [p for p in file.people if p.role == "driver"]
    holder = file.steps[-1].holder if file.steps else ""
    return next((p for p in drivers if holder and holder in p.who), drivers[0] if drivers else None)


def _reply_to_report(manager):
    """The manager's latest message after WASEL's latest message to them, if any."""
    ours = [line.number for line in manager.conversation if line.said_by == "WASEL"]
    after = [
        line
        for line in manager.conversation
        if line.said_by == "them" and ours and line.number > max(ours)
    ]
    return after[-1] if after else None


def _relayed(driver, plan) -> bool:
    return driver is not None and any(
        # The sent text carries the order label first, so look inside it.
        line.said_by == "WASEL" and f"Branch Manager's decision (plan {plan})" in line.text
        for line in driver.conversation
    )


class ManagerFirstWake(CaseWake):
    """One wake of baseline A: the same file and actions as the case agent, chosen by rules."""

    async def run(self, case, reason: str) -> WakeResult:
        wake_id = uuid4().hex[:12]
        self._trace(case, "case_wake_started", wake=wake_id, reason=reason, resumed=False)
        watermark = self.store.case_watermark(case.merchant_id, case.case_id)
        state = Wake()
        try:
            history, people, file = await self._file(case, reason)
        except DependencyFailure as error:
            return self._failed_read(case, wake_id, 0, state, None, error)
        actions = Actions(
            store=self.store,
            messenger=self.messenger,
            case=case,
            history=history,
            file=file,
            now=self.clock(),
            reachable=people,
            wake_id=wake_id,
            wake=state,
            read_details=self.read_details,
            timings=getattr(self.policy, "coordination_timings", None),
        )
        outcome, done = await self._act(file, actions)
        for tool in done:
            self._trace(case, "case_tool_done", wake=wake_id, tool=tool, result="baseline")
        self._trace(
            case,
            "wake_finished",
            wake=wake_id,
            outcome=outcome,
            steps=1,
            prompt_version=VERSION,
            reported_cost_usd="0",
        )
        if outcome != "closed":
            self._alarms(case)
        return WakeResult(
            wake=wake_id, outcome=outcome, steps=1, sent=len(state.sent), seen_watermark=watermark
        )

    async def _act(self, file, actions) -> tuple[str, list[str]]:
        last = file.steps[-1] if file.steps else None
        if last is not None and last.status in OUTCOMES:
            await actions.close_case(t.CloseCase(step=last.number))
            return "closed", ["close_case"]
        if not file.plans:
            await actions.report_plan(
                t.ReportPlan(
                    what_happened=_what_happened(file),
                    plan="You decide the next step for this order.",
                    decision_needed=QUESTION,
                    facts=["company record"],
                )
            )
            return await self._wait(actions, "the manager's decision"), ["report_plan", "wake_me"]
        plan = file.plans[-1]
        manager = next(p for p in file.people if p.role == "Branch Manager")
        driver = _driver(file)
        if plan.state == "proposed":
            reply = _reply_to_report(manager)
            if reply is None:
                return await self._wait(actions, "the manager's decision"), ["wake_me"]
            decision = t.RecordDecision(
                plan=plan.number,
                message=reply.number,
                quote=reply.text[:400],
                decision="changed",
                change=reply.text[:400],
            )
            if NOT_A_DECISION.search(reply.text) or actions.decision_refusal(decision) is not None:
                await actions.hand_to_staff(
                    t.HandToStaff(reason="baseline: the manager's reply is not a decision")
                )
                return "staff", ["hand_to_staff"]
            await actions.record_decision(decision)
            if driver is not None:
                await actions.send_message(
                    t.SendMessage(
                        to=driver.id,
                        text=f"Branch Manager's decision (plan {plan.number}): {reply.text}"[
                            : t.MAX_MESSAGE_CHARS
                        ],
                        purpose="instruct",
                        expects="none",
                        for_plan=plan.number,
                    )
                )
            done = ["record_decision", "send_message", "wake_me"]
            return await self._wait(actions, "the company record"), done
        if plan.state in ("approved", "changed") and not _relayed(driver, plan.number):
            # A decision saved by an earlier wake whose message did not go out.
            if driver is not None:
                words = plan.decision_words or ""
                await actions.send_message(
                    t.SendMessage(
                        to=driver.id,
                        text=f"Branch Manager's decision (plan {plan.number}): {words}"[
                            : t.MAX_MESSAGE_CHARS
                        ],
                        purpose="instruct",
                        expects="none",
                        for_plan=plan.number,
                    )
                )
        return await self._wait(actions, "the company record"), ["wake_me"]

    async def _wait(self, actions, what: str) -> str:
        await actions.wake_me(t.WakeMe(why=f"baseline: waiting for {what}"))
        return "waiting"
