"""Merchant pickup conversation: the model proposes an action, deterministic rules decide.

Owner decisions (2026-11-01): the company menu selects pickup (P7). WASEL shows what
company records hold and notifies the branch only after the merchant confirms (P8).
Merchant notes are passed on as said and labelled (P9; a different location is a
working assumption, P10). Cancelling or silence sends nothing, with no timeout (P11).
Replies follow the merchant's language; the branch notice stays English (P12).
TM4–TM5 (owner, 2026-11-18): a request is sent only once the merchant has said when the
orders will be ready and which vehicle to send (car or motorcycle, two buttons); the merchant
is then told it was sent, with both. Code, not the model, holds a confirmation back while
either is missing.

Code, not the model, accepts a confirmation: it must come from the merchant's latest
message, cite it, and quote the deciding words. Notes must be exact excerpts of that
message. Confirm and cancel replies, and every failure reply, are fixed templates;
a merchant message written only in Arabic letters gets them in Arabic. The model's
reply language is a preference, never a reason to reject a correct proposal (owner,
2026-11-01).
An unconfirmed conversation lives only in this object (known gap: lost on restart).
"""

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, ValidationError

from wasel_core.conversation.topics import SAY, NewerMessage
from wasel_core.domain.accounts import AccountContext
from wasel_core.domain.messaging import MessageChoice
from wasel_core.domain.pickup import (
    MerchantNote,
    PickupHoldReason,
    PickupNoteKind,
    PickupRequest,
    PickupRequestState,
)
from wasel_core.domain.records import Record
from wasel_core.geography.execution import (
    DependencyFailure,
    EvaluationContext,
    GeographicLimits,
    UsageAllowance,
)
from wasel_core.geography.tool_loop import GeographicReasoningModel
from wasel_core.pickup.coordinator import PickupCoordinator, PickupDraft

INSTRUCTIONS = Path(__file__).with_name("conversation_instructions.md").read_text(encoding="utf-8")
PROMPT_VERSION = "pickup-conversation:" + hashlib.sha256(INSTRUCTIONS.encode()).hexdigest()[:12]
MAX_MERCHANT_TEXT = 2000

Language = Literal["english", "arabic", "arabizi", "other"]


class ProposedNote(Record):
    kind: PickupNoteKind
    excerpt: str = Field(max_length=300)


class PickupTurn(Record):
    """The model's proposal for the merchant's latest message."""

    action: Literal["confirm", "cancel", "add_notes", "unclear", "off_topic"]
    cited_message: int
    evidence: str | None = Field(default=None, max_length=300)
    notes: tuple[ProposedNote, ...] = ()
    # TM4: what the latest message says about when the orders are ready (exact words) and
    # which vehicle to send, with the exact words that say so.
    ready_time: str | None = Field(default=None, max_length=300)
    vehicle: Literal["car", "motorcycle"] | None = None
    vehicle_evidence: str | None = Field(default=None, max_length=300)
    language: Language
    reply: str = Field(max_length=800)


ConversationStatus = Literal["awaiting_confirmation", "confirmed", "cancelled", "closed"]


class PickupReply(Record):
    text: str
    status: ConversationStatus
    request: PickupRequest | None = None
    choices: tuple[MessageChoice, ...] = ()
    # The accepted action, or None for a fixed reply that involved no proposal.
    action: str | None = None


ARABIC_LETTER = re.compile(r"[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff]")


LATIN_LETTER = re.compile(r"[A-Za-z]")


def template_language(text: str, label: str) -> str:
    """Language for fixed replies: Arabic for a message in Arabic letters only."""
    if ARABIC_LETTER.search(text) and not LATIN_LETTER.search(text):
        return "arabic"
    return label


def _contains(text: str, excerpt: str | None) -> bool:
    excerpt = (excerpt or "").strip()
    return bool(excerpt) and excerpt.casefold() in text.casefold()


def turn_problem(turn: PickupTurn, latest: int, text: str) -> str | None:
    """Why a proposal cannot be applied to the latest merchant message, if at all."""
    if turn.cited_message != latest:
        return f"cite the merchant's latest message, number {latest}"
    if turn.action in ("confirm", "cancel") and not _contains(text, turn.evidence):
        return "evidence must be exact words from the merchant's latest message"
    if turn.action in ("cancel", "unclear", "off_topic") and turn.notes:
        return f"{turn.action} carries no notes"
    if turn.action == "add_notes" and not (turn.notes or turn.ready_time or turn.vehicle):
        return "add_notes needs a note, a ready time or a vehicle"
    for note in turn.notes:
        if note.kind in (PickupNoteKind.READY_TIME, PickupNoteKind.VEHICLE):
            return "put the ready time and the vehicle in ready_time and vehicle, not in notes"
        if not _contains(text, note.excerpt):
            return f"note excerpt not found in the latest message: {note.excerpt!r}"
    if turn.ready_time is not None and not _contains(text, turn.ready_time):
        return "ready_time must be exact words from the merchant's latest message"
    if turn.vehicle is not None and not _contains(text, turn.vehicle_evidence):
        return "vehicle_evidence must be exact words from the merchant's latest message"
    if turn.action in ("add_notes", "unclear", "off_topic") and not turn.reply.strip():
        return "reply must not be empty"
    return None


