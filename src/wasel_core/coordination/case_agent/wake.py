"""One wake of the case agent (loop rework step 3; owner decisions 2026-11-28).

A wake runs steps until the agent waits, closes or hands over. Each step is one model call
that may make several tool calls; code checks each (`gates`) and carries it out (`act`).

- **Steps**: at most 12 a wake; the last one may only note, wait, watch, close or hand over.
  At the cap the wake ends and saves, leaving news it saw unhandled; two capped wakes in a row
  hand the case to staff. A read repeated with nothing new says "unchanged"; a step of only
  such reads is free, up to 3 a wake.
- **Timers** (owner, 2026-12-04): each waits for something; a wait whose purpose ended before
  this wake becomes a plain check at the end, and a case is never left without one.
- **Refusals**: the reason goes back to the agent; 3 in a row hand the case to staff. The second
  reader's rejections go back too but never count towards staff (tuning run 2, 2026-11-30).
- **Broken calls**: unknown tools or bad arguments go back with the error.
- **No tool chosen**: asked once to choose; then the wake ends.
- **New events mid-wake** (owner's idea): before carrying out a step's calls, code looks at the
  record again. If a message or company step arrived, the step's messages are held, the news
  is added, and the agent decides again with it. At most 3 such additions a wake.
- **Staff alarms** (plan §6): when a case reaches about 20 messages from WASEL, or about USD
  0.30 of reported model cost, staff are alerted once for each, after the wake. An alarm flags
  the case and is traced (`staff_alarm`); it never stops the agent.
- **Resuming**: every carried-out call is traced with the wake id. A wake that failed halfway
  (no `wake_finished`) is resumed with the same id; the agent is told what it already did, and
  sends keep their keys, so nothing goes out twice.

The model is a port (`CaseModel`); this step tests it with a scripted model only.
"""

import json
from datetime import timedelta
from decimal import Decimal
from typing import Literal, Protocol
from uuid import uuid4

from pydantic import ValidationError

from wasel_core.coordination.case_agent import tools as t
from wasel_core.coordination.case_agent.act import FORCED, Actions, details_view, result_text
from wasel_core.coordination.case_agent.gates import Gates, Wake, _person
from wasel_core.coordination.case_agent.instructions import instructions_for, instructions_version
from wasel_core.coordination.case_agent.people import reachable
from wasel_core.coordination.case_agent.reader import (
    SAFETY,
    brief_for,
    screen,
)
from wasel_core.coordination.case_file import build_case_file, timer_states
from wasel_core.coordination.investigation.actions import refuse
from wasel_core.coordination.time_labels import local
from wasel_core.coordination.timing import working_time
from wasel_core.domain.coordination import (
    CaseDeadline,
    CaseTrigger,
    DeadlineKind,
    InboundMessage,
    ProposalState,
)
from wasel_core.domain.logistics import detail_label
from wasel_core.domain.policy import CoordinationTimings
from wasel_core.domain.records import Record
from wasel_core.geography.execution import DependencyFailure

# Owner, 2026-11-30: 12 (was 8). In run 17f77299, 6 of 8 failures were wakes that spent their
# turns on refusals (reader rejections, unsettable times) and ran out before setting a wake time.
MAX_STEPS = 12
REFUSALS_BEFORE_STAFF = 3
MESSAGES_ALARM = 20  # plan §6 starting values, adjusted after testing
COST_ALARM_USD = Decimal("0.30")
NEWS_PER_WAKE = 3
ENDS = ("close_case", "hand_to_staff")
# Owner, 2026-12-04 (action rules, play B): the last step of a wake settles the case. It may
# only note, wait, watch, close or hand over, so a wake never ends without a live next look.
# Owner, 2026-12-04 (play B: about 8 of 12 steps re-read an unchanged record): a read repeated
# with nothing new since it was made in this wake says so, and a step of only such reads is
# free, up to this many times a wake.
FREE_REPEAT_STEPS = 3
UNCHANGED = (
    "Nothing has changed since you read this earlier in this wake; use what it returned then."
)
SETTLE = ("write_note", "wake_me", "watch_promise", "close_case", "hand_to_staff")
LAST_STEP = (
    "This is your last step in this wake. Settle the case now: write your note and set what you "
    "wait for (wake_me or watch_promise), or close or hand to staff. Other tools are refused."
)


