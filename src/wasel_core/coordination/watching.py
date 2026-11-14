"""Delay card selection and durable quiet-wait state (M80/M82)."""


def is_cancellation(store, case):
    return case.trigger == "rejected_cancellation" or any(
        t.trigger == "rejected_cancellation"
        for t in store.case_triggers(case.merchant_id, case.case_id)
    )


def is_watching(store, case):
    current = store.load_case(case.merchant_id, case.case_id)
    return bool(
        current.is_open
        and current.delay_watch
        and not current.delay_report_required
        and not is_cancellation(store, current)
        and not store.case_proposals(case.merchant_id, case.case_id)
    )


def cancellation_opening(tools):
    references = {
        t.trigger_reference
        for t in tools.store.case_triggers(tools.merchant_id, tools.case.case_id)
        if t.trigger == "rejected_cancellation"
    }
    return next(
        c
        for c in tools._claims()
        if c.role == "merchant" and c.statement.source_reference in references
    )
