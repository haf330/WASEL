"""Application "Change an order" task for FrontDoor (order changes, steps 2 and 3).

Owner decisions in the workspace `order_amendments_discussion.md`, all assumed against the
simulated company (T003): WASEL always asks which order, listing only the merchant's own
unfinished orders, even when one fits (AM5); only orders whose six details the company
returns, that is orders WASEL sent, are listed (AM9), plus her orders still being sent, from
WASEL's own record, whose pick keeps her words for later (AM17, AM18); the status is read
again when she picks and only New Order can change (AM1); an unfinished change is closed,
never kept as a draft (AM10, the front door does this).

Step 3: after a New Order pick, the order chat runs on a copy of the current order. Its first
WASEL message shows the order as it is; the merchant's words change only the six details a
new order has (AM6), with the same checks, full summary and fresh confirmation. A short
"Changes to …" message with "(was: …)" lines goes just before each summary (AM12). A further
change before her yes joins the same change; only the newest summary can be confirmed (AM3,
the order chat's own rule). "Never mind" closes with nothing changed; "cancel the whole
order" ends for staff (AM4, AM11). Sending the confirmed change is step 4 and the staff list
step 5; until then the task says nothing was changed.

The task's state is saved per topic in the task-state table, so a restart continues it; the
order chat's own saved state sits inside it.
"""

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from wasel_core import intake as intake_package
from wasel_core.conversation.topics import SAY, TaskReply, Topic
from wasel_core.domain.messaging import MessageChoice
from wasel_core.domain.order_change import (
    CompanyOrderChangeRequest,
    OpenOrdersRequest,
    OrderChange,
)
from wasel_core.intake.state import Intake
from wasel_core.memory.topics import SQLiteTopicMemory
from wasel_runtime.intake_turn import COLLECTION_PROMPT, REVIEW_PROMPT
from wasel_runtime.order_host import OrderHost
from wasel_runtime.order_task import OrderTask

