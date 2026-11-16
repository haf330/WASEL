"""Deterministic readable business summary; no internal routing."""

from wasel_core.domain.models import CanonicalOrderDraft
from wasel_core.domain.order_checking import OrderCheckRequest


def order_summary(request: OrderCheckRequest) -> str:
    """Full business content, no routing or inferred receipt total."""
    return order_summary_for_order(request.order)


def order_summary_for_order(order: CanonicalOrderDraft) -> str:
    """The same exact summary from a compact order snapshot."""
    currency = order.currency.value if order.currency else "(currency not specified)"
    lines = [
        "Full order summary",
        f"Customer: {order.customer_name}",
        f"Phone: {order.customer_phone}",
    ]
    if order.alternative_phone is not None:
        lines.append(f"Alternative phone: {order.alternative_phone}")
    lines.append(f"Original address: {order.original_address}")
    if order.clarified_address is not None:
        lines.append(f"Clarified delivery address: {order.clarified_address}")
    if order.map_link is not None:
        lines.append(f"Map link: {order.map_link}")
    lines.extend(
        [
            f"Order price (excluding delivery charge): {format(order.order_price, 'f')} {currency}",
            f"Parcels: {order.parcel_count}",
        ]
    )
    if order.parcel_description is not None:
        lines.append(f"Parcel description: {order.parcel_description}")
    if order.weight_kg is not None:
        lines.append(f"Weight: {format(order.weight_kg, 'f')} kg")
    if order.parcel_service is not None:
        labels = {"normal": "Normal", "bulky_heavy": "Bulky or heavy", "unknown": "Unknown"}
        lines.append(f"Parcel service: {labels[order.parcel_service]}")
    if order.fragile is not None:
        lines.append(f"Fragile: {'Yes' if order.fragile else 'No'}")
    if order.preferred_delivery_date is not None:
        lines.append(f"Preferred delivery date: {order.preferred_delivery_date.isoformat()}")
    if order.preferred_time_window is not None:
        lines.append(f"Preferred delivery time: {order.preferred_time_window}")
    lines.extend(["", "Confirm these details to proceed, or tell us what to correct."])
    return "\n".join(lines)
