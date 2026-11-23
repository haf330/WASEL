"""Application order task for FrontDoor (CR-4b).

The trusted host factory selects current account/settings for the topic's person. Each host
provides new_session(), conversation(session), turn(session,text) and a sessions dictionary,
as required by intake_turn. No company or channel implementation is selected here.
The runtime serializes all calls; the task keeps no session cache or private draft copy.

MB1: `receive_many` reads a burst as separate messages in one turn (the host's `turn` takes
`earlier=`). It stops before confirming when the merchant wrote again, and asks the host not
to write a reply that is already out of date. A burst already saved is not applied twice.

SV10/K3: the merchant never receives technical text. A failed or refused turn raises
`TurnFailed` and saves nothing, so the front door can try the same messages again by itself;
the technical text goes to the failure record and the service log. Once the order is
confirmed, a later failure is only logged: the order is already saved.
"""

import asyncio
import inspect
import json
import logging
from uuid import UUID

from wasel_core import tracing
from wasel_core.conversation.front_door import stale
from wasel_core.conversation.topics import NewerMessage, TaskReply, Topic, TurnFailed
from wasel_core.memory.topics import SQLiteTopicMemory

ORDER_PROMPT = "Please send the order details: customer, phone, address and price."
log = logging.getLogger("wasel.order")