CHANGEABLE_STATUS = "New Order"  # AM1; the company's own words, assumed (T003)
MAX_LISTED = 10  # one WhatsApp list holds at most ten rows
MAX_KEPT_WORDS = 5
# AM6: the six details a merchant gives for a new order (price and currency count as one).
CHANGE_FIELDS = (
    "customer_name",
    "customer_phone",
    "original_address",
    "order_price",
    "currency",
    "parcel_count",
    "parcel_description",
)
INTAKE = Path(intake_package.__file__).parent
CHANGE_PROMPT = COLLECTION_PROMPT + (INTAKE / "change_instructions.md").read_text(encoding="utf-8")
CHANGE_REVIEW_PROMPT = REVIEW_PROMPT + (INTAKE / "change_review_instructions.md").read_text(
    encoding="utf-8"
)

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
    "The order for {name} is already {status}, so it can't be changed here.\n\n"
    "طلب {name} أصبح بحالة {status}، لذا لا يمكن تعديله هنا."
)
NOT_CHANGEABLE_PASSED = (
    "The order for {name} is already {status}, so it can't be changed here. I've passed your "
    "request to our team.\n\n"
    "طلب {name} أصبح بحالة {status}، لذا لا يمكن تعديله هنا. لقد أرسلت طلبك إلى فريقنا."
)
NOTHING_CHANGED = "OK, nothing was changed.\n\nحسناً، لم يتغير شيء."
CANCEL_TO_STAFF = (
    "I can't cancel the whole order here. Cancelling is handled by our team; nothing was "
    "changed.\n\n"
    "لا يمكنني إلغاء الطلب بالكامل هنا. فريقنا يتولى الإلغاء؛ لم يتغير شيء."
)
# Only when no sending job is wired (a host without step 4).
NOT_SENT_YET = (
    "Your change is confirmed, but sending changes to the company is not available yet, so "
    "nothing was changed in the order.\n\n"
    "تم تأكيد التعديل، لكن إرسال التعديلات إلى الشركة غير متاح بعد، لذا لم يتغير شيء في الطلب."
)
CANCEL_PASSED = (
    "I can't cancel the whole order here, so I've passed your request to our team. Nothing "
    "was changed.\n\n"
    "لا يمكنني إلغاء الطلب بالكامل هنا، لذا أرسلت طلبك إلى فريقنا. لم يتغير شيء."
)
CHOOSE_AGAIN = (
    "Please choose Change an order again from the menu.\n\n"
    "يرجى اختيار تعديل طلب من القائمة مرة أخرى."
)
# AM17, AM18: an order still being sent is listed from WASEL's own record; picking it keeps
# her words for when the company has the order (starting the change then is step 2).
BEING_SENT = "being sent · قيد الإرسال"
KEPT = (
    "The order for {name} is still being sent. I've kept your change and will show it to you "
    "for a Yes once the company has the order.\n\n"
    "طلب {name} لا يزال قيد الإرسال. احتفظت بتعديلك وسأعرضه عليك للموافقة عندما تستلم الشركة "
    "الطلب."
)
KEPT_ASK = (
    "The order for {name} is still being sent. Tell me what to change, and I'll show it to you "
    "for a Yes once the company has the order.\n\n"
    "طلب {name} لا يزال قيد الإرسال. أخبرني ما الذي تريد تعديله، وسأعرضه عليك للموافقة عندما "
    "تستلم الشركة الطلب."
)
KEPT_MORE = "I've added that to your change.\n\nأضفت ذلك إلى تعديلك."
JUST_SENT = (
    "That order has just been sent. Please pick it again from the list.\n\n"
    "تم إرسال هذا الطلب للتو. يرجى اختياره مجدداً من القائمة."
)
MAX_KEPT_CHANGE = 20  # messages kept for an order being sent
NOT_CREATED = (
    "Your change wasn't used because the order for {name} wasn't created.\n\n"
    "لم يُستخدم تعديلك لأن طلب {name} لم يُنشأ."
)
# AM20: the idle close of a change kept for an order whose result is still not known.
KEPT_CLOSED = (
    "The order for {name} is still being checked, so I closed your change. Nothing was changed. "
    "Once you have the order's result, choose Change an order to change it.",
    "طلب {name} لا يزال قيد التحقق، لذا أغلقت تعديلك. لم يتغير شيء. عندما تصلك نتيجة الطلب، "
    "اختر تعديل طلب لتعديله.",
)
NO_NUMBER = (
    "The order for {name} was created. To change it, please choose Change an order again from "
    "the menu.\n\n"
    "تم إنشاء طلب {name}. لتعديله، يرجى اختيار تعديل طلب من القائمة مرة أخرى."
)
SUMMARY_TITLES = {"en": "Full order summary", "ar": "ملخص الطلب الكامل"}
LABELS = {
    "en": {
        "shown": "Here is the order for {name} as it is now:",
        "ask": "What would you like to change?",
        "changes": "Changes to the order for {name}:",
        "was": "was",
        "customer_name": "Customer",
        "customer_phone": "Phone",
        "original_address": "Address",
        "order_price": "Price",
        "parcel_count": "Parcels",
        "parcel_description": "Parcel description",
        "none": "none",
    },
    "ar": {
        "shown": "هذا طلب {name} كما هو الآن:",
        "ask": "ما الذي تريد تعديله؟",
        "changes": "التعديلات على طلب {name}:",
        "was": "كان",
        "customer_name": "الزبون",
        "customer_phone": "الهاتف",
        "original_address": "العنوان",
        "order_price": "السعر",
        "parcel_count": "عدد الطرود",
        "parcel_description": "وصف الطرد",
        "none": "لا يوجد",
    },
}
SHOWN = ("customer_name", "customer_phone", "original_address", "order_price", "parcel_count")


