"""One catalog of failures (tracing step 1, owner, 2026-11-20).

Every failure WASEL raises today keeps its own raw code; this module names it once as
`layer.reason`, with a plain sentence, whether it is usually temporary, and who acts. Tracing
(step 2) records the catalog code beside the raw one, so the dashboard can say where a failure
came from and group failures by part of the system. Nothing here changes behaviour.

`RAW` maps (source, raw code) to a catalog code. A test scans the source for raw codes and
fails when one has no mapping, so a new failure cannot appear unnamed.
"""

from dataclasses import dataclass
from enum import StrEnum


class Who(StrEnum):
    """Who acts when this failure happens."""

    NOBODY = "nobody"  # handled as designed; no one needs to do anything
    RETRY = "retry"  # WASEL tries again by itself
    STAFF = "staff"  # a person on the operations side should look
    US = "us"  # setup, settings or code need fixing


class Source(StrEnum):
    """Where a raw code comes from."""

    DEPENDENCY = "dependency"  # DependencyFailure(code)
    LIMIT = "limit"  # LimitReached(code)
    CASE_FLAG = "case_flag"  # a coordination case flagged for a person
    WAKE = "wake"  # a coordination wake that failed or stalled
    JOB_STOP = "job_stop"  # a confirmed-order job that stopped
    SEND = "send"  # an outgoing message's final state
    EXCEPTION = "exception"  # an error class whose message is free text
    REFUSAL = "refusal"  # M157: a coordination agent action refused by a rule, by fixed code


@dataclass(frozen=True)
class Failure:
    code: str  # "layer.reason"
    sentence: str
    temporary: bool
    who: Who

    @property
    def layer(self) -> str:
        return self.code.split(".", 1)[0]


LAYERS = (
    "config",  # settings and credentials
    "model_provider",  # the model service (OpenRouter and the providers behind it)
    "model",  # a model's answer itself
    "limits",  # our own call, time and spending limits
    "geography",  # map and place evidence (Google)
    "company_api",  # the company's system
    "channel",  # sending and receiving messages (WhatsApp, Frinzo)
    "storage",  # our database
    "agent",  # the coordination agent's own work
    "case",  # a coordination case that needs a person
    "order_job",  # a confirmed order being sent to the company
    "conversation",  # a person's chat turn
    "guard",  # a safety check that refused an action, as designed
    "action",  # M157: a coordination agent action a rule refused, as designed; it chooses again
    "operations",  # an action taken on the operations page
    "unknown",
)

