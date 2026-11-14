"""Timeline-bound holder contacts. Staff mappings are deployment assumptions (T009)."""

from dataclasses import dataclass

from wasel_core.domain.coordination import CoordinationRole
from wasel_core.domain.messaging import MessageRecipient


@dataclass(frozen=True)
class HolderRoute:
    role: CoordinationRole | None
    contact: MessageRecipient | None
    step_sequence: int


def holder_route(history, policy, step_sequence=None) -> HolderRoute:
    step = (
        history.current_step
        if step_sequence is None
        else next((step for step in history.steps if step.sequence == step_sequence), None)
    )
    if step is None:
        return HolderRoute(None, None, step_sequence or 0)
    if step.holder.kind == "person":
        return HolderRoute(
            CoordinationRole.PARCEL_HOLDER, history.holder_contact(step.sequence), step.sequence
        )
    if step.holder.kind in ("branch", "virtual") and step == history.current_step:
        staff = policy.branch_staff_for(step.branch_id)
        if staff is not None:
            return HolderRoute(CoordinationRole.BRANCH_STAFF, staff, step.sequence)
        return HolderRoute(
            CoordinationRole.BRANCH_MANAGER,
            policy.branch_manager_for(step.branch_id),
            step.sequence,
        )
    return HolderRoute(None, None, step.sequence)
