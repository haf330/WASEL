"""Who the case agent may contact, from the company record and the branch settings.

The merchant, each person named as a holder (with a contact the company gave), the staff or
manager for a parcel at a branch, and the Branch Manager of the delivery branch. Customers are
never on this list (owner: customers talk only to the driver and the merchant).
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
    add(CoordinationRole.MERCHANT, history.merchant_contact)
    for step in history.steps:
        if step.holder.kind == "person":
            add(CoordinationRole.PARCEL_HOLDER, history.holder_contact(step.sequence))
    route = holder_route(history, policy)
    if route.role is not None and route.role != CoordinationRole.PARCEL_HOLDER:
        add(route.role, route.contact)
    branch = history.delivery_branch_id or history.current_step.branch_id
    add(CoordinationRole.BRANCH_MANAGER, policy.branch_manager_for(branch))
    return tuple(found)
