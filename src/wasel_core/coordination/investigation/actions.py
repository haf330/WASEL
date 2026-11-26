"""The coordination agent's tools (M157, owner 2026-11-22), used with the points memory.

Each decision is `thinking` plus one `action`, chosen from separate tool shapes in the structured
answer the model already gives (T1; no native function calling, T9). Each shape has its own short
description (its docstring) and only its own fields. Code builds the list per stage, so a tool the
stage does not allow is not in the schema at all (T2). Every action returns a result the next
decision sees, with a fixed refusal code from the failure catalogue (T5). The tool list has its
own version, part of the prompt version and the release fingerprint (T7).

Shipped with the points memory under `coordination_memory = "points"` (T8); the "notes" design
keeps its own decision form unchanged.
"""

import hashlib
import json
from functools import cache
from typing import Literal, Union

from pydantic import Field, ValidationError, create_model

from wasel_core.domain.records import Record, Text
from wasel_core.failures import REFUSAL_CODES

MAX_QUESTION_CHARS = 160


class Refusal(str):
    """A refusal text that also carries its fixed code (T5). It is still a plain string, so the
    "notes" design, which only reads the text, works as before."""

    code: str

    def __new__(cls, code: str, text: str):
        if code not in REFUSAL_CODES:
            raise ValueError(f"unknown refusal code {code}")
        made = super().__new__(cls, text)
        made.code = code
        return made


def refuse(code: str, text: str) -> Refusal:
    return Refusal(code, text)


class LikelyAnswer(Record):
    """A reply the person could realistically give, and what it would change."""

    answer: str = Field(max_length=160)
    changes: Literal["cause", "report", "manager_decision", "nothing"]


class AgreementQuote(Record):
    message: int = Field(strict=True, gt=0)
    quote: str = Field(min_length=1, max_length=800)


class ConfirmedPin(Record):
    source: AgreementQuote = Field(
        description="The case message and exact words confirming the customer's destination."
    )
    address: Text = Field(
        max_length=300, description="The full street address verbatim from the confirmation."
    )
    entrance: Text | None = Field(
        default=None,
        max_length=200,
        description="Any confirmed entrance detail verbatim from the confirmation.",
    )


DRIVER_PIN = Field(
    default=None,
    description=(
        "Required when directing the driver to a customer-confirmed pin at the recorded "
        "address. Cite the confirmation containing the pin. The link is copied by code."
    ),
)


class Agreement(Record):
    next_step: str = Field(min_length=1, max_length=500)
    sources: tuple[AgreementQuote, ...] = Field(min_length=1)
    # M142: the latest local time ("YYYY-MM-DD HH:MM") the agreed words allow, and those words.
    latest: str | None = Field(default=None, max_length=16)
    time_words: str | None = Field(default=None, max_length=300)


class ReadOrderDetails(Record):
    """Read the order's phone, address and price, now and as first submitted. A successful read
    stays in `tool_results`; read again only with a `refresh_reason`."""

    tool: Literal["read_order_details"]
    refresh_reason: str | None = Field(default=None, max_length=400)


class ReadEarlierCases(Record):
    """Read WASEL's earlier cases on this order. A successful read stays in `tool_results`; read
    again only with a `refresh_reason`."""

    tool: Literal["read_earlier_cases"]
    refresh_reason: str | None = Field(default=None, max_length=400)


class ReadTranscript(Record):
    """Show every message of the case in `messages`, when you need one that is not shown."""

    tool: Literal["read_transcript"]


class Ask(Record):
    """Ask one person one question that serves an open point: one thing, in plain words, at most
    160 characters, written exactly as it should be sent. Give the two likely answers and what
    each would change."""

    tool: Literal["ask"]
    to: str
    holder_step: int | None = None  # which holder, when the parcel had several
    point: str = Field(max_length=200)
    question: str = Field(max_length=MAX_QUESTION_CHARS)
    answers: tuple[LikelyAnswer, ...] = Field(min_length=2, max_length=2)


