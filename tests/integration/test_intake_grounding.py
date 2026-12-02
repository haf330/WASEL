"""Offline supplied proposals; c06/r06 texts from tracked span-grounding references."""

import json
from decimal import Decimal

import pytest
from test_single_order_intake import apply, approve, proposed, ready, run
from test_single_order_intake import flow as intake_flow

from wasel_core.checking import ReviewRefused
from wasel_core.intake.grounding import grounded_value
from wasel_core.intake.state import Evidence, Intake, Proposal

flow = intake_flow


@pytest.mark.parametrize("field", ["customer_phone", "alternative_phone"])
def test_bare_foreign_phone_intake_retains_verbatim_source(flow, field):
    defaults = flow.intake.account.defaults.model_dump(mode="json")
    defaults.update(phone_region="LB", phone_region_source="company")
    flow.intake.account = type(flow.intake.account).model_validate(
        flow.intake.account.model_dump(mode="json") | {"defaults": defaults}
    )
    text = "254712345678"
    result = change(flow.intake, field, text, text)
    assert result["accepted"] == [field]
    assert flow.intake.details[field] == "+254712345678"
    assert flow.intake.transcript[-1]["text"] == text
    assert flow.intake.evidence[field][0]["excerpt"] == text


def test_bare_foreign_phone_ambiguous_correction_keeps_hold_until_explicit_repair(flow):
    defaults = flow.intake.account.defaults.model_dump(mode="json")
    defaults.update(phone_region="DE", phone_region_source="company")
    flow.intake.account = type(flow.intake.account).model_validate(
        flow.intake.account.model_dump(mode="json") | {"defaults": defaults}
    )
    assert change(flow.intake, "customer_phone", "+447400123456", "+447400123456")["accepted"]
    result = change(
        flow.intake, "customer_phone", "447400123456", "447400123456", kind="correction"
    )
    assert result["rejected"] and "customer_phone" in flow.intake.invalid
    assert flow.intake.details["customer_phone"] == "+447400123456"
    assert flow.intake.snapshot()["canonical_order"] is None
    result = change(
        flow.intake, "customer_phone", "+447400123456", "+447400123456", kind="correction"
    )
    assert result["accepted"] and "customer_phone" not in flow.intake.invalid


@pytest.mark.parametrize("field", ["original_address", "clarified_address"])
@pytest.mark.parametrize("note_first", [False, True])
def test_price_context_uncited_note_blocks_selected_price_in_either_order(flow, field, note_first):
    intake = flow.intake
    note = "السعر النهائي 21$"
    price = dict(id="price", role="merchant", text="25$")
    if not note_first:
        intake.transcript.append(price)
    assert change(intake, field, note, note)["accepted"] == [field]
    if note_first:
        intake.transcript.append(price)
    result = change(
        intake, "order_price", "25", "25$", refs=[dict(message_id="price", excerpt="25$")]
    )
    assert "order_price" not in result["accepted"]
    assert "order_price" in intake.invalid
    assert intake.details[field] == note
    assert intake.snapshot()["canonical_order"] is None


@pytest.mark.parametrize(
    "note",
    ["price 21 USD", "21 USD", "سعر الطلب 21 دولار", "price: 25 LBP", "price 0", "price عشرين"],
)
def test_price_context_explicit_amount_or_currency_conflict_holds(flow, note):
    intake = flow.intake
    intake.transcript.append(dict(id="note", role="merchant", text=note))
    result = change(intake, "order_price", "25", "25$")
    assert result["rejected"] and "order_price" in intake.invalid


@pytest.mark.parametrize("separator", ["; ", "؛ ", "\n"])
def test_price_context_same_message_conflict_keeps_citation_only_contract_narrow(flow, separator):
    text = "25$" + separator + "السعر النهائي 21$"
    assert grounded_value("order_price", "25", [(text, "25$")], currency="USD") == "25"
    result = change(flow.intake, "order_price", "25", text, excerpt="25$")
    assert result["rejected"] and "order_price" in flow.intake.invalid


def test_price_context_later_note_without_price_change_invalidates_approval(flow):
    ready(flow)
    approve(flow)
    old_price = flow.intake.details["order_price"]
    result = apply(
        flow,
        "السعر النهائي 21$; Synthetic box",
        changes=[("parcel_description", "Synthetic box", "addition")],
    )
    assert "parcel_description" in result["accepted"]
    assert flow.intake.details["order_price"] == old_price
    assert "order_price" in flow.intake.invalid and flow.intake.check_request is None
    with pytest.raises(ReviewRefused):
        flow.confirmation_evidence()
    apply(flow, "done", intent="finished")
    assert "order_price" in flow.intake.invalid and flow.intake.check_request is None


def test_price_context_conflict_does_not_discard_independent_change(flow):
    intake = flow.intake
    intake.transcript = [
        dict(id="price", role="merchant", text="25$"),
        dict(id="note", role="merchant", text="السعر النهائي 21$"),
        dict(id="box", role="merchant", text="Synthetic box"),
    ]
    result = intake.apply(
        Proposal(
            changes=[
                dict(
                    field="order_price",
                    value="25",
                    kind="addition",
                    evidence=[dict(message_id="price", excerpt="25$")],
                ),
                dict(
                    field="parcel_description",
                    value="Synthetic box",
                    kind="addition",
                    evidence=[dict(message_id="box", excerpt="Synthetic box")],
                ),
            ]
        )
    )
    assert result["accepted"] == ["parcel_description"]
    assert "order_price" in intake.invalid


@pytest.mark.parametrize(
    "fake_signal", ["21$", "مش تصحيح السعر 21$", '"تصحيح السعر 21$"', "تصحيح السعر 21$?"]
)
def test_price_context_later_message_cited_as_correction_supersedes_earlier_prices(
    flow, fake_signal
):
    """Revised by PE1 (owner, 2026-11-16): before, only a message starting with the
    correction label could supersede an earlier price. Now a later merchant message that the
    model cites as a correction does; whether its wording really is a correction is the
    model's and the reviewer's judgement, and the merchant confirms the new summary."""
    intake = flow.intake
    intake.transcript = [
        dict(id="old", role="merchant", text="25$"),
        dict(id="note", role="merchant", text="السعر النهائي 21$"),
    ]
    assert change(intake, "order_price", "21", fake_signal, excerpt="21$")["rejected"]
    intake.transcript.pop()
    result = change(intake, "order_price", "21", fake_signal, excerpt="21$", kind="correction")
    assert result["accepted"] == ["order_price"] and "order_price" not in intake.invalid


