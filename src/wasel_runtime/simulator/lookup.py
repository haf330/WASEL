"""Read-only fake correlation; empty/hidden/multiple matches stay inconclusive."""

from datetime import datetime

from wasel_core.domain.lookup import CompanyOrderLookupResult


class SimulatedLookup:
    def __init__(self, accounts, state):
        self.accounts = accounts
        self.state = state

    def lookup(self, request, scenario):
        original = request.creation_request
        fields = dict(
            submission_reference=original.submission_reference,
            input_fingerprint=request.fingerprint(),
            evaluated_at=self.state.now(),
        )
        with self.state.transaction() as con:
            if not self.accounts.allows(request.account_context, con):
                return CompanyOrderLookupResult(
                    **fields, status="access_denied", reason="Synthetic access denied"
                )
            if scenario.availability != "available":
                status = (
                    "temporarily_unavailable"
                    if scenario.availability == "unavailable"
                    else "invalid_company_data"
                )
                return CompanyOrderLookupResult(
                    **fields, status=status, reason="Synthetic lookup failure"
                )
            rows = con.execute(
                "SELECT * FROM orders WHERE reference=? AND merchant=?",
                (str(original.submission_reference), original.order.merchant_id),
            ).fetchall()
            if len(rows) == 1 and rows[0]["fingerprint"] == original.fingerprint():
                if datetime.fromisoformat(rows[0]["visible_at"]) <= self.state.now(con):
                    return CompanyOrderLookupResult(
                        **fields, status="found", company_order_number=rows[0]["number"]
                    )
            if not rows:
                final = con.execute(
                    "SELECT * FROM final_outcomes WHERE reference=? AND fingerprint=?",
                    (str(original.submission_reference), original.fingerprint()),
                ).fetchone()
                if final:
                    return CompanyOrderLookupResult(
                        **fields,
                        status="not_created",
                        reason=(
                            "Synthetic service recorded final completed noncreation; "
                            "no pending create remains"
                        ),
                    )
        return CompanyOrderLookupResult(
            **fields,
            status="inconclusive",
            reason=(
                "Synthetic evidence is empty, delayed, mismatched or multiple; "
                "creation remains unsettled"
            ),
        )