_F = Failure
_ENTRIES = (
    # Settings and credentials.
    _F("config.missing_credentials", "A needed key is not set.", False, Who.US),
    _F("config.no_branch_manager", "No Branch Manager is set for this branch.", False, Who.US),
    _F("config.usage_ledger_unavailable", "The spending ledger cannot be read.", False, Who.US),
    # The model service.
    _F("model_provider.unavailable", "The model service is busy or down.", True, Who.RETRY),
    _F("model_provider.timeout", "The model service did not answer in time.", True, Who.RETRY),
    _F(
        "model_provider.bad_response",
        "The model service sent an answer we cannot read.",
        True,
        Who.RETRY,
    ),
    _F(
        "model_provider.unexpected_route",
        "The answer came from a model or provider we did not choose.",
        False,
        Who.US,
    ),
    _F(
        "model_provider.access_denied",
        "The model service refused our key or request.",
        False,
        Who.US,
    ),
    _F(
        "model_provider.request_too_large",
        "Our request or its answer was larger than allowed.",
        False,
        Who.US,
    ),
    _F(
        "model_provider.request_unsupported",
        "The provider does not support this request right now.",
        True,
        Who.RETRY,
    ),
    # The model's answer.
    _F("model.refused", "The model refused to answer.", True, Who.RETRY),
    _F(
        "model.output_invalid",
        "The model's answer did not match what we asked for.",
        True,
        Who.RETRY,
    ),
    # Our limits.
    _F("limits.call_limit", "A step used all the model or lookup calls allowed.", False, Who.STAFF),
    _F("limits.time_limit", "A step used all the time allowed.", True, Who.RETRY),
    _F("limits.budget_exhausted", "The spending allowance is used up.", False, Who.US),
    # Map and place evidence.
    _F("geography.unavailable", "The map service did not answer in time.", True, Who.RETRY),
    _F(
        "geography.invalid_evidence",
        "The map service's answer could not be trusted or matched.",
        True,
        Who.RETRY,
    ),
    _F(
        "geography.access_denied",
        "The map service refused our key or request.",
        False,
        Who.US,
    ),
    _F(
        "geography.bad_response",
        "The map service sent an answer we cannot read.",
        True,
        Who.RETRY,
    ),
    _F(
        "geography.unsupported_link",
        "A map link or pin we cannot read; the person is asked instead.",
        False,
        Who.NOBODY,
    ),
    _F(
        "geography.outside_or_unverified",
        "The place could not be confirmed inside Lebanon.",
        False,
        Who.NOBODY,
    ),
    # The company's system.
    _F("company_api.read_failed", "The company's record could not be read.", True, Who.RETRY),
    # Sending messages.
    _F("channel.send_failed", "A message could not be sent.", False, Who.STAFF),
    _F(
        "channel.delivery_unknown",
        "A message may or may not have arrived; it is never resent by itself.",
        False,
        Who.STAFF,
    ),
    _F("channel.uncertain", "The channel's answer about a send was unclear.", False, Who.STAFF),
    # Our database.
    _F("storage.failure", "The database could not be read or written.", False, Who.US),
    _F("storage.unavailable", "The database was busy; the work is tried again.", True, Who.RETRY),
    _F("storage.conflict", "Two writes clashed; the work is tried again.", True, Who.RETRY),
    _F("storage.invalid_data", "Saved data failed its own checks.", False, Who.US),
    _F("storage.not_found", "A saved record that should exist was not found.", False, Who.STAFF),
    _F(
        "storage.commit_unknown",
        "We cannot tell whether a database write was saved.",
        False,
        Who.STAFF,
    ),
    # The coordination agent's work.
    _F("agent.wake_failed", "The agent's turn failed and will be tried again.", True, Who.RETRY),
    _F(
        "agent.actions_refused",
        "The agent's chosen actions were refused three times in a row.",
        False,
        Who.STAFF,
    ),
    _F("agent.step_limit", "The agent used all its steps in one turn.", False, Who.STAFF),
    _F(
        "agent.nothing_to_wait_for",
        "The agent chose to wait with nothing pending.",
        False,
        Who.STAFF,
    ),
    _F(
        "agent.decision_not_recorded",
        "The manager's decision could not be saved.",
        True,
        Who.RETRY,
    ),
    _F(
        "agent.action_refused",
        "One of the agent's actions was refused by a rule; it chooses again.",
        False,
        Who.NOBODY,
    ),
    # Coordination cases that need a person.
    _F("case.agent_stalled", "The agent could not move the case forward.", False, Who.STAFF),
    _F("case.wake_failed", "The case failed repeatedly and needs a person.", False, Who.STAFF),
    _F(
        "case.company_unreachable",
        "The company record cannot be read; WASEL waits and assumes nothing until it is back.",
        True,
        Who.RETRY,
    ),
    _F("case.manager_silent", "The Branch Manager has not answered the report.", False, Who.STAFF),
    _F(
        "case.staff_decision_unclear",
        "The agent read the decision staff recorded differently; nobody was told.",
        False,
        Who.STAFF,
    ),
    _F("case.no_merchant_contact", "There is no contact for the merchant.", False, Who.STAFF),
    # M156: the points design's safety stop, 8 questions in a case before the report.
    _F(
        "case.question_limit",
        "The case reached its question limit before a report.",
        False,
        Who.STAFF,
    ),
    _F(
        "case.no_reachable_holder",
        "Nobody holding the parcel can be reached.",
        False,
        Who.STAFF,
    ),
    _F("case.proposal_not_sent", "The report could not be sent.", False, Who.STAFF),
    _F(
        "case.send_outcome_unresolved",
        "A case message may or may not have arrived.",
        False,
        Who.STAFF,
    ),
    _F(
        "case.follow_through_refused",
        "Someone said they will not do what the manager decided.",
        False,
        Who.STAFF,
    ),
    _F(
        "case.follow_through_silent",
        "Someone did not answer whether they will do what the manager decided.",
        False,
        Who.STAFF,
    ),
    _F("case.handed_off", "The agent handed the case to a person.", False, Who.STAFF),
    # Confirmed orders sent to the company.
    _F(
        "order_job.stopped_while_sending",
        "The service stopped while sending the result message.",
        False,
        Who.STAFF,
    ),
    _F(
        "order_job.delivery_unconfirmed",
        "The result message was sent, but the channel did not confirm it.",
        False,
        Who.STAFF,
    ),
    _F(
        "order_job.outcome_unverified",
        "We could not confirm whether the company created the order.",
        False,
        Who.STAFF,
    ),
    _F(
        "order_job.submission_unconfirmed",
        "Our record of sending the order could not be confirmed.",
        False,
        Who.STAFF,
    ),
    _F(
        "order_job.lookup_unconfirmed",
        "Our record of the company lookup could not be confirmed.",
        False,
        Who.STAFF,
    ),
    _F(
        "order_job.validation_blocked",
        "Company validation blocked the order after confirmation.",
        False,
        Who.STAFF,
    ),
    _F(
        "order_job.confirmation_changed",
        "The order changed after it was confirmed.",
        False,
        Who.STAFF,
    ),
    _F("order_job.unexpected", "An unexpected error stopped the job.", False, Who.US),
    _F(
        "order_job.change_unverified",
        "We could not confirm whether the company applied the order change.",
        False,
        Who.STAFF,
    ),
    # A person's chat turn.
    _F(
        "conversation.turn_failed",
        "A chat turn failed; nothing was saved and it is tried again.",
        True,
        Who.RETRY,
    ),
    _F(
        "conversation.model_unavailable",
        "No order-chat model route could answer.",
        True,
        Who.RETRY,
    ),
    _F(
        "conversation.newer_message",
        "A newer message arrived, so the older turn was dropped.",
        False,
        Who.NOBODY,
    ),
    # Safety checks refusing an action, as designed.
    _F(
        "guard.operations_refused",
        "An operations action was refused by its safety check.",
        False,
        Who.NOBODY,
    ),
    _F(
        "guard.review_refused",
        "An order review step was refused by its safety check.",
        False,
        Who.NOBODY,
    ),
    _F(
        "guard.submission_refused",
        "Sending an order was refused by its safety check.",
        False,
        Who.NOBODY,
    ),
    _F(
        "guard.reconciliation_refused",
        "Matching an order with the company's was refused by its safety check.",
        False,
        Who.NOBODY,
    ),
    _F(
        "guard.review_unavailable",
        "The order review could not run; nothing was changed.",
        True,
        Who.RETRY,
    ),
    _F(
        "guard.simulator_response_invalid",
        "The simulator's answer was invalid (tests only).",
        False,
        Who.US,
    ),
    _F(
        "operations.action_failed",
        "An action on the operations page did not complete.",
        False,
        Who.STAFF,
    ),
    _F("unknown.unmapped", "A failure the catalog does not name yet.", False, Who.US),
)

