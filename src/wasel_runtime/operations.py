"""The operations view (SV5, part P7): what is stuck, and the few safe ways to release it.

Owner decisions G1 and G2 (2026-11-17). Read-only lists: stopped jobs with their reason,
failed bursts, timer errors, held coordination messages, coordination messages that may not
have arrived, conversations held by staff and model spending. Then only these actions, each
recorded with the typed name and the time:

- resend once: the claimed result message whose delivery is unknown goes out one more time;
- mark as told: a person confirms the merchant has that result; nothing is sent;
- record outcome: after a manual check with the company, "created" or "not created"; sends
  the final message;
- pause and hand back a conversation (the staff takeover of SN2);
- retry now (K3): messages whose automatic retries are used up are tried again;
- done (AM8): close a merchant change request;
- resend message / mark as sent: a coordination message (to a driver, branch or manager)
  that may not have arrived, because the service stopped while sending it or the channel
  answered unknown or failed. It is resent once, or marked as sent with nothing sent; a
  failed one can only be resent. Never resent automatically. Once the person has it, the
  case carries on as if the first send had worked (G7: reminder, follow-up, no model call);
- geography on / off (TM3): the real address routing for orders checked after the change.

"Who" is a typed name: a record, not proof of identity. There is no sign-in; the web entry
serves this page to this machine only (G2). Each action carries its own id: repeating it
returns the first result and changes nothing. Actions are serialized only within this
process, so run one service per database.

This reads only data the service already saves. It is not the observability dashboard
(deferred); `view()` is the reusable data layer, separate from the page.
"""

import asyncio
import json
import sqlite3
import threading
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

from wasel_core import tracing
from wasel_core.conversation.topics import person_from_key, person_key
from wasel_core.domain.enums import SourceChannel
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.intake.replies import checked_outcome_notice
from wasel_core.memory.change_requests import close_change_request, open_change_requests
from wasel_core.memory.errors import MemoryConflict, MemoryNotFound
from wasel_core.memory.evaluation import SQLiteEvaluationResults
from wasel_runtime import case_actions, controls, live_checks, ratings, releases, targets
from wasel_runtime.case_views import case_views
from wasel_runtime.confirmed_orders import UNVERIFIED

CLAIMED = ("notification_claimed", "followup_claimed")

EXPLAIN = {
    "stopped_while_sending": "The service stopped while sending the result message. "
    "We do not know whether it arrived.",
    "delivery_unconfirmed": "The result message was sent, but the channel did not confirm it.",
    "outcome_unverified": "The single lookup could not confirm whether the company created "
    "the order. The merchant was told it needs a manual check.",
    "submission_unconfirmed": "Our record of sending the order to the company could not be "
    "confirmed. Check with the company whether the order exists.",
    "lookup_unconfirmed": "Our record of the lookup could not be confirmed. Check with the "
    "company whether the order exists.",
    "validation_blocked": "Company validation blocked the order after confirmation. "
    "The merchant has not been told. No action here yet.",
    "confirmation_changed": "The confirmed order changed after confirmation. No action here yet.",
    "unexpected": "An unexpected error stopped the job. No action here yet.",
}

CHANGE_EXPLAIN = {
    "unverified": "The single lookup could not confirm whether the company applied the "
    "change. The merchant was told it needs a manual check.",
    "message_unconfirmed": "The result message was sent, but the channel did not confirm it. "
    "We do not know whether the merchant got it.",
    "stopped_while_sending": "The service stopped while sending the result message. "
    "We do not know whether it arrived.",
}
CHANGE_ACTIONS = (
    "change_applied",
    "change_not_applied",
    "resend_change",
    "mark_change_told",
    "close_change",
)
CHANGE_UNEXPECTED = "An unexpected error stopped the change. Check with the company."