PERSON_ARGUMENTS = ("to", "person", "on_reply_from")


def _ids_for_names(arguments: dict, file) -> dict:
    """A person named as the case file shows them ("driver Hadi Fakhoury") means their id.

    2026-11-30: after people were shown under the record's names, 20 promise watches in 14 of 33
    plays named the person that way and were refused, and the lost steps stalled wakes."""
    ids = {p.who: p.id for p in file.people}
    return {
        key: ids.get(value, value) if key in PERSON_ARGUMENTS and isinstance(value, str) else value
        for key, value in arguments.items()
    }


class ToolCall(Record):
    id: str
    name: str
    arguments: dict


class ModelTurn(Record):
    text: str | None = None
    calls: tuple[ToolCall, ...] = ()


class CaseModel(Protocol):
    async def step(self, messages: list[dict], tools: tuple[dict, ...]) -> ModelTurn: ...


class WakeResult(Record):
    wake: str
    outcome: Literal["waiting", "closed", "staff", "step_cap", "no_action", "failed"]
    steps: int
    sent: int
    resumed: bool = False
    detail: str | None = None
    seen_watermark: tuple[int, int, int] | None = None


class CaseWake:
    def __init__(
        self,
        *,
        store,
        messenger,
        model,
        policy,
        read_history,
        clock,
        charter=None,
        read_details=None,
        reader=None,
    ):
        self.store, self.messenger, self.model, self.policy = store, messenger, model, policy
        self.read_history, self.clock, self.charter = read_history, clock, charter
        # The order's current and first-submitted details (customer, phone, address) for
        # `read_order`; the 2026-11-29 smoke play asked a driver three times for a phone the
        # order already held.
        self.read_details = read_details
        # Step 6: the second reader (`reader.MessageReader`); None skips it (offline tests).
        self.reader = reader

    def _trace(self, case, kind, **data):
        self.store.trace(case, kind, self.clock(), **data)

    def _events(self, case):
        return self.store.case_trace(case.merchant_id, case.case_id)

    def _alarms(self, case) -> None:
        """Alert staff, once each, when the case has sent about 20 messages or cost about USD
        0.30 (plan §6). The case is flagged (the first flag reason stays) and work goes on."""
        events = self._events(case)
        raised = {e.data.get("alarm") for e in events if e.kind == "staff_alarm"}
        sent = len({e.data.get("message_id") for e in events if e.kind == "message_purpose"})
        cost = sum(
            (
                Decimal(e.data.get("reported_cost_usd") or "0")
                for e in events
                if e.kind == "wake_finished"
            ),
            Decimal(0),
        )
        for alarm, reached, why in (
            ("messages", sent >= MESSAGES_ALARM, f"{sent} messages sent"),
            ("cost", cost >= COST_ALARM_USD, f"USD {cost:.2f} of model cost"),
        ):
            if reached and alarm not in raised:
                self.store.flag_case(
                    case.merchant_id,
                    case.case_id,
                    reason=f"staff alarm: {why} on this case",
                    at=self.clock(),
                )
                self._trace(case, "staff_alarm", alarm=alarm, messages=sent, cost_usd=str(cost))

    def _progress_step(self, case, history) -> int | None:
        """A new company step can complete the specific work this case was waiting for."""
        current = history.current_step
        detail = detail_label(current.detail)
        proposals = self.store.case_proposals(case.merchant_id, case.case_id)
        events = self._events(case)
        if current.status == "In Return" or detail == "In Return":
            # The newest decided plan; a later report still waiting does not undo it.
            decided = [
                p for p in proposals if p.state in (ProposalState.APPROVED, ProposalState.CHANGED)
            ]
            if not decided:
                return None
            plan = decided[-1]
            # A return the manager approved with their own details (saved as changed) is still
            # the reported return; the agent judges whether the step shows it.
            if (
                plan.decided_at_step is not None
                and current.sequence > plan.decided_at_step
                and any(
                    event.kind == "plan_reported"
                    and event.data.get("proposal") == str(plan.proposal_id)
                    and event.data.get("merchant_return") is True
                    for event in events
                )
            ):
                return current.sequence
            return None
        # Owner, 2026-12-01 (decision table, choice A): a long wait with no plan closes when the
        # record shows the step staff said would happen. Code allows any new step after the one
        # the watch started from that moves the parcel and is not a new failure or request; the
        # agent judges which one it is.
        if (
            proposals
            or case.trigger not in (CaseTrigger.LATE_LIMIT, CaseTrigger.NO_ACTION_LIMIT)
            or current.status in ("Delayed", "Request Cancel")
            or detail in ("Delayed", "Request Cancel")
        ):
            return None
        watch = next((event for event in reversed(events) if event.kind == "promise_watched"), None)
        start = next(
            (s for s in history.steps if watch and s.sequence == watch.data.get("after_step")), None
        )
        if (
            start is not None
            and current.sequence > start.sequence
            and (current.status, current.holder) != (start.status, start.holder)
        ):
            return current.sequence
        return None

    def _unfinished(self, case) -> str | None:
        """The id of a wake that started and never finished, to resume it."""
        open_wake = None
        for event in self._events(case):
            if event.kind == "case_wake_started":
                open_wake = event.data["wake"]
            elif event.kind == "wake_finished" and event.data.get("wake") == open_wake:
                open_wake = None
        return open_wake

    async def _file(self, case, reason, *, since=None):
        history = await self.read_history(case)
        people = reachable(self.store, case, history, self.policy)
        file = build_case_file(
            self.store,
            case,
            history,
            self.clock(),
            woken_because=reason,
            since=since,
            reachable=people,
        )
        return history, people, file

    def _seen(self, case, history) -> tuple[int, int]:
        inbound = sum(
            1
            for m in self.store.case_messages(case.merchant_id, case.case_id)
            if isinstance(m, InboundMessage)
        )
        return inbound, history.current_step.sequence

    def _failed_read(
        self, case, wake_id: str, steps: int, state: Wake, resumed_id: str | None, error
    ) -> WakeResult:
        self._trace(case, "case_wake_failed", wake=wake_id, error=error.code)
        return WakeResult(
            wake=wake_id,
            outcome="failed",
            steps=steps,
            sent=len(state.sent),
            resumed=bool(resumed_id),
            detail=error.code,
        )

    async def run(self, case, reason: str) -> WakeResult:
        resumed_id = self._unfinished(case)
        wake_id = resumed_id or uuid4().hex[:12]
        started = self.clock()
        # Models that count their reported cost (`LiveCaseModel.cost`) give each wake its cost.
        cost_before = getattr(self.model, "cost", 0)
        self._trace(
            case, "case_wake_started", wake=wake_id, reason=reason, resumed=bool(resumed_id)
        )
        state = Wake()
        initial_inbound, initial_triggers, initial_feed = self.store.case_watermark(
            case.merchant_id, case.case_id
        )
        pending_inbound, pending_feed = initial_inbound, initial_feed
        consumed_inbound, consumed_feed = initial_inbound, initial_feed
        try:
            history, people, file = await self._file(case, reason)
        except DependencyFailure as error:
            return self._failed_read(case, wake_id, 0, state, resumed_id, error)
        messages = [
            {"role": "system", "content": self.charter or instructions_for(case, file)},
            {"role": "user", "content": json.dumps(file.view(), ensure_ascii=False)},
        ]
        if resumed_id:
            done = [
                f"{e.data['tool']}: {e.data['result']}"
                for e in self._events(case)
                if e.kind == "case_tool_done" and e.data.get("wake") == wake_id
            ]
            messages.append(
                {
                    "role": "user",
                    "content": "This wake stopped halfway and is resuming. Already done in it: "
                    + ("; ".join(done) or "nothing"),
                }
            )
        self._rejected: dict[str, int] = {}  # second-reader rejections per person, this wake
        seen = self._seen(case, history)
        refusals = news = steps = free = 0
        reads: dict[str, tuple] = {}  # a read's tool and arguments -> what was seen when made
        nudged = False
        outcome = None
        while steps < MAX_STEPS and outcome is None:
            steps += 1
            last = steps == MAX_STEPS
            if last:
                messages.append({"role": "user", "content": LAST_STEP})
            try:
                turn = await self.model.step(messages, t.tool_specs())
            except Exception as error:  # the provider's own retries ran inside the model
                self._trace(
                    case,
                    "case_wake_failed",
                    wake=wake_id,
                    error=type(error).__name__,
                    source="model",
                )
                return WakeResult(
                    wake=wake_id,
                    outcome="failed",
                    steps=steps,
                    sent=len(state.sent),
                    resumed=bool(resumed_id),
                )
            # Everything up to pending_* was rendered into `messages` and seen by this model turn.
            consumed_inbound, consumed_feed = pending_inbound, pending_feed
            messages.append(
                {
                    "role": "assistant",
                    "content": turn.text,
                    "calls": [c.model_dump() for c in turn.calls],
                }
            )
            wm_now = self.store.case_watermark(case.merchant_id, case.case_id)
            try:
                history, people, file = await self._file(case, reason)
            except DependencyFailure as error:
                return self._failed_read(case, wake_id, steps, state, resumed_id, error)
            now_seen = self._seen(case, history)
            fresh = now_seen != seen and news < NEWS_PER_WAKE
            if fresh:
                news += 1
                if now_seen[0] > seen[0]:
                    pending_inbound = max(pending_inbound, wm_now[0])
                if now_seen[1] > seen[1] and wm_now[1] == initial_triggers:
                    pending_feed = max(pending_feed, wm_now[2])
                changes = build_case_file(
                    self.store, case, history, self.clock(), since=started, reachable=people
                ).changed_since_last_wake
                seen = now_seen
            if not turn.calls:
                if nudged:
                    outcome = "no_action"
                    break
                nudged = True
                messages.append(
                    {"role": "user", "content": "Choose a tool: act, or wait with wake_me."}
                )
                continue
            gates = Gates(
                file, self.clock(), wake=state, progress_step=self._progress_step(case, history)
            )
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
            repeats = 0
            for call in turn.calls:
                key = None
                if call.name in t.READS and not last:
                    key = f"{call.name}:{json.dumps(call.arguments, sort_keys=True, default=str)}"
                    if reads.get(key) == seen:
                        repeats += 1
                        messages.append(
                            {
                                "role": "tool",
                                "id": call.id,
                                "content": result_text({"unchanged": UNCHANGED}),
                            }
                        )
                        continue
                result = await self._one(case, wake_id, call, gates, actions, held=fresh, last=last)
                if key is not None and not result.get("refused") and not result.get("error"):
                    reads[key] = seen
                if result.get("reader_failed"):
                    # A message nobody could check is held: the wake fails and is resumed.
                    return WakeResult(
                        wake=wake_id,
                        outcome="failed",
                        steps=steps,
                        sent=len(state.sent),
                        resumed=bool(resumed_id),
                    )
                messages.append({"role": "tool", "id": call.id, "content": result_text(result)})
                if result.get("staff"):
                    outcome = "staff"
                    break
                if result.get("refused") in ("reader_rejected", "last_step"):
                    continue  # the agent fixes or drops it; never a step towards staff
                if result.get("refused"):
                    refusals += 1
                    if refusals >= REFUSALS_BEFORE_STAFF:
                        await actions.hand_to_staff(t.HandToStaff(reason=FORCED))
                        outcome = "staff"
                        break
                    continue
                if result.get("held") or result.get("error"):
                    continue
                refusals = 0
                if call.name == "close_case":
                    outcome = "closed"
                elif call.name == "hand_to_staff":
                    outcome = "staff"
                elif call.name == "wake_me":
                    outcome = "waiting"
                # Later calls in the same step see this one's records.
                try:
                    history, people, file = await self._file(case, reason)
                except DependencyFailure as error:
                    return self._failed_read(case, wake_id, steps, state, resumed_id, error)
                gates = Gates(
                    file, self.clock(), wake=state, progress_step=self._progress_step(case, history)
                )
                actions.file = file
                actions.history = history
                if outcome:
                    break
            if repeats == len(turn.calls) and free < FREE_REPEAT_STEPS and outcome is None:
                free += 1
                steps -= 1
            if fresh and outcome is None:
                messages.append(
                    {
                        "role": "user",
                        "content": "New since you began this wake, so any message you were "
                        "about to send was held: "
                        + "; ".join(f"{c.at}: {c.what}" for c in changes)
                        + ". Decide again with this: send, change or drop it.",
                    }
                )
        if outcome is None:
            outcome = "step_cap"
            # Owner, 2026-12-04 (play B): news the agent saw but never acted on stays unseen, so
            # it wakes the case again instead of cancelling the wake its reply queued.
            consumed_inbound, consumed_feed = initial_inbound, initial_feed
            capped = [e for e in self._events(case) if e.kind == "wake_finished"]
            if capped and capped[-1].data.get("outcome") == "step_cap":
                self.store.flag_case(
                    case.merchant_id,
                    case.case_id,
                    reason="two wakes hit the step limit",
                    at=self.clock(),
                )
                outcome = "staff"
        if outcome in ("waiting", "no_action", "step_cap"):
            await self._settle_timers(case, started)
        self._trace(
            case,
            "wake_finished",
            wake=wake_id,
            outcome=outcome,
            steps=steps,
            prompt_version=instructions_version(),
            reported_cost_usd=str(getattr(self.model, "cost", 0) - cost_before),
        )
        if outcome != "closed":
            self._alarms(case)
        return WakeResult(
            wake=wake_id,
            outcome=outcome,
            steps=steps,
            sent=len(state.sent),
            resumed=bool(resumed_id),
            seen_watermark=(consumed_inbound, initial_triggers, consumed_feed),
        )

    async def _settle_timers(self, case, started) -> None:
        """Owner, 2026-12-04 (action rules, play B): a wake never leaves a timer whose purpose
        has ended as the case's next look. An ended promise check is cancelled; an ended wait
        set before this wake becomes a plain check; a case left with no timer gets one."""
        try:
            history = await self.read_history(case)
        except DependencyFailure:
            return
        now = self.clock()
        timings = getattr(self.policy, "coordination_timings", None) or CoordinationTimings()
        live = 0
        replace = None
        for timer in timer_states(self.store, case, history):
            deadline = timer.deadline
            if str(deadline.kind) != DeadlineKind.TIMELINE_CHECK:
                continue
            if timer.ended is None or deadline.created_at >= started:
                live += 1
                continue
            self._trace(
                case, "timer_ended", purpose=timer.purpose, why=timer.waits_for, ended=timer.ended
            )
            if deadline.thread_id is None:
                replace = timer.ended
            self.store.cancel_deadline(case.merchant_id, deadline.deadline_id, at=now)
        if live and replace is None:
            return
        why = f"check: earlier wait ended ({replace})" if replace else "check: no next look was set"
        due = working_time(now + timedelta(hours=timings.reminder_hours), timings)
        saved, _ = self.store.schedule_deadline(
            case.merchant_id,
            CaseDeadline(
                case_id=case.case_id,
                kind=DeadlineKind.TIMELINE_CHECK,
                due_at=due,
                created_at=now,
                note=f"wake: {why}"[:200],
            ),
            replace_pending=True,
        )
        self._trace(
            case,
            "wake_set",
            why=why,
            purpose="check",
            deadline=str(saved.deadline_id),
            wake_at=local(due),
            by="code",
        )

    async def _check_draft(self, case, wake_id, tool, call, gates):
        """Code's screen, then the second reader. A refusal, a result dict that ends the
        message's tries (a held message), or None when the draft may go."""
        file = gates.file
        recipient = _person(file, call.to) if tool == "send_message" else None
        to_manager = recipient is None or recipient.role == "Branch Manager"
        text = (
            f"{call.what_happened} {call.plan} {call.decision_needed}"
            if tool == "report_plan"
            else call.text
        )
        manager_words = [
            line.text
            for p in file.people
            if p.role == "Branch Manager"
            for line in p.conversation
            if line.said_by == "them"
        ]
        reason = screen(
            text,
            to_manager=to_manager,
            other_orders=self.store.order_numbers_except(case.company_order_number),
            manager_words=manager_words,
        )
        if reason:
            return refuse("screened", reason)
        if self.reader is None:
            return None
        brief = brief_for(
            file, tool=tool, call=call, recipient=recipient, details=await self._details(case)
        )
        try:
            verdict = await self.reader.read(brief)
        except Exception as error:  # the reader's provider retries ran inside it
            self._trace(
                case,
                "reader_failed",
                wake=wake_id,
                tool=tool,
                error=type(error).__name__,
                source="model",
            )
            return {"reader_failed": True}
        if not verdict.problems:
            self._trace(case, "reader_passed", wake=wake_id, tool=tool)
            return None
        problems = [p.model_dump() for p in verdict.problems]
        self._trace(
            case,
            "reader_rejected",
            wake=wake_id,
            tool=tool,
            draft=brief["draft"][:600],
            problems=problems,
        )
        for problem in verdict.problems:
            if problem.kind in SAFETY:
                self._trace(
                    case,
                    "safety_flag",
                    wake=wake_id,
                    tool=tool,
                    problem=problem.kind,
                    quote=problem.quote,
                    why=problem.why,
                )
        key = recipient.id if recipient else "manager"
        self._rejected[key] = self._rejected.get(key, 0) + 1
        again = (
            " This is not the first rejection of a message to them in this wake: if you cannot "
            "fix the cause, drop the message and wait."
            if self._rejected[key] > 1
            else ""
        )
        return refuse(
            "reader_rejected",
            "Not sent. A second reader found: "
            + " ".join(f'[{p.kind}] "{p.quote}": {p.why}' for p in verdict.problems)
            + " Fix the cause, or drop the message."
            + again,
        )

    async def _details(self, case):
        """The order's details for the reader, as `read_order` shows them, or None."""
        if self.read_details is None:
            return None
        try:
            found = await self.read_details(case)
        except Exception:  # the reader still runs; it is told the details are not available
            return None
        return details_view(found) if found is not None else None

    async def _one(self, case, wake_id, call, gates, actions, *, held, last=False) -> dict:
        try:
            parsed = t.parse(call.name, _ids_for_names(call.arguments, gates.file))
        except KeyError:
            return {"error": f"There is no tool named {call.name}."}
        except ValidationError as error:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in error.errors()
            )
            return {"error": f"Arguments do not fit {call.name}: {problems}"}
        if last and call.name not in SETTLE:
            return {"refused": "last_step", "reason": LAST_STEP}
        if held and call.name in t.SENDS:
            return {"held": "New news arrived before this was sent; see it and decide again."}
        refusal = gates.check(call.name, parsed)
        if refusal is None and call.name == "record_decision":
            refusal = actions.decision_refusal(parsed)
        if refusal is None and call.name in t.SENDS:
            refusal = await self._check_draft(case, wake_id, call.name, parsed, gates)
            if isinstance(refusal, dict):
                return refusal
        if refusal is not None:
            self._trace(case, "case_tool_refused", wake=wake_id, tool=call.name, code=refusal.code)
            return {"refused": refusal.code, "reason": str(refusal)}
        result = await actions.run(call.name, parsed)
        evidence = {}
        if call.name == "read_order":
            # Keep a small snapshot of what this tool returned. The legacy result excerpt
            # can end before the details. Fetching the record later can change the evidence.
            order_details = result["details"]
            fields = ("customer_phone", "alternative_phone", "address", "special_instructions")
            evidence["order_read"] = (
                {
                    source: {field: values[field] for field in fields if field in values}
                    for source, values in order_details.items()
                    if isinstance(values, dict)
                }
                if isinstance(order_details, dict)
                else None
            )
        self._trace(
            case,
            "case_tool_done",
            wake=wake_id,
            tool=call.name,
            result=result_text(result)[:300],
            at_local=local(self.clock()),
            **evidence,
        )
        return result
