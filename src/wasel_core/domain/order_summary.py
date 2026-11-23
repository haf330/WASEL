"""Deterministic readable business summary; no internal routing.

SV17 (owner, 2026-11-17): the summary is written in the merchant's language. The labels,
headings and closing line are fixed text in English or Arabic; the values are exactly what
was recorded, in both. Checks accept the summary in either supported language.

AM13 (owner, 2026-11-23): a single address is labelled "Address"; "Original address" is kept
only beside a clarified delivery address. Summaries saved before then used "Original address"
alone and stay valid (`is_order_summary` accepts both wordings).
"""

from wasel_core.domain.models import CanonicalOrderDraft
from wasel_core.domain.order_checking import OrderCheckRequest

SUMMARY_LANGUAGES = ("en", "ar")

_TEXT = {
    "en": {
        "title": "Full order summary",
        "customer": "Customer",
        "phone": "Phone",
        "alternative_phone": "Alternative phone",
        "address": "Address",
        "original_address": "Original address",
        "clarified_address": "Clarified delivery address",
        "map_link": "Map link",
        "price": "Order price (excluding delivery charge)",
        "no_currency": "(currency not specified)",
        "parcels": "Parcels",
        "description": "Parcel description",
        "weight": "Weight",
        "kg": "kg",
        "service": "Parcel service",
        "services": {"normal": "Normal", "bulky_heavy": "Bulky or heavy", "unknown": "Unknown"},
        "fragile": "Fragile",
        "yes": "Yes",
        "no": "No",
        "date": "Preferred delivery date",
        "time": "Preferred delivery time",
        "instructions": "Special instructions",
        "closing": "Confirm these details to proceed, or tell us what to correct.",
    },
    "ar": {
        "title": "ملخص الطلب الكامل",
        "customer": "الزبون",
        "phone": "الهاتف",
        "alternative_phone": "هاتف بديل",
        "address": "العنوان",
        "original_address": "العنوان كما أُرسل",
        "clarified_address": "عنوان التوصيل الموضّح",
        "map_link": "رابط الخريطة",
        "price": "سعر الطلب (بدون رسوم التوصيل)",
        "no_currency": "(العملة غير محددة)",
        "parcels": "عدد الطرود",
        "description": "وصف الطرد",
        "weight": "الوزن",
        "kg": "كغ",
        "service": "نوع الخدمة",
        "services": {"normal": "عادي", "bulky_heavy": "كبير أو ثقيل", "unknown": "غير معروف"},
        "fragile": "قابل للكسر",
        "yes": "نعم",
        "no": "لا",
        "date": "تاريخ التوصيل المفضل",
        "time": "وقت التوصيل المفضل",
        "instructions": "تعليمات خاصة",
        "closing": "أكّد هذه التفاصيل للمتابعة، أو أخبرنا بما يجب تصحيحه.",
    },
}


def summary_language(language: str | None) -> str:
    return language if language in SUMMARY_LANGUAGES else "en"


def order_summary(request: OrderCheckRequest, language: str = "en") -> str:
    """Full business content, no routing or inferred receipt total."""
    return order_summary_for_order(request.order, language)


def is_order_summary(text: str, order: CanonicalOrderDraft) -> bool:
    """True when `text` is this order's exact summary in a supported language, in the current
    wording or the one used before AM13."""
    return any(
        text == order_summary_for_order(order, lang, before_am13=old)
        for lang in SUMMARY_LANGUAGES
        for old in (False, True)
    )


def order_summary_for_order(
    order: CanonicalOrderDraft, language: str = "en", *, before_am13: bool = False
) -> str:
    """The same exact summary from a compact order snapshot."""
    t = _TEXT[summary_language(language)]
    currency = order.currency.value if order.currency else t["no_currency"]
    lines = [
        t["title"],
        f"{t['customer']}: {order.customer_name}",
        f"{t['phone']}: {order.customer_phone}",
    ]
    if order.alternative_phone is not None:
        lines.append(f"{t['alternative_phone']}: {order.alternative_phone}")
    single = order.clarified_address is None and not before_am13
    lines.append(f"{t['address' if single else 'original_address']}: {order.original_address}")
    if order.clarified_address is not None:
        lines.append(f"{t['clarified_address']}: {order.clarified_address}")
    if order.map_link is not None:
        lines.append(f"{t['map_link']}: {order.map_link}")
    lines.extend(
        [
            f"{t['price']}: {format(order.order_price, 'f')} {currency}",
            f"{t['parcels']}: {order.parcel_count}",
        ]
    )
    if order.parcel_description is not None:
        lines.append(f"{t['description']}: {order.parcel_description}")
    if order.weight_kg is not None:
        lines.append(f"{t['weight']}: {format(order.weight_kg, 'f')} {t['kg']}")
    if order.parcel_service is not None:
        lines.append(f"{t['service']}: {t['services'][order.parcel_service]}")
    if order.fragile is not None:
        lines.append(f"{t['fragile']}: {t['yes'] if order.fragile else t['no']}")
    if order.preferred_delivery_date is not None:
        lines.append(f"{t['date']}: {order.preferred_delivery_date.isoformat()}")
    if order.preferred_time_window is not None:
        lines.append(f"{t['time']}: {order.preferred_time_window}")
    if order.special_instructions is not None:
        lines.append(f"{t['instructions']}: {order.special_instructions}")
    lines.extend(["", t["closing"]])
    return "\n".join(lines)