UNSENT = {
    "claimed": (
        "stopped_while_sending",
        "The service stopped while sending this message. We do not know whether it arrived.",
    ),
    "unknown": (
        "delivery_unknown",
        "The channel did not confirm this message. It may or may not have arrived.",
    ),
    "failed": ("send_failed", "The channel said this message was not delivered."),
}

ACTIONS = (
    "resend",
    "mark_told",
    "resend_message",
    "mark_sent",
    "record_created",
    "record_not_created",
    "pause",
    "hand_back",
    "retry_now",
    "close_change_request",
    *CHANGE_ACTIONS,  # AM14-AM16: on a stopped order change
    "geography_on",
    "geography_off",
    "mark_reviewed",
    *controls.ACTIONS,  # release plan R2: the switches
    "release",  # release plan R3: the gate passes
    "release_anyway",  # release plan R3: with a written reason
    *case_actions.ACTIONS,  # staff actions plan step 1: on one case, from its page
)


class Refused(Exception):
    """The action does not apply to the current state; nothing changed."""


class Operations:
    def __init__(self, service):
        self.service = service
        self._lock = threading.Lock()

    def view(self) -> dict:
        service = self.service
        memory = service.memory
        held_people = memory.staff_holds()
        unsent = service.unsent_coordination()
        return {
            "frinzo": service.frinzo.problems() if getattr(service, "frinzo", None) else None,
            "geography": {
                "configured": service.geography_configured,
                "on": service.geography_on(),
            },
            "stopped_jobs": self.stopped_jobs(),
            "stopped_changes": self.stopped_changes(),
            "failed_bursts": [
                {
                    "person": person_key(person),
                    "error": type(error).__name__,
                    "waiting_messages": len(memory.pending(person)),
                }
                for person, error in service.door.burst_error_items()
            ],
            "timers": self.timers(),
            "unsent_coordination": self.unsent_coordination(unsent),
            "open_cases": case_views(service, unsent=unsent if service.coordinator else None),
            "held_coordination": [
                {"person": person, "since": since.isoformat(), "text": text}
                for person, since, text in memory.all_held()
            ],
            "held_by_staff": [
                {
                    "person": person_key(person),
                    "sender": person.recipient_reference,
                    "until": until.isoformat(),
                    "kept_messages": len(memory.kept_for_staff(person)),
                }
                for person, until in held_people
            ],
            "waiting_for_team": self.waiting_for_team(),
            "change_requests": open_change_requests(service.database),
            "turn_failures": memory.turn_failures(20),
            "company_connection": self.company_connection(),
            "spending": self.spending(),
            "test_results": self.test_results(),
            "live_quality": live_checks.quality(service),
            "targets": targets.for_service(service),
            "release": releases.view(service),
            "to_rate": ratings.to_rate(service) if service.coordinator else None,
            "actions": self.recent_actions(),
        }

    def test_results(self, earlier: int = 5) -> dict | None:
        """The latest saved scorecard run with each story's result, and the runs before it, one
        line each. Simulated test stories, never real cases. None before the first run."""
        runs = SQLiteEvaluationResults(self.service.database).runs(earlier + 1)
        if not runs:
            return None
        from wasel_runtime import releases

        latest = SQLiteEvaluationResults(self.service.database).run(runs[0]["run_id"])
        # AV6: the latest run against the version in production, story by story.
        compared = releases.comparison(
            self.service.database, latest["stories"], (latest.get("stamp") or {}).get("fingerprint")
        )
        for story in latest["stories"]:
            story.pop("tries_detail")
            story.pop("messages")
        releases.mark_released(self.service.database, [latest, *runs[1:]])
        return {"latest": latest, "earlier": runs[1:], "comparison": compared}

    def company_connection(self) -> dict | None:
        """SV53: the company connection's state and its recent gaps; None on the simulator."""
        service = self.service
        if getattr(service, "connection_health", None) is None:
            return None
        store = service.coordinator.store
        return service.connection_health.state() | {"gaps": list(store.feed_gaps())[-5:]}

    def waiting_for_team(self) -> list[dict]:
        """K3: people whose messages failed every automatic retry."""
        memory = self.service.memory
        failures = memory.turn_failures(500)
        waiting = []
        for key, since in memory.team_people():
            person = person_from_key(key)
            last = next((f for f in failures if f["person"] == key), None)
            waiting.append(
                {
                    "person": key,
                    "sender": person.recipient_reference,
                    "since": since.isoformat(),
                    "messages": len(memory.pending(person)),
                    "last_reason": last["reason"] if last else None,
                }
            )
        return waiting

    def unsent_coordination(self, items=None) -> list[dict]:
        """Coordination messages that may not have arrived, oldest first, with what staff may
        do: resend once (not for a resend) and mark as sent (not for a failed send)."""
        rows = []
        for item in self.service.unsent_coordination() if items is None else items:
            message = item.message
            reason, explanation = UNSENT[message.state]
            if item.resend_of is not None:
                explanation += " It was already resent once."
            rows.append(
                {
                    "id": str(message.message_id),
                    "person": message.request.recipient.recipient_reference,
                    "channel": str(message.request.recipient.channel),
                    "role": str(item.role) if item.role is not None else None,
                    "orders": [case.company_order_number for case in item.cases],
                    "message": message.request.text,
                    "since": message.claimed_at.isoformat(),
                    "reason": reason,
                    "explanation": explanation,
                    "detail": message.detail
                    or (message.send_result.reason if message.send_result else None),
                    "resend_of": str(item.resend_of) if item.resend_of else None,
                    "actions": _message_actions(message.state, item.resend_of),
                }
            )
        return rows

    def timers(self) -> dict:
        health = self.service.health()
        return {
            key: health[key]
            for key in (
                "worker_running",
                "worker_error",
                "draft_timer_running",
                "burst_timer_running",
                "timer_error",
                "coordination_running",
                "coordination_error",
                "active_turn_workers",
                "max_turn_workers",
                "pending_burst_people",
                "active_coordination_workers",
                "max_coordination_workers",
                "pending_coordination_wakes",
                "lock_wait_failures",
                "tracing",
                "monitoring",
            )
        }

    def stopped_jobs(self) -> list[dict]:
        jobs = self.service.jobs
        stopped = []
        for job in jobs.jobs():
            reason = self._reason(job)
            if reason is None:
                continue
            claim = json.loads(job["claim"]) if job.get("claim") else None
            stopped.append(
                {
                    "id": job["id"],
                    "merchant": job["merchant"],
                    "phase": job["phase"],
                    "reason": reason,
                    "explanation": EXPLAIN.get(reason, EXPLAIN["unexpected"]),
                    "error": job.get("error"),
                    "since": job.get("changed_at"),
                    "message": claim["text"] if claim and self._delivery(reason) else None,
                    "actions": self._allowed(job, reason, claim),
                }
            )
        return stopped

    def stopped_changes(self) -> list[dict]:
        """Order change jobs that stopped (display only: no staff action yet)."""
        changes = getattr(self.service, "change_jobs", None)
        if changes is None:
            return []
        from wasel_runtime.change_task import _values, change_lines

        stopped = []
        for job in changes.stopped():
            reason = job["reason"]
            before = json.loads(job["before"])
            change = json.loads(job["request"])["change"]
            after = _values(before | {k: v for k, v in change.items() if v is not None})
            lines = (change_lines(_values(before), after, "en") or "").splitlines()[1:]
            claim = json.loads(job["claim"]) if job.get("claim") else None
            known = reason in CHANGE_EXPLAIN
            stopped.append(
                {
                    "id": job["id"],
                    "order_number": job["order_number"],
                    "merchant": job["merchant"],
                    "customer": before.get("customer_name"),
                    "changes": lines,
                    "words": job["words"],
                    "reason": reason if known else "unexpected",
                    "explanation": CHANGE_EXPLAIN.get(reason, CHANGE_UNEXPECTED),
                    "error": None if known else reason,
                    "message": claim["text"]
                    if claim and reason in ("message_unconfirmed", "stopped_while_sending")
                    else None,
                    "since": job["changed_at"],
                    "actions": changes.staff_actions(job),
                }
            )
        return stopped

    def _reason(self, job) -> str | None:
        if job["phase"] == "blocked":
            return job.get("reason") or "unexpected"
        if job["phase"] in CLAIMED:
            # Claimed but not being sent right now: the send was interrupted.
            with self.service.jobs.lock(job["id"]) as owned:
                return "stopped_while_sending" if owned else None
        return None

    @staticmethod
    def _delivery(reason) -> bool:
        return reason in ("stopped_while_sending", "delivery_unconfirmed")

    def _allowed(self, job, reason, claim) -> list[str]:
        if self._delivery(reason):
            if claim is None or not claim.get("fronted"):
                return []
            allowed = ["mark_told"]
            state = self.service.runtime.result_state(job["id"])
            if job.get("resends", 0) == 0 and state == claim["from"]:
                allowed.insert(0, "resend")
            return allowed
        if reason in UNVERIFIED and self.service.runtime.result_state(job["id"]) in (
            "pending",
            "unknown",
        ):
            return ["record_created", "record_not_created"]
        return []

    def spending(self) -> list[dict]:
        """What the usage records say, per model. Reserved amounts are upper bounds set
        before each call, not the reported cost."""
        settings = self.service.settings
        rows = [self._calls("order chat", settings.order_calls)]
        rows[0]["reserved_usd"] = _reserved(settings.order_reservations)
        for name, path in settings.agent_model_files():
            ledger = _ledger_of(path)
            rows.append(
                {
                    "model": name,
                    "calls": None,
                    "reported_usd": None,
                    "unknown_cost_calls": None,
                    "reserved_usd": _reserved(ledger) if ledger else None,
                }
            )
        return rows

    @staticmethod
    def _calls(name, path: Path) -> dict:
        row = {"model": name, "calls": 0, "reported_usd": "0", "unknown_cost_calls": 0}
        if not path.is_file():
            return row
        with sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True) as db:
            costs = [r[0] for r in db.execute("SELECT reported FROM attempts")]
        known = [Decimal(cost) for cost in costs if cost is not None]
        row |= {
            "calls": len(costs),
            "reported_usd": str(sum(known, Decimal("0"))),
            "unknown_cost_calls": len(costs) - len(known),
        }
        return row

    def recent_actions(self, limit: int = 50) -> list[dict]:
        with self.service.database.transaction() as con:
            rows = con.execute(
                "SELECT * FROM operations_actions ORDER BY sequence DESC LIMIT ?", (limit,)
            ).fetchall()
        return [{key: row[key] for key in row.keys() if key != "sequence"} for row in rows]

    def act(
        self,
        *,
        action_id: str,
        actor: str,
        action: str,
        target: str,
        detail: str | None = None,
        fields: dict | None = None,
    ) -> dict:
        """Apply one action once. Returns {"result": ...}: "done", "refused: ..." or
        "failed: ...". A repeated `action_id` returns the first result."""
        # Tracing 2d: each operations action is a trace, with who acted and its result.
        with tracing.step(
            f"operations:{action}", layer="operations", actor=actor[:80], target=target[:200]
        ) as span:
            outcome = self._act(
                action_id=action_id,
                actor=actor,
                action=action,
                target=target,
                detail=detail,
                fields=fields,
            )
            result = str(outcome.get("result", ""))
            span.set_attribute("wasel.action_result", result[:200])
            if result.startswith("refused"):
                tracing.refused(span, result, raw="Refused")
            elif result.startswith("failed"):
                tracing.fail(
                    span, source="exception", raw=result[:80], code="operations.action_failed"
                )
            return outcome

    def _act(
        self,
        *,
        action_id: str,
        actor: str,
        action: str,
        target: str,
        detail: str | None = None,
        fields: dict | None = None,
    ) -> dict:
        actor = " ".join(actor.split())
        if not actor or len(actor) > 80:
            raise ValueError("Type your name (up to 80 characters).")
        if action not in ACTIONS:
            raise ValueError("Unknown action.")
        if not action_id or len(action_id) > 100 or not target or len(target) > 200:
            raise ValueError("Missing action id or target.")
        detail = " ".join((detail or "").split())[:500] or None
        if action == "close_change_request":
            return self._close_change_request(action_id, actor, action, target)
        # A case action is applied and recorded under the case's lock, taken first so a long
        # wake on one case does not hold up other actions: a take-over recorded here is in force
        # before any wake can start on the case.
        with case_actions.lock(self.service, action, target), self._lock:
            with self.service.database.transaction() as con:
                earlier = self._recorded(con, action_id)
            if earlier is not None:
                return {"result": earlier, "repeated": True}
            try:
                result = self._apply(action, target, actor, detail, fields)
            except Refused as why:
                result = f"refused: {why}"
            with self.service.database.transaction(write=True) as con:
                self._record(
                    con, action_id, actor, action, target, result, detail, self.service.clock()
                )
        return {"result": result, "repeated": False}

    def _close_change_request(self, action_id, actor, action, target) -> dict:
        # Holding the operations lock keeps action IDs serialized with the other staff forms.
        with self._lock, self.service.database.transaction(write=True) as con:
            earlier = self._recorded(con, action_id)
            if earlier is not None:
                return {"result": earlier, "repeated": True}
            now = self.service.clock()
            closed = close_change_request(con, target, actor, now)
            result = "done" if closed else "refused: request is missing or already closed"
            self._record(con, action_id, actor, action, target, result, None, now)
        return {"result": result, "repeated": False}

    @staticmethod
    def _recorded(con, action_id):
        row = con.execute(
            "SELECT result FROM operations_actions WHERE action_id=?", (action_id,)
        ).fetchone()
        return row["result"] if row else None

    @staticmethod
    def _record(con, action_id, actor, action, target, result, detail, at):
        con.execute(
            "INSERT INTO operations_actions (action_id,actor,action,target,detail,result,at) "
            "VALUES (?,?,?,?,?,?,?)",
            (action_id, actor, action, target, detail, result, at.isoformat()),
        )

    def _mark_reviewed(self, target: str) -> str:
        """Step 5: staff looked at a case's broken message rules. Recorded with the name and
        time like every action; the reasons leave "needs you" until a new message breaks a rule."""
        try:
            case_id = UUID(target)
        except ValueError:
            raise Refused("that is not a case") from None
        with self.service.database.transaction() as con:
            row = con.execute(
                "SELECT closed_at FROM coordination_cases WHERE case_id=?", (str(case_id),)
            ).fetchone()
        if row is None:
            raise Refused("no such case")
        if row["closed_at"] is not None:
            raise Refused("the case is closed")
        return "done"

    def _person(self, action: str, target: str) -> MessageRecipient:
        channels = {channel.value for channel in SourceChannel}
        if ":" in target:
            prefix, reference = target.split(":", 1)
            if prefix in channels and reference:
                return MessageRecipient(
                    channel=SourceChannel(prefix), recipient_reference=reference
                )
        memory = self.service.memory
        candidates: list[str] = []
        if action == "retry_now":
            candidates.extend(key for key, _ in memory.team_people())
            candidates.extend(person_key(person) for person, _, _ in memory.pending_people())
        elif action == "hand_back":
            candidates.extend(person_key(person) for person, _ in memory.staff_holds())
        candidates.extend(person_key(person) for person, _ in memory.staff_holds())
        candidates.extend(key for key, _ in memory.team_people())
        candidates.extend(person_key(person) for person, _, _ in memory.pending_people())
        with self.service.database.transaction() as con:
            for table in ("topic_people", "topic_pending", "topics"):
                rows = con.execute(f"SELECT DISTINCT person FROM {table}").fetchall()
                candidates.extend(row["person"] for row in rows)
        for key in candidates:
            if ":" not in key:
                continue
            channel, reference = key.split(":", 1)
            if reference == target and channel in channels:
                return MessageRecipient(
                    channel=SourceChannel(channel), recipient_reference=reference
                )
        return MessageRecipient(channel=SourceChannel.WHATSAPP, recipient_reference=target)

    def _apply(self, action, target, actor, detail=None, fields=None) -> str:
        if action in case_actions.ACTIONS:
            try:
                return case_actions.apply(self.service, action, target, actor, detail, fields)
            except case_actions.Refused as why:
                raise Refused(str(why)) from None
        if action in controls.ACTIONS:
            try:
                controls.check(self.service, action, target)
            except ValueError as why:
                raise Refused(str(why)) from None
            return "done"
        if action in ("release", "release_anyway"):
            if target != self.service.version["fingerprint"]:
                raise Refused("the running version changed; reload the page")
            try:
                releases.release(
                    self.service, actor=actor, override=action == "release_anyway", reason=detail
                )
            except ValueError as why:
                raise Refused(str(why)) from None
            return "done"
        if action == "mark_reviewed":
            return self._mark_reviewed(target)
        if action in ("resend_message", "mark_sent"):
            return self._message_action(action, target, actor)
        if action in ("geography_on", "geography_off"):
            if not self.service.geography_configured:
                raise Refused("real geography is not configured for this service")
            if (action == "geography_on") == self.service.geography_on():
                raise Refused("geography is already " + action.removeprefix("geography_"))
            return "done"
        if action == "retry_now":
            person = self._person(action, target)
            with self.service.person_locks.hold(person_key(person)):
                if not self.service.memory.reset_tries(person):
                    raise Refused("no failed messages are waiting for this person")
                self.service.memory.set_team(person, None)
            return "done"
        if action in ("pause", "hand_back"):
            person = self._person(action, target)
            runtime = self.service.runtime
            try:
                routed = runtime.pause(person) if action == "pause" else runtime.hand_back(person)
            except ValueError as error:
                raise Refused(str(error)) from None
            if routed.route == "not_held":
                raise Refused("this conversation is not held by staff")
            return "done"
        if action in CHANGE_ACTIONS:
            return self._change_action(action, target, detail)
        jobs = self.service.jobs
        if jobs.job(target) is None:
            raise Refused("no such job")
        with jobs.lock(target) as owned:
            if not owned:
                raise Refused("the worker is using this job; try again")
            job = jobs.job(target)
            if job is None:
                raise Refused("no such job")
            reason = self._reason_locked(job)
            claim = json.loads(job["claim"]) if job.get("claim") else None
            if reason is None or action not in self._allowed(job, reason, claim):
                raise Refused("not available for this job now")
            if action == "mark_told":
                return self._mark_told(job, claim)
            if action == "resend":
                if not jobs.use_resend(job["id"]):
                    raise Refused("the one resend was already used")
                return self._send(job, claim)
            created = action == "record_created"
            text, state = checked_outcome_notice(created, language=job["language"])
            claim = {
                "text": text,
                "state": state,
                "next": "done",
                "from": self.service.runtime.result_state(job["id"]),
                "fronted": True,
            }
            # Claim before sending, like the worker: an interrupted send can be resent once.
            jobs.reset_resends(job["id"])
            jobs.set_phase(job, "notification_claimed", claim=claim)
            return self._send(job, claim)

    def _change_action(self, action, target, detail) -> str:
        changes = self.service.change_jobs
        if action == "close_change" and (detail is None or len(detail) < 10):
            raise Refused("write what you checked or did (at least 10 characters)")
        with changes.lock(target) as owned:
            if not owned:
                raise Refused("the worker is using this change; try again")
            job = next((j for j in changes.jobs() if j["id"] == target), None)
            if job is None:
                raise Refused("no such change")
            if action not in changes.staff_actions(job):
                raise Refused("not available for this change now")
            return changes.staff_act(job, action)

    def _message_action(self, action, target, actor) -> str:
        """Resend once or mark as sent one listed coordination message. The list is read
        again here, so a message being sent right now, or already handled, is refused."""
        coordinator = self.service.coordinator
        if coordinator is None:
            raise Refused("coordination is not running in this service")
        try:
            message_id = UUID(target)
        except ValueError:
            raise Refused("no such message") from None
        item = next(
            (i for i in self.service.unsent_coordination() if i.message.message_id == message_id),
            None,
        )
        if item is None:
            raise Refused("this message is not waiting for staff")
        if action not in _message_actions(item.message.state, item.resend_of):
            raise Refused("not available for this message")
        # G7: once the person has it, the case carries on as if the first send had worked.
        if action == "mark_sent":
            try:
                coordinator.mark_message_sent(item.message, actor=actor)
            except (MemoryConflict, MemoryNotFound) as error:
                raise Refused(str(error)) from None
            return "done"
        try:
            sent = asyncio.run(coordinator.resend_message(item.message))
        except MemoryConflict as error:
            raise Refused(str(error)) from None
        except Exception as error:
            return f"failed: {type(error).__name__}"
        if sent is None:
            raise Refused("the one resend was already used")
        if sent.state != "sent":
            return f"failed: the resend's delivery is {sent.state}"
        return "done"

    def _reason_locked(self, job):
        """Like `_reason`, for a job whose lock this thread already holds."""
        if job["phase"] == "blocked":
            return job.get("reason") or "unexpected"
        return "stopped_while_sending" if job["phase"] in CLAIMED else None

    def _send(self, job, claim) -> str:
        runtime = self.service.runtime
        reference = uuid4()
        try:
            result = runtime.report_result(
                job["id"],
                claim["text"],
                state=claim["state"],
                message_reference=reference,
                expect=(claim["from"],),
            )
            delivered = result.message_reference == reference and result.status == "accepted"
        except Exception as error:
            self.service.jobs.set_phase(
                job, "blocked", reason="delivery_unconfirmed", error=type(error).__name__
            )
            return f"failed: {type(error).__name__}"
        if not delivered:
            self.service.jobs.set_phase(job, "blocked", reason="delivery_unconfirmed")
            return "failed: the channel did not confirm the message"
        self._advance(job, claim)
        return "done"

    def _mark_told(self, job, claim) -> str:
        self.service.runtime.mark_result(job["id"], state=claim["state"], expect=(claim["from"],))
        self._advance(job, claim)
        return "done"

    def _advance(self, job, claim) -> None:
        """Where a delivered message leads; "unverified" stops for a manual check."""
        if claim["next"] == "unverified":
            self.service.jobs.set_phase(job, "blocked", reason="outcome_unverified")
        else:
            self.service.jobs.set_phase(job, claim["next"])


def _message_actions(state, resend_of) -> list[str]:
    actions = [] if resend_of is not None else ["resend_message"]
    if state in ("claimed", "unknown"):
        actions.append("mark_sent")
    return actions


def _ledger_of(settings_path: Path) -> Path | None:
    try:
        from wasel_runtime.geography.settings import load_geo_settings

        return load_geo_settings(settings_path).usage_ledger
    except Exception:
        return None


def _reserved(path: Path) -> str | None:
    if not path.is_file():
        return None
    with sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True) as db:
        row = db.execute("SELECT reserved FROM budget WHERE id=1").fetchone()
    return row[0] if row else None