def test_price_context_explicit_correction_resolves_then_later_conflict_holds(flow):
    intake = flow.intake
    assert change(intake, "order_price", "25", "25$")["accepted"]
    change(intake, "clarified_address", "السعر النهائي 21$", "السعر النهائي 21$")
    assert "order_price" in intake.invalid
    result = change(intake, "order_price", "21", "تصحيح السعر 21$", kind="correction")
    assert result["accepted"] == ["order_price"] and "order_price" not in intake.invalid
    assert intake.details["order_price"] == "21"
    assert intake.evidence["order_price"][0]["excerpt"] == "تصحيح السعر 21$"
    assert intake.transcript[-2]["text"] == "السعر النهائي 21$"
    change(intake, "parcel_description", "Synthetic box", "price 23 USD; Synthetic box")
    assert "order_price" in intake.invalid


@pytest.mark.parametrize("field", ["original_address", "clarified_address"])
def test_price_context_structured_address_note_is_still_available_context(flow, field):
    quote = json.dumps({field: "السعر النهائي 21$"}, ensure_ascii=False)
    flow.intake.transcript.append(dict(id="note", role="merchant", text=quote))
    assert change(flow.intake, "order_price", "25", "25$")["rejected"]


@pytest.mark.parametrize(
    "note",
    [
        "floor 21",
        "phone 21",
        "weight 21 kg",
        "parcel count 21",
        "delivery fee 21 USD",
        "building 21",
        "pricey building 21",
        "near price 21 USD",
    ],
)
def test_price_context_unrelated_numbers_are_not_prices(flow, note):
    flow.intake.transcript.append(dict(id="note", role="merchant", text=note))
    assert change(flow.intake, "order_price", "25", "25$")["accepted"] == ["order_price"]


def test_price_context_ignores_assistant_and_preserves_equivalent_amount_representation(flow):
    intake = flow.intake
    intake.transcript = [
        dict(id="a", role="assistant", text="السعر النهائي 21$"),
        dict(id="m", role="merchant", text="price 25.00 USD"),
    ]
    assert change(intake, "order_price", "25", "25.0000 USD")["accepted"] == ["order_price"]
    assert intake.details["order_price"] == "25.0000"


def test_price_context_duplicate_source_cannot_authorize_correction(flow):
    flow.intake.transcript = [
        dict(id="price", role="merchant", text="25$"),
        dict(id="duplicate", role="merchant", text="السعر النهائي 21$"),
        dict(id="duplicate", role="merchant", text="تصحيح السعر 25$"),
    ]
    result = change(
        flow.intake, "order_price", "25", "25$", refs=[dict(message_id="price", excerpt="25$")]
    )
    assert result["rejected"] and "order_price" in flow.intake.invalid


@pytest.mark.parametrize("note", ["price 25 USD LBP", "السعر 1,000 USD"])
def test_price_context_ambiguous_clause_can_be_repaired_by_complete_correction(flow, note):
    intake = flow.intake
    intake.transcript.append(dict(id="note", role="merchant", text=note))
    assert change(intake, "order_price", "25", "25$")["rejected"]
    assert change(intake, "order_price", "25", "تصحيح السعر 25", kind="correction")["rejected"]
    result = change(intake, "order_price", "25", "تصحيح السعر 25 USD", kind="correction")
    assert result["accepted"] == ["order_price"] and "order_price" not in intake.invalid


def test_price_context_amount_only_correction_cannot_clear_currency_conflict(flow):
    intake = flow.intake
    intake.transcript = [
        dict(id="old", role="merchant", text="25 USD"),
        dict(id="note", role="merchant", text="price 21 LBP"),
    ]
    assert change(intake, "order_price", "21", "تصحيح السعر 21", kind="correction")["rejected"]
    assert change(intake, "order_price", "21", "تصحيح السعر 21 USD", kind="correction")[
        "accepted"
    ] == ["order_price"]


def test_price_context_structured_note_cannot_authorize_correction(flow):
    intake = flow.intake
    intake.transcript = [
        dict(id="old", role="merchant", text="25$"),
        dict(id="note", role="merchant", text="السعر النهائي 21$"),
    ]
    text = json.dumps(
        {"order_price": "25", "clarified_address": "تصحيح السعر 25$"}, ensure_ascii=False
    )
    assert change(intake, "order_price", "25", text, kind="correction")["rejected"]


def test_price_context_currency_only_change_cannot_hide_conflict(flow):
    intake = flow.intake
    intake.details["currency"] = "USD"
    assert change(intake, "order_price", "25", "25 USD")["accepted"]
    result = change(intake, "currency", "LBP", "LBP", kind="correction")
    assert "currency" in result["accepted"]
    assert "order_price" in intake.invalid and intake.details["order_price"] == "25"


def test_price_context_supported_correction_requires_new_summary_and_confirmation(flow):
    ready(flow)
    approve(flow)
    old_summary = flow.review().summary.message_reference
    apply(flow, "السعر النهائي 21$")
    assert flow.intake.check_request is None
    apply(flow, "تصحيح السعر 21$", changes=[("order_price", "21", "correction")])
    assert "order_price" not in flow.intake.invalid
    assert flow.review().summary.message_reference != old_summary
    assert flow.review().confirmation is None
    approve(flow)
    assert flow.confirmation_evidence().matches_order(flow.intake.draft)


def test_price_context_embedded_label_words_with_numbers_are_not_prices(flow):
    flow.intake.transcript.append(
        dict(id="note", role="merchant", text="pricey building 21 and floor 25 USD")
    )
    assert change(flow.intake, "order_price", "25", "25$")["accepted"]


def change(intake, field, value, text, *, excerpt=None, kind="addition", refs=None):
    message_id = f"source-{len(intake.transcript)}"
    intake.transcript.append({"id": message_id, "role": "merchant", "text": text})
    evidence = refs or [dict(message_id=message_id, excerpt=excerpt or text)]
    return intake.apply(
        Proposal(
            changes=[dict(field=field, value=value, kind=kind, evidence=evidence)],
            issues=[],
            unresolved_fields=[],
            resolutions=[],
            intent="no_change",
            intent_evidence=[],
            address_quality="unknown",
            address_evidence=[],
        )
    )