class OrderTask:
    def __init__(self, host_for, memory: SQLiteTopicMemory):
        self.host_for, self.memory = host_for, memory

    async def _open(self, topic: Topic, payload: str | None = None):
        host = self.host_for(topic)
        if inspect.isawaitable(host):  # a host may look the account up first (SV1)
            host = await host
        session = host.new_session()
        temporary = session.id
        try:
            flow = host.conversation(session)
            if flow.recipient != topic.person:
                raise ValueError("Order host does not belong to this topic's person.")
            if payload is not None:
                saved = json.loads(payload)
                # A changed account must never consume the previous merchant's draft.
                account = session.account
                identity = (account.merchant_id, account.actor_id)
                if (saved["merchant_id"], saved["actor_id"]) != identity:
                    raise ValueError("Order state does not belong to the current account.")
                flow.load(saved["conversation"])
                flow.conversation_id = UUID(session.id)
            host.sessions.pop(temporary, None)
            host.sessions[session.id] = session
            return host, session, flow
        except BaseException:
            host.sessions.pop(temporary, None)
            raise

    @staticmethod
    def _payload(session, flow, burst=None):
        saved = {
            "merchant_id": session.account.merchant_id,
            "actor_id": session.account.actor_id,
            "conversation": flow.save(),
        }
        if burst is not None:
            saved["burst"] = burst  # the last held message already applied
        return json.dumps(saved)

    @staticmethod
    def _finished(session, flow):
        return bool(flow.submission_started or flow.confirmed_saved or session.cancelled)

    @staticmethod
    def _discard(host, session):
        host.sessions.pop(session.id, None)

    async def start(self, topic: Topic) -> TaskReply:
        host, session, flow = await self._open(topic)
        try:
            self.memory.save_order_state(topic.topic_id, self._payload(session, flow))
            return TaskReply(texts=(ORDER_PROMPT,))
        finally:
            self._discard(host, session)

    async def receive(self, topic: Topic, text: str) -> TaskReply:
        return await self._turn(topic, (text,), None)

    async def receive_texts(self, topic: Topic, texts) -> TaskReply:
        """Several messages already received, read as one turn (order changes: the words a
        merchant typed before picking the order)."""
        return await self._turn(topic, tuple(texts), None)

    async def receive_many(self, topic: Topic, messages) -> TaskReply:
        """B4: one turn for a burst; each message stays its own source message."""
        payload = self.memory.order_state(topic.topic_id)
        done = json.loads(payload).get("burst", 0) if payload else 0
        fresh = tuple(m for m in messages if m.sequence > done)
        if not fresh:
            return TaskReply()  # saved before a crash; never applied twice
        return await self._turn(topic, tuple(m.text for m in fresh), fresh[-1].sequence)

    async def _turn(self, topic: Topic, texts, burst) -> TaskReply:
        # Tracing 2f: one step per order-chat turn; its model calls (2b) sit inside it.
        with tracing.step(
            "order_turn",
            layer="conversation",
            topic=str(topic.topic_id),
            messages=len(texts),
            burst=burst,
        ) as span:
            try:
                reply = await self._turn_traced(topic, texts, burst, span)
            except TurnFailed as failure:
                span.set_attribute("wasel.turn_failure", str(failure)[:500])
                raise
            _attributes = {
                "wasel.replies": len(reply.texts),
                "wasel.finished": reply.finished,
                "wasel.superseded": reply.superseded,
            }
            for key, value in _attributes.items():
                span.set_attribute(key, value)
            return reply

    async def _turn_traced(self, topic: Topic, texts, burst, span) -> TaskReply:
        payload = self.memory.order_state(topic.topic_id)
        if payload is None:
            raise ValueError("Active order state is missing; no replacement order was started.")
        host, session, flow = await self._open(topic, payload)
        if burst is not None:
            session.newer_message = lambda: self.memory.pending_after(topic.person, burst)
            session.skip_reply = lambda: stale(self.memory, topic.person, burst)
        shown = {e["id"] for e in session.transcript}
        enqueue = getattr(flow, "confirmed_handler", None)
        if enqueue is not None:
            # OL1: link the order to this topic before it is queued, so the background result
            # always finds its topic. An enqueue failure leaves the topic active and unchanged.
            def confirmed(key, language):
                self.memory.await_result(str(key.draft_id), topic.topic_id)
                enqueue(key, language)

            flow.confirmed_handler = confirmed
        try:
            # The synchronous model turn uses asyncio.run internally.
            try:
                if len(texts) == 1:
                    view = await asyncio.to_thread(host.turn, session, texts[0])
                else:
                    view = await asyncio.to_thread(host.turn, session, texts[-1], texts[:-1])
            except NewerMessage:
                # B6: stopped before confirming. Nothing was saved; the saved state stands.
                return TaskReply(superseded=True)
            except ValueError as refusal:
                view = {"transcript": session.transcript}
                refusal_text = str(refusal)
                span.add_event("turn_refused", {"reason": refusal_text[:300]})
            else:
                refusal_text = None
            entries = (view or {}).get("transcript") or session.transcript
            new = [
                e for e in entries if e.get("role") in ("agent", "system") and e["id"] not in shown
            ]
            replies = tuple(e["text"] for e in new if e["role"] == "agent")
            failures = [e["text"] for e in new if e["role"] == "system"]
            if refusal_text:
                failures.append(refusal_text)
            for failure in failures:
                log.warning("order turn failed for topic %s: %s", topic.topic_id, failure)
            confirmed = getattr(flow, "confirmed_saved", False) or getattr(
                flow, "submission_started", False
            )
            span.set_attribute("wasel.confirmed", bool(confirmed))
            if failures and not confirmed:
                raise TurnFailed(" | ".join(failures))  # nothing saved; tried again later
            finished = self._finished(session, flow)
            if not finished:
                self.memory.save_order_state(topic.topic_id, self._payload(session, flow, burst))
            # FrontDoor closes the topic and clears state when this reply finishes.
            return TaskReply(
                texts=replies,
                finished=finished,
                always=burst is not None,  # the turn itself decided what is still current
                language=getattr(session, "submission_language", None),
            )
        finally:
            self._discard(host, session)

    async def save_draft(self, topic: Topic) -> str:
        payload = self.memory.order_state(topic.topic_id)
        if payload is None:
            raise ValueError("Active order state is missing; cannot save an empty draft.")
        return payload

    async def resume(self, topic: Topic, draft: str | None) -> TaskReply:
        if not draft:
            raise ValueError("Draft order state is missing.")
        # CR-4b step 1's playground drafts predate the account envelope. The current host
        # was single-merchant, so legacy migration must be explicit in that host.
        host, session, flow = await self._open(topic, draft)
        try:
            self.memory.save_order_state(topic.topic_id, self._payload(session, flow))
            last = next(
                (e["text"] for e in reversed(session.transcript) if e["role"] == "agent"), None
            )
            return TaskReply(
                texts=("Here is where you left off:\n" + last if last else ORDER_PROMPT,)
            )
        finally:
            self._discard(host, session)
