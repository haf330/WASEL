"""Bookkeeping for actual effects and reusable tool observations."""

from wasel_core.coordination.investigation.evidence import version
from wasel_core.domain.coordination import CommitmentState, OutboundState


class ProgressMixin:
    def _check_version(self, tools):
        return version(
            {
                "details": getattr(tools, "open_detail_values", None),
                "sent_fields": tools.confirm_values,
                "history": tools.history.model_dump(mode="json", exclude={"observed_at"}),
            }
        )

    def _cached_checks(self, tools):
        latest = {
            e.data["tool"]: {**e.data, "read_at": e.recorded_at}
            for e in self._events(tools, "open_check")
            if not e.data.get("refused") and not e.data.get("reused")
        }
        current = self._check_version(tools)
        return {tool: data for tool, data in latest.items() if data.get("input_version") == current}

    async def _send(
        self, case, tools, role, holder_step, written, kind, asks_to_act=None, *, after=None
    ):
        tools.open_last_send = None
        problems = await super()._send(
            case, tools, role, holder_step, written, kind, asks_to_act, after=after
        )
        sent = tools.open_last_send
        if not problems and sent is not None and sent.state != OutboundState.SENT:
            self._trace(
                case,
                "open_send_issue",
                message_id=str(sent.message_id),
                thread_id=str(sent.thread_id),
                state=sent.state.value,
            )
            tools.store.flag_case(
                tools.merchant_id, case.case_id, reason="send_outcome_unresolved", at=tools.clock()
            )
            # M219 (owner, 2026-11-27, "Keep working"): staff resolve the send; the case goes on.
            outcome = (
                "This message was not delivered, so this person has not seen it"
                if sent.state == OutboundState.FAILED
                else "Delivery of this message is unconfirmed, so this person may not have seen it"
            )
            return [
                f"{outcome}; it is not recorded as asked. Staff are told and will deal with the "
                "message, so it is no reason to hand the case over. Carry on with anyone else who "
                "can help, and if you report, say this person could not be reached because the "
                "message was not delivered or confirmed."
            ]
        return problems

    async def _run(self, tools, action):
        if action.tool == "close_case" and action.basis == "manager":
            messages = tools._messages()
            index = action.message_number
            source = messages[index - 1] if index and 0 < index <= len(messages) else None
            proposal = tools._proposal()
            if (
                source
                and proposal
                and source.message_id == proposal.decision_message_id
                and any(
                    r.state != CommitmentState.WILL_APPLY and r.proposal_id == proposal.proposal_id
                    for r in tools.store.case_commitments(tools.merchant_id, tools.case.case_id)
                )
            ):
                return None, [
                    "Required follow-through is unresolved or refused. The original decision "
                    "cannot close the case."
                ]
        return await super()._run(tools, action)
