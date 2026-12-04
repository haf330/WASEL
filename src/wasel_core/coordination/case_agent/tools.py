"""The case agent's tools, for the model's built-in tool calling (owner, 2026-11-28).

Every call sends the same full list in the same order, so the provider can reuse it from its
cache and the model always knows every tool's shape. What is not allowed right now is refused
by code (`gates`) with a plain reason, and the case file says what the agent can do now.

Each tool has a short description of what it does and when it helps, and only its own fields.
People are named by their `id` in the case file; messages and plans by their numbers there.
"""

import hashlib
import json
from functools import cache
from typing import Literal

from pydantic import Field

from wasel_core.domain.records import Record

# Owner, 2026-12-01: what the driver may do without the manager is one principle with examples,
# shared by the agent's tool and the second reader so the two cannot drift apart.
DRIVERS_OWN_STEP = (
    "a step the driver who has the parcel arranges on their own round, using what the order "
    "shows or what the customer agreed, directly or through the merchant (for example: call "
    "again or another number the order shows or the merchant gave, a floor or entrance detail, "
    "a confirmed pin, an address the merchant confirmed in the same area, coming back later "
    "today, or a later attempt the same driver agreed, even with the parcel at the branch "
    "overnight, which the branch hands over for that round as routine); it needs no manager "
    "approval. Order changes (an address in another area, a "
    "number neither on the order nor from the merchant, a price change, a return, a "
    "cancellation, lifting a cancel request, or an attempt the branch must arrange because no "
    "driver agreed one) need an approved plan"
)

MAX_MESSAGE_CHARS = 700
EXTRA_SKILLS = ("address_and_pin", "parcel_at_another_branch")
Purpose = Literal["ask", "answer", "inform", "remind", "instruct"]
Expects = Literal["yes_no", "fact", "time", "none"]


class When(Record):
    """A time as people said it. Code works out the actual deadline; never do it yourself."""

    day: str = Field(
        default="today",
        description='"today", "tomorrow", or a date as YYYY-MM-DD.',
    )
    kind: Literal["by", "after", "around", "in", "any_time"] = Field(
        description=(
            '"by 5 pm" is by; "after 5 pm" is after; "around 5" is around; "in an hour" is in; '
            "no time given is any_time."
        )
    )
    clock: str | None = Field(default=None, description="The time said, as HH:MM, if any.")
    part_of_day: Literal["morning", "afternoon", "evening"] | None = None
    minutes: int | None = Field(
        default=None, ge=1, le=24 * 60, description='For "in": how many minutes.'
    )
    said_in_message: int | None = Field(
        default=None,
        description="The case message the words are from; times count from when it was sent.",
    )


# Look things up: always allowed, nothing is sent.
class ReadOrder(Record):
    """Read the company record for this order as it stands now, with the order details."""


class ReadEarlierCases(Record):
    """Read earlier cases on this order: what happened and how they ended."""


class ReadConversation(Record):
    """Read one person's whole conversation when the case file shortened it."""

    person: str = Field(description="The person's id from the case file.")


class OpenSkill(Record):
    """Open an extra guide when the case needs it, such as a new map pin or another branch."""

    name: Literal["address_and_pin", "parcel_at_another_branch"]


class WorkOutTime(Record):
    """Turn a time people said into the actual local deadline, worked out by code."""

    when: When


# Remember.
class RecordFact(Record):
    """Save a fact someone gave, with their exact words. Code checks the quote is theirs."""

    text: str = Field(max_length=300, description="The fact in a few plain words.")
    message: int = Field(gt=0, description="The case message the fact comes from.")
    quote: str = Field(min_length=1, max_length=400, description="Their exact words.")
    replaces: str | None = Field(default=None, description="The id of a fact this one replaces.")
    known: bool = Field(
        default=True,
        description=(
            "False when the reply says they don't know, haven't checked or can't find out: save "
            "it, but it is not a new fact."
        ),
    )
    no_help: bool = Field(
        default=False,
        description=(
            "True when the reply gives nothing usable for the next step: no step they can take "
            '("nothing in my power"), a brush-off or refusal ("not my business"), cursing, "idk", '
            'or a step only if someone else acts first ("I may try if the customer answers"): '
            "that is not a step they can promise."
        ),
    )


class WriteNote(Record):
    """Write your short note for your next wake: what you are waiting for and what comes next."""

    text: str = Field(max_length=600)


