"""Fake order timelines and CRM rejections. Statuses and rules here are ours, not Talabetak's.

Modelled on the anonymized patterns in the Stage 4 decisions file. Which steps exist, how the
counts are derived, and a rejection needing a current `Request Cancel` are working assumptions
(T009). A rejection adds no step: the order changes only when staff add one. Current and
first-submitted order details are invented, and whether the company can supply them is unverified.
"""

import json
from datetime import datetime
from uuid import uuid4

from pydantic import ValidationError

from wasel_core.domain.coordination import CancellationRejection, CancellationRejectionsResult
from wasel_core.domain.coordination_reads import (
    ActiveCoordinationOrder,
    ActiveCoordinationOrdersResult,
    DelayEvent,
    DelayEventsResult,
)
from wasel_core.domain.logistics import (
    CompanyOrderDetails,
    CompanyOrderDetailsResult,
    CompanyOrderHistory,
    CompanyOrderHistoryResult,
    OrderDetails,
    OrderStep,
    detail_label,
)

STEP_STATUSES = (
    "New Order",
    "In Warehouse",
    "Transfer",
    "Picked Up",
    "Delayed",
    "Request Cancel",
    "Cancel Confirmed",
    "Canceled",
    "In Return",
    "Returned",
    "Delivered",
    "Delivered & Return",
    "Paid",
)
# The September 2026 export records warehouse and return custody as `Picked Up` with detail
# `In Warehouse` / `In Return`, and a new attempt as `Picked Up` with detail `To Be Delivered`.
# Older stories still use `In Warehouse` and `In Return` as statuses; both shapes are accepted.
# Status and detail are stored as given and never merged.

# Outcomes on the record, as in the approved decision table (2026-12-01). The real-order replay
# (2026-12-01) found that ending clocks only when the latest non-Paid step was Delivered, Returned
# or Canceled kept the 72 h clocks running on 481 settled September orders: an exchange already
# delivered or a cancel already confirmed while the parcel went back.
OUTCOMES = ("Delivered", "Delivered & Return", "Canceled", "Cancel Confirmed", "Returned")


def settled(steps) -> bool:
    """Our assumption: an order is finished once an outcome is recorded, unless a later delay or
    new delivery attempt reopens it (rare in September: a few orders, each later settled again).
    Paid and return steps after the outcome do not reopen it."""
    last = max((i for i, s in enumerate(steps) if s.status in OUTCOMES), default=None)
    if last is None:
        return False
    return not any(
        s.status == "Delayed"
        or (s.status == "Picked Up" and detail_label(s.detail) == "To Be Delivered")
        for s in steps[last + 1 :]
    )


def _holder_contacts(steps):
    """Our assumption: a person holder is reachable at an invented address from their reference."""
    references = dict.fromkeys(s.holder.reference for s in steps if s.holder.kind == "person")
    return tuple(
        {
            "reference": reference,
            "recipient": {"channel": "whatsapp", "recipient_reference": f"synthetic:{reference}"},
        }
        for reference in references
    )