def reference(flow, case, *, wrong=False):
    account = flow.intake.account.model_dump(mode="json")
    account["defaults"].update(
        currency="USD", currency_source="company", phone_region="LB", phone_region_source="company"
    )
    intake = Intake(type(flow.intake.account).model_validate(account))
    if case == "c06":
        texts = [
            "طلب لـLina Mansour، +961 76 444 444",
            "جبيل، حي مار يوحنا، بناية البحر",
            "السعر 18.4500 متل عملة حسابي",
            "done entering, please check",
        ]
        slots = [
            ("customer_name", "Lina Mansour", 1, "Lina Mansour"),
            ("customer_phone", "+96176444444", 1, "+961 76 444 444"),
            ("original_address", texts[1], 2, texts[1]),
            ("order_price", "999" if wrong else "18.4500", 3, "18.4500"),
        ]
    else:
        texts = [
            "طلب لسارة ناصر 71 111 111، بيروت، الحمرا، بناية الأرز؛ 30 USD",
            "الغرض مش قابل للكسر",
            "هيدي كل التفاصيل",
        ]
        slots = [
            ("customer_name", "سارة ناصر", 1, "سارة ناصر"),
            ("customer_phone", "+96171111111", 1, "71 111 111"),
            ("original_address", "بيروت، الحمرا، بناية الأرز", 1, "بيروت، الحمرا، بناية الأرز"),
            ("order_price", "30", 1, "30"),
            ("currency", "USD", 1, "USD"),
            ("fragile", wrong, 2, "قابل للكسر" if wrong else "مش قابل للكسر"),
        ]
    intake.transcript = [dict(id=f"m{i}", role="merchant", text=t) for i, t in enumerate(texts, 1)]
    proposal = Proposal(
        changes=[
            dict(field=f, value=v, kind="addition", evidence=[dict(message_id=f"m{i}", excerpt=e)])
            for f, v, i, e in slots
        ],
        issues=[],
        unresolved_fields=[],
        resolutions=[],
        intent="finished",
        intent_evidence=[dict(message_id=f"m{len(texts)}", excerpt=texts[-1])],
        address_quality="adequate",
        address_evidence=[
            dict(message_id=f"m{i}", excerpt=e) for f, _, i, e in slots if f == "original_address"
        ],
    )
    return intake, intake.apply(proposal)


@pytest.mark.parametrize("case,field", [("c06", "order_price"), ("r06", "fragile")])
def test_exact_tracked_probes_and_unchanged_controls(flow, case, field):
    _, control = reference(flow, case)
    assert control["state"]["status"] == "ready_for_checking"
    intake, bad = reference(flow, case, wrong=True)
    assert field not in bad["accepted"] and field in intake.invalid
    assert bad["state"]["canonical_order"] is None
    assert bad["state"]["check_request"] is None


@pytest.mark.parametrize(
    "quote,value",
    [
        ("18.4500", "18.45"),
        ("٠", "0"),
        ("صفر", "0"),
        ("٣٠٫٥٠", "30.50"),
        ("٢٥٬٠٠٠", "25000"),
        ("ثلاثين دولار", "30"),
        ("خمسة وعشرين ألف", "25000"),
        ("tletin dollar", "30"),
        ("khamsa w 3eshreen alf", "25000"),
    ],
)
def test_supported_prices_are_exact_and_quotes_unchanged(flow, quote, value):
    result = change(flow.intake, "order_price", value, quote)
    assert result["accepted"] == ["order_price"]
    assert Decimal(flow.intake.details["order_price"]) == Decimal(value)
    assert flow.intake.evidence["order_price"][0]["excerpt"] == quote
    assert flow.intake.transcript[-1]["text"] == quote
    if quote == "18.4500":
        assert flow.intake.details["order_price"] == "18.4500"


@pytest.mark.parametrize(
    "quote,value,reason",
    [
        ("18.4500", "999", "Invalid evidence"),
        ("18.4500", "0", "Invalid evidence"),
        ("حوالي عشرين", "20", "Invalid evidence"),
        ("1,000", "1000", "Ambiguity"),
        ("18,45", "18.45", "Ambiguity"),
        ("20 or 30", "20", "Ambiguity"),
        ("20 USD LBP", "20", "Ambiguity"),
        ("20 dollar lira", "20", "Ambiguity"),
        ("20 liraat", "20", "Invalid evidence"),
    ],
)
def test_unsupported_mismatched_and_ambiguous_prices_hold(flow, quote, value, reason):
    result = change(flow.intake, "order_price", value, quote)
    assert not result["accepted"] and reason in result["rejected"][0]["reason"]
    assert "order_price" in flow.intake.invalid


def test_conflicting_price_references_and_currency_hold(flow):
    intake = flow.intake
    intake.transcript = [
        dict(id="a", role="merchant", text="20 USD"),
        dict(id="b", role="merchant", text="30 USD"),
    ]
    refs = [dict(message_id="a", excerpt="20 USD"), dict(message_id="b", excerpt="30 USD")]
    outcome = change(intake, "order_price", "20", "done", refs=refs)
    assert "Ambiguity" in outcome["rejected"][0]["reason"]
    intake.details["currency"] = "LBP"
    outcome = change(intake, "order_price", "20", "20 USD", kind="correction")
    assert "Ambiguity" in outcome["rejected"][0]["reason"]


@pytest.mark.parametrize(
    "quote,value",
    [("قابل للكسر", True), ("مش قابل للكسر", False), ("fragile", True), ("mish fragile", False)],
)
def test_bounded_fragility_statements(flow, quote, value):
    assert change(flow.intake, "fragile", value, quote)["accepted"] == ["fragile"]
    assert flow.intake.details["fragile"] is value


@pytest.mark.parametrize(
    "quote,value", [("مش قابل للكسر", True), ("قابل للكسر", False), ("يمكن قابل للكسر", True)]
)
def test_fragility_mismatch_or_unknown_wording_holds(flow, quote, value):
    assert change(flow.intake, "fragile", value, quote)["rejected"]
    assert "fragile" in flow.intake.invalid


@pytest.mark.parametrize("prefix", ["مش ", "ما", "mish ", "mesh ", "bale ma ", "don't ", "do not "])
@pytest.mark.parametrize(
    "field,quote,value",
    [("fragile", "قابل للكسر", True), ("clarified_address", "ring the bell", "ring the bell")],
)
def test_clipped_negation_uses_actual_occurrence(flow, prefix, field, quote, value):
    result = change(flow.intake, field, value, prefix + quote, excerpt=quote)
    assert "Invalid evidence" in result["rejected"][0]["reason"]


