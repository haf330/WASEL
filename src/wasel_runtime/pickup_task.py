"""Application pickup task for FrontDoor (SV3, part P5; moved from the workspace test chat).

One merchant pickup conversation per topic. The open conversation is saved after every turn
in the per-topic task-state table (the one the order task uses), so a restart continues it.
A pickup that is left idle is closed by the front door, never kept as a draft (CR7).
The host supplies the conversation (its model) and the sender's current account.
"""

import json
from uuid import uuid4

from wasel_core import tracing
from wasel_core.conversation.topics import NewerMessage, TaskReply, Topic, TurnFailed
from wasel_core.memory.topics import SQLiteTopicMemory

UNAVAILABLE = "Pickup requests are not available right now.\n\nطلبات الاستلام غير متاحة حالياً."
CHOOSE_AGAIN = (
    "Please choose Request pickup again from the menu.\n\n"
    "يرجى اختيار طلب استلام من القائمة مرة أخرى."
)


class PickupTask:
    def __init__(self, conversation_for, account_for, memory: SQLiteTopicMemory, newer=None):
        """`conversation_for()` returns a new `PickupConversation`, or None when no model is
        configured. `account_for(person)` is async and returns the current account or None.
        `newer(person)` says whether the person wrote again during this turn (MB1, B6)."""
        self.conversation_for, self.account_for = conversation_for, account_for
        self.memory, self.newer = memory, newer

    def _save(self, topic: Topic, conversation) -> None:
        saved = {
            "merchant_id": conversation.draft.context.merchant_id,
            "actor_id": conversation.draft.context.actor_id,
            "conversation": conversation.save(),
        }
        self.memory.save_order_state(topic.topic_id, json.dumps(saved))

    async def start(self, topic: Topic) -> TaskReply:
        conversation = self.conversation_for()
        if conversation is None:
            return TaskReply(texts=(UNAVAILABLE,), finished=True)
        account = await self.account_for(topic.person)
        if account is None:
            raise ValueError("The sender's account is not available.")
        reply = await conversation.start(account, uuid4())
        waiting = reply.status == "awaiting_confirmation"
        if waiting:
            self._save(topic, conversation)
        return TaskReply(texts=(reply.text,), finished=not waiting, choices=reply.choices)

    async def receive(self, topic: Topic, text: str) -> TaskReply:
        # Tracing 2f: one step per pickup turn; its model call (2b) sits inside it.
        with tracing.step("pickup_turn", layer="conversation", topic=str(topic.topic_id)) as span:
            reply = await self._receive(topic, text)
            span.set_attribute("wasel.finished", reply.finished)
            span.set_attribute("wasel.superseded", reply.superseded)
            return reply

    async def _receive(self, topic: Topic, text: str) -> TaskReply:
        payload = self.memory.order_state(topic.topic_id)
        conversation = self.conversation_for()
        if payload is None or conversation is None:
            return TaskReply(texts=(CHOOSE_AGAIN,), finished=True)
        saved = json.loads(payload)
        account = await self.account_for(topic.person)
        # A changed account must never continue another merchant's pickup request.
        if account is None or (saved["merchant_id"], saved["actor_id"]) != (
            account.merchant_id,
            account.actor_id,
        ):
            raise ValueError("Pickup state does not belong to the current account.")
        conversation.load(saved["conversation"])
        if self.newer is not None:
            conversation.newer_message = lambda: self.newer(topic.person)
        try:
            reply = await conversation.receive(text)
        except NewerMessage:
            return TaskReply(superseded=True)  # nothing sent or saved; read together next
        waiting = reply.status == "awaiting_confirmation"
        tracing.current().set_attribute("wasel.pickup_status", str(reply.status))
        if waiting and reply.action is None:
            # K3: the model could not be used. Nothing is saved or sent; the front door
            # tries the same message again instead of asking the merchant to resend it.
            raise TurnFailed("pickup model unavailable or its answers were rejected")
        if waiting:
            self._save(topic, conversation)
        # FrontDoor closes the topic and clears the saved state when this reply finishes.
        return TaskReply(texts=(reply.text,), finished=not waiting, choices=reply.choices)

    async def save_draft(self, topic: Topic) -> str:
        return "{}"  # the front door closes pickups instead of keeping them (CR7)

    async def resume(self, topic: Topic, draft: str | None) -> TaskReply:
        return TaskReply(texts=(CHOOSE_AGAIN,), finished=True)
