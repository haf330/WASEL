"""Code-owned collection/update replies: acknowledge only actual stored changes."""

import re

LABELS = {
    "customer_name": ("customer name", "اسم الزبون"),
    "customer_phone": ("phone number", "رقم الهاتف"),
    "alternative_phone": ("alternative phone", "رقم الهاتف البديل"),
    "original_address": ("original address", "العنوان الأصلي"),
    "clarified_address": ("address details", "تفاصيل العنوان"),
    "map_link": ("map link", "رابط الموقع"),
    "order_price": ("order price", "سعر الطلب"),
    "currency": ("currency", "العملة"),
    "weight_kg": ("total weight (kg)", "الوزن الإجمالي (كغ)"),
    "parcel_service": ("parcel service", "نوع خدمة الطرد"),
    "parcel_count": ("parcel count", "عدد الطرود"),
    "parcel_description": ("parcel description", "وصف الطرد"),
    "fragile": ("fragile handling", "التعامل مع محتوى قابل للكسر"),
    "preferred_delivery_date": ("preferred delivery date", "تاريخ التسليم المفضل"),
    "preferred_time_window": ("preferred delivery time", "وقت التسليم المفضل"),
    "special_instructions": ("special instructions", "تعليمات خاصة"),
}


# OC1–OC3 (owner, 2026-11-23): what an order-chat reply may not say before a confirmation is
# recorded. These catch the wordings seen in the multilingual replays; they are a safety net
# behind the instructions, not a full reading of the reply.
CLAIMS = {
    "confirmation": re.compile(
        r"وصل(?:ني|تني|نا)\s+(?:ال)?تأكيد|(?<!لم ي)تم\s+(?:ال)?تأكيد|"
        r"\b(?:order|it)\s+(?:is|has\s+been)\s+(?:now\s+)?confirmed\b|"
        r"\b(?:got|received|have)\s+your\s+(?:confirmation|approval)\b|"
        r"\bthanks?\s+(?:you\s+)?for\s+(?:confirming|approving|your\s+confirmation)\b",
        re.IGNORECASE,
    ),
    "saved": re.compile(
        r"(?<!لم ي)تم\s+(?:ال)?(?:تسجيل|حفظ)|سجّ?ل(?:ت|نا)|حفظ(?:ت|نا)|محفوظ|"
        r"\b(?:saved|recorded|stored)\b",
        re.IGNORECASE,
    ),
    "summary": re.compile(
        r"(?:الملخص|ملخص\s+الطلب)\s+جاهز|جاهز\s+للمراجعة|"
        r"\bsummary\s+(?:is|'s)\s+ready\b|\bready\s+for\s+(?:your\s+)?review\b",
        re.IGNORECASE,
    ),
}
# A claim word right after one of these is a condition or a denial ("not saved until …").
NEGATION = re.compile(
    r"\b(?:not|nothing|never|until|once|after|when|will)\b|n't|\bلم\b|\bلن\b|\bما\b|\bمش\b|\bرح\b",
    re.IGNORECASE,
)


def _arabic_share(text):
    letters = [c for c in text if c.isalpha()]
    return sum("؀" <= c <= "ۿ" for c in letters) / len(letters) if letters else None


def merchant_language(texts):
    """OC4: "ar" when the merchant writes mostly Arabic script, else None (the reading decides
    between English and Arabic for English or Arabizi)."""
    share = _arabic_share(" ".join(texts))
    return "ar" if share is not None and share >= 0.5 else None


def reply_problem(text, *, language, summary_shown, values=()):
    """Why this free reply may not be sent before confirmation, or None.

    "confirmation", "saved" or "summary" (a summary is announced while none is shown), then
    "language" when the reply is not in the order's language. `values` (the order's own
    values, such as an Arabic customer name) do not count towards the language."""
    for reason, pattern in CLAIMS.items():
        if reason == "summary" and summary_shown:
            continue
        for match in pattern.finditer(text):
            if not NEGATION.search(text[max(0, match.start() - 25) : match.start()]):
                return reason
    rest = text
    for value in values:
        if isinstance(value, str) and value:
            rest = rest.replace(value, " ")
    share = _arabic_share(rest)
    if language and share is not None and (share >= 0.5) != (language == "ar"):
        return "language"
    return None