# Fixed replies. Bilingual (English, then Arabic) before the merchant's language is known.
TEMPLATES = {
    "sent": {
        "english": (
            "Done, I sent your pickup request to the pickup team.\n"
            "Ready: {ready} · Vehicle: {vehicle}\nReference: {ref}"
        ),
        "arabic": (
            "تم، أُرسل طلب الاستلام إلى فريق الاستلام.\n"
            "الجهوزية: {ready} · المركبة: {vehicle}\nالمرجع: {ref}"
        ),
        "arabizi": (
            "Tamam, talab el pickup nba3at la fari2 el pickup (reference {ref}).\n"
            "Jehez: {ready}. Vehicle: {vehicle}."
        ),
    },
    "send_now": {
        "english": (
            "Noted. Ready: {ready}. Vehicle: {vehicle}. Shall I send the pickup request now?"
        ),
        "arabic": "تم. الجهوزية: {ready}. المركبة: {vehicle}. هل أرسل طلب الاستلام الآن؟",
        "arabizi": "Tamam. Jehez: {ready}. Vehicle: {vehicle}. Neb3at talab el pickup halla2?",
    },
    "need_details": {
        "english": "Before I send it: {missing}",
        "arabic": "قبل الإرسال: {missing}",
        "arabizi": "Abel ma neb3at: {missing}",
    },
    "failed": {
        "english": (
            "Your pickup request could not be sent to the pickup team (reference {ref}). "
            "It will not be retried automatically; please contact customer service."
        ),
        "arabic": (
            "تعذّر إرسال طلب الاستلام إلى فريق الاستلام (المرجع {ref}). "
            "لن تُعاد المحاولة تلقائيًا؛ يرجى التواصل مع خدمة العملاء."
        ),
        "arabizi": (
            "Ma zabat neb3at talab el pickup la fari2 el pickup (reference {ref}). "
            "Ma rah n3id el mo7awale automatic; please ehke ma3 customer service."
        ),
    },
    "unknown": {
        "english": (
            "We could not confirm that your pickup request reached the pickup team "
            "(reference {ref}). It will not be sent again automatically; please contact "
            "customer service before requesting again."
        ),
        "arabic": (
            "لم نتمكن من التأكد من وصول طلب الاستلام إلى فريق الاستلام (المرجع {ref}). "
            "لن يُرسل مجددًا تلقائيًا؛ يرجى التواصل مع خدمة العملاء قبل طلبه مرة أخرى."
        ),
        "arabizi": (
            "Ma 2deerna nt2akkad eza talab el pickup wosel la fari2 el pickup "
            "(reference {ref}). Ma rah yenba3at marra tenye automatic; please ehke ma3 "
            "customer service abel ma totlob marra tenye."
        ),
    },
    "cancelled": {
        "english": "Cancelled. Nothing was sent to the pickup team.",
        "arabic": "تم الإلغاء. لم يُرسل شيء إلى فريق الاستلام.",
        "arabizi": "Tamam, l8ayna. Ma ba3atna shi la fari2 el pickup.",
    },
    "closed": {
        "english": (
            "This pickup request is finished. To request a pickup again, choose "
            "Request pickup from the menu."
        ),
        "arabic": "انتهى طلب الاستلام هذا. لطلب استلام جديد، اختر طلب استلام من القائمة.",
        "arabizi": "Hayda el talab khalas. La totlob pickup jdid, na22e Request pickup mn el menu.",
    },
    "unavailable": {
        "english": (
            "Sorry, I could not process your message right now. Nothing was sent. "
            "Please reply again: yes to send the pickup request, or cancel."
        ),
        "arabic": (
            "عذرًا، تعذّرت معالجة رسالتك الآن. لم يُرسل شيء. "
            "يرجى الرد مجددًا: نعم لإرسال طلب الاستلام، أو إلغاء."
        ),
        "arabizi": (
            "Sorry, ma 2derna nefham el message halla2. Ma ba3atna shi. "
            "Rodd marra tenye: eh la neb3at talab el pickup, aw cancel."
        ),
    },
}