@pytest.mark.parametrize("text", ["ما تدق عالجرس", "bale ma tde2", "don't ring the bell"])
def test_full_negated_instructions_stay_verbatim_in_existing_address_field(flow, text):
    assert change(flow.intake, "clarified_address", text, text)["accepted"]
    assert flow.intake.details["clarified_address"] == text


def test_repeated_excerpt_with_conflicting_context_is_ambiguous(flow):
    for text in ("قابل للكسر؛ مش قابل للكسر", "مش قابل للكسر؛ قابل للكسر"):
        result = change(flow.intake, "fragile", True, text, excerpt="قابل للكسر")
        assert "Ambiguity" in result["rejected"][0]["reason"]


@pytest.mark.parametrize("text,quote", [("118.4500", "18.4500"), ("18.4500", "18.45")])
def test_numeric_token_clipping_is_not_a_price_occurrence(flow, text, quote):
    assert change(flow.intake, "order_price", quote, text, excerpt=quote)["rejected"]


@pytest.mark.parametrize("damage", ["nonverbatim", "unknown_source", "outgoing", "duplicate_id"])
def test_bad_provenance_holds_correction_without_losing_valid_sibling(flow, damage):
    ready(flow)
    turn = flow.begin_turn("correction", "18.4500")
    proposal = proposed(
        flow,
        changes=[
            ("order_price", "18.4500", "correction"),
            ("parcel_description", "Synthetic box", "addition"),
        ],
    )
    flow.intake.transcript.append(dict(id="box-source", role="merchant", text="Synthetic box"))
    proposal.changes[1].evidence = [Evidence(message_id="box-source", excerpt="Synthetic box")]
    if damage == "nonverbatim":
        proposal.changes[0].evidence[0].excerpt = "١٨٫٤٥٠٠"
    elif damage == "unknown_source":
        proposal.changes[0].evidence[0].message_id = "other-conversation"
    elif damage == "outgoing":
        flow.intake.transcript.append(dict(id="outgoing", role="assistant", text="18.4500"))
        proposal.changes[0].evidence[0].message_id = "outgoing"
    else:
        flow.intake.transcript.append(dict(id="correction", role="merchant", text="999"))
    result = run(flow.apply(proposal, turn=turn))
    assert result["rejected"] and "order_price" in flow.intake.invalid
    assert "parcel_description" in result["accepted"]
    assert flow.intake.details["order_price"] == "12.30"
    assert flow.intake.check_request is None


@pytest.mark.parametrize("invalid_value", ["999", "0"])
def test_invalid_correction_survives_omission_completion_and_defaults_then_repairs(
    flow, invalid_value
):
    ready(flow)
    approve(flow)
    old_revision = flow.intake.revision
    result = apply(flow, "18.4500", changes=[("order_price", invalid_value, "correction")])
    assert result["rejected"] and flow.intake.revision > old_revision
    for text, options in [("done", {"intent": "finished"}), ("ok", {})]:
        apply(flow, text, **options)
        assert flow.intake.snapshot()["canonical_order"] is None
        with pytest.raises(ReviewRefused):
            flow.confirmation_evidence()
    apply(flow, "18.4500", changes=[("order_price", "18.45", "correction")])
    assert not flow.intake.invalid and flow.review().summary
    assert flow.review().confirmation is None
    approve(flow)
    assert flow.confirmation_evidence().matches_order(flow.intake.draft)


def test_evidenced_zero_remains_ready_without_currency(flow):
    flow.raw["order"]["order_price"] = "0"
    flow.raw["order"]["currency"] = None
    ready(flow)
    assert flow.intake.draft.order_price == 0 and flow.intake.draft.currency is None
    assert flow.review().summary


def test_repeated_numeric_quotes_with_conflicting_adjacent_currencies_hold(flow):
    result = change(flow.intake, "order_price", "20", "20 USD or 20 LBP", excerpt="20")
    assert "Ambiguity" in result["rejected"][0]["reason"]


def test_currency_clear_cannot_hide_conflicting_price_evidence_behind_default(flow):
    defaults = flow.intake.account.defaults.model_dump(mode="json")
    defaults.update(currency="LBP", currency_source="company")
    flow.intake.account = type(flow.intake.account).model_validate(
        flow.intake.account.model_dump(mode="json") | {"defaults": defaults}
    )
    turn = flow.begin_turn("units", "20 USD")
    result = run(
        flow.apply(
            proposed(
                flow, changes=[("order_price", "20", "addition"), ("currency", None, "correction")]
            ),
            turn=turn,
        )
    )
    assert "order_price" in flow.intake.invalid and result["rejected"]


def with_default_currency(intake, currency):
    defaults = intake.account.defaults.model_dump(mode="json")
    defaults.update(currency=currency, currency_source="company" if currency else None)
    intake.account = type(intake.account).model_validate(
        intake.account.model_dump(mode="json") | {"defaults": defaults}
    )


@pytest.mark.parametrize("default", [None, "USD", "LBP"])
@pytest.mark.parametrize(
    "text,excerpt,currency",
    [
        ("el 7seb 17 dollar", "17 dollar", "USD"),
        ("el 7seb 17 dollar", "17", "USD"),
        ("الحساب 23 دولار", "23 دولار", "USD"),
        ("el 7seb 17000 lbp", "17000 lbp", "LBP"),
        # OC9 (owner, 2026-11-23, fresh chat az-f2): Arabizi writes the pound in Latin letters.
        ("el se3r 1500000 lira", "1500000 lira", "LBP"),
        ("el 7sab 900000 Lira", "900000 Lira", "LBP"),
        ("el 7sab 250000 liras", "250000 liras", "LBP"),
        ("el 7sab 750000 leira", "750000 leira", "LBP"),
        ("el 7sab 600000 lera", "600000 lera", "LBP"),
    ],
)
def test_currency_stated_with_the_cited_price_is_recorded_when_the_model_omits_it(
    flow, default, text, excerpt, currency
):
    """OC7 (owner, 2026-11-23): a currency the merchant wrote next to the cited price is the
    order's currency even when the proposal leaves the currency field out."""
    with_default_currency(flow.intake, default)
    value = excerpt.split()[0]
    result = change(flow.intake, "order_price", value, text, excerpt=excerpt)
    assert not result["rejected"]
    assert flow.intake.details["currency"] == currency
    assert flow.intake.details["order_price"] == value