def safe_reply(state, *, language="en"):
    """A fixed reply that claims nothing, sent instead of a free reply that `reply_problem`
    refused. It asks for what is missing, points to a shown summary, or asks whether the
    merchant has finished."""
    ar = language == "ar"

    def label(field):
        if field == "original_address":
            return "عنوان التوصيل" if ar else "delivery address"
        return LABELS.get(field, ("additional details", "تفاصيل إضافية"))[int(ar)]

    missing = [f for f in state.get("missing", ()) if f in LABELS]
    review = state.get("review") or {}
    outstanding = (state.get("semantic_review") or {}).get("outstanding_fields", ())
    if missing:
        return (
            ("ابعتلي " if ar else "Please send the ")
            + (" و" if ar else " and ").join(label(f) for f in missing[:2])
            + "."
        )
    if review.get("summary") and review.get("status") == "awaiting_approval":
        return (
            "راجع ملخص الطلب الكامل فوق. التفاصيل صحيحة؟"
            if ar
            else "Please review the full summary above. Is it correct?"
        )
    if outstanding:
        fields = ", ".join(label(f) for f in outstanding if f in LABELS)
        return (
            (
                "وضّحلي التفاصيل اللي بعدها مش واضحة"
                if ar
                else "Please clarify the outstanding details"
            )
            + (": " + fields if fields else "")
            + "."
        )
    return (
        "في شي تاني بدك تضيفه، أو هيدي كل تفاصيل الطلب؟"
        if ar
        else "Anything else to add, or are these all the order details?"
    )