def _line(order: dict) -> str:
    line = f"{order['name']} · {order['address']} · {order['price']}"
    return f"{line} · {BEING_SENT}" if order.get("sending") else line


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _values(details: dict) -> dict:
    """The six details in one shape, from the company's order or the chat's saved details."""
    price = details.get("order_price")
    return {
        "customer_name": details.get("customer_name"),
        "customer_phone": details.get("customer_phone"),
        "original_address": details.get("original_address") or details.get("address"),
        "order_price": Decimal(str(price)) if price is not None else None,
        "currency": details.get("currency"),
        "parcel_count": int(details.get("parcel_count") or 1),
        "parcel_description": details.get("parcel_description"),
    }


def _show(values: dict, field: str, labels: dict) -> str:
    if field == "order_price":
        return " ".join(p for p in (format(values["order_price"], "f"), values["currency"]) if p)
    value = values[field]
    return labels["none"] if value is None else str(value)


def _differences(before: dict, after: dict) -> tuple[str, ...]:
    """The fields that changed, price and currency together."""
    fields = []
    for field in ("customer_name", "customer_phone", "original_address"):
        if before[field] != after[field]:
            fields.append(field)
    if (before["order_price"], before["currency"]) != (after["order_price"], after["currency"]):
        fields.append("order_price")
    for field in ("parcel_count", "parcel_description"):
        if before[field] != after[field]:
            fields.append(field)
    return tuple(fields)


def change_lines(before: dict, after: dict, language: str) -> str | None:
    """AM12: "Changes to the order for Ahmad:" with one "(was: …)" line per change."""
    labels = LABELS["ar" if language == "ar" else "en"]
    changed = _differences(before, after)
    if not changed:
        return None
    lines = [labels["changes"].format(name=before["customer_name"])]
    for field in changed:
        lines.append(
            f"{labels[field]}: {_show(after, field, labels)} "
            f"({labels['was']}: {_show(before, field, labels)})"
        )
    return "\n".join(lines)


def current_order_text(values: dict, language: str | None = None) -> str:
    """The first WASEL message of a change chat: the order as the company holds it now, in
    the person's language once known, in English and Arabic until then (CR8)."""
    parts = []
    for shown_in in (language,) if language in ("en", "ar") else ("en", "ar"):
        labels = LABELS[shown_in]
        lines = [labels["shown"].format(name=values["customer_name"])]
        lines += [f"{labels[f]}: {_show(values, f, labels)}" for f in SHOWN]
        if values["parcel_description"]:
            lines.append(f"{labels['parcel_description']}: {values['parcel_description']}")
        parts.append("\n".join(lines) + "\n\n" + labels["ask"])
    return "\n\n".join(parts)


def _order_change(before: dict, after: dict) -> OrderChange | None:
    """The confirmed differences as one company change; None when nothing differs."""
    values = {}
    for field in _differences(before, after):
        if field == "order_price":
            values["order_price"] = after["order_price"]
            values["currency"] = after["currency"]
        elif field == "original_address":
            values["address"] = after["original_address"]
        else:
            values[field] = after[field]
    values = {k: v for k, v in values.items() if v is not None}
    return OrderChange(**values) if values else None


def _merchant_words(session) -> str:
    """Her exact messages in the change chat, for the team."""
    return "\n".join(m["text"] for m in session.transcript if m["role"] == "merchant")


class _HeldHistory:
    """The confirmation record the order chat requires before its handoff. Nothing is sent
    in step 3, so it is kept only for this turn."""

    def __init__(self, holder: dict):
        self.holder = holder

    def save(self, record) -> None:
        self.holder["history"] = record