def test_price_without_a_stated_currency_keeps_the_account_default(flow):
    """Guard (OC7): silence about currency still uses the account default, shown in the
    summary so the merchant can correct it."""
    with_default_currency(flow.intake, "LBP")
    flow.raw["order"]["currency"] = None
    state = ready(flow)
    assert "currency" not in flow.intake.details
    assert flow.intake.draft.currency.value == "LBP"
    assert " LBP" in state.summary.text


@pytest.mark.parametrize("default", ["USD", "LBP"])
@pytest.mark.parametrize(
    "text,excerpt",
    [
        # OC10 (owner, 2026-11-23, fresh chats en-f3, ar-f3, az-f3): an amount written with a
        # collection label and no currency is the price; the account default supplies the
        # currency and the summary shows it.
        ("Customer Tony Bou Saab, 70 432 100, Broummana, collect 40", "collect 40"),
        ("to collect 40", "to collect 40"),
        ("collection 40", "collection 40"),
        ("cod 40", "cod 40"),
        ("amount: 40", "amount: 40"),
        ("زبون اسمو كريم عيتاني، صيدا، الحساب 40", "الحساب 40"),
        ("المبلغ 40", "المبلغ 40"),
        ("talab la Sami Khoury, Dekwaneh, el 7sab 40", "el 7sab 40"),
        ("talab la Sami Khoury, Dekwaneh, el 7sab 40", "7sab 40"),
        ("l7sab 40", "l7sab 40"),
        ("el 7seb 40", "el 7seb 40"),
        ("el se3r 40", "el se3r 40"),
    ],
)
def test_labelled_amount_without_currency_uses_the_account_default(flow, default, text, excerpt):
    with_default_currency(flow.intake, default)
    result = change(flow.intake, "order_price", "40", text, excerpt=excerpt)
    assert result["accepted"] == ["order_price"], result["rejected"]
    assert flow.intake.details["order_price"] == "40"
    assert "currency" not in flow.intake.details


@pytest.mark.parametrize(
    "text,excerpt,value,currency",
    [
        ("collect 40$", "collect 40$", "40", "USD"),
        ("الحساب 400000 ليرة", "الحساب 400000 ليرة", "400000", "LBP"),
        ("el 7sab 400000 lira", "el 7sab 400000 lira", "400000", "LBP"),
    ],
)
def test_labelled_amount_with_a_written_currency_records_it(flow, text, excerpt, value, currency):
    with_default_currency(flow.intake, "USD")
    result = change(flow.intake, "order_price", value, text, excerpt=excerpt)
    assert result["accepted"] == ["order_price"], result["rejected"]
    assert flow.intake.details["currency"] == currency


@pytest.mark.parametrize(
    "excerpt", ["collect about 40", "collect 2 parcels 40", "collect 40 or 50"]
)
def test_collection_label_keeps_the_wording_guards(flow, excerpt):
    result = change(flow.intake, "order_price", "40", excerpt)
    assert not result["accepted"]
    assert "order_price" in flow.intake.invalid


def test_collection_wording_elsewhere_is_not_a_price_statement(flow):
    """Guard: only the strict price labels make a clause a price statement, so a pickup-style
    line with several numbers does not hold a cited price."""
    flow.intake.transcript.append(
        dict(id="note", role="merchant", text="collect 2 parcels at 5\namount 2 or 3 boxes")
    )
    assert change(flow.intake, "order_price", "25", "25$")["accepted"]


def test_recorded_currency_still_conflicts_with_a_different_cited_currency(flow):
    flow.intake.details["currency"] = "LBP"
    result = change(flow.intake, "order_price", "20", "price 20 USD", excerpt="20 USD")
    assert "Ambiguity" in result["rejected"][0]["reason"]
    assert flow.intake.details["currency"] == "LBP"


@pytest.mark.parametrize(
    "text,address",
    [
        ("el 3enwen share3 el ward, bineyet amar", "share3 el ward, bineyet amar"),
        ("l3enwen: share3 el ward, bineyet amar", "share3 el ward, bineyet amar"),
        ("el 3enwan huwe share3 el ward", "share3 el ward"),
        ("العنوان شارع الورد، بناية قمر", "شارع الورد، بناية قمر"),
        ("العنوان: شارع الورد، بناية قمر", "شارع الورد، بناية قمر"),
        ("Address: Rose Street, Moon Building", "Rose Street, Moon Building"),
        ("the address is Rose Street", "Rose Street"),
    ],
)
@pytest.mark.parametrize("field", ["original_address", "clarified_address"])
def test_leading_address_label_is_not_part_of_the_address(flow, field, text, address):
    """az-2, az-4 (2026-11-22): the summary showed "el 3enwen" ("the address") as part of
    the address the merchant sent."""
    flow.intake.details.pop(field, None)
    result = change(flow.intake, field, text, text)
    assert not result["rejected"] and flow.intake.details[field] == address


@pytest.mark.parametrize(
    "text",
    [
        "share3 el ward, bineyet amar",
        "el 3enwen el jdid share3 el ward",
        "العنوان الجديد شارع الورد",
        "3enwen el ma7al share3 el ward",
        "Addressee building, Rose Street",
    ],
)
def test_address_without_a_plain_leading_label_is_kept_as_written(flow, text):
    flow.intake.details.pop("original_address", None)
    result = change(flow.intake, "original_address", text, text)
    assert not result["rejected"] and flow.intake.details["original_address"] == text


def test_full_negative_instruction_cannot_be_rewritten_as_positive(flow):
    result = change(flow.intake, "clarified_address", "ring the bell", "don't ring the bell")
    assert "Invalid evidence" in result["rejected"][0]["reason"]


def test_asserted_instruction_cannot_bypass_occurrence_guard(flow):
    turn = flow.begin_turn("instruction", "bale ma tde2")
    proposal = proposed(flow)
    proposal.address_statements = [Evidence(message_id="instruction", excerpt="tde2")]
    result = run(flow.apply(proposal, turn=turn))
    assert result["rejected"] and "clarified_address" in flow.intake.invalid
    assert "clarified_address" not in flow.intake.details