# Talk to people.
class SendMessage(Record):
    """Send one WhatsApp message to one person in this case."""

    to: str = Field(description="The person's id from the case file.")
    text: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    purpose: Purpose
    expects: Expects = Field(description="The reply this message needs, or none.")
    about: str | None = Field(
        default=None,
        max_length=100,
        description=(
            "For a question: what it wants to learn, in a few words. Use the same words whenever "
            "you ask anyone about the same thing; once a person said they don't know it or "
            "answered it twice, code stops asking them about it."
        ),
    )
    facts: list[str] = Field(
        default_factory=list,
        description="Ids of the facts the message rests on. Informing or instructing needs some.",
    )
    for_plan: int | None = Field(
        default=None, description="An instruction carrying out this approved plan number."
    )
    this_trip: bool = Field(
        default=False,
        description=f"An instruction that is {DRIVERS_OWN_STEP}.",
    )


class ReportPlan(Record):
    """Report the case to the Branch Manager with the plan you propose. It gets a plan number."""

    what_happened: str = Field(max_length=1500)
    plan: str = Field(max_length=800, description="The move itself and what follows it.")
    decision_needed: str = Field(max_length=400)
    facts: list[str] = Field(min_length=1)
    merchant_return: bool = Field(
        default=False, description="True only when the plan sends the parcel back to the merchant."
    )


class UpdateManager(Record):
    """Tell the Branch Manager something new while they hold the report."""

    text: str = Field(max_length=MAX_MESSAGE_CHARS)
    why_it_changes_the_decision: str = Field(max_length=300)
    facts: list[str] = Field(min_length=1)


# Decisions and time.
class RecordDecision(Record):
    """Save the manager's decision on a plan, quoting their words. A question, or a task to do
    before they decide, is not a decision: the plan stays waiting while you work on it. A reply
    that says what happens to the parcel, even with a condition, is a decision. A later
    instruction from the manager on a decided plan (a new number, a time) is saved as changed and
    needs no new report; tell anyone told the earlier one."""

    plan: int = Field(gt=0)
    message: int = Field(gt=0)
    quote: str = Field(min_length=1, max_length=400)
    decision: Literal["approved", "changed", "declined"]
    change: str | None = Field(default=None, max_length=400, description="What they changed.")


class WatchPromise(Record):
    """Watch a step someone promised, quoting their promise; code checks the record by then."""

    person: str = Field(description="The person's id from the case file.")
    step: str = Field(max_length=300)
    message: int = Field(gt=0)
    quote: str = Field(min_length=1, max_length=400)
    by: When
    depends_on_customer: bool = Field(
        default=False,
        description=(
            "True when the step happens only if the customer answers or agrees, which the "
            "promiser cannot control. It gets one check; it is not watched again on the same "
            "delay."
        ),
    )


class WakeMe(Record):
    """Set when to look at the case again, or wait for someone's reply. Waiting for a reply
    alone also wakes you after about two working hours if they have not answered."""

    at: When | None = None
    on_reply_from: str | None = None
    why: str = Field(max_length=200)


# Finish.
class HandToStaff(Record):
    """Hand the case to staff when it is stuck or needs a person."""

    reason: str = Field(max_length=400)


class CloseCase(Record):
    """Close the case once the company record shows how it ended."""

    step: int = Field(gt=0, description="The company step that shows the outcome.")


TOOLS: dict[str, type[Record]] = {
    "read_order": ReadOrder,
    "read_earlier_cases": ReadEarlierCases,
    "read_conversation": ReadConversation,
    "open_skill": OpenSkill,
    "work_out_time": WorkOutTime,
    "record_fact": RecordFact,
    "write_note": WriteNote,
    "send_message": SendMessage,
    "report_plan": ReportPlan,
    "update_manager": UpdateManager,
    "record_decision": RecordDecision,
    "watch_promise": WatchPromise,
    "wake_me": WakeMe,
    "hand_to_staff": HandToStaff,
    "close_case": CloseCase,
}
READS = ("read_order", "read_earlier_cases", "read_conversation", "open_skill", "work_out_time")
SENDS = ("send_message", "report_plan", "update_manager")


@cache
def tool_specs() -> tuple[dict, ...]:
    """The full list, same order every call: name, description and argument schema."""
    specs = []
    for name, shape in TOOLS.items():
        schema = shape.model_json_schema()
        schema.pop("title", None)
        description = " ".join((shape.__doc__ or "").split())
        schema.pop("description", None)
        specs.append({"name": name, "description": description, "parameters": schema})
    return tuple(specs)


@cache
def tools_version() -> str:
    text = json.dumps(tool_specs(), sort_keys=True, ensure_ascii=False)
    return "case-tools:" + hashlib.sha256(text.encode()).hexdigest()[:12]


def parse(name: str, arguments: dict) -> Record:
    """A tool call's arguments as their typed shape; raises KeyError or ValidationError."""
    return TOOLS[name].model_validate(arguments)