def collection_reply(state, outcome, *, language="en"):
    """None preserves existing pure-review replies. No free model save claims here."""
    saved = outcome.get("saved_changes", {})
    if state["status"] not in ("collecting", "needs_details", "cancelled") and not saved:
        return None
    ar = language == "ar"

    def choose(en, arabic):
        return arabic if ar else en

    def label(field):
        return LABELS.get(field, ("additional details", "تفاصيل إضافية"))[int(ar)]

    parts = []
    if saved:
        values = [f"{label(k)}: {v}" for k, v in sorted(saved.items()) if v is not None]
        if values:
            parts.append(
                choose("Kept in this draft: ", "حفظت بهالمسودة: ") + "; ".join(values) + "."
            )
        removed = [label(k) for k, v in sorted(saved.items()) if v is None]
        if removed:
            parts.append(
                choose("Removed from this draft: ", "شلت من هالمسودة: ") + ", ".join(removed) + "."
            )
    if state["cancelled"]:
        return " ".join(parts + [choose("This entry is cancelled.", "تم إلغاء هالإدخال.")])
    questions = []
    missing = list(state["missing"])
    issues = state["issues"]
    if "parcel_service" in issues:
        questions.append(choose("Is the parcel bulky or heavy?", "هل الطرد كبير الحجم أو ثقيل؟"))
    for field in ("customer_phone", "weight_kg"):
        if field in missing or field in issues:
            questions.append(
                choose("Please send a valid phone number.", "ابعثلي رقم هاتف صحيح.")
                if field == "customer_phone"
                else choose(
                    "What is the positive total order weight in kilograms?",
                    "قديش الوزن الإجمالي للطلب بالكيلوغرام؟ لازم يكون رقم موجب.",
                )
            )
            if field in missing:
                missing.remove(field)
    if missing:
        questions.append(
            choose("Please provide ", "ابعثلي ") + ", ".join(label(f) for f in missing[:2]) + "."
        )
    assessment = state.get("address_assessment")
    if state.get("address_quality") != "no_more_detail":
        kind = assessment.get("question_kind") if assessment else None
        dialogue = state.get("address_dialogue_kind", "none")
        if dialogue in ("place_question", "cannot_identify"):
            if dialogue == "place_question":
                information = assessment.get("place_information", []) if assessment else []
                if information:
                    parts.append(
                        choose(
                            "Google Maps describes the suggested place as:",
                            "Google Maps بيوصف المكان المقترح هيك:",
                        )
                    )
                    for place in information:
                        parts.append(place["description"])
                        if place.get("map_link"):
                            parts.append(
                                choose(
                                    "Candidate location on Google Maps: ",
                                    "موقع المكان المقترح عـ Google Maps: ",
                                )
                                + str(place["map_link"])
                            )
                    parts.append(
                        choose(
                            "This describes a candidate. "
                            "Your delivery destination still needs clarification.",
                            "هيدا وصف للمكان المقترح. بعدنا بحاجة نحدد وجهة التسليم المقصودة.",
                        )
                    )
                else:
                    parts.append(
                        choose(
                            "I could not retrieve reliable location information "
                            "for that place right now.",
                            "ما قدرت جيب معلومات موثوقة عن موقع هالمكان هلّق.",
                        )
                    )
            questions.append(
                choose(
                    "Could you send a map pin, a nearby street, another landmark or directions "
                    "that identify the intended place? If you have no more useful detail, tell me.",
                    "فيك تبعت موقع عالخريطة، شارع قريب، معلم تاني أو وصف بيدلّ على المكان المقصود؟ "
                    "إذا ما عندك أي تفاصيل مفيدة إضافية خبرني.",
                )
            )
        elif kind == "place_choice":
            options = " / ".join("«" + option["label"] + "»" for option in assessment["options"])
            questions.append(choose("Which place do you mean: ", "أي مكان بتقصد: ") + options + "؟")
        elif kind == "confirm_place":
            place = "«" + assessment["options"][0]["label"] + "»"
            questions.append(choose("Do you mean ", "بتقصد ") + place + "؟")
        elif kind == "city":
            questions.append(
                choose("Which city or town is this place in?", "بأي مدينة أو بلدة موجود هالمكان؟")
            )
        elif kind == "location_detail":
            questions.append(
                choose(
                    "What detail locates the intended place—its name, street, "
                    "entrance or nearby landmark?",
                    "شو التفصيل اللي بيدلّ على المكان المقصود—اسمه، الشارع، المدخل أو معلم قريب؟",
                )
            )
        elif assessment and assessment["status"] == "unavailable" and "address_detail" in issues:
            questions.append(
                choose(
                    "I could not check this place right now. "
                    "Add location details if you have them, "
                    "or tell me if you cannot provide more.",
                    "ما قدرت أتحقق من هالمكان هلّق. إذا عندك تفاصيل للموقع ابعتها، "
                    "أو خبرني إذا ما فيك تعطيني تفاصيل أكتر.",
                )
            )
        elif "address_detail" in issues:
            questions.append(
                choose(
                    "Which city and identifiable building or landmark do you mean?",
                    "أي مدينة وأي مبنى أو معلم واضح بتقصد؟",
                )
            )
    if state.get("address_quality") == "no_more_detail":
        parts.append(
            choose(
                "The address remains insufficient and will need operations review.",
                "العنوان بعده غير كافي وبدو مراجعة من العمليات.",
            )
        )
    if questions:
        parts += questions
    elif issues:
        outstanding = state.get("semantic_review", {}).get("outstanding_fields", [])
        if "fragile" in outstanding:
            parts.append(choose("Should this parcel be handled as fragile?", "الطرد قابل للكسر؟"))
        else:
            fields = ", ".join(label(f) for f in outstanding if f in LABELS)
            parts.append(
                choose(
                    "Please clarify the outstanding details", "وضّحلي التفاصيل اللي بعدها مش واضحة"
                )
                + (": " + fields if fields else "")
                + "."
            )
    elif not state["complete"]:
        parts.append(
            choose(
                "Anything else to add, or are these all the order details?",
                "في شي تاني بدك تضيفه، أو هيدي كل تفاصيل الطلب؟",
            )
        )
    elif state.get("review", {}).get("summary"):
        parts.append(
            choose(
                "Please review the full summary above. Is it correct?",
                "راجع ملخص الطلب الكامل فوق. التفاصيل صحيحة؟",
            )
        )
    else:
        parts.append(
            choose(
                "Your details are retained; the order has not been submitted.",
                "التفاصيل محفوظة، والطلب بعده ما انبعت للشركة.",
            )
        )
    return " ".join(parts)


