"""Fake company pickup reads; synthetic statuses are not Talabetak rules."""

from datetime import datetime

from wasel_core.domain.pickup import (
    AwaitingPickupOrder,
    AwaitingPickupOrdersResult,
    MerchantPickupProfile,
    MerchantPickupProfileResult,
)


class SimulatedPickup:
    def __init__(self, accounts, state):
        self.accounts = accounts
        self.state = state

    def _failure(self, request, scenario, con):
        if not self.accounts.allows(request.account_context, con):
            return "access_denied", "Synthetic access denied"
        if scenario.availability == "unavailable":
            return "temporarily_unavailable", "Synthetic pickup read failure"
        if scenario.availability == "invalid_data":
            return "invalid_company_data", "Synthetic pickup read failure"
        return None

    def _fields(self, request, con):
        return dict(
            merchant_id=request.account_context.merchant_id,
            input_fingerprint=request.fingerprint(),
            evaluated_at=self.state.now(con),
        )

    def profile(self, request, scenario):
        merchant_id = request.account_context.merchant_id
        with self.state.transaction() as con:
            fields = self._fields(request, con)
            failure = self._failure(request, scenario, con)
            if failure:
                return MerchantPickupProfileResult(**fields, status=failure[0], reason=failure[1])
            merchant = next(
                (m for m in self.accounts.catalog.merchants if m.merchant_id == merchant_id), None
            )
            if merchant is None or merchant.pickup is None:
                return MerchantPickupProfileResult(
                    **fields,
                    status="no_information",
                    reason="Synthetic merchant has no pickup profile",
                )
            return MerchantPickupProfileResult(
                **fields,
                status="found",
                profile=MerchantPickupProfile(
                    merchant_id=merchant_id,
                    pickup_address=merchant.pickup.pickup_address,
                    pickup_branch_id=merchant.pickup.pickup_branch_id,
                    observed_at=fields["evaluated_at"],
                    source_reference="simulator:merchant-fixture",
                ),
            )

    def awaiting(self, request, scenario):
        with self.state.transaction() as con:
            fields = self._fields(request, con)
            failure = self._failure(request, scenario, con)
            if failure:
                return AwaitingPickupOrdersResult(**fields, status=failure[0], reason=failure[1])
            rows = [
                row
                for row in con.execute(
                    "SELECT number,pickup_status,visible_at FROM orders WHERE merchant=? "
                    "AND pickup_status='awaiting_pickup' ORDER BY sequence",
                    (fields["merchant_id"],),
                )
                if datetime.fromisoformat(row["visible_at"]) <= fields["evaluated_at"]
            ]
            return AwaitingPickupOrdersResult(
                **fields,
                status="found",
                orders=tuple(
                    AwaitingPickupOrder(
                        company_order_number=row["number"],
                        original_status=row["pickup_status"],
                        observed_at=fields["evaluated_at"],
                    )
                    for row in rows
                ),
            )