class RequestCall(Record):
    """Ask the driver, once in a case, to try again on this trip and tell you what happened: call
    the customer again on the number on the order (or the corrected one), or use a delivery detail
    someone gave, such as the floor, flat or entrance. Changes no order record."""

    tool: Literal["request_call"]
    holder_step: int | None = None
    point: str = Field(max_length=200)
    request: str = Field(max_length=MAX_QUESTION_CHARS)
    confirmed_pin: ConfirmedPin | None = DRIVER_PIN


class AnswerPerson(Record):
    """Answer what a person asked you, or tell them a result. Keep each fact with its place, time
    and person."""

    tool: Literal["answer_person"]
    to: str
    holder_step: int | None = None
    note: str = Field(max_length=800)
    confirmed_pin: ConfirmedPin | None = DRIVER_PIN


class UpdateManager(Record):
    """After your report: tell the Branch Manager a new fact, or the answer to their task, in the
    person's own words."""

    tool: Literal["update_manager"]
    note: str = Field(max_length=800)


class ReportToManager(Record):
    """Send the report to the Branch Manager. Code has it written from the points, the quotes and
    the messages; say in `thinking` why you report now."""

    tool: Literal["report_to_manager"]
    confirmed_pin: ConfirmedPin | None = Field(
        default=None,
        description=(
            "Required for a customer-confirmed pin at a different address. Cite the "
            "confirmation containing the pin. Code includes it in the approval request."
        ),
    )


class DelayReportToManager(ReportToManager):
    """Send the report to the Branch Manager. Code has it written from the points, the quotes and
    the messages; say in `thinking` why you report now, and give the report situation."""

    report_reason: (
        Literal[
            "order_change", "unsettled_conflict", "cannot_or_silent", "new_trigger_after_agreement"
        ]
        | None
    ) = None


class CancellationReportToManager(ReportToManager):
    """Send the report to the Branch Manager. Code has it written from the points, the quotes and
    the messages; say in `thinking` why you report now. When people agreed a plan for the next
    step, give it in `agreement`: the manager approves it and lifts the cancel request, or not."""

    agreement: Agreement | None = None


class WatchAgreedStep(Record):
    """Watch quietly a next step people agreed that needs no order change: the step, the exact
    incoming quotes it rests on, and the latest time the words allow."""

    tool: Literal["watch_agreed_step"]
    agreement: Agreement


class WaitForReply(Record):
    """Wait: the reply that is owed, the manager's decision or the decided step will wake the
    case."""

    tool: Literal["wait_for_reply"]


class HandToStaff(Record):
    """Hand the case to staff when you cannot go on: name the open issue."""

    tool: Literal["hand_to_staff"]
    issue: str = Field(max_length=500)


class CloseOnCompanyStep(Record):
    """Close the case on a newer company step that shows it resolved: name the step and the
    resolution it records."""

    tool: Literal["close_on_company_step"]
    step_sequence: int
    reason: str = Field(max_length=500)


ALL_TOOLS = (
    "read_order_details",
    "read_earlier_cases",
    "read_transcript",
    "ask",
    "request_call",
    "answer_person",
    "update_manager",
    "report_to_manager",
    "watch_agreed_step",
    "wait_for_reply",
    "hand_to_staff",
    "close_on_company_step",
)

# T2: the tools each stage allows (plan table). "manager_task" is `investigating` while the Branch
# Manager has given a task.
STAGE_TOOLS = {
    "investigating": (
        "read_order_details",
        "read_earlier_cases",
        "read_transcript",
        "ask",
        "request_call",
        "answer_person",
        "report_to_manager",
        "watch_agreed_step",
        "wait_for_reply",
        "hand_to_staff",
        "close_on_company_step",
    ),
    "report_with_manager": ("update_manager", "answer_person", "wait_for_reply", "hand_to_staff"),
    "decided": ("update_manager", "answer_person", "wait_for_reply", "hand_to_staff"),
    # M216: a manager may ask for the record itself (Story 11).
    "manager_task": (
        "read_order_details",
        "ask",
        "update_manager",
        "wait_for_reply",
        "hand_to_staff",
    ),
    "following_up": (
        "read_order_details",
        "ask",
        "answer_person",
        "report_to_manager",
        "wait_for_reply",
        "hand_to_staff",
        "close_on_company_step",
    ),
}


