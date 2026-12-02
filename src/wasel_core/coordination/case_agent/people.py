"""Who the case agent may contact, from the company record and the branch settings.

The merchant (one contact), each person named as a holder (with a contact the company gave),
the staff or manager for a parcel at a branch, the staff of the branch a driver's parcel belongs
to, and the Branch Manager of the delivery branch.
Customers are never on this list (owner: customers talk only to the driver and the merchant).
"""

from wasel_core.coordination.contacts import holder_route
from wasel_core.domain.coordination import CoordinationRole


def reachable(store, case, history, policy) -> tuple:
    found, seen = [], set()

    def add(role, recipient):
        if recipient is not None and recipient.recipient_reference not in seen:
            seen.add(recipient.recipient_reference)
            found.append((role, recipient))

    for participant in store.participants(case.merchant_id, case.case_id):
        if participant.role == CoordinationRole.MERCHANT:
            add(participant.role, store.load_thread(participant.thread_id).recipient)
    # One merchant: the record's contact only when no merchant is in the case yet. A merchant
    # who already wrote (a rejection) is the one to talk to; offering the record's chat number
    # too made the agent write to a second contact (tuning run 4, 2026-11-30).
    if not any(role == CoordinationRole.MERCHANT for role, _ in found):
        add(CoordinationRole.MERCHANT, history.merchant_contact)
    for step in history.steps:
        if step.holder.kind == "person":
            add(CoordinationRole.PARCEL_HOLDER, history.holder_contact(step.sequence))
    route = holder_route(history, policy)
    if route.role is not None and route.role != CoordinationRole.PARCEL_HOLDER:
        add(route.role, route.contact)
    # Owner, 2026-12-02 (run fc5f94e1): when the driver holding the parcel is silent, WASEL asks
    # branch staff where it is (decision table row 8), so the branch on the driver's step is
    # reachable too, not only a branch that holds the parcel.
    current = history.current_step
    if current is not None and current.holder.kind == "person":
        add(CoordinationRole.BRANCH_STAFF, policy.branch_staff_for(current.branch_id))
    branch = history.delivery_branch_id or history.current_step.branch_id
    add(CoordinationRole.BRANCH_MANAGER, policy.branch_manager_for(branch))
    return tuple(found)