# M157 (T5, owner 2026-11-22): every refusal of a coordination agent action has a fixed name, so
# Insights can count which refusals happen most. The agent sees the code with the reason.
REFUSAL_CODES = {
    "asked_enough": "The person already said they don't know that subject, or answered it twice.",
    "watching": "A watched promise is not yet due and nothing new came in; no report yet.",
    "not_offered": "The agent chose a tool this stage does not offer.",
    "point_missing": "A question did not name the point it serves.",
    "point_unknown": "A question named a point the case does not have.",
    "point_settled": "A question asked about a point already settled, disputed or unavailable.",
    "point_followed_up": "A point already had its one follow-up for that person.",
    "point_asked_before": "The person was already asked about that point.",
    "call_requested": "The driver was already asked to try again, with nothing new since.",
    "bad_text": "The message text failed the message check, for example stray letters.",
    "not_committed": "The cited words showed availability or an offer, not a commitment.",
    "task_question_limit": "The person already had the task's question and one follow-up.",
    "task_check_repeated": "The person already had two requests to make the same customer check.",
    "rounds_used": "The person already had their questions before the report.",
    "enough_to_act": "The case already had enough to act; no more questions.",
    "case_question_limit": "The case reached its question limit and went to staff.",
    "reply_pending": "The person has not answered the last question yet.",
    "question_too_long": "A question was longer than the limit.",
    "no_contact": "The person cannot be contacted in this case.",
    "use_staff_contact": "The holder's staff contact comes before the manager fallback.",
    "staff_facts_only": "Branch staff were asked to act; they give facts only.",
    "staff_custody_gap": "A question to branch staff did not name the custody fact it needs.",
    "staff_asked_early": "Branch staff were asked before the people who held the parcel.",
    "staff_not_asked": "Branch staff were told something before they were asked anything.",
    "already_read": "A tool was read again with nothing changed.",
    "replies_owed": "Someone still owes a reply, so the report waits.",
    "report_required": "This delay must be reported to the Branch Manager.",
    "report_again": "The manager already has the report and gave a task.",
    "quote_not_found": "An agreement quote is not found word for word in a message.",
    "bad_time": "An agreement's latest time is not a valid future local time.",
    "read_refused": "A read was refused by its rule.",
    "send_refused": "A message was refused by its rule.",
    "report_refused": "The report was refused by its rule.",
    "watch_refused": "Watching the agreed step was refused by its rule.",
    "wait_refused": "Waiting was refused by its rule.",
    "close_refused": "Closing the case was refused by its rule.",
    # The reworked case agent's gates (loop rework step 3, owner 2026-11-28).
    "not_their_message": "A cited message is not from the person the call names.",
    "fact_unknown": "A message or fact named a fact the case file does not hold.",
    "facts_needed": "A message that informs or instructs named no facts it rests on.",
    "customer_contact": "The agent tried to message a customer.",
    "unknown_person": "The call named someone who is not in the case.",
    "manager_channel": "A plain message to the Branch Manager that is not an answer.",
    "plan_needed": "An instruction named neither this trip nor an approved plan.",
    "this_trip_role": "A this-trip fix went to someone other than the driver or merchant.",
    "plan_out_of_date": "The plan named is not the current plan or is out of date.",
    "plan_not_approved": "An instruction named a plan the manager has not approved.",
    "plan_pending": "A new report while the last plan still waits for the manager.",
    "plan_decided": "A decision was recorded for a plan that is already decided.",
    "plan_in_force": "A new report while a decided plan stands and nothing shows it failed.",
    "blocked": "A question to someone with nothing usable, or a plain wait, on a blocked delay.",
    "staff_instruction": "An instruction to branch staff, who do the branch's part unasked.",
    "conditional_again": "A second watch of a step that waits on the customer on one delay.",
    "last_step": "A tool other than note, wait, watch, close or hand-off on a wake's last step.",
    "decision_wrong_plan": "The manager reply is not tied to the current plan.",
    "decision_unclear": "The reply leaves the manager's decision open.",
    "no_plan": "A manager update with no report waiting for a decision.",
    "manager_updates": "The manager already had the allowed updates before deciding.",
    "manager_nothing_new": "The manager was already answered and nothing new has come in.",
    "repeat_question": "A question repeats one the person already answered.",
    "already_sent": "The same message already went to that person.",
    "wake_message_cap": "The wake already sent its allowed messages.",
    "pace_unanswered": "The person already has the allowed unanswered messages in a row.",
    "pace_daily": "The person already had the allowed messages today.",
    "nothing_new": "The person's last two replies gave no new fact, so no third question.",
    "close_without_outcome": "A close named a step that does not show how the case ended.",
    # Loop rework step 6 (owner, 2026-11-29): checks before a message is sent.
    "screened": "Code found an internal id, another order or the manager's own words in the text.",
    "reader_rejected": "The second reader found a problem in the draft.",
    "reader_rejected_twice": "The second reader rejected a message to this person twice.",
}
_ENTRIES += tuple(
    _F(f"action.{code}", sentence, False, Who.NOBODY) for code, sentence in REFUSAL_CODES.items()
)