class ChangeHost(OrderHost):
    """The order chat's host for changing a sent order: the chat starts from the current
    order, edits only the six details and reads its own added instructions."""

    prompt = CHANGE_PROMPT
    review_prompt = CHANGE_REVIEW_PROMPT

    def __init__(self, account, person, *, current: dict, holder: dict, **kwargs):
        super().__init__(account, person, enqueue=None, **kwargs)
        self.current, self.holder = current, holder

    def new_session(self):
        session = Intake(
            self.account,
            defer_geography=True,
            require_parcel_service=False,
            editable_fields=CHANGE_FIELDS,
            allow_cancel_order=True,
            replace_address=True,
            clock=self.clock,
        )
        values = _values(self.current)
        shown = current_order_text(values)
        session.transcript.append(
            {"id": "c0", "role": "agent", "text": shown, "source": "company_order"}
        )
        for field in CHANGE_FIELDS:
            value = values[field]
            if value is None:
                continue
            session.details[field] = session.normalize(field, value)
            excerpt = _show(values, field, LABELS["en"]) if field != "currency" else value
            session.evidence[field] = [{"message_id": "c0", "excerpt": str(excerpt)}]
        self.sessions[session.id] = session
        self.holder["session"] = session
        return session

    def conversation(self, session):
        if not hasattr(session, "flow"):
            flow = super().conversation(session)
            flow.history_store = _HeldHistory(self.holder)
            flow.confirmed_handler = self._confirmed
        return session.flow

    def _confirmed(self, key, language):
        review = self.holder["session"].flow.review()
        self.holder["confirmed"] = {"order": review.request.order, "language": language}


class _InnerMemory:
    """The order chat's saved state lives inside the change task's own state."""

    def __init__(self, memory: SQLiteTopicMemory, task: "ChangeTask", topic: Topic, saved: dict):
        self._memory, self._task, self._topic, self._saved = memory, task, topic, saved

    def __getattr__(self, name):
        return getattr(self._memory, name)

    def order_state(self, topic_id):
        return self._saved.get("chat")

    def save_order_state(self, topic_id, payload):
        self._saved["chat"] = payload
        self._task._save(self._topic, self._saved)

    def await_result(self, draft_id, topic_id):
        pass  # the order chat's own link; the change task links the change itself


