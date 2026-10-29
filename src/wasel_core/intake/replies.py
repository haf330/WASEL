"""Code-owned collection/update replies: acknowledge only actual stored changes."""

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
    "parcel_count": ("parcel count", "عدد الطرود"),
    "parcel_description": ("parcel description", "وصف الطرد"),
    "fragile": ("fragile handling", "التعامل مع محتوى قابل للكسر"),
    "preferred_delivery_date": ("preferred delivery date", "تاريخ التسليم المفضل"),
    "preferred_time_window": ("preferred delivery time", "وقت التسليم المفضل"),
}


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
