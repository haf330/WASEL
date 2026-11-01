"""Atomic fake creation. No caller workflow, retries, lookup or real-company connection."""

from datetime import timedelta

from wasel_core.domain.cases import OrderSubmission
from wasel_core.domain.creation import CompanyOrderCreationResult
from wasel_core.domain.validation import CompanyValidationIssue
from wasel_runtime.simulator.validation import synthetic_issue


class SimulatedCreation:
    def __init__(self, accounts, state):
        self.accounts = accounts
        self.state = state

    def report(self, request, status, *, reason=None, number=None, issues=(), kind=None):
        return CompanyOrderCreationResult(
            input_fingerprint=request.fingerprint(),
            submission=OrderSubmission(
                status=status,
                submission_reference=request.submission_reference,
                submitted_order=request.order,
                submitted_geo_resolution=request.geo_resolution,
                country_context=request.country_context,
                recorded_at=self.state.now(),
                reason=reason,
            ),
            company_order_number=number,
            rejection_kind=kind,
            issues=issues,
        )

    def create(self, request, scenario):
        with self.state.transaction(write=True) as con:
            if not self.accounts.allows(request.account_context, con):
                return self.report(
                    request,
                    "rejected",
                    reason="Synthetic current access denied",
                    kind="access_denied",
                )
            if scenario.availability != "available":
                return self.report(
                    request, "unknown", reason="Synthetic company outcome unavailable"
                )
            reference = str(request.submission_reference)
            orders = con.execute("SELECT * FROM orders WHERE reference=?", (reference,)).fetchall()
            final = con.execute(
                "SELECT * FROM final_outcomes WHERE reference=?", (reference,)
            ).fetchone()
            existing = orders[0] if orders else final
            if scenario.duplicate_protection and existing is not None:
                if existing["fingerprint"] != request.fingerprint():
                    issue = CompanyValidationIssue(
                        code="synthetic_reference_conflict",
                        message="Synthetic reference already binds different inputs",
                        severity="error",
                    )
                    return self.report(
                        request,
                        "rejected",
                        reason="Synthetic reference conflict",
                        kind="invalid_input",
                        issues=(issue,),
                    )
                if len(orders) > 1:
                    return self.report(
                        request, "unknown", reason="Synthetic duplicate records need investigation"
                    )
                if orders:
                    return self.report(request, "accepted", number=orders[0]["number"])
                return CompanyOrderCreationResult.model_validate_json(final["payload"])
            if scenario.creation in ("failed", "rejected"):
                rejected = scenario.creation == "rejected"
                result = self.report(
                    request,
                    "rejected" if rejected else "failed",
                    reason="Synthetic final noncreation",
                    kind="invalid_input" if rejected else None,
                    issues=(synthetic_issue(),) if rejected else (),
                )
                con.execute(
                    "INSERT OR IGNORE INTO final_outcomes VALUES (?,?,?)",
                    (reference, request.fingerprint(), result.model_dump_json()),
                )
                return result
            epoch = con.execute("SELECT value FROM meta WHERE key='epoch'").fetchone()[0]
            sequence = con.execute("SELECT COALESCE(MAX(sequence),0)+1 FROM orders").fetchone()[0]
            number = f"SIM-{epoch}-{sequence:06d}"
            con.execute(
                "INSERT INTO orders (sequence,number,reference,merchant,fingerprint,request,"
                "visible_at) VALUES (?,?,?,?,?,?,?)",
                (
                    sequence,
                    number,
                    reference,
                    request.order.merchant_id,
                    request.fingerprint(),
                    request.model_dump_json(),
                    (
                        self.state.now(con) + timedelta(seconds=scenario.visibility_delay_seconds)
                    ).isoformat(),
                ),
            )
        if scenario.creation == "lost_reply":
            return self.report(
                request, "unknown", reason="Synthetic success reply lost after creation"
            )
        return self.report(request, "accepted", number=number)
