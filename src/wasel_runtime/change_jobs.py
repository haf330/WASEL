"""Durable jobs that send a confirmed order change (order changes, step 4).

Owner decisions in the workspace `order_amendments_discussion.md`, assumed against the
simulated company (T003). On the merchant's yes the change task queues one job; the
background worker then:

1. reads the order again (AM1): only New Order may change; any other status goes to staff
   through the `staff` hook when it is set; if one of the six details differs from what the
   merchant saw, nothing is sent and she is asked to start again;
2. claims the send and sends once under the change's own reference;
3. reports under the change's topic: changed ("Done" with the changes), refused (the reasons,
   nothing changed, start again from the menu, as for a refused new order, AM7), failed, or
   unknown. Unknown promises a check; one saved lookup runs on a later pass and never a blind
   resend (AM7). Still unclear stops the job for a manual check.

A crash after the send was claimed leaves the job "sending": the next pass looks the change up
instead of sending it again. A crash after a result message was claimed stops the job
("message_claimed"), as for confirmed orders: the message is never resent automatically.

The jobs live in their own `change_jobs` table in the application database, created here like
the confirmed-order `jobs` table.
"""

import asyncio
import json
import sqlite3
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from wasel_core import tracing
from wasel_core.domain.order_change import (
    CompanyOrderChangeLookupRequest,
    CompanyOrderChangeRequest,
    OpenOrdersRequest,
)
from wasel_runtime.confirmed_orders import exclusive

CHANGEABLE_STATUS = "New Order"  # AM1; the company's own words, assumed (T003)
RUNNABLE = ("queued", "sending", "checking")

DONE = "Done. The order for {name} was changed:\n\nتم تعديل طلب {name}:"
NOT_SENT = (
    "The order for {name} is already {status}, so the change was not sent. Nothing was "
    "changed.\n\n"
    "طلب {name} أصبح بحالة {status}، لذا لم يُرسل التعديل. لم يتغير شيء."
)
TO_STAFF = "I've passed your request to our team.\n\nلقد أرسلت طلبك إلى فريقنا."
CHANGED_MEANWHILE = (
    "The order for {name} was changed by someone else meanwhile, so your change was not sent. "
    "Please choose Change an order again to see it as it is now.\n\n"
    "تم تعديل طلب {name} من جهة أخرى في هذه الأثناء، لذا لم يُرسل تعديلك. يرجى اختيار تعديل طلب "
    "مرة أخرى لرؤيته كما هو الآن."
)
REFUSED = (
    "The company refused the change: {reasons}. Nothing was changed. You can start Change an "
    "order again from the menu.\n\n"
    "رفضت الشركة التعديل: {reasons}. لم يتغير شيء. يمكنك بدء تعديل طلب مرة أخرى من القائمة."
)
FAILED = (
    "Sending the change failed, so nothing was changed. You can start Change an order again "
    "from the menu.\n\n"
    "فشل إرسال التعديل، لذا لم يتغير شيء. يمكنك بدء تعديل طلب مرة أخرى من القائمة."
)
UNCONFIRMED = (
    "We could not confirm yet whether your change went through. We are checking and will "
    "message you. Please do not send it again.\n\n"
    "لم نتمكن بعد من تأكيد وصول تعديلك. نحن نتحقق وسنراسلك. يرجى عدم إرساله مرة أخرى."
)
NOT_APPLIED = (
    "We checked: the change did not go through, so nothing was changed. You can start Change "
    "an order again from the menu.\n\n"
    "تحققنا: لم يصل التعديل، لذا لم يتغير شيء. يمكنك بدء تعديل طلب مرة أخرى من القائمة."
)
MANUAL_CHECK = (
    "We still could not confirm whether your change went through. It needs a manual check by "
    "our team. Please do not send it again.\n\n"
    "ما زلنا غير قادرين على تأكيد وصول تعديلك. يحتاج إلى تحقق يدوي من فريقنا. يرجى عدم إرساله "
    "مرة أخرى."
)


def _pick(pair: str, language: str) -> str:
    """One language once it is known; both until then (the order chat's rule)."""
    english, arabic = pair.split("\n\n", 1)
    return arabic if language == "ar" else english