def test_conflicting_structured_keys_are_ambiguous(flow):
    result = change(flow.intake, "order_price", "20", '{"order_price":"20","order_price":"30"}')
    assert "Ambiguity" in result["rejected"][0]["reason"]


def test_equivalent_sources_preserve_first_representation_and_evidence_order(flow):
    intake = flow.intake
    intake.transcript = [
        dict(id="first", role="merchant", text="18.4500"),
        dict(id="second", role="merchant", text="18.45"),
    ]
    refs = [dict(message_id="first", excerpt="18.4500"), dict(message_id="second", excerpt="18.45")]
    assert change(intake, "order_price", "18.45", "done", refs=refs)["accepted"]
    assert intake.details["order_price"] == "18.4500"
    assert intake.evidence["order_price"] == refs


def test_supported_english_negative_cannot_be_clipped(flow):
    assert change(flow.intake, "fragile", False, "not fragile")["accepted"]
    result = change(
        flow.intake, "fragile", True, "not fragile", excerpt="fragile", kind="correction"
    )
    assert result["rejected"] and flow.intake.details["fragile"] is False


def test_interpretation_whitespace_does_not_change_quote(flow):
    quote = "مش  قابل للكسر"
    assert change(flow.intake, "fragile", False, quote)["accepted"]
    assert flow.intake.evidence["fragile"][0]["excerpt"] == quote


def test_missing_input_and_invalid_evidence_remain_distinct(flow):
    assert "order_price" in flow.intake.snapshot()["missing"] and not flow.intake.invalid
    result = change(flow.intake, "order_price", "999", "18.4500")
    assert "Invalid evidence" in result["state"]["issues"]["order_price"]


def test_invalid_fragility_correction_cannot_reuse_previous_approval(flow):
    flow.raw["order"]["fragile"] = False
    ready(flow)
    approve(flow)
    apply(flow, "مش قابل للكسر", changes=[("fragile", True, "correction")])
    assert flow.intake.details["fragile"] is False and "fragile" in flow.intake.invalid
    apply(flow, "done", intent="finished")
    assert flow.intake.check_request is None
    with pytest.raises(ReviewRefused):
        flow.confirmation_evidence()


BADGE = "الطرد قابل للكسر"
PRICE = "السعر النهائي 21$"
INSTRUCTIONS = [
    ("ممنوع فتح الطرد", "فتح الطرد"),
    ("الرجاء عدم فتح الكيس قبل الدفع", "فتح الكيس قبل الدفع"),
]


def test_baseline_hardening_full_badge_grounds_true():
    assert grounded_value("fragile", True, [(BADGE, BADGE)]) is True


def test_baseline_hardening_final_price_label_grounds_exact_value_and_currency():
    assert grounded_value("order_price", "21", [(PRICE, PRICE)], currency="USD") == "21"


@pytest.mark.parametrize("field", ["original_address", "clarified_address"])
@pytest.mark.parametrize("full,clip", INSTRUCTIONS)
def test_baseline_hardening_prohibition_clips_are_rejected(field, full, clip):
    assert grounded_value(field, full, [(full, full)]) == full
    with pytest.raises(ValueError, match="excerpt clips preceding negation"):
        grounded_value(field, clip, [(full, clip)])


@pytest.mark.parametrize("field", ["original_address", "clarified_address"])
@pytest.mark.parametrize("full,clip", INSTRUCTIONS)
def test_baseline_hardening_fully_cited_prohibition_cannot_be_rewritten_as_positive(
    field, full, clip
):
    with pytest.raises(ValueError, match="preserve full negated instructions verbatim"):
        grounded_value(field, clip, [(full, full)])


@pytest.mark.parametrize("field", ["original_address", "clarified_address"])
@pytest.mark.parametrize("full,clip", INSTRUCTIONS)
@pytest.mark.parametrize("reverse", [False, True])
def test_baseline_hardening_every_prohibition_occurrence_is_checked(field, full, clip, reverse):
    text = "؛ ".join([clip, full] if reverse else [full, clip])
    with pytest.raises(ValueError, match="identical excerpts have conflicting negation contexts"):
        grounded_value(field, clip, [(text, clip)])
    with pytest.raises(ValueError, match="excerpt clips preceding negation"):
        grounded_value(field, clip, [(full + "؛ " + full, clip)])


@pytest.mark.parametrize("field", ["original_address", "clarified_address"])
@pytest.mark.parametrize("token", ["ممنوع", "عدم"])
def test_baseline_hardening_prohibition_markers_are_whole_words(field, token):
    clip = "فتح الطرد"
    for text in (token + "ية " + clip, "ب" + token + " " + clip):
        assert grounded_value(field, clip, [(text, clip)]) == clip
        # A marker embedded in another word must not force full-quote preservation.
        assert grounded_value(field, clip, [(text, text)]) == clip
    text = token + "\n" + clip
    with pytest.raises(ValueError, match="excerpt clips preceding negation"):
        grounded_value(field, clip, [(text, clip)])


@pytest.mark.parametrize("field", ["original_address", "clarified_address"])
@pytest.mark.parametrize("full,clip", INSTRUCTIONS)
def test_baseline_hardening_structured_instruction_cannot_discard_prohibition(field, full, clip):
    quote = json.dumps({field: full}, ensure_ascii=False)
    assert grounded_value(field, full, [(quote, quote)]) == full
    with pytest.raises(ValueError, match="preserve full negated instructions verbatim"):
        grounded_value(field, clip, [(quote, quote)])


@pytest.mark.parametrize("prefix", ["مش ", "ما ", "not "])
def test_baseline_hardening_full_badge_retains_clipped_negation_guard(prefix):
    with pytest.raises(ValueError, match="excerpt clips preceding negation"):
        grounded_value("fragile", True, [(prefix + BADGE, BADGE)])


@pytest.mark.parametrize(
    "text,excerpt,value",
    [
        (BADGE, BADGE, False),
        ("غير " + BADGE, "غير " + BADGE, True),
        ("س" + BADGE, BADGE, True),
        (BADGE + "ية", BADGE, True),
        (BADGE, "الطرد  قابل للكسر", True),
    ],
)
def test_baseline_hardening_badge_does_not_accept_mismatch_unknown_wording_or_malformed_evidence(
    text, excerpt, value
):
    with pytest.raises(ValueError):
        grounded_value("fragile", value, [(text, excerpt)])