def offered(
    stage: str,
    *,
    card: str,
    manager_task: bool,
    reply_owed: bool,
    report_required: bool,
    ask_to: tuple[str, ...],
    early_reply: bool = False,
    retry_open: bool = False,
) -> tuple[str, ...]:
    """The tools this decision may choose, in a fixed order. Hand to staff is always offered."""
    key = "manager_task" if stage == "investigating" and manager_task else stage
    names = list(STAGE_TOOLS[key])
    if stage == "decided" and early_reply:
        # A driver's reply that changes the approved plan goes to the manager in a new report.
        names.append("report_to_manager")
    drop = set()
    if card != "delay":
        # M190: a cancellation reports an agreed plan to the manager instead of watching it.
        drop.add("watch_agreed_step")
    if not reply_owed:
        drop.add("wait_for_reply")
    if report_required:
        drop |= {"watch_agreed_step", "close_on_company_step"}
        if not reply_owed:
            # M211: no wait can follow, so a new question or call request would go out in the
            # same minute as the report and be listed there as unanswered.
            drop |= {"ask", "request_call"}
    if not ask_to:
        drop.add("ask")
    # M169: a try-again with someone else's new detail stays open past the driver's rounds.
    if "parcel_holder" not in ask_to and not retry_open:
        drop.add("request_call")
    return tuple(name for name in ALL_TOOLS if name in names and name not in drop)


def _people(names: tuple[str, ...]):
    return Literal[names] if names else str


@cache
def _shape(name: str, card: str, ask_to: tuple, answer_to: tuple, custody_gap: bool):
    if name == "ask":
        fields = {"to": (_people(ask_to), ...)}
        if custody_gap:
            fields["custody_gap"] = (
                str | None,
                Field(
                    default=None,
                    max_length=300,
                    description=(
                        "Required when asking branch_staff: the fact about where the parcel is or "
                        "its condition that the record and the people who held it cannot give."
                    ),
                ),
            )
        return create_model("Ask", __base__=Ask, __doc__=Ask.__doc__, **fields)
    if name == "answer_person":
        return create_model(
            "AnswerPerson",
            __base__=AnswerPerson,
            __doc__=AnswerPerson.__doc__,
            to=(_people(answer_to), ...),
        )
    if name == "report_to_manager" and card == "delay":
        return DelayReportToManager
    if name == "report_to_manager":
        return CancellationReportToManager
    return SHAPES[name]


SHAPES = {
    "read_order_details": ReadOrderDetails,
    "read_earlier_cases": ReadEarlierCases,
    "read_transcript": ReadTranscript,
    "ask": Ask,
    "request_call": RequestCall,
    "answer_person": AnswerPerson,
    "update_manager": UpdateManager,
    "report_to_manager": ReportToManager,
    "watch_agreed_step": WatchAgreedStep,
    "wait_for_reply": WaitForReply,
    "hand_to_staff": HandToStaff,
    "close_on_company_step": CloseOnCompanyStep,
}


class DecisionBase(Record):
    """One decision: thinking, then one action from the tools offered."""

    thinking: str

    @property
    def next(self) -> str:  # the action's name, for tracing and the case page
        return self.action.tool


@cache
def decision_model(
    tools: tuple[str, ...],
    *,
    card: str = "cancellation",
    ask_to: tuple[str, ...] = ("merchant", "parcel_holder"),
    answer_to: tuple[str, ...] = ("merchant", "parcel_holder"),
    custody_gap: bool = False,
):
    """The decision schema for one decision: only the offered tools can be chosen (T2)."""
    shapes = tuple(_shape(name, card, ask_to, answer_to, custody_gap) for name in tools)
    action = shapes[0] if len(shapes) == 1 else Union[shapes]  # noqa: UP007 (a runtime tuple)
    model = create_model(
        "Decision",
        __base__=DecisionBase,
        __doc__=DecisionBase.__doc__,
        action=(action, Field(description="The one action, chosen from the tools offered.")),
    )
    OFFERED[model] = dict(zip(tools, shapes, strict=True))
    return model


