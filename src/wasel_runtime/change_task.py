"""Application "Change an order" task for FrontDoor (order changes, step 2).

Owner decisions in the workspace `order_amendments_discussion.md`, all assumed against the
simulated company (T003): WASEL always asks which order, listing only the merchant's own
unfinished orders, even when one fits (AM5); only orders whose six details the company
returns, that is orders WASEL sent, are listed (AM9); the status is read again when she picks
and only New Order can change (AM1); an unfinished change is closed, never kept as a draft
(AM10, the front door does this). The change conversation (step 3), sending (step 4) and
the staff list (step 5) are not built yet: after a pick the task says so and closes.

The list question is saved per topic in the task-state table, so a restart continues it.
"""

import json

from wasel_core.conversation.topics import SAY, TaskReply, Topic
from wasel_core.domain.messaging import MessageChoice
from wasel_core.domain.order_change import OpenOrdersRequest
from wasel_core.memory.topics import SQLiteTopicMemory

CHANGEABLE_STATUS = "New Order"  # AM1; the company's own words, assumed (T003)
MAX_LISTED = 10  # one WhatsApp list holds at most ten rows
MAX_KEPT_WORDS = 5

UNAVAILABLE = "Changing an order is not available right now.\n\nتعديل الطلبات غير متاح حالياً."
CHOOSE = "Which order do you want to change?\n\nأي طلب تريد تعديله؟"
PICK_FIRST = "Please pick the order from the list first.\n\nيرجى اختيار الطلب من القائمة أولاً."
NO_ORDERS = (
    "You have no orders that can be changed here. Only unfinished orders sent through this "
    "chat can be changed.\n\n"
    "لا توجد لديك طلبات يمكن تعديلها هنا. يمكن تعديل الطلبات غير المنتهية المرسلة عبر هذه "
    "المحادثة فقط."
)
READ_FAILED = (
    "I can't read your orders right now. Please try again in a few minutes.\n\n"
    "لا يمكنني قراءة طلباتك الآن. يرجى المحاولة بعد بضع دقائق."
)
GONE = "That order can no longer be changed here.\n\nلم يعد بالإمكان تعديل هذا الطلب هنا."
NOT_CHANGEABLE = (
    "{name}'s order is already {status}, so it can't be changed here.\n\n"
    "طلب {name} أصبح بحالة {status}، لذا لا يمكن تعديله هنا."
)
NOT_YET = (
    "Changing the details of a sent order is not available yet. Nothing was changed.\n\n"
    "تعديل تفاصيل طلب مُرسل غير متاح بعد. لم يتغير شيء."
)
CHOOSE_AGAIN = (
    "Please choose Change an order again from the menu.\n\n"
    "يرجى اختيار تعديل طلب من القائمة مرة أخرى."
)


def _line(order: dict) -> str:
    return f"{order['name']} · {order['address']} · {order['price']}"


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class ChangeTask:
    def __init__(self, company, account_for, memory: SQLiteTopicMemory):
        """`company` offers `list_open_orders` (CompanyOrderChangePort) or the task is
        unavailable. `account_for(person)` is async and returns the current account or None."""
        self.company, self.account_for, self.memory = company, account_for, memory

    async def _account(self, topic: Topic):
        account = await self.account_for(topic.person)
        if account is None:
            raise ValueError("The sender's account is not available.")
        return account

    async def _open_orders(self, account):
        """The company's current changeable orders, newest first, or None if unreadable."""
        result = await self.company.list_open_orders(OpenOrdersRequest(account_context=account))
        if result.status != "found":
            return None
        return [order for order in reversed(result.orders) if order.details is not None]

    def _ask(self, saved: dict, first: str) -> TaskReply:
        orders = saved["orders"]
        lines = "\n".join(f"{n}. {_line(order)}" for n, order in enumerate(orders, 1))
        choices = tuple(
            MessageChoice(
                choice_id=f"{SAY}{n}",
                title=_cut(f"{n}. {order['name']}", 24),
                description=_cut(f"{order['address']} · {order['price']}", 72),
            )
            for n, order in enumerate(orders, 1)
        )
        return TaskReply(texts=(f"{first}\n\n{lines}",), choices=choices)

    def _save(self, topic: Topic, saved: dict) -> None:
        self.memory.save_order_state(topic.topic_id, json.dumps(saved))

    async def start(self, topic: Topic) -> TaskReply:
        if not hasattr(self.company, "list_open_orders"):
            return TaskReply(texts=(UNAVAILABLE,), finished=True)
        account = await self._account(topic)
        orders = await self._open_orders(account)
        if orders is None:
            return TaskReply(texts=(READ_FAILED,), finished=True)
        if not orders:
            return TaskReply(texts=(NO_ORDERS,), finished=True)
        saved = {
            "merchant_id": account.merchant_id,
            "actor_id": account.actor_id,
            "orders": [
                {
                    "number": order.company_order_number,
                    "name": order.details.customer_name,
                    "address": order.details.address,
                    "price": " ".join(
                        part
                        for part in (order.details.currency, str(order.details.order_price))
                        if part
                    ),
                }
                for order in orders[:MAX_LISTED]
            ],
            # Her words before picking; the change conversation (step 3) will read them.
            "words": [],
        }
        self._save(topic, saved)
        return self._ask(saved, CHOOSE)

    async def receive(self, topic: Topic, text: str) -> TaskReply:
        payload = self.memory.order_state(topic.topic_id)
        if payload is None:
            return TaskReply(texts=(CHOOSE_AGAIN,), finished=True)
        saved = json.loads(payload)
        account = await self._account(topic)
        # A changed account must never see or change another merchant's orders.
        if (saved["merchant_id"], saved["actor_id"]) != (account.merchant_id, account.actor_id):
            raise ValueError("Order change state does not belong to the current account.")
        try:
            picked = int(text.strip())
        except ValueError:
            picked = 0
        if not 1 <= picked <= len(saved["orders"]):
            if text.strip() and not text.strip().isdigit():
                saved["words"] = (saved["words"] + [text])[-MAX_KEPT_WORDS:]
                self._save(topic, saved)
            return self._ask(saved, PICK_FIRST)
        chosen = saved["orders"][picked - 1]
        # AM1: read the status again when she picks; the list may be minutes old.
        orders = await self._open_orders(account)
        if orders is None:
            return TaskReply(texts=(READ_FAILED,), finished=True)
        current = next((o for o in orders if o.company_order_number == chosen["number"]), None)
        if current is None:
            return TaskReply(texts=(GONE,), finished=True)
        if current.original_status != CHANGEABLE_STATUS:
            # Step 5 will pass her request to staff (AM1, AM8); until then, say it plainly.
            text = NOT_CHANGEABLE.format(name=chosen["name"], status=current.original_status)
            return TaskReply(texts=(text,), finished=True)
        return TaskReply(texts=(NOT_YET,), finished=True)

    async def save_draft(self, topic: Topic) -> str:
        return "{}"  # the front door closes an unfinished change instead (AM10)

    async def resume(self, topic: Topic, draft: str | None) -> TaskReply:
        return TaskReply(texts=(CHOOSE_AGAIN,), finished=True)