class ChangeTask:
    def __init__(
        self,
        company,
        account_for,
        memory: SQLiteTopicMemory,
        host_for=None,
        jobs=None,
        staff=None,
        sending=None,
        order_number=None,
        clock=lambda: datetime.now(UTC),
    ):
        """`company` offers `list_open_orders` (CompanyOrderChangePort) or the task is
        unavailable. `account_for(person)` is async and returns the current account or None.
        `host_for(account, person, current=, holder=)` builds the change chat's `ChangeHost`;
        without it a New Order pick says changing is not available. `jobs` (ChangeJobs) sends
        a confirmed change in the background (step 4). `staff(**)` records a request for the
        team (step 5's list), or None. `sending(account, person)` lists her confirmed new orders
        still being sent, newest first, as dicts with reference, name, address and price
        (AM18); without it they are not listed. Async `order_number(account, reference)` gives
        the company number of a created order from WASEL's case file, or None."""
        self.company, self.account_for, self.memory = company, account_for, memory
        self.clock = clock
        self.host_for, self.jobs, self.staff = host_for, jobs, staff
        self.sending, self.order_number = sending, order_number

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

    async def _being_sent(self, account, person, listed=()) -> list[dict]:
        """Her orders being sent, leaving out any whose company number is already saved and
        in the company's list (created a moment ago, result not yet reported)."""
        if self.sending is None:
            return []
        found = []
        for order in self.sending(account, person):
            if listed and self.order_number is not None:
                if await self.order_number(account, order["reference"]) in listed:
                    continue
            found.append(order | {"sending": True})
        return found

    async def _listing(self, account, person) -> list[dict] | None:
        """Orders being sent first (newest first), then the company's changeable orders."""
        orders = await self._open_orders(account)
        if orders is None:
            return None
        sent = [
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
            for order in orders
        ]
        numbers = {order["number"] for order in sent}
        return (await self._being_sent(account, person, numbers) + sent)[:MAX_LISTED]

    def _ask(self, saved: dict, first: str) -> TaskReply:
        orders = saved["orders"]
        lines = "\n".join(f"{n}. {_line(order)}" for n, order in enumerate(orders, 1))
        choices = tuple(
            MessageChoice(
                choice_id=f"{SAY}{n}",
                title=_cut(f"{n}. {order['name']}", 24),
                description=_cut(
                    " · ".join(
                        [order["address"], order["price"]]
                        + ([BEING_SENT] if order.get("sending") else [])
                    ),
                    72,
                ),
            )
            for n, order in enumerate(orders, 1)
        )
        return TaskReply(texts=(f"{first}\n\n{lines}",), choices=choices)

    def _save(self, topic: Topic, saved: dict) -> None:
        self.memory.save_order_state(topic.topic_id, json.dumps(saved))

    async def _load(self, topic: Topic):
        payload = self.memory.order_state(topic.topic_id)
        if payload is None:
            return None, None
        saved = json.loads(payload)
        account = await self._account(topic)
        # A changed account must never see or change another merchant's orders.
        if (saved["merchant_id"], saved["actor_id"]) != (account.merchant_id, account.actor_id):
            raise ValueError("Order change state does not belong to the current account.")
        return saved, account

    async def start(self, topic: Topic) -> TaskReply:
        if not hasattr(self.company, "list_open_orders"):
            return TaskReply(texts=(UNAVAILABLE,), finished=True)
        account = await self._account(topic)
        orders = await self._listing(account, topic.person)
        if orders is None:
            return TaskReply(texts=(READ_FAILED,), finished=True)
        if not orders:
            return TaskReply(texts=(NO_ORDERS,), finished=True)
        saved = {
            "merchant_id": account.merchant_id,
            "actor_id": account.actor_id,
            "orders": orders,
            # Her words before picking; the change chat reads them as its first message.
            "words": [],
        }
        self._save(topic, saved)
        return self._ask(saved, CHOOSE)

    async def receive(self, topic: Topic, text: str) -> TaskReply:
        return await self._receive(topic, (text,), None)

    async def receive_many(self, topic: Topic, messages) -> TaskReply:
        """MB1: a burst. While choosing, a number picks and the words around it are kept;
        in the change chat each message stays its own source message."""
        return await self._receive(topic, tuple(m.text for m in messages), messages)

    async def _receive(self, topic: Topic, texts, messages) -> TaskReply:
        saved, account = await self._load(topic)
        if saved is None:
            return TaskReply(texts=(CHOOSE_AGAIN,), finished=True)
        if "kept" in saved:
            # AM18: kept without a model call until the company has the order.
            words = [text for text in texts if text.strip()]
            saved["kept"]["words"] = (saved["kept"]["words"] + words)[-MAX_KEPT_CHANGE:]
            self._save(topic, saved)
            # A result that came in without starting the change (a restart or a failure
            # right after it, or a result marked as told) is handled now.
            found = self.memory.awaited(saved["kept"]["reference"])
            state = found[1] if found is not None else None
            if state in ("created", "not_created"):
                return await self._after_kept(topic, saved, account, state)
            return TaskReply(texts=(KEPT_MORE,) if words else ())
        if "picked" in saved:
            inner = self._inner(topic, saved, account)
            holder = inner.holder
            if messages is not None:
                reply = await inner.receive_many(topic, messages)
            else:
                reply = await inner.receive(topic, texts[-1])
            return self._after_chat(topic, saved, account, holder, reply)
        choice = None
        words = []
        for text in texts:
            value = text.strip()
            try:
                number = int(value)
            except ValueError:
                number = 0
            if 1 <= number <= len(saved["orders"]):
                choice, words = number, []
            elif value and not value.isdigit():
                words.append(text)
        if choice is None:
            if words:
                saved["words"] = (saved["words"] + words)[-MAX_KEPT_WORDS:]
                self._save(topic, saved)
            return self._ask(saved, PICK_FIRST)
        saved["words"] = (saved["words"] + words)[-MAX_KEPT_WORDS:]
        return await self._pick(topic, saved, account, saved["orders"][choice - 1])

    async def _pick(self, topic: Topic, saved: dict, account, chosen: dict) -> TaskReply:
        if chosen.get("sending"):
            return await self._keep(topic, saved, account, chosen)
        # AM1: read the status again when she picks; the list may be minutes old.
        orders = await self._open_orders(account)
        if orders is None:
            return TaskReply(texts=(READ_FAILED,), finished=True)
        current = next((o for o in orders if o.company_order_number == chosen["number"]), None)
        if current is None:
            return TaskReply(texts=(GONE,), finished=True)
        if current.original_status != CHANGEABLE_STATUS:
            # AM1, AM8: her words typed before the pick go to the team's Change requests.
            status = current.original_status
            text = NOT_CHANGEABLE.format(name=chosen["name"], status=status)
            if self.staff is not None and saved["words"]:
                self.staff(
                    order_number=chosen["number"],
                    status=status,
                    merchant_words="\n".join(saved["words"]),
                    merchant_id=account.merchant_id,
                    requested_at=self.clock(),
                )
                text = NOT_CHANGEABLE_PASSED.format(name=chosen["name"], status=status)
            return TaskReply(texts=(text,), finished=True)
        if self.host_for is None:
            return TaskReply(texts=(UNAVAILABLE,), finished=True)
        saved["picked"] = {
            "number": current.company_order_number,
            "details": current.details.model_dump(mode="json"),
        }
        words, saved["words"] = saved["words"], []
        inner = self._inner(topic, saved, account)
        await inner.start(topic)  # saves the chat's first state; its prompt is not shown
        shown = current_order_text(
            _values(saved["picked"]["details"]), self.memory.language(topic.person)
        )
        if not words:
            return TaskReply(texts=(shown,))
        reply = await inner.receive_texts(topic, words)
        after = self._after_chat(topic, saved, account, inner.holder, reply)
        return after.model_copy(update={"texts": (shown, *after.texts)})

    async def _keep(self, topic: Topic, saved: dict, account, chosen: dict) -> TaskReply:
        """AM17, AM18: the order has no company number yet, so her change is kept."""
        still = {o["reference"] for o in await self._being_sent(account, topic.person)}
        if chosen["reference"] not in still:
            # Its result came in after the list was shown: list again with its new state.
            orders = await self._listing(account, topic.person)
            if orders is None:
                return TaskReply(texts=(READ_FAILED,), finished=True)
            if not orders:
                return TaskReply(texts=(GONE,), finished=True)
            saved["orders"] = orders
            self._save(topic, saved)
            return self._ask(saved, JUST_SENT)
        words, saved["words"] = saved["words"], []
        saved["kept"] = {"reference": chosen["reference"], "name": chosen["name"], "words": words}
        self._save(topic, saved)
        text = KEPT if words else KEPT_ASK
        return TaskReply(texts=(text.format(name=chosen["name"]),))

    def closing_notice(self, topic: Topic) -> tuple[str, str] | None:
        """AM20: the front door's idle close (AM10, 24 hours) of a kept change says the order
        is still being checked; any other change keeps the usual notice."""
        payload = self.memory.order_state(topic.topic_id)
        kept = json.loads(payload).get("kept") if payload else None
        if kept is None:
            return None
        # The front door fills the notice once more; braces in a name must stay text.
        name = kept["name"].replace("{", "{{").replace("}", "}}")
        return tuple(text.format(name=name) for text in KEPT_CLOSED)

    async def result_arrived(self, topic: Topic, reference: str, state: str) -> TaskReply | None:
        """AM18, AM19: the front door reports a confirmed order's result. Only a change kept
        for that order acts on it, once: the kept change is removed before anything else."""
        saved, account = await self._load(topic)
        if saved is None or saved.get("kept", {}).get("reference") != reference:
            return None
        if state not in ("created", "not_created"):
            return None  # unknown: it stays kept (AM20)
        return await self._after_kept(topic, saved, account, state)

    async def _after_kept(self, topic: Topic, saved: dict, account, state: str) -> TaskReply:
        kept = saved["kept"]
        name = kept["name"]
        if state == "not_created":
            return TaskReply(texts=(NOT_CREATED.format(name=name),), finished=True)
        number = None
        if self.order_number is not None:
            number = await self.order_number(account, kept["reference"])
        if number is None:
            return TaskReply(texts=(NO_NUMBER.format(name=name),), finished=True)
        # The normal pick: the status is read again, and her kept words are its first message.
        # The kept change is removed only once the change chat has answered, so a failure
        # here (a model call, say) keeps her words for her next message.
        saved["words"] = list(kept["words"])
        reply = await self._pick(topic, saved, account, {"number": number, "name": name})
        saved.pop("kept", None)
        self._save(topic, saved)
        return reply

    def _inner(self, topic: Topic, saved: dict, account) -> OrderTask:
        holder: dict = {}
        current = saved["picked"]["details"]

        def host(_topic):
            return self.host_for(account, topic.person, current=current, holder=holder)

        inner = OrderTask(host, _InnerMemory(self.memory, self, topic, saved))
        inner.holder = holder
        return inner

    def _after_chat(self, topic, saved, account, holder: dict, reply: TaskReply) -> TaskReply:
        before = _values(saved["picked"]["details"])
        session = holder.get("session")
        if "confirmed" in holder:
            return self._confirmed(topic, saved, account, holder, reply)
        if session is not None and session.cancelled:
            if not session.cancel_order:
                return TaskReply(texts=(NOTHING_CHANGED,), finished=True, language=reply.language)
            text = CANCEL_TO_STAFF
            if self.staff is not None:  # AM4, AM11: the team handles a whole cancellation
                self.staff(
                    order_number=saved["picked"]["number"],
                    status=CHANGEABLE_STATUS,
                    merchant_words=_merchant_words(session),
                    merchant_id=account.merchant_id,
                    requested_at=self.clock(),
                )
                text = CANCEL_PASSED
            return TaskReply(texts=(text,), finished=True, language=reply.language)
        texts = []
        for text in reply.texts:
            language = next((k for k, v in SUMMARY_TITLES.items() if v in text), None)
            if language is not None and session is not None:
                lines = change_lines(before, _values(session.details), language)
                if lines:
                    texts.append(lines)
            texts.append(text)
        return reply.model_copy(update={"texts": tuple(texts)})

    def _confirmed(self, topic, saved, account, holder, reply) -> TaskReply:
        """Step 4: queue the confirmed change; the worker sends it and reports the result."""
        confirmed = holder["confirmed"]
        before = _values(saved["picked"]["details"])
        after = _values(confirmed["order"].model_dump(mode="json"))
        change = _order_change(before, after)
        language = confirmed["language"]
        if change is None:
            return TaskReply(texts=(NOTHING_CHANGED,), finished=True, language=reply.language)
        if self.jobs is None:
            lines = change_lines(before, after, language)
            return TaskReply(
                texts=(NOT_SENT_YET + "\n\n" + lines,), finished=True, language=reply.language
            )
        request = CompanyOrderChangeRequest(
            company_order_number=saved["picked"]["number"],
            account_context=account,
            change=change,
            change_reference=uuid4(),
            confirmed_by=account.actor_id,
            confirmed_at=self.clock(),
        )
        # Linked before it is queued, so the result always finds this topic (as OL1).
        self.memory.await_result(str(request.change_reference), topic.topic_id)
        self.jobs.enqueue(
            topic_id=topic.topic_id,
            request=request,
            before=saved["picked"]["details"],
            words=_merchant_words(holder["session"]),
            language=language,
        )
        # NC8: no "saved" acknowledgment; the merchant hears once, with the company's answer.
        return TaskReply(finished=True, language=reply.language)

    async def save_draft(self, topic: Topic) -> str:
        return "{}"  # the front door closes an unfinished change instead (AM10)

    async def resume(self, topic: Topic, draft: str | None) -> TaskReply:
        return TaskReply(texts=(CHOOSE_AGAIN,), finished=True)