VEHICLE_NAMES = {
    "car": {"english": "car", "arabic": "سيارة", "arabizi": "car"},
    "motorcycle": {"english": "motorcycle", "arabic": "دراجة نارية", "arabizi": "motor"},
}
ASK = {
    "ready_time": {
        "english": "When will the orders be ready?",
        "arabic": "متى ستكون الطلبات جاهزة؟",
        "arabizi": "Aymta el talabet jehzin?",
    },
    "vehicle": {
        "english": "Should we send a car or a motorcycle?",
        "arabic": "هل نرسل سيارة أم دراجة نارية؟",
        "arabizi": "Neb3at car aw motor?",
    },
}
# TM4: two buttons; a tap reaches the conversation as the word before the slash.
VEHICLE_CHOICES = (
    MessageChoice(choice_id=SAY + "Car", title="Car / سيارة"),
    MessageChoice(choice_id=SAY + "Motorcycle", title="Motorcycle / موتو"),
)


def _only_details(turn: PickupTurn) -> bool:
    """True when a confirmation's evidence is just the ready time or vehicle words."""
    evidence = (turn.evidence or "").strip().casefold()
    return any(
        evidence and evidence in (words or "").casefold()
        for words in (turn.vehicle_evidence, turn.ready_time)
    )


def _lang(language: str | None) -> str:
    """NC4: Arabizi is understood, but the reply is in Arabic."""
    if language == "arabizi":
        return "arabic"
    return language if language in ("english", "arabic") else "english"


def fixed_reply(key: str, language: str | None, **values) -> str:
    texts = TEMPLATES[key]
    if language == "arabizi":
        language = "arabic"  # NC4: replies are in English or Arabic only
    if language in texts:
        return texts[language].format(**values)
    if language is None:
        return SEPARATOR.join(texts[lang].format(**values) for lang in ("english", "arabic"))
    return texts["english"].format(**values)


HOLD_TEXT = {
    PickupHoldReason.PROFILE_UNAVAILABLE: (
        "your pickup address could not be read from company records",
        "تعذّرت قراءة عنوان الاستلام من سجلات الشركة",
    ),
    PickupHoldReason.ORDERS_UNAVAILABLE: (
        "your orders could not be read from company records",
        "تعذّرت قراءة طلباتك من سجلات الشركة",
    ),
    PickupHoldReason.NO_AWAITING_ORDERS: (
        "company records show no orders awaiting pickup",
        "لا تظهر سجلات الشركة أي طلبات بانتظار الاستلام",
    ),
    PickupHoldReason.NO_RECIPIENT: (
        "no pickup team is set up for your branch",
        "لا يوجد فريق استلام معتمد لفرعك",
    ),
}


def held_reply(request: PickupRequest) -> str:
    english, arabic = HOLD_TEXT[request.hold_reason]
    return (
        f"A pickup request cannot be sent now: {english}. Nothing was sent; "
        "please contact customer service."
        + SEPARATOR
        + f"لا يمكن إرسال طلب الاستلام الآن: {arabic}. لم يُرسل شيء؛ يرجى التواصل مع خدمة العملاء."
    )


SEPARATOR = "\n\n— — —\n\n"  # NC12: English and Arabic as two clean blocks


def summary(draft: PickupDraft, *, simulated: bool) -> str:
    """Bilingual summary of company records; the merchant's language is not known yet.
    NC10: structured, one order per line, then the questions (the topic label is added by
    the front door on the first message)."""
    count, address = len(draft.orders), draft.profile.pickup_address
    name = draft.context.merchant_name
    orders = "\n".join(f"• {order.company_order_number}" for order in draft.orders)
    waiting = "1 order is" if count == 1 else f"{count} orders are"
    english = (
        f"{name}, {waiting} waiting for pickup:\n{orders}\nPickup address: {address}\n\n"
        "When will they be ready, and should we send a car or a motorcycle?\n"
        "You can also add anything else (extra parcels, a different place), or say cancel."
    )
    arabic = (
        f"{name}، الطلبات بانتظار الاستلام ({count}):\n{orders}\nعنوان الاستلام: {address}\n\n"
        "متى ستكون الطلبات جاهزة، وهل نرسل سيارة أم دراجة نارية؟\n"
        "يمكنكم إضافة أي شيء آخر (طرود إضافية، مكان آخر)، أو كتابة «إلغاء»."
    )
    banner = "SIMULATED - no real pickup\n" if simulated else ""
    return banner + english + SEPARATOR + arabic


