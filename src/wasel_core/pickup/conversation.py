"""Merchant pickup conversation: the model proposes an action, deterministic rules decide.

Owner decisions (2026-11-01): the company menu selects pickup (P7). WASEL shows what
company records hold and notifies the branch only after the merchant confirms (P8).
Merchant notes are passed on as said and labelled (P9; a different location is a
working assumption, P10). Cancelling or silence sends nothing, with no timeout (P11).
Replies follow the merchant's language; the branch notice stays English (P12).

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

from wasel_core.conversation.topics import NewerMessage
from wasel_core.domain.accounts import AccountContext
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
    language: Language
    reply: str = Field(max_length=800)


ConversationStatus = Literal["awaiting_confirmation", "confirmed", "cancelled", "closed"]


class PickupReply(Record):
    text: str
    status: ConversationStatus
    request: PickupRequest | None = None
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
    if turn.action == "add_notes" and not turn.notes:
        return "add_notes needs at least one note"
    for note in turn.notes:
        if not _contains(text, note.excerpt):
            return f"note excerpt not found in the latest message: {note.excerpt!r}"
    if turn.action in ("add_notes", "unclear", "off_topic") and not turn.reply.strip():
        return "reply must not be empty"
    return None


# Fixed replies. Bilingual (English, then Arabic) before the merchant's language is known.
TEMPLATES = {
    "sent": {
        "english": "Done. Your pickup request was sent to the pickup team (reference {ref}).",
        "arabic": "تم. أُرسل طلب الاستلام إلى فريق الاستلام (المرجع {ref}).",
        "arabizi": "Tamam, talab el pickup nba3at la fari2 el pickup (reference {ref}).",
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


def fixed_reply(key: str, language: str | None, **values) -> str:
    texts = TEMPLATES[key]
    if language in texts:
        return texts[language].format(**values)
    if language is None:
        return "\n\n".join(texts[lang].format(**values) for lang in ("english", "arabic"))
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
        "please contact customer service.\n\n"
        f"لا يمكن إرسال طلب الاستلام الآن: {arabic}. لم يُرسل شيء؛ يرجى التواصل مع خدمة العملاء."
    )


def summary(draft: PickupDraft, *, simulated: bool) -> str:
    """Bilingual summary of company records; the merchant's language is not known yet."""
    numbers = ", ".join(order.company_order_number for order in draft.orders)
    count, address = len(draft.orders), draft.profile.pickup_address
    name = draft.context.merchant_name
    lines = ["SIMULATED - no real pickup"] if simulated else []
    lines += [
        f"Pickup request for {name}. Company records show {count} order(s) awaiting "
        f"pickup: {numbers}. Pickup address: {address}.",
        "Reply yes to send this to the pickup team, tell me anything to add (extra "
        "packages, ready time, a different location), or say cancel.",
        "",
        f"طلب استلام لـ {name}. تُظهر سجلات الشركة {count} طلب/طلبات بانتظار الاستلام: "
        f"{numbers}. عنوان الاستلام: {address}.",
        "أجب بنعم لإرسال الطلب إلى فريق الاستلام، أو أخبرني بأي إضافة (طرود إضافية، "
        "وقت الجهوزية، موقع مختلف)، أو اكتب إلغاء.",
    ]
    return "\n".join(lines)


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
        return PickupReply(text=text, status=self.status)

    def save(self) -> dict:
        """The open conversation as JSON-ready data, so a restart can continue it (SV3)."""
        return {
            "format": "wasel-pickup-conversation-v1",
            "draft": self.draft.model_dump(mode="json") if self.draft else None,
            "status": self.status,
            "transcript": list(self.transcript),
            "notes": [note.model_dump(mode="json") for note in self.notes],
            "language": self.language,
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

    def _close(self, text, request) -> PickupReply:
        self.status = "closed"
        return PickupReply(text=text, status=self.status, request=request)

    def _say(self, text: str, action: str | None, request=None) -> PickupReply:
        self.transcript.append({"n": len(self.transcript) + 1, "from": "wasel", "text": text})
        return PickupReply(text=text, status=self.status, request=request, action=action)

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
        if turn.action != "confirm":
            return self._say(turn.reply.strip(), turn.action)
        request = await self.coordinator.send(
            self.draft, confirmation=self.transcript[-1]["text"], notes=self.notes
        )
        self.status = "confirmed"
        key = {
            PickupRequestState.SENT: "sent",
            PickupRequestState.FAILED: "failed",
        }.get(request.state, "unknown")
        reply = fixed_reply(key, self.language, ref=request.pickup_reference)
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