def test_baseline_hardening_repeated_full_badge_keeps_conflicting_occurrences_ambiguous():
    with pytest.raises(ValueError, match="conflicting negation contexts"):
        grounded_value("fragile", True, [(BADGE + "؛ مش " + BADGE, BADGE)])


@pytest.mark.parametrize(
    "sources,value,currency,reason",
    [
        ([(PRICE, PRICE)], "25", "USD", "differs from its cited value"),
        ([(PRICE, PRICE)], "21", "LBP", "currency conflicts"),
        ([(PRICE, PRICE), ("25$", "25$")], "21", "USD", "conflicting cited values"),
        ([(PRICE, PRICE), ("21 LBP", "21 LBP")], "21", "USD", "conflicting cited values"),
        ([(PRICE, "السعر النهائي 25$")], "25", "USD", "not verbatim"),
        ([("السعر النهائي 21$ LBP", "السعر النهائي 21$ LBP")], "21", "USD", "currencies"),
        ([("السعر النهائي 21$ أو 25$", "السعر النهائي 21$ أو 25$")], "21", "USD", "amounts"),
        ([("السعر النهائي21$", "السعر النهائي21$")], "21", "USD", "unsupported price"),
        (
            [("السعر النهائي تقريبا 21$", "السعر النهائي تقريبا 21$")],
            "21",
            "USD",
            "unsupported price",
        ),
    ],
)
def test_baseline_hardening_final_price_label_preserves_conflict_mismatch_and_wording_guards(
    sources, value, currency, reason
):
    with pytest.raises(ValueError, match=reason):
        grounded_value("order_price", value, sources, currency=currency)


def test_baseline_hardening_final_price_label_does_not_scan_uncited_amounts():
    text = PRICE + "؛ 25 LBP"
    assert grounded_value("order_price", "21", [(text, PRICE)], currency="USD") == "21"


def test_currency_marked_proposal_accepts_exact_cited_price(flow):
    result = change(flow.intake, "order_price", "20$", "20$")
    assert result["accepted"] == ["order_price"]
    assert flow.intake.details["order_price"] == "20"


def test_currency_marked_proposal_cannot_override_cited_amount(flow):
    result = change(flow.intake, "order_price", "21$", "20$")
    assert not result["accepted"] and result["rejected"]


def test_currency_marked_proposal_cannot_override_cited_currency(flow):
    result = change(flow.intake, "order_price", "20 LBP", "20$")
    assert not result["accepted"] and result["rejected"]


# PE1 (owner, 2026-11-16): a later cited correction supersedes earlier stated prices.


@pytest.mark.parametrize(
    "text,excerpt",
    [
        ("wait, make the price 25 USD", "price 25 USD"),
        ("wait, make the price 25 USD", "25 USD"),
        ("make it 25", "25"),
        ("change price to 25 USD", "25 USD"),
        ("خليه 25 دولار", "25 دولار"),
    ],
)
def test_later_cited_correction_replaces_the_earlier_price(flow, text, excerpt):
    intake = flow.intake
    assert change(intake, "order_price", "20", "price 20 USD")["accepted"]
    result = change(intake, "order_price", "25", text, excerpt=excerpt, kind="correction")
    assert result["accepted"] == ["order_price"] and "order_price" not in intake.invalid
    assert intake.details["order_price"] == "25"
    # The earlier statement stays superseded on later turns and after save/load.
    assert not change(intake, "clarified_address", "near the bakery", "near the bakery")["rejected"]
    restored = Intake(intake.account)
    restored.load(intake.save())
    assert not change(restored, "clarified_address", "second floor", "second floor")["rejected"]
    assert restored.details["order_price"] == "25"


def test_a_different_later_price_without_a_correction_is_still_held(flow):
    intake = flow.intake
    assert change(intake, "order_price", "20", "price 20 USD")["accepted"]
    assert change(intake, "order_price", "25", "price 25 USD")["rejected"]
    assert intake.details["order_price"] == "20"


def test_whole_message_with_words_is_asked_for_a_tighter_quote_not_called_ambiguous(flow):
    intake = flow.intake
    assert change(intake, "order_price", "20", "price 20 USD")["accepted"]
    text = "wait, make the price 25 USD"
    (rejected,) = change(intake, "order_price", "25", text, kind="correction")["rejected"]
    assert rejected["reason"] == "Invalid evidence: unsupported price wording."
    assert intake.details["order_price"] == "20"


# PE2 (2026-11-24) superseded the "two prices in the correcting message" case.
@pytest.mark.parametrize(
    "text,excerpt",
    [
        ("make it 1,500 LBP", "1,500 LBP"),  # a comma next to digits is still a separator
        ("make it about 25 USD", "about 25 USD"),  # hedged wording
    ],
)
def test_correction_keeps_the_number_and_wording_guards(flow, text, excerpt):
    intake = flow.intake
    assert change(intake, "order_price", "20", "price 20 USD")["accepted"]
    value = "1500" if "1,500" in text else "25"
    assert change(intake, "order_price", value, text, excerpt=excerpt, kind="correction")[
        "rejected"
    ]
    assert intake.details["order_price"] == "20"


def test_a_new_price_after_the_correction_conflicts_until_corrected_again(flow):
    intake = flow.intake
    assert change(intake, "order_price", "20", "price 20 USD")["accepted"]
    assert change(intake, "order_price", "25", "make it 25", excerpt="25", kind="correction")[
        "accepted"
    ]
    change(
        intake,
        "clarified_address",
        "second floor",
        "price 30 USD\nsecond floor",
        excerpt="second floor",
    )
    assert "order_price" in intake.invalid
    result = change(intake, "order_price", "30", "yes 30 USD", excerpt="30 USD", kind="correction")
    assert result["accepted"] == ["order_price"] and "order_price" not in intake.invalid


# PE2 (owner, 2026-11-24): several amounts in one price clause are the model's to read.


@pytest.mark.parametrize(
    "text, excerpt",
    [
        ("السعر صار 35 دولار مش 20", "35 دولار"),
        ("price 35 dollars, not 20", "35 dollars"),
        ("price: 35 dollars not 20", "35 dollars"),
        ("l se3er sar 35 dollar mish 20", "35 dollar"),
        ("price 21 or 35 USD", "35 USD"),
    ],
)
def test_two_amounts_in_one_price_clause_leave_the_choice_to_the_model(flow, text, excerpt):
    result = change(flow.intake, "order_price", "35", text, excerpt=excerpt)
    assert result["accepted"] == ["order_price"] and "order_price" not in flow.intake.invalid
    assert flow.intake.details["order_price"] == "35"