class PickupConversation:
    """One merchant's pickup conversation, from the menu choice to send or cancel."""

    def __init__(
        self,
        coordinator: PickupCoordinator,
        model: GeographicReasoningModel,
        *,
        limits: GeographicLimits | None = None,
        allowance: UsageAllowance | None = None,
        diagnostics: Callable[[dict], None] | None = None,
    ) -> None:
        self.coordinator = coordinator
        self.model = model
        self.limits = limits or GeographicLimits()
        self.allowance = allowance
        self.diagnostics = diagnostics
        self.draft: PickupDraft | None = None
        self.status: ConversationStatus = "closed"
        self.transcript: list[dict] = []
        self.notes: tuple[MerchantNote, ...] = ()
        self.language: str | None = None
        self.ready_time: str | None = None  # TM4, the merchant's words
        self.vehicle: str | None = None  # TM4, "car" or "motorcycle"
        # MB1 (B6): set by the host; true when the merchant wrote again after this text.
        self.newer_message: Callable[[], bool] | None = None

    async def start(self, context: AccountContext, pickup_reference: UUID) -> PickupReply:
        prepared = await self.coordinator.prepare(context, pickup_reference)
        if isinstance(prepared, PickupRequest):
            if prepared.state == PickupRequestState.HELD:
                return self._close(held_reply(prepared), prepared)
            return self._close(fixed_reply("closed", None), prepared)
        self.draft, self.status = prepared, "awaiting_confirmation"
        text = summary(prepared, simulated=self.coordinator.policy.simulated)
        self.transcript.append({"n": 1, "from": "wasel", "text": text})
        return PickupReply(text=text, status=self.status, choices=VEHICLE_CHOICES)

    def save(self) -> dict:
        """The open conversation as JSON-ready data, so a restart can continue it (SV3)."""
        return {
            "format": "wasel-pickup-conversation-v1",
            "draft": self.draft.model_dump(mode="json") if self.draft else None,
            "status": self.status,
            "transcript": list(self.transcript),
            "notes": [note.model_dump(mode="json") for note in self.notes],
            "language": self.language,
            "ready_time": self.ready_time,
            "vehicle": self.vehicle,
        }

    def load(self, saved: dict) -> None:
        """Resume from `save()` on a conversation built with the current coordinator."""
        if saved.get("format") != "wasel-pickup-conversation-v1":
            raise ValueError("Unknown saved pickup conversation format.")
        self.draft = PickupDraft.model_validate(saved["draft"]) if saved["draft"] else None
        self.status = saved["status"]
        self.transcript = [dict(entry) for entry in saved["transcript"]]
        self.notes = tuple(MerchantNote.model_validate(note) for note in saved["notes"])
        self.language = saved["language"]
        self.ready_time = saved.get("ready_time")
        self.vehicle = saved.get("vehicle")

    def _close(self, text, request) -> PickupReply:
        self.status = "closed"
        return PickupReply(text=text, status=self.status, request=request)

    def _say(self, text: str, action: str | None, request=None) -> PickupReply:
        self.transcript.append({"n": len(self.transcript) + 1, "from": "wasel", "text": text})
        waiting = self.status == "awaiting_confirmation" and self.vehicle is None
        choices = VEHICLE_CHOICES if waiting else ()
        return PickupReply(
            text=text, status=self.status, request=request, action=action, choices=choices
        )

    def _missing(self) -> list[str]:
        return [
            key
            for key, value in (("ready_time", self.ready_time), ("vehicle", self.vehicle))
            if value is None
        ]

    async def receive(self, text: str) -> PickupReply:
        """Apply one merchant message. Nothing is sent unless it confirms."""
        if self.status != "awaiting_confirmation":
            return PickupReply(text=fixed_reply("closed", self.language), status=self.status)
        text = text[:MAX_MERCHANT_TEXT]
        latest = len(self.transcript) + 1
        self.transcript.append({"n": latest, "from": "merchant", "text": text})
        context = EvaluationContext(self.limits, self.allowance)
        turn, outcome = None, "model_unavailable"
        try:
            async with asyncio.timeout(context.remaining()):
                turn = await self._propose(context, latest, text)
            outcome = "accepted" if turn else "rejected"
        except (DependencyFailure, TimeoutError) as error:
            code = error.code if isinstance(error, DependencyFailure) else "evaluation_timeout"
            context.record("failure", code=code)
        if turn is not None and turn.action == "confirm" and self.newer_message is not None:
            if self.newer_message():
                # Nothing is sent or kept; the host reads the messages together.
                self.transcript.pop()
                raise NewerMessage()
        reply = await self._apply(turn)
        self._report(context, latest, turn, outcome, reply)
        return reply

    async def _propose(self, context, latest, text) -> PickupTurn | None:
        records = {
            "orders_awaiting_pickup": [o.company_order_number for o in self.draft.orders],
            "pickup_address": self.draft.profile.pickup_address,
        }
        observation = {
            "company_records": records,
            "ready_time_so_far": self.ready_time,
            "vehicle_so_far": self.vehicle,
            "notes_so_far": [note.model_dump(mode="json") for note in self.notes],
            "conversation": self.transcript,
            "latest_merchant_message": latest,
        }
        messages = [
            {"role": "system", "content": INSTRUCTIONS},
            {"role": "user", "content": json.dumps(observation, ensure_ascii=False)},
        ]
        while True:
            context.start_model()
            raw = await self.model.complete(messages, context)
            try:
                turn = PickupTurn.model_validate_json(raw)
                problem = turn_problem(turn, latest, text)
            except (ValueError, ValidationError):
                turn, problem = None, "Return one JSON object matching the schema."
            if problem is None:
                return turn
            context.corrections += 1
            context.record("rejected_proposal", problem=problem)
            if context.corrections > context.limits.output_corrections:
                return None
            messages.append({"role": "assistant", "content": raw})
            messages.append({"role": "user", "content": json.dumps({"error": problem})})

    async def _apply(self, turn: PickupTurn | None) -> PickupReply:
        if turn is None:
            return self._say(fixed_reply("unavailable", self.language), None)
        self.language = template_language(self.transcript[-1]["text"], turn.language)
        known = {(note.kind, note.text) for note in self.notes}
        for note in turn.notes:
            if (note.kind, note.excerpt.strip()) not in known:
                known.add((note.kind, note.excerpt.strip()))
                self.notes += (MerchantNote(kind=note.kind, text=note.excerpt.strip()),)
        if turn.action == "cancel":
            self.status = "cancelled"
            return self._say(fixed_reply("cancelled", self.language), turn.action)
        if turn.ready_time is not None:
            self.ready_time = turn.ready_time.strip()
        if turn.vehicle is not None:
            self.vehicle = turn.vehicle
        if turn.action == "confirm" and _only_details(turn):
            # P8 with TM4: giving the time or the vehicle is not agreeing to send.
            if not self._missing():
                lang = _lang(self.language)
                vehicle = VEHICLE_NAMES[self.vehicle][lang]
                text = fixed_reply("send_now", lang, ready=self.ready_time, vehicle=vehicle)
                return self._say(text, "add_notes")
            return self._say(turn.reply.strip() or "?", "add_notes")
        if turn.action != "confirm":
            return self._say(turn.reply.strip(), turn.action)
        if self._missing():
            # TM4: never sent without the ready time and the vehicle.
            lang = _lang(self.language)
            missing = " ".join(ASK[key][lang] for key in self._missing())
            return self._say(fixed_reply("need_details", lang, missing=missing), "need_details")
        lang = _lang(self.language)
        details = (
            MerchantNote(kind=PickupNoteKind.READY_TIME, text=self.ready_time),
            MerchantNote(kind=PickupNoteKind.VEHICLE, text=self.vehicle),
        )
        request = await self.coordinator.send(
            self.draft, confirmation=self.transcript[-1]["text"], notes=details + self.notes
        )
        self.status = "confirmed"
        key = {
            PickupRequestState.SENT: "sent",
            PickupRequestState.FAILED: "failed",
        }.get(request.state, "unknown")
        reply = fixed_reply(
            key,
            self.language,
            ref=request.pickup_reference,
            ready=self.ready_time,
            vehicle=VEHICLE_NAMES[self.vehicle][lang],
        )
        return self._say(reply, turn.action, request)

    def _report(self, context, latest, turn, outcome, reply) -> None:
        if self.diagnostics is None:
            return
        report = {
            "operation": "pickup_conversation",
            "evaluation_reference": context.reference,
            "pickup_reference": str(self.draft.pickup_reference),
            "prompt_version": PROMPT_VERSION,
            "merchant_message": latest,
            "outcome": outcome,
            "action": turn.action if turn else None,
            "status": reply.status,
            "elapsed_seconds": time.monotonic() - context.started,
            "model_attempts": context.model_attempts,
            "model_retries": context.model_retries,
            "output_corrections": context.corrections,
            "events": context.events,
        }
        try:
            self.diagnostics(report)
        except OSError:
            # A diagnostic write failure must not change the conversation.
            pass