def submission_reply(outcome, *, language="en"):
    """Pure merchant text: company evidence and local persistence remain distinct."""
    from wasel_core.domain.reconciliation import ReconciliationOutcome
    from wasel_core.domain.submission import SubmissionOutcome

    if not isinstance(outcome, (SubmissionOutcome, ReconciliationOutcome)):
        raise TypeError("Expected a submission or reconciliation outcome")
    if language not in ("en", "ar"):
        raise ValueError("Unsupported reply language")
    ar = language == "ar"
    result = outcome.result
    status = outcome.status
    if status in ("accepted", "found"):
        text = (
            "تم تأكيد طلبك. رقم الطلب: " if ar else "Your order is confirmed. Order number: "
        ) + result.company_order_number
    elif status == "rejected":
        reasons = [issue.message for issue in result.issues]
        if result.submission.reason:
            reasons.insert(0, result.submission.reason)
        text = ("رفضت الشركة الطلب: " if ar else "The company rejected the order: ") + "; ".join(
            reasons
        )
    elif status == "not_created":
        text = (
            "أكدت الشركة أن الطلب لم يُنشأ. لم تتم إعادة الإرسال. "
            if ar
            else "The company confirmed the order was not created. No resend was attempted. "
        ) + result.reason
    elif status == "failed":
        text = (
            "فشل إرسال الطلب ولم يتم إنشاء طلب لدى الشركة. لم تتم إعادة الإرسال."
            if ar
            else "Submission failed without creating an order. No resend was attempted."
        )
    else:
        text = (
            "تعذّر التحقق من نتيجة الطلب بعد. يلزم التحقق؛ لم تتم إعادة الإرسال."
            if ar
            else "The order outcome could not be verified yet. Verification is needed; "
            "no resend was attempted."
        )
    if outcome.persistence == "unconfirmed":
        text += (
            " لم يتم تأكيد حفظ النتيجة محلياً؛ يلزم التحقق من السجل."
            if ar
            else " Saving this result locally is unconfirmed; the record needs verification."
        )
    elif (
        isinstance(outcome, ReconciliationOutcome)
        and outcome.case_application == "revision_conflict"
    ):
        text += (
            " لم يتم تحديث السجل المحلي بسبب تغيير فيه؛ يلزم مراجعته."
            if ar
            else " The local record could not be updated because it changed; review is needed."
        )
    return text


def checked_outcome_notice(created: bool, *, language="en"):
    """SV5: the final message after a person checked the company result by hand.
    Returns (text, state). Fixed text; no company process or order number is described."""
    ar = language == "ar"
    if created:
        text = (
            "تحققنا من طلبك: تم إنشاؤه. اختر من القائمة لأي طلب آخر."
            if ar
            else "We checked your order: it was created. Choose from the menu for anything else."
        )
        return text, "created"
    text = (
        "تحققنا من طلبك: لم يُنشأ. يمكنك بدء طلب جديد من القائمة."
        if ar
        else "We checked your order: it was not created. You can start a new order from the menu."
    )
    return text, "not_created"


def outcome_notice(outcome, *, language="en", checking=False):
    """OL4: the result plus the merchant's next step, as fixed text.

    Returns (text, state): "created", "not_created", "pending" while a promised check runs,
    or "unknown". `checking` is true only when the host will run the saved lookup and send a
    second message. No company process is described.
    """
    from wasel_core.domain.reconciliation import ReconciliationOutcome

    ar = language == "ar"
    status = outcome.status
    if status in ("accepted", "found"):
        more = (
            "\nاختر من القائمة لأي طلب آخر." if ar else "\nChoose from the menu for anything else."
        )
        return submission_reply(outcome, language=language) + more, "created"
    if status in ("rejected", "not_created", "failed"):
        none = (" لم يُنشأ أي طلب." if ar else " No order was created.") * (status == "rejected")
        more = (
            " يمكنك بدء طلب جديد من القائمة." if ar else " You can start a new order from the menu."
        )
        return submission_reply(outcome, language=language) + none + more, "not_created"
    if checking:
        text = (
            "لم نتمكن من تأكيد نتيجة طلبك بعد. نحن نتحقق وسنراسلك. يرجى عدم إرساله مرة أخرى."
            if ar
            else "We could not confirm the result of your order yet. We are checking and will "
            "message you. Please do not send it again."
        )
        return text, "pending"
    if isinstance(outcome, ReconciliationOutcome):
        text = (
            "ما زلنا غير قادرين على تأكيد نتيجة طلبك. يحتاج إلى تحقق يدوي. "
            "يرجى عدم إرساله مرة أخرى."
            if ar
            else "We still could not confirm the result of your order. It needs a manual check. "
            "Please do not send it again."
        )
        return text, "unknown"
    return submission_reply(outcome, language=language), "unknown"