@pytest.mark.parametrize(
    "text, excerpt, value",
    [
        ("السعر صار 35 دولار مش 20", "السعر صار 35 دولار مش 20", "35"),  # quote with two numbers
        ("السعر صار 35 دولار مش 20", "35 دولار", "20"),  # not the quoted number
        ("price 35 USD not 20 LBP", "35 USD", "35"),  # currencies conflict in the clause
        ("السعر 1,500 دولار", "1,500 دولار", "1500"),  # a number separator
    ],
)
def test_two_amounts_keep_the_quote_and_currency_checks(flow, text, excerpt, value):
    result = change(flow.intake, "order_price", value, text, excerpt=excerpt)
    assert result["rejected"] and "order_price" in flow.intake.invalid


def test_two_price_clauses_in_one_message_still_conflict(flow):
    text = "price 35 USD; price 20 USD"
    result = change(flow.intake, "order_price", "35", text, excerpt="35 USD")
    assert result["rejected"] and "order_price" in flow.intake.invalid


# Intake review, 2026-12-02 (owner: "Yes, build it"): a saved phone must be a number the
# merchant wrote in the cited quote, after the same normalization.
def lebanon(flow):
    defaults = flow.intake.account.defaults.model_dump(mode="json")
    defaults.update(phone_region="LB", phone_region_source="company")
    flow.intake.account = type(flow.intake.account).model_validate(
        flow.intake.account.model_dump(mode="json") | {"defaults": defaults}
    )


@pytest.mark.parametrize("field", ["customer_phone", "alternative_phone"])
@pytest.mark.parametrize(
    "text, value, stored",
    [
        ("03 123 456", "+961 3 123 456", "+9613123456"),
        ("03/123456", "03123456", "+9613123456"),
        ("+961 3 123 456", "03123456", "+9613123456"),
        ("00961 71 234 567", "+96171234567", "+96171234567"),
        ("٠٣ ١٢٣ ٤٥٦", "+9613123456", "+9613123456"),
        ("Rana, 03 123 456, Hamra", "03123456", "+9613123456"),
        ("rakam l zboune 03-123-456 w l se3er 20$", "+9613123456", "+9613123456"),
        ("03 123 456 20$", "+9613123456", "+9613123456"),
        ("+1 (202) 555-0123", "+12025550123", "+12025550123"),
    ],
)
def test_a_phone_written_in_the_quote_is_accepted_in_any_written_form(
    flow, field, text, value, stored
):
    lebanon(flow)
    result = change(flow.intake, field, value, text)
    assert result["accepted"] == [field] and field not in flow.intake.invalid
    assert flow.intake.details[field] == stored
    assert flow.intake.evidence[field][0]["excerpt"] == text


@pytest.mark.parametrize("field", ["customer_phone", "alternative_phone"])
@pytest.mark.parametrize(
    "text, excerpt, value, reason",
    [
        ("+1 (202) 555-0123", None, "+12025550132", "differs from the number"),
        ("03 123 456", None, "+9613123465", "differs from the number"),
        ("Rana in Hamra", None, "+9613123456", "differs from the number"),
        ("order 9613123456789", None, "+9613123456", "differs from the number"),
        ("71 234 5678", "71 234 567", "+96171234567", "cuts a word or numeric token"),
    ],
)
def test_a_phone_not_written_in_the_quote_is_held(flow, field, text, excerpt, value, reason):
    lebanon(flow)
    result = change(flow.intake, field, value, text, excerpt=excerpt)
    assert result["rejected"][0]["field"] == field and reason in result["rejected"][0]["reason"]
    assert field in flow.intake.invalid and field not in flow.intake.details


def test_a_structured_record_phone_must_match_its_proposal(flow):
    record = json.dumps({"customer_phone": "+12025550123"})
    result = change(flow.intake, "customer_phone", "+12025550132", record)
    assert result["rejected"] and "customer_phone" in flow.intake.invalid
    result = change(flow.intake, "customer_phone", "+12025550123", record, kind="correction")
    assert result["accepted"] == ["customer_phone"] and "customer_phone" not in flow.intake.invalid


def test_phone_grounding_requires_the_proposal_normalization():
    with pytest.raises(TypeError):
        grounded_value("customer_phone", "+12025550123", [("+12025550123", "+12025550123")])


def test_a_changed_digit_blocks_the_summary_during_a_reviewer_outage_until_corrected(flow):
    """The fixture's semantic reviewer is unavailable, as in the intake review's challenge."""
    flow.intake = Intake(flow.intake.account, defer_geography=True)
    text = "Test Recipient / +1 (202) 555-0123 / Test Street / 20 USD / Order complete."
    turn = flow.begin_turn("m1", text)
    message = flow.intake.transcript[-1]["id"]

    def cite(*quotes):
        return [dict(message_id=message, excerpt=q) for q in quotes]

    facts = [
        ("customer_name", "Test Recipient", "Test Recipient"),
        ("customer_phone", "+12025550132", "+1 (202) 555-0123"),
        ("original_address", "Test Street", "Test Street"),
        ("order_price", "20", "20 USD"),
    ]
    proposal = Proposal.model_validate(
        {
            "changes": [
                dict(field=k, value=v, kind="addition", evidence=cite(q)) for k, v, q in facts
            ],
            "intent": "finished",
            "intent_evidence": cite("Order complete."),
            "address_quality": "adequate",
            "address_evidence": cite("Test Street"),
        }
    )
    run(flow.apply(proposal, turn=turn))
    assert flow.review() is None and flow.messaging.messages == []
    assert flow.intake.snapshot()["canonical_order"] is None
    turn = flow.begin_turn("m2", "The number is +1 (202) 555-0123")
    correction = flow.intake.transcript[-1]["id"]
    run(
        flow.apply(
            Proposal.model_validate(
                {
                    "changes": [
                        dict(
                            field="customer_phone",
                            value="+12025550123",
                            kind="correction",
                            evidence=[dict(message_id=correction, excerpt="+1 (202) 555-0123")],
                        )
                    ]
                }
            ),
            turn=turn,
        )
    )
    assert "Phone: +12025550123" in flow.review().summary.text
    approve(flow)
    assert flow.confirmation_evidence().matches_order(flow.intake.draft)
    assert flow.intake.draft.customer_phone == "+12025550123"