OFFERED: dict = {}  # each decision model's offered tools, by name


def problem(model, raw: str, error: Exception) -> str:
    """A short reason an unusable decision is sent back: the tool is not offered, or what is
    wrong in the chosen tool's own fields, rather than every tool's errors at once."""
    shapes = OFFERED.get(model)
    try:
        data = json.JSONDecoder().raw_decode(raw.strip())[0]
    except ValueError:
        return str(error)
    action = data.get("action") if isinstance(data, dict) else None
    name = action.get("tool") if isinstance(action, dict) else None
    if shapes is None or not isinstance(action, dict):
        return str(error)
    if name not in shapes:
        offered_now = ", ".join(shapes)
        return f"`action.tool` must be one of the tools offered now ({offered_now}); " + (
            f"`{name}` is not offered." if name else "it is missing."
        )
    try:
        shapes[name].model_validate(action)
    except ValidationError as inner:
        return f"In your `{name}` action: {inner}"
    return str(error)


def _enum_for_const(value):
    """Plain `enum` for single values, which strict-schema endpoints accept everywhere."""
    if isinstance(value, list):
        return [_enum_for_const(v) for v in value]
    if not isinstance(value, dict):
        return value
    value = {k: _enum_for_const(v) for k, v in value.items()}
    if "const" in value:
        value["enum"] = [value.pop("const")]
    return value


def json_schema(model) -> dict:
    return _enum_for_const(model.model_json_schema())


def describe(tools: tuple[str, ...], card: str = "delay") -> list[dict]:
    """The offered tools with their descriptions, as the case file lists them."""

    def shape(name):
        if name == "report_to_manager" and card == "cancellation":
            return CancellationReportToManager  # M190: it may carry the agreed plan
        return SHAPES[name]

    return [{"tool": name, "use": " ".join(shape(name).__doc__.split())} for name in tools]


def people_for(card: str, staff: bool) -> tuple[tuple, tuple, bool]:
    """Who an ask and an answer may go to, and whether a staff ask names its custody gap (M94),
    as the "notes" design's schemas allow them."""
    staff = staff or card == "delay"
    ask_to = ("merchant", "parcel_holder") + (("branch_staff", "branch_manager") if staff else ())
    answer_to = ("merchant", "parcel_holder") + (("branch_staff",) if staff else ())
    return ask_to, answer_to, card == "cancellation" and staff


def tool_list() -> dict:
    """Every tool shape the agent can be offered, in each variant, with the stage lists (T7)."""
    variants = {}
    for card, staff in (("cancellation", False), ("cancellation", True), ("delay", True)):
        ask_to, answer_to, custody_gap = people_for(card, staff)
        model = decision_model(
            ALL_TOOLS, card=card, ask_to=ask_to, answer_to=answer_to, custody_gap=custody_gap
        )
        variants[f"{card}:{'staff' if staff else 'plain'}"] = json_schema(model)
    return {"variants": variants, "stages": STAGE_TOOLS}


def tools_version(found: dict | None = None) -> str:
    text = json.dumps(found if found is not None else tool_list(), sort_keys=True)
    return "coordination-tools:" + hashlib.sha256(text.encode()).hexdigest()[:12]


TOOLS_VERSION = tools_version()


class ActionResult(Record):
    """What happened to the last action (T5): done, refused (with a fixed code) or waiting."""

    tool: str
    outcome: Literal["done", "refused", "waiting"]
    code: str | None = None
    detail: str = Field(max_length=800)
    message: int | None = None  # the number of the message it sent, when it sent one