class ChangeJobs:
    def __init__(
        self,
        path,
        company,
        *,
        results=None,
        staff=None,
        lookup_wait_seconds=0.0,
        clock=None,
        timeout_seconds: float = 5.0,
    ):
        """`results` reports under the change's topic (the front door runtime). `staff(**)`
        records a request a person must handle (step 5's list), or None."""
        self.path = Path(path)
        self.company, self.results, self.staff = company, results, staff
        self.lookup_wait_seconds = lookup_wait_seconds
        self.clock = clock or (lambda: datetime.now(UTC))
        self.clock_scope = lambda _merchant: nullcontext()
        self.timeout_seconds = timeout_seconds
        with self._connect(write=True) as con:
            con.execute(
                "CREATE TABLE IF NOT EXISTS change_jobs (id TEXT PRIMARY KEY, "
                "topic_id TEXT NOT NULL, merchant TEXT NOT NULL, order_number TEXT NOT NULL, "
                "request TEXT NOT NULL, before TEXT NOT NULL, words TEXT NOT NULL, "
                "language TEXT NOT NULL, phase TEXT NOT NULL, outcome TEXT, reason TEXT, "
                "claim TEXT, created_at TEXT NOT NULL, changed_at TEXT NOT NULL, "
                "trace_link TEXT)"
            )

    @contextmanager
    def _connect(self, *, write: bool = False):
        con = sqlite3.connect(self.path, timeout=self.timeout_seconds)
        con.row_factory = sqlite3.Row
        try:
            if write:
                con.execute("BEGIN IMMEDIATE")
            yield con
            if write:
                con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    def enqueue(
        self,
        *,
        topic_id,
        request: CompanyOrderChangeRequest,
        before: dict,
        words: str,
        language: str,
    ) -> str:
        now = self.clock().isoformat()
        job_id = str(request.change_reference)
        with self._connect(write=True) as con:
            con.execute(
                "INSERT INTO change_jobs (id,topic_id,merchant,order_number,request,before,words,"
                "language,phase,created_at,changed_at,trace_link) "
                "VALUES (?,?,?,?,?,?,?,?,'queued',?,?,?)",
                (
                    job_id,
                    str(topic_id),
                    request.account_context.merchant_id,
                    request.company_order_number,
                    request.model_dump_json(),
                    json.dumps(before, default=str),
                    words,
                    language,
                    now,
                    now,
                    tracing.trace_link(),
                ),
            )
        return job_id

    def jobs(self) -> list[dict]:
        with self._connect() as con:
            return [dict(r) for r in con.execute("SELECT * FROM change_jobs ORDER BY rowid")]

    def stopped(self) -> list[dict]:
        """Jobs a person must look at (the operations page): stopped for a manual check, a
        result message not confirmed sent, or an unexpected error. A claimed message whose
        job is not locked was interrupted while sending."""
        stopped = []
        for job in self.jobs():
            if job["phase"] == "blocked":
                reason = job["reason"] or "unexpected"
            elif job["phase"] == "message_claimed":
                with self.lock(job["id"]) as owned:
                    if not owned:
                        continue  # being sent right now
                reason = "stopped_while_sending"
            else:
                continue
            stopped.append(job | {"reason": reason})
        return stopped

    def _job(self, job_id: str) -> dict:
        return next(job for job in self.jobs() if job["id"] == job_id)

    def _phase(self, job: dict, phase: str, *, outcome=None, reason=None, claim=None) -> None:
        with self._connect(write=True) as con:
            con.execute(
                "UPDATE change_jobs SET phase=?,changed_at=?,"
                "outcome=COALESCE(?,outcome),reason=?,claim=COALESCE(?,claim) WHERE id=?",
                (
                    phase,
                    self.clock().isoformat(),
                    outcome,
                    reason,
                    json.dumps(claim) if claim is not None else None,
                    job["id"],
                ),
            )
        job["phase"] = phase

    def lock(self, job_id: str):
        return exclusive(str(self.path) + ".change-" + job_id + ".lock")

    async def run_pending(self) -> None:
        for job in self.jobs():
            if job["phase"] not in RUNNABLE:
                continue
            with self.clock_scope(job["merchant"]), self.lock(job["id"]) as owned:
                if not owned:
                    continue
                current = self._job(job["id"])  # re-read under the lock
                if current["phase"] not in RUNNABLE:
                    continue
                try:
                    with tracing.step(
                        "change_job",
                        layer="order_job",
                        link=current.get("trace_link"),
                        job=current["id"],
                        phase=current["phase"],
                    ):
                        await self._run(current)
                except Exception as error:  # noqa: BLE001  stop for a person to look at
                    stored = self._job(job["id"])["phase"]
                    if stored == "sending":
                        continue  # the send may have reached the company: look it up next pass
                    # A claimed result message that was not confirmed: never resent.
                    why = "message_unconfirmed" if stored == "message_claimed" else None
                    self._phase(current, "blocked", reason=why or type(error).__name__)

    async def _run(self, job: dict) -> None:
        request = CompanyOrderChangeRequest.model_validate_json(job["request"])
        before = json.loads(job["before"])
        if job["phase"] == "queued":
            listed = await self.company.list_open_orders(
                OpenOrdersRequest(account_context=request.account_context)
            )
            if listed.status != "found":
                return  # the company could not be read: try again on a later pass
            current = next(
                (o for o in listed.orders if o.company_order_number == job["order_number"]),
                None,
            )
            status = current.original_status if current else "finished"
            if status != CHANGEABLE_STATUS or current.details is None:
                await self._not_sent(job, request, before, status)
                return
            from wasel_runtime.change_task import _values

            if _values(current.details.model_dump(mode="json")) != _values(before):
                text = CHANGED_MEANWHILE.format(name=before["customer_name"])
                await self._notify(job, text, "not_created", "done")
                return
            self._phase(job, "sending")  # claimed: never sent twice
            result = await self.company.change_order(request)
            await self._report(job, request, before, result)
            return
        if job["phase"] == "sending":
            # A crash after the claim: the change may have reached the company.
            self._phase(job, "checking")
        if job["phase"] == "checking":
            waited = (self.clock() - datetime.fromisoformat(job["changed_at"])).total_seconds()
            if self.lookup_wait_seconds and waited < self.lookup_wait_seconds:
                return
            found = await self.company.lookup_change(
                CompanyOrderChangeLookupRequest(
                    change_request=request, account_context=request.account_context
                )
            )
            self._phase(job, "checking", outcome=found.model_dump_json())
            if found.status == "applied":
                await self._done(job, request, before)
            elif found.status == "not_applied":
                await self._notify(job, NOT_APPLIED, "not_created", "done")
            else:
                await self._notify(job, MANUAL_CHECK, "unknown", "blocked", reason="unverified")

    async def _report(self, job, request, before, result) -> None:
        self._phase(job, "sending", outcome=result.model_dump_json())
        if result.status == "changed":
            await self._done(job, request, before)
        elif result.status == "not_allowed":
            await self._not_sent(job, request, before, result.original_status)
        elif result.status == "rejected":
            reasons = [issue.message for issue in result.issues] or [result.reason]
            text = REFUSED.replace("{reasons}", "; ".join(reasons))
            await self._notify(job, text, "not_created", "done")
        elif result.status == "failed":
            await self._notify(job, FAILED, "not_created", "done")
        else:
            await self._notify(job, UNCONFIRMED, "pending", "checking")

    async def _done(self, job, request, before) -> None:
        await self._notify(job, self._done_text(job), "created", "done", single=True)

    @staticmethod
    def _done_text(job) -> str:
        from wasel_runtime.change_task import _values, change_lines

        request = CompanyOrderChangeRequest.model_validate_json(job["request"])
        before = json.loads(job["before"])
        after = _values(before | request.change.model_dump(exclude_none=True, mode="json"))
        lines = change_lines(_values(before), after, job["language"]) or ""
        heading = _pick(DONE, job["language"]).format(name=before["customer_name"])
        lines = "\n".join(lines.splitlines()[1:])  # the heading replaces "Changes to …"
        return f"{heading}\n{lines}"

    # Staff actions from the operations page (AM14-AM16). The caller holds `lock(job id)`.

    def staff_reason(self, job) -> str | None:
        if job["phase"] == "blocked":
            return job["reason"] or "unexpected"
        return "stopped_while_sending" if job["phase"] == "message_claimed" else None

    def staff_actions(self, job) -> list[str]:
        reason = self.staff_reason(job)
        state = self.results.result_state(job["id"]) if self.results is not None else None
        if reason == "unverified":
            return ["change_applied", "change_not_applied"] if state == "unknown" else []
        if reason in ("message_unconfirmed", "stopped_while_sending"):
            claim = json.loads(job["claim"]) if job.get("claim") else None
            if claim is None:
                return []
            allowed = ["mark_change_told"]
            if not claim.get("resent") and state == claim.get("from", "pending"):
                allowed.insert(0, "resend_change")
            return allowed
        return [] if reason is None else ["close_change"]

    def staff_act(self, job, action: str) -> str:
        """AM14: record the checked outcome and tell the merchant once; AM15: resend the
        claimed message once or mark it as told; AM16: close (the reason is in the action
        log). Returns "done" or "failed: ..."; the caller checks `staff_actions` first."""
        claim = json.loads(job["claim"]) if job.get("claim") else None
        if action == "close_change":
            self._phase(job, "closed", reason=job["reason"])
            return "done"
        if action == "mark_change_told":
            self.results.mark_result(
                job["id"], state=claim["state"], expect=(claim.get("from", "pending"),)
            )
            self._advance(job, claim)
            return "done"
        if action == "resend_change":
            claim = claim | {"resent": True}
        else:
            applied = action == "change_applied"
            text = self._done_text(job) if applied else _pick(NOT_APPLIED, job["language"])
            state = "created" if applied else "not_created"
            claim = {"text": text, "state": state, "next": "done", "from": "unknown"}
        self._phase(job, "message_claimed", claim=claim)  # claimed before sending
        reference = uuid4()
        try:
            result = self.results.report_result(
                job["id"],
                claim["text"],
                state=claim["state"],
                message_reference=reference,
                expect=(claim.get("from", "pending"),),
            )
        except Exception as error:  # noqa: BLE001  the row stays for staff
            self._phase(job, "blocked", reason="message_unconfirmed")
            return f"failed: {type(error).__name__}"
        if result.message_reference != reference or result.status != "accepted":
            self._phase(job, "blocked", reason="message_unconfirmed")
            return "failed: the channel did not confirm the message"
        self._advance(job, claim)
        return "done"

    def _advance(self, job, claim) -> None:
        """Where a delivered message leads; a manual check stays listed (AM14)."""
        after = claim.get("next", "done")
        self._phase(job, after, reason="unverified" if after == "blocked" else None)

    async def _not_sent(self, job, request, before, status) -> None:
        text = NOT_SENT.format(name=before["customer_name"], status=status)
        if self.staff is not None:
            self.staff(
                order_number=job["order_number"],
                status=status,
                merchant_words=job["words"],
                merchant_id=job["merchant"],
                requested_at=self.clock(),
                request_id=UUID(job["id"]),  # a re-run records the same request once
            )
            text = _pick(text, job["language"]) + " " + _pick(TO_STAFF, job["language"])
        await self._notify(job, text, "not_created", "done")

    async def _notify(self, job, text, state, after, *, reason=None, single=False) -> None:
        """One claimed result message under the change's topic; never resent automatically."""
        if not single and "\n\n" in text and job["language"] in ("en", "ar"):
            text = _pick(text, job["language"])
        reference = uuid4()
        claim = {"text": text, "state": state, "next": after, "from": "pending"}
        self._phase(job, "message_claimed", claim=claim)
        if self.results is None:
            raise RuntimeError("no front door to report the change result")
        result = await asyncio.to_thread(
            self.results.report_result,
            job["id"],
            text,
            state=state,
            message_reference=reference,
        )
        if result.message_reference != reference or result.status != "accepted":
            raise RuntimeError("change result delivery unconfirmed")
        self._phase(job, after, reason=reason)
