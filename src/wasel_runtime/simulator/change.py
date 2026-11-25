"""Fake order changes and the merchant's open-order list. Simulator choices, not company rules.

Assumed here (AM1-AM9, T003 open): an order with no steps yet counts as New Order; an
order whose latest step is Canceled, Returned, Delivered or Paid is finished; only orders
WASEL created carry all six details. A change is applied at most once per reference, and
every final outcome is kept so a lookup can tell applied from not applied.
"""

import json
from datetime import datetime

from pydantic import ValidationError

from wasel_core.domain.logistics import OrderDetails, OrderStep
from wasel_core.domain.order_change import (
    ChangeableOrder,
    CompanyOrderChangeLookupResult,
    CompanyOrderChangeResult,
    OpenOrder,
    OpenOrdersResult,
    OrderChange,
)
from wasel_core.domain.validation import CompanyValidationIssue
from wasel_runtime.simulator.coordination import SimulatedCoordination
from wasel_runtime.simulator.validation import synthetic_issue

CHANGEABLE_STATUS = "New Order"
FINISHED_STATUSES = ("Canceled", "Returned", "Delivered", "Paid")


def _issue(code, message):
    return CompanyValidationIssue(code=code, message=message, severity="error")


class SimulatedOrderChange:
    def __init__(self, accounts, state):
        self.accounts = accounts
        self.state = state

    @staticmethod
    def _status(con, number):
        row = con.execute(
            "SELECT payload FROM order_steps WHERE number=? ORDER BY sequence DESC LIMIT 1",
            (number,),
        ).fetchone()
        return OrderStep.model_validate_json(row["payload"]).status if row else CHANGEABLE_STATUS

    @staticmethod
    def _current(con, order):
        """WASEL's submitted details with every applied change, in order; None if unknown."""
        try:
            draft = json.loads(order["request"]).get("order")
        except ValueError:
            return None
        if not draft:
            return None
        current = ChangeableOrder(
            customer_name=draft["customer_name"],
            customer_phone=draft["customer_phone"],
            address=draft.get("clarified_address") or draft["original_address"],
            order_price=draft["order_price"],
            currency=draft.get("currency"),
            parcel_count=draft.get("parcel_count", 1),
            parcel_description=draft.get("parcel_description"),
        )
        for row in con.execute(
            "SELECT change FROM order_changes WHERE number=? AND applied=1 ORDER BY sequence",
            (order["number"],),
        ):
            current = current.changed_by(OrderChange.model_validate_json(row["change"]))
        return current

    def _order(self, con, number, merchant_id, now):
        order = con.execute(
            "SELECT * FROM orders WHERE number=? AND merchant=?", (number, merchant_id)
        ).fetchone()
        if order is None or datetime.fromisoformat(order["visible_at"]) > now:
            return None
        return order

    def open_orders(self, request, scenario):
        merchant_id = request.account_context.merchant_id
        with self.state.transaction() as con:
            fields = dict(
                merchant_id=merchant_id,
                input_fingerprint=request.fingerprint(),
                evaluated_at=self.state.now(con),
            )
            if not self.accounts.allows(request.account_context, con):
                return OpenOrdersResult(
                    **fields, status="access_denied", reason="Synthetic access denied"
                )
            if scenario.availability != "available":
                status = (
                    "temporarily_unavailable"
                    if scenario.availability == "unavailable"
                    else "invalid_company_data"
                )
                return OpenOrdersResult(
                    **fields, status=status, reason="Synthetic open-order read failure"
                )
            orders = []
            try:
                for order in con.execute(
                    "SELECT * FROM orders WHERE merchant=? ORDER BY sequence", (merchant_id,)
                ).fetchall():
                    if datetime.fromisoformat(order["visible_at"]) > fields["evaluated_at"]:
                        continue
                    status = self._status(con, order["number"])
                    if status in FINISHED_STATUSES:
                        continue
                    orders.append(
                        OpenOrder(
                            company_order_number=order["number"],
                            original_status=status,
                            details=self._current(con, order),
                            observed_at=fields["evaluated_at"],
                        )
                    )
            except (ValidationError, KeyError, TypeError):
                return OpenOrdersResult(
                    **fields,
                    status="invalid_company_data",
                    reason="Synthetic order records are malformed",
                )
            return OpenOrdersResult(**fields, status="found", orders=tuple(orders))

    def report(self, request, status, recorded_at, **values):
        return CompanyOrderChangeResult(
            change_reference=request.change_reference,
            company_order_number=request.company_order_number,
            input_fingerprint=request.fingerprint(),
            status=status,
            recorded_at=recorded_at,
            **values,
        )

    @staticmethod
    def _keep(con, request, result, applied):
        con.execute(
            "INSERT INTO order_changes (reference,number,fingerprint,change,applied,payload) "
            "VALUES (?,?,?,?,?,?)",
            (
                str(request.change_reference),
                request.company_order_number,
                request.fingerprint(),
                request.change.model_dump_json(),
                int(applied),
                result.model_dump_json(),
            ),
        )
        return result

    @staticmethod
    def _update_details(con, order, changed):
        """Keep the coordination view of the order in step with the applied change."""
        row = con.execute(
            "SELECT current,submitted FROM order_details WHERE number=?", (order["number"],)
        ).fetchone()
        if row is None:
            submitted = SimulatedCoordination._submitted_order(order)
            previous = submitted
        else:
            previous = OrderDetails.model_validate_json(row["current"])
            submitted = (
                OrderDetails.model_validate_json(row["submitted"]) if row["submitted"] else previous
            )
        current = OrderDetails(
            customer_name=changed.customer_name,
            customer_phone=changed.customer_phone,
            alternative_phone=previous.alternative_phone if previous else None,
            address=changed.address,
            parcel_description=changed.parcel_description,
            order_price=str(changed.order_price),
            currency=str(changed.currency) if changed.currency else None,
        )
        con.execute(
            "INSERT INTO order_details VALUES (?,?,?) ON CONFLICT(number) DO UPDATE "
            "SET current=excluded.current,submitted=excluded.submitted",
            (
                order["number"],
                current.model_dump_json(),
                submitted.model_dump_json() if submitted else None,
            ),
        )

    def change(self, request, scenario):
        context = request.account_context
        with self.state.transaction(write=True) as con:
            now = self.state.now(con)
            denied = dict(rejection_kind="access_denied", reason="Synthetic access denied")
            if not self.accounts.allows(context, con):
                return self.report(request, "rejected", now, **denied)
            order = self._order(con, request.company_order_number, context.merchant_id, now)
            if order is None:
                return self.report(request, "rejected", now, **denied)
            if scenario.availability != "available":
                return self.report(
                    request, "unknown", now, reason="Synthetic company outcome unavailable"
                )
            kept = con.execute(
                "SELECT fingerprint,payload FROM order_changes WHERE reference=?",
                (str(request.change_reference),),
            ).fetchone()
            if kept is not None:
                if kept["fingerprint"] == request.fingerprint():
                    return CompanyOrderChangeResult.model_validate_json(kept["payload"])
                return self.report(
                    request,
                    "rejected",
                    now,
                    rejection_kind="invalid_input",
                    issues=(
                        _issue(
                            "synthetic_reference_conflict",
                            "Synthetic change reference already binds different inputs",
                        ),
                    ),
                    reason="Synthetic reference conflict",
                )
            status = self._status(con, order["number"])
            if status != CHANGEABLE_STATUS:
                result = self.report(
                    request,
                    "not_allowed",
                    now,
                    original_status=status,
                    reason="Synthetic order is past New Order",
                )
                return self._keep(con, request, result, False)
            current = self._current(con, order)
            if current is None:
                result = self.report(
                    request,
                    "rejected",
                    now,
                    rejection_kind="invalid_input",
                    issues=(
                        _issue(
                            "synthetic_details_unavailable",
                            "Synthetic order has no WASEL details to change",
                        ),
                    ),
                    reason="Synthetic order details unavailable",
                )
                return self._keep(con, request, result, False)
            if scenario.change == "rejected":
                result = self.report(
                    request,
                    "rejected",
                    now,
                    rejection_kind="invalid_input",
                    issues=(synthetic_issue(),),
                    reason="Synthetic change restriction",
                )
                return self._keep(con, request, result, False)
            if scenario.change == "failed":
                result = self.report(request, "failed", now, reason="Synthetic final nonchange")
                return self._keep(con, request, result, False)
            changed = current.changed_by(request.change)
            result = self.report(request, "changed", now, order=changed)
            self._keep(con, request, result, True)
            self._update_details(con, order, changed)
        if scenario.change == "lost_reply":
            return self.report(
                request, "unknown", now, reason="Synthetic change reply lost after applying"
            )
        return result

    def lookup(self, request, scenario):
        original = request.change_request
        fields = dict(
            change_reference=original.change_reference,
            input_fingerprint=request.fingerprint(),
            evaluated_at=self.state.now(),
        )
        with self.state.transaction() as con:
            if not self.accounts.allows(request.account_context, con):
                return CompanyOrderChangeLookupResult(
                    **fields, status="access_denied", reason="Synthetic access denied"
                )
            if scenario.availability != "available":
                status = (
                    "temporarily_unavailable"
                    if scenario.availability == "unavailable"
                    else "invalid_company_data"
                )
                return CompanyOrderChangeLookupResult(
                    **fields, status=status, reason="Synthetic change lookup failure"
                )
            kept = con.execute(
                "SELECT c.fingerprint,c.applied FROM order_changes c JOIN orders o "
                "ON o.number=c.number WHERE c.reference=? AND c.number=? AND o.merchant=?",
                (
                    str(original.change_reference),
                    original.company_order_number,
                    request.account_context.merchant_id,
                ),
            ).fetchone()
        if kept is not None and kept["fingerprint"] == original.fingerprint():
            if kept["applied"]:
                return CompanyOrderChangeLookupResult(**fields, status="applied")
            return CompanyOrderChangeLookupResult(
                **fields,
                status="not_applied",
                reason="Synthetic service recorded a final outcome without the change",
            )
        return CompanyOrderChangeLookupResult(
            **fields,
            status="inconclusive",
            reason="Synthetic evidence is empty or mismatched; the change remains unsettled",
        )