CATALOG: dict[str, Failure] = {failure.code: failure for failure in _ENTRIES}

_GEOGRAPHY_INVALID = (
    "ambiguous_or_invalid_grounding",
    "duplicate_grounding_source",
    "grounding_findings_limit",
    "grounding_place_mismatch",
    "invalid_evidence_binding",
    "invalid_evidence_country",
    "invalid_google_components",
    "invalid_google_finding",
    "invalid_google_location_shape",
    "invalid_google_place",
    "invalid_google_place_binding",
    "invalid_google_place_id",
    "invalid_google_place_shape",
    "invalid_google_prediction",
    "invalid_google_report_binding",
    "invalid_google_reverse_response",
    "invalid_google_source_link",
    "invalid_google_suggestions",
    "invalid_google_url_entity",
    "invalid_google_url_failure",
    "invalid_google_url_resolution",
    "invalid_grounded_finding",
    "invalid_grounding_content",
    "invalid_grounding_country_binding",
    "invalid_grounding_location",
    "invalid_grounding_payload",
    "invalid_grounding_rpc_binding",
    "invalid_grounding_source",
    "invalid_grounding_tool_result",
    "missing_google_country_evidence",
    "missing_google_source_link",
    "missing_grounding_attribution",
)

RAW: dict[tuple[Source, str], str] = {
    # DependencyFailure codes.
    **{(Source.DEPENDENCY, raw): "geography.invalid_evidence" for raw in _GEOGRAPHY_INVALID},
    (Source.DEPENDENCY, "evidence_timeout"): "geography.unavailable",
    (Source.DEPENDENCY, "evidence_unavailable"): "geography.unavailable",
    (Source.DEPENDENCY, "grounding_rpc_failure"): "geography.unavailable",
    (Source.DEPENDENCY, "unsupported_map_link"): "geography.unsupported_link",
    (Source.DEPENDENCY, "unsupported_map_coordinates"): "geography.unsupported_link",
    (Source.DEPENDENCY, "unsupported_unique_place_link"): "geography.unsupported_link",
    (Source.DEPENDENCY, "map_country_conflict_or_unverified"): "geography.outside_or_unverified",
    (Source.DEPENDENCY, "company_read_failed"): "company_api.read_failed",
    (Source.DEPENDENCY, "missing_credentials"): "config.missing_credentials",
    (Source.DEPENDENCY, "usage_ledger_unavailable"): "config.usage_ledger_unavailable",
    (Source.DEPENDENCY, "temporarily_unavailable"): "model_provider.unavailable",
    (Source.DEPENDENCY, "model_timeout"): "model_provider.timeout",
    (Source.DEPENDENCY, "invalid_model_response"): "model_provider.bad_response",
    (Source.DEPENDENCY, "invalid_provider_json"): "model_provider.bad_response",
    (Source.DEPENDENCY, "invalid_provider_shape"): "model_provider.bad_response",
    (Source.DEPENDENCY, "invalid_usage_metadata"): "model_provider.bad_response",
    (Source.DEPENDENCY, "missing_provider_identity"): "model_provider.unexpected_route",
    (Source.DEPENDENCY, "unexpected_model"): "model_provider.unexpected_route",
    (Source.DEPENDENCY, "unexpected_provider"): "model_provider.unexpected_route",
    (Source.DEPENDENCY, "provider_access_denied"): "model_provider.access_denied",
    (Source.DEPENDENCY, "provider_redirect_refused"): "model_provider.access_denied",
    (Source.DEPENDENCY, "provider_response_too_large"): "model_provider.request_too_large",
    (Source.DEPENDENCY, "model_input_limit"): "model_provider.request_too_large",
    (Source.DEPENDENCY, "unsupported_provider_request"): "model_provider.request_unsupported",
    (Source.DEPENDENCY, "model_refusal"): "model.refused",
    (Source.DEPENDENCY, "model_refused_or_invalid_response"): "model.refused",
    (Source.DEPENDENCY, "invalid_model_output"): "model.output_invalid",
    # LimitReached codes.
    (Source.LIMIT, "model_call_limit"): "limits.call_limit",
    (Source.LIMIT, "conversation_model_call_limit"): "limits.call_limit",
    (Source.LIMIT, "evidence_call_limit"): "limits.call_limit",
    (Source.LIMIT, "evidence_http_limit"): "limits.call_limit",
    (Source.LIMIT, "evaluation_timeout"): "limits.time_limit",
    (Source.LIMIT, "usage_budget_exhausted"): "limits.budget_exhausted",
    # Coordination case flags.
    (Source.CASE_FLAG, "agent_stalled"): "case.agent_stalled",
    (Source.CASE_FLAG, "wake_failed"): "case.wake_failed",
    (Source.CASE_FLAG, "company_unreachable"): "case.company_unreachable",
    (Source.CASE_FLAG, "manager_silent"): "case.manager_silent",
    (Source.CASE_FLAG, "staff_decision_unclear"): "case.staff_decision_unclear",
    (Source.CASE_FLAG, "no_branch_manager"): "config.no_branch_manager",
    (Source.CASE_FLAG, "no_merchant_contact"): "case.no_merchant_contact",
    (Source.CASE_FLAG, "question_limit"): "case.question_limit",
    (Source.CASE_FLAG, "no_reachable_holder"): "case.no_reachable_holder",
    (Source.CASE_FLAG, "proposal_not_sent"): "case.proposal_not_sent",
    (Source.CASE_FLAG, "send_outcome_unresolved"): "case.send_outcome_unresolved",
    (Source.CASE_FLAG, "follow_through_refused"): "case.follow_through_refused",
    (Source.CASE_FLAG, "follow_through_silent"): "case.follow_through_silent",
    (Source.CASE_FLAG, "handoff"): "case.handed_off",  # saved as "handoff: <issue>"
    # Coordination wakes that failed or stalled.
    (Source.WAKE, "failed"): "agent.wake_failed",
    (Source.WAKE, "company_read_failed"): "company_api.read_failed",
    (Source.WAKE, "agent_actions_refused"): "agent.actions_refused",
    (Source.WAKE, "step_limit"): "agent.step_limit",
    (Source.WAKE, "nothing_to_wait_for"): "agent.nothing_to_wait_for",
    (Source.WAKE, "decision_not_recorded"): "agent.decision_not_recorded",
    (Source.WAKE, "evaluation_timeout"): "limits.time_limit",
    # Confirmed-order job stops.
    **{
        (Source.JOB_STOP, raw): f"order_job.{raw}"
        for raw in (
            "stopped_while_sending",
            "delivery_unconfirmed",
            "outcome_unverified",
            "submission_unconfirmed",
            "lookup_unconfirmed",
            "validation_blocked",
            "confirmation_changed",
            "unexpected",
        )
    },
    # Order change job stops (operations "Stopped order changes").
    (Source.JOB_STOP, "unverified"): "order_job.change_unverified",
    (Source.JOB_STOP, "message_unconfirmed"): "order_job.delivery_unconfirmed",
    # Outgoing message states.
    (Source.SEND, "failed"): "channel.send_failed",
    (Source.SEND, "unknown"): "channel.delivery_unknown",
    # Error classes with free-text messages; step 2 can give them finer codes.
    (Source.EXCEPTION, "TechnicalFailure"): "conversation.model_unavailable",
    (Source.EXCEPTION, "TurnFailed"): "conversation.turn_failed",
    (Source.EXCEPTION, "NewerMessage"): "conversation.newer_message",
    (Source.EXCEPTION, "MemoryFailure"): "storage.failure",
    (Source.EXCEPTION, "MemoryConflict"): "storage.conflict",
    (Source.EXCEPTION, "MemoryUnavailable"): "storage.unavailable",
    (Source.EXCEPTION, "InvalidMemory"): "storage.invalid_data",
    (Source.EXCEPTION, "MemoryNotFound"): "storage.not_found",
    (Source.EXCEPTION, "UnknownCommit"): "storage.commit_unknown",
    (Source.EXCEPTION, "ReadFailed"): "company_api.read_failed",
    (Source.EXCEPTION, "Uncertain"): "channel.uncertain",
    (Source.EXCEPTION, "ToolRefused"): "agent.action_refused",
    (Source.EXCEPTION, "Refused"): "guard.operations_refused",
    (Source.EXCEPTION, "ReviewRefused"): "guard.review_refused",
    (Source.EXCEPTION, "ReviewUnavailable"): "guard.review_unavailable",
    (Source.EXCEPTION, "SubmissionRefused"): "guard.submission_refused",
    (Source.EXCEPTION, "ReconciliationRefused"): "guard.reconciliation_refused",
    (Source.EXCEPTION, "InvalidSimulatorResponse"): "guard.simulator_response_invalid",
    (Source.EXCEPTION, "JobStopped"): "order_job.unexpected",  # its reason maps via JOB_STOP
    # M157: refusals of the coordination agent's actions, by fixed code.
    **{(Source.REFUSAL, code): f"action.{code}" for code in REFUSAL_CODES},
}


# Exception classes that are internal signals, not failures.
NOT_FAILURES = {
    "_Held": "a reply held before any model call (routing control flow)",
    "ScheduledContactDeferred": "scheduled work waits until the next opening",
    "ReleaseError": "the release command refusing to score (a missing file, a changed judge); "
    "a development tool, never raised by the service",
}


# The same transport codes, raised by a map-service call rather than a model call (tracing 2c).
MAP_SERVICE = {
    "temporarily_unavailable": "geography.unavailable",
    "provider_access_denied": "geography.access_denied",
    "provider_redirect_refused": "geography.access_denied",
    "unsupported_provider_request": "geography.bad_response",
    "provider_response_too_large": "geography.bad_response",
    "invalid_provider_json": "geography.bad_response",
    "invalid_provider_shape": "geography.bad_response",
}


def classify(source: Source | str, raw: str) -> Failure:
    """The catalog entry for a raw failure code; `unknown.unmapped` when it has none."""
    source = Source(source)
    key = raw.split(":", 1)[0].strip() if source == Source.CASE_FLAG else raw
    return CATALOG[RAW.get((source, key), "unknown.unmapped")]
