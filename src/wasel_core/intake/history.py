"""Build business history from accepted state, never from proposed model values."""

from wasel_core.domain.order_history import ConfirmedOrderHistory, HistorySummary
from wasel_core.intake.semantic import _changes


def remember_summary(flow):
    review = flow.review()
    if review is None or review.summary is None:
        return
    summary = HistorySummary(
        order=review.request.order,
        message=review.summary,
        prepared_at=review.summary_prepared_at,
        send_result=review.send_result,
    )
    for index, prior in enumerate(flow.summary_history):
        if prior.message.message_reference == summary.message.message_reference:
            # A prepared send may later acquire its acknowledgement.
            if prior.message != summary.message or prior.order != summary.order:
                raise ValueError("summary reference reused for changed content")
            flow.summary_history[index] = summary
            return
    flow.summary_history.append(summary)


def confirmed_history(flow):
    review = flow.review()
    flow.confirmation_evidence()
    changes = []
    # The approving burst is kept whole: a later message may qualify an earlier one.
    needed = {flow.active_message, *flow.intake.current_messages}
    for raw, delta in zip(flow.intake.trace, _changes(flow.intake.trace), strict=True):
        for change in delta["changes"]:
            evidence = change["evidence"] or []
            needed.update(quote["message_id"] for quote in evidence)
            changes.append(
                dict(
                    change,
                    evidence=evidence,
                    revision=delta["revision"],
                    applied_at=raw.get("applied_at"),
                )
            )
    sources = [
        {
            "message_id": message["id"],
            "text": message["text"],
            "received_at": message.get("occurred_at"),
        }
        for message in flow.intake.transcript
        # Order changes: the shown company order is the source of the details not changed.
        if (message["role"] == "merchant" or message.get("source") == "company_order")
        and message["id"] in needed
    ]
    return ConfirmedOrderHistory(
        key=review.key,
        conversation_id=flow.conversation_id,
        actor_id=flow.intake.account.actor_id,
        changes=changes,
        sources=sources,
        summaries=flow.summary_history,
        confirmation=review.confirmation,
        reply=review.reply,
        approval_message_id=flow.active_message,
        complete=flow.history_complete,
    )