class SimulatedCoordination:
    def __init__(self, accounts, state):
        self.accounts = accounts
        self.state = state
        # Story time windows (start, end) when order records cannot be read (scorecard stories).
        self.outages: list[tuple[datetime, datetime]] = []

    def set_outages(self, windows) -> None:
        """Order history and details reads fail while the simulator's clock is in a window."""
        self.outages = [(start, end) for start, end in windows]

    def _steps(self, con, number):
        rows = con.execute(
            "SELECT payload FROM order_steps WHERE number=? ORDER BY sequence", (number,)
        )
        return tuple(OrderStep.model_validate_json(row["payload"]) for row in rows)

    def _order(self, con, number):
        row = con.execute("SELECT * FROM orders WHERE number=?", (number,)).fetchone()
        if row is None:
            raise ValueError("unknown synthetic order number")
        return row

    def add_step(
        self,
        number,
        status,
        *,
        holder,
        detail=None,
        assigner=None,
        reason=None,
        branch_id=None,
        at: datetime | None = None,
    ) -> OrderStep:
        if status not in STEP_STATUSES:
            raise ValueError("unknown synthetic step status")
        with self.state.transaction(write=True) as con:
            self._order(con, number)
            steps = self._steps(con, number)
            step = OrderStep(
                sequence=len(steps) + 1,
                status=status,
                detail=detail,
                holder=holder,
                assigner=assigner,
                occurred_at=at or self.state.now(con),
                reason=reason,
                branch_id=branch_id,
            )
            if steps and step.occurred_at < steps[-1].occurred_at:
                raise ValueError("a step cannot precede the order's latest step")
            con.execute(
                "INSERT INTO order_steps (number,sequence,payload) VALUES (?,?,?)",
                (number, step.sequence, step.model_dump_json()),
            )
            return step

    def set_delivery_branch(self, number, branch_id) -> None:
        with self.state.transaction(write=True) as con:
            self._order(con, number)
            con.execute("UPDATE orders SET delivery_branch=? WHERE number=?", (branch_id, number))

    def set_order_details(self, number, current, submitted=None) -> None:
        """Set the record, and what the merchant first submitted when it should differ."""
        current = OrderDetails.model_validate(current)
        submitted = OrderDetails.model_validate(submitted) if submitted is not None else None
        with self.state.transaction(write=True) as con:
            self._order(con, number)
            con.execute(
                "INSERT INTO order_details VALUES (?,?,?) ON CONFLICT(number) DO UPDATE "
                "SET current=excluded.current,submitted=excluded.submitted",
                (
                    number,
                    current.model_dump_json(),
                    submitted.model_dump_json() if submitted else None,
                ),
            )

    @staticmethod
    def _submitted_order(order):
        """The order WASEL submitted, for orders created through the creation route."""
        try:
            draft = json.loads(order["request"]).get("order")
        except ValueError:
            return None
        if not draft:
            return None
        return OrderDetails(
            customer_name=draft["customer_name"],
            customer_phone=draft["customer_phone"],
            alternative_phone=draft.get("alternative_phone"),
            address=draft.get("clarified_address") or draft["original_address"],
            parcel_description=draft.get("parcel_description"),
            order_price=str(draft["order_price"]),
            currency=draft.get("currency"),
            special_instructions=draft.get("special_instructions"),
        )

    def reject_cancellation(self, number, merchant_reply, contact_reference):
        """Record the simulated CRM event for the order's current cancel request, once."""
        with self.state.transaction(write=True) as con:
            order = self._order(con, number)
            steps = self._steps(con, number)
            if not steps or steps[-1].status != "Request Cancel":
                raise ValueError("synthetic order has no current cancel request")
            if con.execute(
                "SELECT 1 FROM cancellation_rejections WHERE number=? AND step_sequence=?",
                (number, steps[-1].sequence),
            ).fetchone():
                raise ValueError("this synthetic cancel request was already rejected")
            sequence = con.execute(
                "SELECT COALESCE(MAX(sequence),0)+1 FROM cancellation_rejections"
            ).fetchone()[0]
            event = CancellationRejection(
                event_reference=f"sim-crm:{uuid4()}",
                sequence=sequence,
                company_order_number=number,
                merchant_id=order["merchant"],
                step_sequence=steps[-1].sequence,
                merchant_reply=merchant_reply,
                merchant_contact={"channel": "whatsapp", "recipient_reference": contact_reference},
                occurred_at=self.state.now(con),
                source_reference="simulator:crm-rejection",
            )
            con.execute(
                "INSERT INTO cancellation_rejections VALUES (?,?,?,?,?,?)",
                (
                    event.sequence,
                    event.event_reference,
                    number,
                    event.merchant_id,
                    event.step_sequence,
                    event.model_dump_json(),
                ),
            )
            return event

    def _failure(self, request, scenario, con, *, order_read=False):
        if not self.accounts.allows(request.account_context, con):
            return "access_denied", "Synthetic access denied"
        if order_read and any(start <= self.state.now(con) < end for start, end in self.outages):
            return "temporarily_unavailable", "Synthetic company system outage"
        if scenario.availability == "unavailable":
            return "temporarily_unavailable", "Synthetic coordination read failure"
        if scenario.availability == "invalid_data":
            return "invalid_company_data", "Synthetic coordination read failure"
        return None

    def history(self, request, scenario):
        number = request.company_order_number
        with self.state.transaction() as con:
            fields = dict(
                company_order_number=number,
                input_fingerprint=request.fingerprint(),
                evaluated_at=self.state.now(con),
            )
            failure = self._failure(request, scenario, con, order_read=True)
            if failure:
                return CompanyOrderHistoryResult(**fields, status=failure[0], reason=failure[1])
            order = con.execute(
                "SELECT * FROM orders WHERE number=? AND merchant=?",
                (number, request.account_context.merchant_id),
            ).fetchone()
            no_information = CompanyOrderHistoryResult(
                **fields, status="no_information", reason="Synthetic order has no step history"
            )
            if (
                order is None
                or datetime.fromisoformat(order["visible_at"]) > fields["evaluated_at"]
            ):
                return no_information
            try:
                steps = self._steps(con, number)
                if not steps:
                    return no_information
                return CompanyOrderHistoryResult(
                    **fields,
                    status="found",
                    history=CompanyOrderHistory(
                        company_order_number=number,
                        merchant_id=order["merchant"],
                        delivery_branch_id=order["delivery_branch"],
                        holder_contacts=_holder_contacts(steps),
                        merchant_contact=next(
                            (
                                m.coordination_contact
                                for m in self.accounts.catalog.merchants
                                if m.merchant_id == order["merchant"]
                            ),
                            None,
                        ),
                        steps=steps,
                        delay_count=sum(step.status == "Delayed" for step in steps),
                        request_cancel_count=sum(step.status == "Request Cancel" for step in steps),
                        observed_at=fields["evaluated_at"],
                        source_reference="simulator:order-steps",
                    ),
                )
            except ValidationError:
                return CompanyOrderHistoryResult(
                    **fields,
                    status="invalid_company_data",
                    reason="Synthetic order steps are malformed",
                )

    def details(self, request, scenario):
        number = request.company_order_number
        with self.state.transaction() as con:
            fields = dict(
                company_order_number=number,
                input_fingerprint=request.fingerprint(),
                evaluated_at=self.state.now(con),
            )
            failure = self._failure(request, scenario, con, order_read=True)
            if failure:
                return CompanyOrderDetailsResult(**fields, status=failure[0], reason=failure[1])
            order = con.execute(
                "SELECT * FROM orders WHERE number=? AND merchant=?",
                (number, request.account_context.merchant_id),
            ).fetchone()
            no_information = CompanyOrderDetailsResult(
                **fields, status="no_information", reason="Synthetic order has no details"
            )
            if (
                order is None
                or datetime.fromisoformat(order["visible_at"]) > fields["evaluated_at"]
            ):
                return no_information
            row = con.execute(
                "SELECT current,submitted FROM order_details WHERE number=?", (number,)
            ).fetchone()
            try:
                if row is not None:
                    current = OrderDetails.model_validate_json(row["current"])
                    submitted = (
                        OrderDetails.model_validate_json(row["submitted"])
                        if row["submitted"]
                        else None
                    )
                else:
                    current = submitted = self._submitted_order(order)
                    if current is None:
                        return no_information
                return CompanyOrderDetailsResult(
                    **fields,
                    status="found",
                    details=CompanyOrderDetails(
                        company_order_number=number,
                        merchant_id=order["merchant"],
                        current=current,
                        originally_submitted=submitted,
                        observed_at=fields["evaluated_at"],
                        source_reference="simulator:order-details",
                    ),
                )
            except (ValidationError, KeyError, TypeError):
                return CompanyOrderDetailsResult(
                    **fields,
                    status="invalid_company_data",
                    reason="Synthetic order details are malformed",
                )

    def rejections(self, request, scenario):
        merchant_id = request.account_context.merchant_id
        with self.state.transaction() as con:
            fields = dict(
                merchant_id=merchant_id,
                input_fingerprint=request.fingerprint(),
                evaluated_at=self.state.now(con),
            )
            failure = self._failure(request, scenario, con)
            if failure:
                return CancellationRejectionsResult(**fields, status=failure[0], reason=failure[1])
            rows = con.execute(
                "SELECT payload FROM cancellation_rejections WHERE merchant=? AND sequence>? "
                "ORDER BY sequence",
                (merchant_id, request.after_sequence),
            ).fetchall()
            try:
                events = tuple(
                    CancellationRejection.model_validate_json(row["payload"]) for row in rows
                )
            except ValidationError:
                return CancellationRejectionsResult(
                    **fields,
                    status="invalid_company_data",
                    reason="Synthetic rejection events are malformed",
                )
            return CancellationRejectionsResult(**fields, status="found", events=events)

    def delays(self, request, scenario):
        """Reuse persisted step IDs as a stable event cursor, including pre-existing steps."""
        merchant = request.account_context.merchant_id
        with self.state.transaction() as con:
            fields = dict(
                merchant_id=merchant,
                input_fingerprint=request.fingerprint(),
                evaluated_at=self.state.now(con),
            )
            failure = self._failure(request, scenario, con)
            if failure:
                return DelayEventsResult(**fields, status=failure[0], reason=failure[1])
            rows = con.execute(
                "SELECT s.id,s.number,s.sequence,s.payload,o.visible_at FROM order_steps s "
                "JOIN orders o ON o.number=s.number WHERE o.merchant=? AND s.id>? ORDER BY s.id",
                (merchant, request.after_sequence),
            )
            try:
                events = []
                for row in rows:
                    # Stop at a hidden order so a later cursor cannot skip its delay.
                    if datetime.fromisoformat(row["visible_at"]) > fields["evaluated_at"]:
                        break
                    step = OrderStep.model_validate_json(row["payload"])
                    if step.sequence != row["sequence"]:
                        raise ValueError("step sequence does not match its stored identity")
                    if step.status == "Delayed":
                        events.append(
                            DelayEvent(
                                event_reference=f"sim-delay:{row['number']}:{row['sequence']}",
                                sequence=row["id"],
                                company_order_number=row["number"],
                                merchant_id=merchant,
                                step=step,
                                source_reference="simulator:order-steps",
                            )
                        )
                return DelayEventsResult(**fields, status="found", events=tuple(events))
            except ValueError:
                return DelayEventsResult(
                    **fields,
                    status="invalid_company_data",
                    reason="Synthetic delay steps are malformed",
                )

    def active_orders(self, request, scenario):
        """Our assumptions: first warehouse custody registers; a recorded outcome ends clocks
        (`settled`). No step/branch means missing clock inputs, never a guessed value.
        """
        merchant = request.account_context.merchant_id
        with self.state.transaction() as con:
            fields = dict(
                merchant_id=merchant,
                input_fingerprint=request.fingerprint(),
                evaluated_at=self.state.now(con),
            )
            failure = self._failure(request, scenario, con)
            if failure:
                return ActiveCoordinationOrdersResult(
                    **fields, status=failure[0], reason=failure[1]
                )
            rows = con.execute(
                "SELECT * FROM orders WHERE merchant=? ORDER BY sequence", (merchant,)
            ).fetchall()
            try:
                orders = []
                for order in rows:
                    if datetime.fromisoformat(order["visible_at"]) > fields["evaluated_at"]:
                        continue
                    steps = self._steps(con, order["number"])
                    if steps:
                        # Validate ordering as well as each individual step.
                        history = CompanyOrderHistory(
                            company_order_number=order["number"],
                            merchant_id=merchant,
                            steps=steps,
                            delay_count=sum(s.status == "Delayed" for s in steps),
                            request_cancel_count=sum(s.status == "Request Cancel" for s in steps),
                            observed_at=fields["evaluated_at"],
                            source_reference="simulator:order-steps",
                        )
                        steps = history.steps
                    if settled(steps):
                        continue
                    registered = next(
                        (
                            s
                            for s in steps
                            if s.status == "In Warehouse"
                            or (
                                s.status == "Picked Up" and detail_label(s.detail) == "In Warehouse"
                            )
                        ),
                        None,
                    )
                    orders.append(
                        ActiveCoordinationOrder(
                            company_order_number=order["number"],
                            merchant_id=merchant,
                            first_registered_at=registered.occurred_at if registered else None,
                            delivery_branch_id=order["delivery_branch"],
                            current_step=steps[-1] if steps else None,
                            source_reference="simulator:order-steps",
                        )
                    )
                return ActiveCoordinationOrdersResult(
                    **fields, status="found", orders=tuple(orders)
                )
            except ValueError:
                return ActiveCoordinationOrdersResult(
                    **fields,
                    status="invalid_company_data",
                    reason="Synthetic active order data is malformed",
                )
