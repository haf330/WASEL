"""Application order task for FrontDoor (CR-4b).

The trusted host factory selects current account/settings for the topic's person. Each host
provides new_session(), conversation(session), turn(session,text) and a sessions dictionary,
as required by intake_turn. No company or channel implementation is selected here.
The runtime serializes all calls; the task keeps no session cache or private draft copy.
"""

import asyncio
import json
from uuid import UUID

from wasel_core.conversation.topics import TaskReply, Topic
from wasel_core.memory.topics import SQLiteTopicMemory

ORDER_PROMPT = "Please send the order details: customer, phone, address and price."


class OrderTask:
    def __init__(self, host_for, memory: SQLiteTopicMemory, *, legacy_account=None):
        self.host_for, self.memory = host_for, memory
        # Only the former single-account playground may explicitly bind its old draft format.
        self.legacy_account = legacy_account

    def _open(self, topic: Topic, payload: str | None = None):
        host = self.host_for(topic)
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
                if "merchant_id" not in saved and self.legacy_account == identity:
                    saved = saved | {"merchant_id": identity[0], "actor_id": identity[1]}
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
    def _payload(session, flow):
        return json.dumps(
            {
                "merchant_id": session.account.merchant_id,
                "actor_id": session.account.actor_id,
                "conversation": flow.save(),
            }
        )

    @staticmethod
    def _finished(session, flow):
        return bool(flow.submission_started or flow.confirmed_saved or session.cancelled)

    @staticmethod
    def _discard(host, session):
        host.sessions.pop(session.id, None)

    async def start(self, topic: Topic) -> TaskReply:
        host, session, flow = self._open(topic)
        try:
            self.memory.save_order_state(topic.topic_id, self._payload(session, flow))
            return TaskReply(texts=(ORDER_PROMPT,))
        finally:
            self._discard(host, session)

    async def receive(self, topic: Topic, text: str) -> TaskReply:
        payload = self.memory.order_state(topic.topic_id)
        if payload is None:
            raise ValueError("Active order state is missing; no replacement order was started.")
        host, session, flow = self._open(topic, payload)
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
                view = await asyncio.to_thread(host.turn, session, text)
            except ValueError as refusal:
                view = {"transcript": session.transcript}
                refusal_text = str(refusal)
            else:
                refusal_text = None
            entries = (view or {}).get("transcript") or session.transcript
            replies = tuple(
                e["text"]
                for e in entries
                if e.get("role") in ("agent", "system") and e["id"] not in shown
            )
            if refusal_text:
                replies += (refusal_text,)
            finished = self._finished(session, flow)
            if not finished:
                self.memory.save_order_state(topic.topic_id, self._payload(session, flow))
            # FrontDoor closes the topic and clears state when this reply finishes.
            return TaskReply(
                texts=replies,
                finished=finished,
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
        host, session, flow = self._open(topic, draft)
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
