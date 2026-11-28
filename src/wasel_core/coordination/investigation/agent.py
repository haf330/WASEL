"""The case investigator: a decider that thinks and chooses freely, with the playbook for the
recorded reason.

Moved into the application from the workspace open experiment (owner, 2026-11-14). Code owns
identities and evidence, and keeps a few limits, each for a stated reason:
- the right people and case, and the case stages;
- a question goes out as the decider wrote it: code adds the order number and fixed parts, and a
  translate call only translates (R114: a rewording changed a question's meaning);
- one open question per person, so one person's silence does not stop questions to the other;
- notes cite messages by number; code checks the numbers exist and attaches who sent them;
- the report covers fixed parts, each with content or "unknown";
- three refused actions in a row stop the wake, and the case goes to staff;
- no duplicate sends. The base module supplies confirmations, sending, reminders and everything
  after the report.

With `coordination_memory = "points"` (M156, M157) the decider keeps no notes: case points hold
what is known, and each decision is thinking plus one action from the tools the stage offers
(`actions.py`), each returning its result. The "notes" design below is unchanged.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, ValidationError, create_model, model_validator

from wasel_core import tracing
from wasel_core.coordination.agent import WakeOutcome
from wasel_core.coordination.investigation import actions, base
from wasel_core.coordination.investigation import points as case_points
from wasel_core.coordination.investigation.actions import Agreement, refuse
from wasel_core.coordination.investigation.base import ROLE_LIMITS
from wasel_core.coordination.investigation.evidence import (
    AttributedPin,
    EvidenceMixin,
    without_map_links,
)
from wasel_core.coordination.investigation.progress import ProgressMixin
from wasel_core.coordination.messages import BANNER
from wasel_core.coordination.timing import (
    BEIRUT,
    NOW_TOLERANCE,
    check_time,
    local_now,
    read_local,
)
from wasel_core.coordination.tools import ARABIC_LETTER, NOT_COMPLETION, AgentAction, ToolRefused
from wasel_core.coordination.watching import cancellation_opening, is_cancellation, is_watching
from wasel_core.domain.coordination import (
    CauseState,
    CommitmentState,
    CoordinationRole,
    DeadlineKind,
    DeadlineState,
    DelayAgreementSource,
    DelayWatch,
    InboundMessage,
    OutboundMessage,
    OutboundState,
    WakeReason,
    reply_from,
)
from wasel_core.domain.records import Record
from wasel_core.failures import Source
from wasel_core.geography.execution import DependencyFailure
from wasel_core.memory.errors import MemoryConflict

HERE = Path(__file__).parent
CORE = {
    path.stem: path.read_text(encoding="utf-8") for path in sorted((HERE / "prompts").glob("*.md"))
}
CARDS = {
    card: json.loads((HERE / "prompts" / f"{card}.json").read_text())
    for card in ("cancellation", "delay")
}


# The "notes" decide prompt has a `{{memory}}` slot (M156), empty in "notes".
MEMORY_SECTION = {"notes": ""}
# M157 (T6): with points the report writer reads the points, quotes and messages, not notes.
REPORT_MEMORY = {"notes": "", "points": CORE.pop("write_report_points") + "\n"}
# M194 (owner, 2026-11-25): in the points design the report names what WASEL asked people to do
# (a call asked as a question included) and who has not answered. The notes design keeps its
# frozen wording.
REPORT_REQUESTS = {
    "notes": 'any request WASEL itself made to someone to do something now, such as calling the '
    'number on the order, and what happened; "None" if WASEL made none. Questions are not '
    'requests: if WASEL only asked questions, write "None".',
    "points": "newest first, anything WASEL itself asked someone to do now, such as calling the "
    "customer or the number on the order, however it was worded, even as a question, and what "
    "happened; then each question WASEL sent that is still unanswered: who, about what, when, "
    "any reminder, and that no reply came; then each question someone answered without the fact "
    "asked for, such as a merchant saying the customer gave no time: who, about what, and their "
    'answer in a few words. "None" if there are none of these. A question answered with the fact '
    "asked for is not listed: its answer is in the accounts. These are WASEL's: write "
    '"WASEL asked the driver …", never "you asked".',
}
REPORT_SILENCE = {
    "notes": "",
    "points": " Do not suggest getting a fact from someone who has not answered without saying "
    "they have not answered, and never from someone whose words in this report say they do not "
    "know it (M210). When the next attempt needs a time and nobody passed on a time the "
    "customer can receive, say plainly that no such time is known. A time the customer gave "
    "through the driver or the merchant is known: give it as the customer's, passed on by that "
    "person, and never also call it unconfirmed. When the next attempt needs a destination, "
    "or another fact the case asked for, and nobody has confirmed it, say plainly that it is not "
    "confirmed and who was asked, for example \"the delivery destination is not confirmed\"; a "
    "pin the driver followed is only what they followed, never the confirmed destination.",
}
# M158 (owner, 2026-11-22): the points design's decide prompt is its own: a shared part plus the
# current stage's section, with its own per-card text. "Notes" keeps decide.md and the cards.
POINTS = {
    path.stem: path.read_text(encoding="utf-8")
    for path in sorted((HERE / "prompts" / "points").glob("*.md"))
}
POINTS_CARDS = json.loads((HERE / "prompts" / "points" / "cards.json").read_text(encoding="utf-8"))
# M161 (owner, 2026-11-22): in the points design, the customer's receiving limit may be asked for
# when the answer would change what happens; "notes" keeps the playbook's "do not ask".
RECEIVING_NOTE = (
    "Report it when someone gives it. Ask for it when the answer would change what happens: "
    "whether a delivery on this trip still works, or what the Branch Manager has to arrange and "
    "nobody has said yet."
)
STAGES = {
    "investigating": ("investigating", "investigating"),
    "report_with_manager": ("after_report", "report with the Branch Manager"),
    "decided": ("after_report", "decided"),
    "manager_task": ("manager_task", "a task from the Branch Manager"),
    "following_up": ("following_up", "following up an overdue decided step"),
}


def decision_stage(content) -> str:
    """The stage section a points-design decision gets (M158 I2), read from its case file."""
    stage = content.get("stage", "investigating") if isinstance(content, dict) else None
    if stage == "investigating" and content.get("manager_instruction"):
        return "manager_task"
    return stage if stage in STAGES else "investigating"


def _points_decide(card: str, stage: str) -> str:
    section, name = STAGES[stage]
    text = POINTS["decide"].replace("{{stage}}", POINTS[section].strip())
    text = text.replace("{{stage_name}}", name)
    values = dict(POINTS_CARDS[card])
    if stage != "decided":
        values["early_reply"] = ""  # the driver's early reply is read only once decided
    for slot, value in values.items():
        text = text.replace("{{" + slot + "}}", value)
    return text


def prompts_for(card, memory="notes", stage="investigating"):
    result = dict(CORE)
    if memory == "points":
        result["decide"] = _points_decide(card, stage)
    else:
        result["decide"] = result["decide"].replace("{{memory}}", MEMORY_SECTION[memory])
    result["write_report"] = (
        result["write_report"]
        .replace("{{report_memory}}", REPORT_MEMORY[memory])
        .replace("{{report_requests}}", REPORT_REQUESTS[memory])
        .replace("{{report_silence}}", REPORT_SILENCE[memory])
    )
    if memory == "points" and POINTS_CARDS[card]["report_plan"]:
        # M190: a cancellation report in the points design names any agreed plan.
        result["write_report"] = result["write_report"].replace(
            "{{write_report_0}}", "{{write_report_0}}\n" + POINTS_CARDS[card]["report_plan"]
        )
    for name in ("decide", "write_report"):
        for slot, value in CARDS[card].items():
            result[name] = result[name].replace("{{" + slot + "}}", value)
    for name in ("decide", "write_message", "write_report"):
        # NC (owner, 2026-11-19): one shared voice for every message WASEL writes.
        result[name] = result[name].replace("{{voice}}", CORE["voice"])
    return result


# The cancellation card's prompts, which the M83 captures were made with.
PROMPT = prompts_for("cancellation")
PROMPT_VERSION = (
    "coordination-investigation:"
    + hashlib.sha256(
        json.dumps(
            {
                "core": CORE,
                "cards": CARDS,
                "memory": MEMORY_SECTION,
                "report_memory": REPORT_MEMORY,
                "points": POINTS,
                "points_cards": POINTS_CARDS,
                # M157 (T7): a tool change is a new prompt version, and shows on its own.
                "tools": actions.TOOLS_VERSION,
            },
            sort_keys=True,
            ensure_ascii=False,
        ).encode()
        + (HERE / "playbook.json").read_bytes()
        + (HERE / "delay_playbook.json").read_bytes()
        + (HERE / "roles.json").read_bytes()
    ).hexdigest()[:12]
)
# Prompt caching (SV63, sources in `latest/prompt_caching_research_2026-11-18.md`). OpenAI models
# reuse an unchanged start of a request only at saved boundaries; by default the one boundary is
# the end of the latest message, which here is the per-call state, so only the instructions were
# reused. The case file is therefore sent in parts: background, then each case message as its own
# part (they are only ever added to), then the current state, with a cache marker on the last part
# before the state. The model sees the same keys and values as before; only the split is new.
BACKGROUND = (
    "rules_card",
    "playbook",
    "role_limits",
    "record_shows",
    "case",
    "opening_messages",
    "people",
)
SPLIT_CALLS = ("decide", "write_report")
CASE_FILE_PARTS = (
    "The case file comes in parts: this background, then each message of `messages` as its own "
    "part, then the current state. Together they are one case file."
)


def _part(content: dict, *, mark: bool) -> dict:
    block = {"type": "text", "text": json.dumps(content, ensure_ascii=False, default=str)}
    if mark:
        block["cache_control"] = {"type": "ephemeral"}
    return {"role": "user", "content": [block]}


def case_file_messages(content: dict, *, decide: bool = False) -> list[dict]:
    """The case file as user messages: background, each message, then the current state."""
    background = {"case_file": CASE_FILE_PARTS} | {
        key: content[key] for key in BACKGROUND if key in content
    }
    messages = list(content.get("messages") or ())
    rest = {
        key: value for key, value in content.items() if key not in BACKGROUND and key != "messages"
    }
    parts = [_part(background, mark=not messages)]
    parts += [
        _part({"messages_part": message}, mark=n == len(messages) - 1)
        for n, message in enumerate(messages)
    ]
    final = {"current_state": rest}
    if decide:
        final["decision_request"] = "Choose one allowed action for the current case."
    parts.append(_part(final, mark=False))
    return parts


def case_file_content(messages: list[dict]) -> dict:
    """The one case file a model call carries, rebuilt from its parts (for fakes and diagnostics);
    a call sent as one JSON message is returned as it is."""
    texts = []
    for message in messages[1:]:
        if message.get("role") != "user":
            break  # a correction round follows the case file
        content = message["content"]
        texts.append(content[0]["text"] if isinstance(content, list) else content)
    parts = [json.loads(text) for text in texts]
    if not parts or "current_state" not in parts[-1]:
        return json.loads(texts[-1]) if texts else {}
    background = dict(parts[0])
    background.pop("case_file", None)
    found = [part["messages_part"] for part in parts[1:-1]]
    return background | {"messages": found} | parts[-1]["current_state"]


# SV64: a correction round resends the unusable answer. One live answer ran about 100 s and was so
# long that resending it pushed the input past `max_input_bytes`, so the wake failed. The model
# only needs to see what it wrote around the problem, so a long answer goes back shortened.
RESENT_HEAD_CHARS = 3000
RESENT_TAIL_CHARS = 1000


def shortened(raw: str) -> str:
    """An unusable answer as it is resent for correction: whole when short, else its start and
    end with a note of how much was left out."""
    if len(raw) <= RESENT_HEAD_CHARS + RESENT_TAIL_CHARS:
        return raw
    left_out = len(raw) - RESENT_HEAD_CHARS - RESENT_TAIL_CHARS
    return (
        raw[:RESENT_HEAD_CHARS]
        + f"\n[... {left_out} characters of this answer left out ...]\n"
        + raw[-RESENT_TAIL_CHARS:]
    )


MAX_REFUSED_IN_A_ROW = 3
# Owner, 2026-11-12: a short question asks one thing. Bundles in R116, R117 and R119 ran to about
# 190 to 220
# characters.
MAX_QUESTION_CHARS = actions.MAX_QUESTION_CHARS
# How a report names each person WASEL can ask (role value -> words, the first used in feedback).
ASKED_WORDS = {
    "parcel_holder": ("driver",),
    "merchant": ("merchant",),
    "branch_staff": ("branch staff", "staff"),
}
CONFIRM_AGAIN = (
    "Please also confirm the order details we sent you.",
    "يرجى أيضاً تأكيد تفاصيل الطلب التي أرسلناها لك.",
)


def runtime_identity():
    """Instruction, schema and playbook identity plus source hashes, for run records."""
    paths = sorted(HERE.glob("*.py")) + [
        HERE / "playbook.json",
        HERE / "roles.json",
        HERE / "delay_playbook.json",
    ]
    paths += [
        HERE.parent / name
        for name in ("agent.py", "tools.py", "messages.py", "routing.py", "watching.py")
    ]
    return {
        "agent": "investigation",
        "rules_cards": CARDS,
        "prompt_cores": CORE,
        "delay_prompts": prompts_for("delay"),
        "points_prompts": {
            card: {stage: prompts_for(card, "points", stage)["decide"] for stage in STAGES}
            for card in CARDS
        },
        "points_report_prompts": {
            card: prompts_for(card, "points")["write_report"] for card in CARDS
        },
        "tools_version": actions.TOOLS_VERSION,
        "tools": actions.tool_list(),
        "delay_schemas": {
            "decide": DelayDecideStep.model_json_schema(),
            "write_report": DelayReport.model_json_schema(),
        },
        "points_cancellation_report_schema": PlanReport.model_json_schema(),
        "delay_playbook": DELAY_PLAYBOOK,
        "prompts": {f"{name}.md": text for name, text in PROMPT.items()},
        "roles": ROLE_LIMITS,
        "schemas": {name: schema.model_json_schema() for name, schema in SCHEMAS.items()},
        "playbooks": {reason: playbook_for(reason) for reason in PLAYBOOK["reasons"]},
        "unknown_reason": playbook_for(None),
        "source_hashes": {
            path.name if path.parent == HERE else f"coordination/{path.name}": hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
            for path in paths
        },
    }


class Note(Record):
    """One line of the agent's case record. `refs` are message numbers; code checks them and adds
    who sent each.
    """

    text: str = Field(max_length=500)
    kind: Literal["said", "record", "judgment", "unknown"]
    refs: tuple[int, ...] = ()


class LedgerUpdate(Record):
    """The decider's reading of where one asked question stands. Whether a reply came is code's to
    say.
    """

    question: str = Field(max_length=80)  # its id, read from the start (R122)
    addressed: bool
    known: bool
    part_unknown: str | None = Field(default=None, max_length=300)
    refs: tuple[int, ...] = ()


class LikelyAnswer(Record):
    """A reply the person could realistically give, and what it would change (owner, 2026-11-13)."""

    answer: str = Field(max_length=160)
    changes: Literal["cause", "report", "manager_decision", "nothing"]
    how: str = Field(max_length=200)


class Ask(Record):
    to: Literal["merchant", "parcel_holder"]
    holder_step: int | None = None
    kind: Literal["question", "request"]
    # M156: with the points design, the open point this question serves (an `id` from `points`,
    # or "new: <what you need>" for a fact no point covers). Ignored without points.
    point: str | None = Field(default=None, max_length=200)
    about: str = Field(max_length=160)
    question: str = Field(max_length=400)
    answers: tuple[LikelyAnswer, ...] = Field(min_length=2, max_length=3)


class Tell(Record):
    to: Literal["merchant", "parcel_holder", "branch_manager"]
    holder_step: int | None = None
    kind: Literal["answer", "result", "manager_update"]
    note: str = Field(max_length=800)


class Handoff(Record):
    issue: str = Field(max_length=500)
    next_owner: str = Field(max_length=120)


class DecideStep(Record):
    """One step: the case record, the question ledger, thinking, then one action."""

    notes: tuple[Note, ...]
    ledger: tuple[LedgerUpdate, ...] = ()
    thinking: str
    next: Literal["check", "ask", "tell", "report", "handoff", "wait", "close"]
    check: Literal["order_steps", "order_details", "earlier_cases", "transcript"] | None = None
    refresh_reason: str | None = Field(default=None, max_length=400)
    ask: tuple[Ask, ...] = Field(default=(), max_length=2)
    tell: Tell | None = None
    handoff: Handoff | None = None
    closing: base.Closing | None = None


class StaffAsk(Ask):
    to: Literal["merchant", "parcel_holder", "branch_staff", "branch_manager"]


class StaffTell(Tell):
    to: Literal["merchant", "parcel_holder", "branch_staff", "branch_manager"]


class StaffDecideStep(DecideStep):
    """Additional fact contacts only for branch-holder/staff cases; default schema stays frozen."""

    ask: tuple[StaffAsk, ...] = Field(default=(), max_length=2)
    tell: StaffTell | None = None


class CancellationStaffAsk(StaffAsk):
    custody_gap: str | None = Field(
        default=None,
        max_length=300,
        description=(
            "Required when asking branch_staff: the fact about where the parcel is or its "
            "condition that the record and the people who held it cannot give."
        ),
    )


class CancellationStaffDecideStep(StaffDecideStep):
    """Branch-holder cancellations (M94): staff questions name the custody gap they fill."""

    ask: tuple[CancellationStaffAsk, ...] = Field(default=(), max_length=2)


class DelayDecideStep(StaffDecideStep):
    next: Literal["check", "ask", "tell", "report", "handoff", "wait", "close", "quiet_wait"]
    agreement: Agreement | None = None
    report_reason: (
        Literal[
            "order_change", "unsettled_conflict", "cannot_or_silent", "new_trigger_after_agreement"
        ]
        | None
    ) = None


class Translation(Record):
    arabic_text: str = Field(max_length=1500)


class Report(Record):
    """The report covers each part, with content or "unknown" (owner, 2026-11-12)."""

    problem_clear: bool
    record_and_rejection: str = Field(min_length=1, max_length=500)
    driver_account: str = Field(min_length=1, max_length=600)
    customer_account: str = Field(min_length=1, max_length=600)
    cause: str = Field(min_length=1, max_length=500)
    this_trip: str = Field(min_length=1, max_length=400)
    requests_and_results: str = Field(min_length=1, max_length=400)
    limits: str = Field(min_length=1, max_length=500)
    decision_needed: str = Field(min_length=1, max_length=500)
    record_errors: tuple[str, ...] = ()
    differences: tuple[base.Difference, ...] = ()
    suggestion: str = Field(min_length=1, max_length=800)
    if_no_response: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _differences_have_two_sources(self):
        # R122: a person's own correction was listed as two accounts that differ (owner,
        # 2026-11-12).
        for item in self.differences:
            if (item.first.source, item.first.holder_step) == (
                item.second.source,
                item.second.holder_step,
            ):
                raise ValueError(
                    "a difference needs two different sources; write a person's own correction in "
                    "their account"
                )
        return self


# Shared report parts retain the frozen cancellation schema. Delay substitutes the opening
# field and adds the agreement; all other parts and validation are shared.
DelayReport = create_model(
    "DelayReport",
    **{
        ("record_and_delay" if name == "record_and_rejection" else name): (field.annotation, field)
        for name, field in Report.model_fields.items()
    },
    agreement=(str, Field(min_length=1, max_length=800)),
    __validators__={
        "_differences_have_two_sources": model_validator(mode="after")(
            Report._differences_have_two_sources
        )
    },
)


class PlanReport(Report):
    """M190: a points-design cancellation report also gives the plan people agreed, if any."""

    agreement: str = Field(default="None", min_length=1, max_length=800)


SCHEMAS = {
    "write_message": base.Written,
    "read_confirmation": base.ConfirmationRead,
    "read_decision": base.DecisionRead,
    "read_follow_through": base.FollowThroughRead,
    "read_decision_step": base.DecisionStepRead,
    "read_commitment": base.CommitmentRead,
    "decide": DecideStep,
    "translate": Translation,
    "write_report": Report,
    "write_memory": case_points.MemoryWrite,
}


@dataclass
class ModelCalls:
    """One model per named call, each with its prompt and schema."""

    models: dict

    async def ask(self, name, content, context, trace, check=None, schema=None):
        seen = len(context.events)
        tools_schema = schema
        schema = SCHEMAS[name]
        card = content.get("rules_card", "cancellation")
        if tools_schema is not None:
            # M157: the points design's decision, offering only this stage's tools.
            schema = tools_schema
        elif card == "delay" and name == "decide":
            schema = DelayDecideStep
        elif card == "delay" and name == "write_report":
            schema = DelayReport
        elif name == "write_report" and isinstance(content, dict) and "points" in content:
            schema = PlanReport  # M190: the cancellation report names any agreed plan
        if (
            tools_schema is None  # 2026-11-24 run: it replaced the points tools schema
            and card == "cancellation"
            and name == "decide"
            and (
                "branch_holder_contact" in content.get("people", {})
                or "branch_staff" in content.get("role_limits", {})
            )
        ):
            schema = CancellationStaffDecideStep
        model = self.models[name]
        if tools_schema is not None and hasattr(model, "with_schema"):
            model = model.with_schema(actions.json_schema(schema), f"investigation_{name}_tools")
        elif schema is not SCHEMAS[name] and hasattr(model, "with_schema"):
            model = model.with_schema(
                schema.model_json_schema(),
                f"investigation_{name}_"
                + ("plan" if schema is PlanReport else card if card == "delay" else "staff"),
            )
        memory = "points" if isinstance(content, dict) and "points" in content else "notes"
        stage = decision_stage(content) if memory == "points" else "investigating"
        messages = [{"role": "system", "content": prompts_for(card, memory, stage)[name]}]
        if name in SPLIT_CALLS and isinstance(content, dict):
            messages += case_file_messages(content, decide=name == "decide" and memory == "points")
        else:
            messages.append(
                {"role": "user", "content": json.dumps(content, ensure_ascii=False, default=str)}
            )
        for _ in range(3):
            context.start_model()
            raw = await model.complete(messages, context)
            try:
                result = schema.model_validate(json.JSONDecoder().raw_decode(raw.strip())[0])
                # A case rule the schema cannot know is corrected the same way.
                if check is not None and (problem := check(result)):
                    raise ValueError(problem)
            except (ValueError, ValidationError) as error:
                if tools_schema is not None and isinstance(error, ValidationError):
                    # M157: say which tool is not offered, or what its own fields lack.
                    error = ValueError(actions.problem(schema, raw, error))
                # Tracing 2e: an answer that did not match its schema is asked again.
                tracing.current().add_event(
                    "answer_corrected", {"call": name, "problem": str(error)[:300]}
                )
                messages.append({"role": "assistant", "content": shortened(raw)})
                messages.append(
                    {
                        "role": "user",
                        "content": f"Return one JSON object matching the schema. Problem: "
                        f"{str(error)[:400]}",
                    }
                )
                continue
            cost = [e for e in context.events[seen:] if e.get("kind") == "model"]
            trace(
                "call",
                name=name,
                result=result.model_dump(mode="json"),
                model=cost,
                rules_card=card if name in ("decide", "write_report") else "shared",
            )
            return result
        raise DependencyFailure("invalid_model_output")


# M166 (owner, 2026-11-23: "Yes"): in the points design the driver may be asked once in a case to
# try again on this trip, with another call or a detail someone gave; no order record changes.
# The 2026-11-13 limits in roles.json stay as they are for the "notes" design.
RETRY_ON_THIS_TRIP = (
    "try again once on this trip when asked: call the customer again, or use a delivery detail "
    "someone gave (floor, flat, entrance), and say what happened"
)
WASEL_RETRY = (
    "ask the driver once in a case to try again on this trip: call the customer again, or use a "
    "detail someone gave (floor, flat, entrance) that changes no order record"
)
OLD_HOLDER_CALL = (
    "call the number on the order and report the result, when the number they called was not "
    "that one or after the number was corrected"
)
OLD_WASEL_CALL = (
    "request only a call to the number on the order before the manager decides, when the driver "
    "called another number or after the number was corrected"
)


def points_role_limits(limits: dict) -> dict:
    """The role limits the points decider reads: as roles.json, with M166's retry on this trip."""
    changed = dict(limits)
    for role, old, new in (
        ("parcel_holder", OLD_HOLDER_CALL, RETRY_ON_THIS_TRIP),
        ("wasel", OLD_WASEL_CALL, WASEL_RETRY),
    ):
        if role in changed:
            can = [new if item == old else item for item in changed[role]["can"]]
            changed[role] = {**changed[role], "can": can}
    if "wasel" in changed:
        changed["wasel"] = {
            **changed["wasel"],
            "cannot": [
                "treat a person's proposal or agreement as permission to change records"
                if item.startswith("treat a person's proposal or agreement")
                else item
                for item in changed["wasel"]["cannot"]
            ],
        }
    return changed


@dataclass(frozen=True)
class _Question:
    """A question or call request from the points design's tools, as `_ask` reads one."""

    to: str
    holder_step: int | None
    kind: str
    about: str
    question: str
    point: str
    custody_gap: str | None = None
    delivery_details: str | None = None


def decision_reason(tools) -> str | None:
    """The latest decision's thinking, as the wait tool records it."""
    trace = tools.store.case_trace(tools.merchant_id, tools.case.case_id)
    steps = [e for e in trace if e.kind == "open_step"]
    return (steps[-1].data["step"].get("thinking") or "")[:500] if steps else None


def question_id(raw: str) -> str:
    """The leading question id, as in "Q1" or "Q1: Please…" (R122: the decider added the question's
    start).
    """
    found = re.match(r"\s*(Q\d+)\b", raw)
    return found.group(1) if found else raw.strip()


PLAYBOOK = json.loads((HERE / "playbook.json").read_text(encoding="utf-8"))


def _with_then(causes: list, then: str, *, points: bool) -> list:
    """Each cause with what to do once it is established, then the card's next step (M159 P5):
    the action is shared data; each playbook says what follows it."""
    if points:
        return [
            {
                **cause,
                "when_established": (
                    "A missing detail for the same address may help the driver finish this trip. "
                    "A change to the address on the order goes to the Branch Manager."
                ),
            }
            if cause["id"] == "C_ADDRESS_INCOMPLETE"
            else cause
            for cause in causes
        ]
    return [
        {**cause, "when_established": f"{cause.get('when_established', '')} {then}".strip()}
        for cause in causes
    ]


POINTS_PLAYBOOK_NOTE = (
    "Possible explanations and checks for this recorded reason. Use the ones that could change "
    "the next feasible action or manager decision. Use accounts already given and follow the "
    "evidence when it points to a different obstacle."
)


POINTS_TRIP_NOTE = "Check a remaining condition only if it could change a feasible next action."


# The made-up English labels older stories still use, read as the company's own labels until
# those stories are converted (2026-11-28, order export findings, proposal 1).
OLD_LABELS = {
    "No Answer": "No Answer لم يرد",
    "Customer not at address": "Not Available غير موجود",
    "Customer refused": "لا يريد الاستلام - Cancel By Customer",
    "will be delivered next time": "سيتم توصيله في المرة الثانية",
    "Wrong Number": "Wrong Number رقم غلط",
    "Numerous Postpone": "Numerous Postpone تأجيل أكثر من مرة",
}


def playbook_for(reason: str | None, *, points: bool = False) -> dict:
    """The cause-based playbook for the recorded reason: possible causes, the questions that test
    each and when they apply, and what to do once one is established (owner, 2026-11-13). Help,
    not a script; drafts, not company rules (T009). Built from playbook.json.
    """
    general = PLAYBOOK["general"]
    specific = PLAYBOOK["reasons"].get(OLD_LABELS.get(reason, reason), {})
    book = {
        "recorded_reason": reason,
        "note": POINTS_PLAYBOOK_NOTE if points else PLAYBOOK["note"],
        "first": general["first"],
        "checks": general["checks"],
        "customer_side": general["customer_side"],
        "possible_causes": _with_then(
            general["causes"] + specific.get("causes", []), PLAYBOOK["then"], points=points
        ),
        "after_the_cause": (
            {**general["after_the_cause"], "note": POINTS_TRIP_NOTE}
            if points
            else general["after_the_cause"]
        ),
        "report_topics_only": general["report_topics_only"],
    }
    if specific.get("advice"):
        book["advice"] = specific["advice"]  # M159 (P6): advice for this recorded reason
    return book


DELAY_PLAYBOOK = json.loads((HERE / "delay_playbook.json").read_text())


def delay_playbook_for(reason, *, points: bool = False):
    """The same parts as the cancellation playbook, with the delay's first step, note and next
    step, plus the delay-only causes for the reason, all as data (M159 P3)."""
    general = PLAYBOOK["general"]
    label = OLD_LABELS.get(reason, reason)
    specific = PLAYBOOK["reasons"].get(label, {})
    extra = [
        cause
        for cause in DELAY_PLAYBOOK["additional_causes"]
        if (label or "no reason").casefold() in [r.casefold() for r in cause["matches"]]
    ]
    book = {
        "recorded_reason": reason,
        "draft_status": DELAY_PLAYBOOK["status"],
        "note": POINTS_PLAYBOOK_NOTE if points else DELAY_PLAYBOOK["note"],
        "first": DELAY_PLAYBOOK["first"],
        "matching_cancellation_reasons": DELAY_PLAYBOOK["matching_cancellation_reasons"],
        "checks": general["checks"],
        "customer_side": general["customer_side"],
        "possible_causes": _with_then(
            general["causes"] + specific.get("causes", []) + extra,
            DELAY_PLAYBOOK["then"],
            points=points,
        ),
        "after_the_cause": (
            {**general["after_the_cause"], "note": POINTS_TRIP_NOTE}
            if points
            else general["after_the_cause"]
        ),
    }
    if specific.get("advice"):
        book["advice"] = specific["advice"]
    return book


# M190 (owner, 2026-11-25: "yes, only for plan reports"): a cancellation report that carries an
# agreed plan ends with a plain yes or no; every other report keeps the open question.
PLAN_QUESTION = "Do you approve this plan and lift the cancel request? Reply yes or no."


def _plan_report(report) -> bool:
    return isinstance(report, Report) and _says_something(getattr(report, "agreement", None))


_YOU_ASKED = re.compile(r"\b[Yy]ou (asked|requested|reminded|followed up|sent|told|messaged)\b")
_YOUR_ASK = re.compile(r"\b[Yy]our (follow-up|reminder|request|question|message)")


def _wasel_voice(text: str | None) -> str | None:
    """M207 (owner, 2026-11-26): what WASEL asked is WASEL's, never the manager's.

    The report speaks to the Branch Manager as "you", and probe 3 wrote "You asked the driver to
    call" and "your follow-up" for WASEL's own requests. This part only lists WASEL's requests,
    so "you asked" there is always wrong.
    """
    if not text:
        return text
    text = _YOU_ASKED.sub(lambda m: f"WASEL {m.group(1)}", text)
    return _YOUR_ASK.sub(lambda m: f"WASEL's {m.group(1)}", text)


def _says_something(text) -> bool:
    """R179: a short-report line that would only say "None" or "Unknown" is left out."""
    words = (text or "").strip().rstrip(".").lower()
    return bool(words) and words not in ("none", "no", "unknown", "n/a")


class InvestigationReportTools(base.InvestigationTools):
    """The report layout: each covered part, then what each person said, word for word."""

    def _holder_heading(self) -> str:
        """R193: plain words, not the system's "current holder"."""
        current = self.history.current_step if self.history is not None else None
        if current is not None and current.holder.kind in ("branch", "virtual"):
            return "The branch's account"
        return "The driver's account"

    def _render(self, what, solution, claims, conflicts, unknowns, checked, undetermined=None):
        report = self.report
        lines = [BANNER] if self.policy.simulated else []
        lines += [
            f"WASEL report for order {self.case.company_order_number}",
            f"Case: {self.case.case_id}",
            "",
        ]
        if history := self._order_history():
            lines += [history, ""]
        for title, value in (
            (
                "The record and the merchant's rejection"
                if isinstance(report, Report)
                else "The delay and any agreed step",
                (
                    report.record_and_rejection
                    + (
                        f"\nAgreed plan: {report.agreement}"
                        if _says_something(getattr(report, "agreement", None))
                        else ""
                    )
                )
                if isinstance(report, Report)
                else f"{report.record_and_delay}\nAgreed next step: {report.agreement}",
            ),
            (
                "The driver's account" if isinstance(report, Report) else self._holder_heading(),
                report.driver_account,
            ),
            ("The customer's account", report.customer_account),
            (
                "Why it failed" if report.problem_clear else "Why it failed (not determined)",
                report.cause,
            ),
            ("This trip", report.this_trip),
            ("Requests made and their results", _wasel_voice(report.requests_and_results)),
            ("Limits for the next step", report.limits),
            ("What you need to decide", report.decision_needed),
        ):
            lines += [f"{title}:", value, ""]
        if report.record_errors:
            lines += ["Errors on the record:", *[f"- {item}" for item in report.record_errors], ""]
        lines += ["Suggested next move:", solution, ""]
        if pin := getattr(self, "confirmed_pin_change", None):
            lines += [part for part in (pin.entrance, pin.url, "") if part is not None]
        if report.if_no_response:
            lines += ["If they stay silent:", report.if_no_response, ""]
        if report.differences:
            lines.append("Where accounts differ:")
            for item in report.differences:
                lines.append(
                    f"- {base._who(item.first.model_dump(), self.history)}: "
                    f"{base._sentence(item.first.text)} "
                    f"{base._who(item.second.model_dump(), self.history)}: "
                    f"{base._sentence(item.second.text)}"
                )
            lines.append("")
        if self.said_lines:
            lines += ["What each person said:", *[f"- {line}" for line in self.said_lines], ""]
        lines.append(PLAN_QUESTION if _plan_report(report) else "Reply with what should happen.")
        # NC (owner, 2026-11-19): the manager gets a short report; the full one stays in the
        # case record and is sent when they reply "details".
        self.trace("report_details", text="\n".join(lines))
        return self._short(solution)

    def _order_history(self) -> str | None:
        """M142: earlier delays and cancellations on this order, written by code, not the model.

        Company steps before this case opened, and WASEL's earlier cases with how they ended.
        """

        def day(moment):
            local = moment.astimezone(BEIRUT)
            return f"{local.day} {local.strftime('%b')}"

        def entry(step):
            when = day(step.occurred_at)
            return f"{when}, {step.reason}" if step.reason else when

        earlier = [
            s
            for s in self.history.steps
            if s.status in NOT_COMPLETION and s.sequence < self.case.opened_at_step
        ]
        delays = [s for s in earlier if s.status != "Request Cancel"]
        cancels = [s for s in earlier if s.status == "Request Cancel"]
        parts = []
        if delays:
            times = "once" if len(delays) == 1 else f"{len(delays)} times"
            parts.append(f"delayed {times} ({'; '.join(entry(s) for s in delays)})")
        if cancels:
            times = "once" if len(cancels) == 1 else f"{len(cancels)} times"
            parts.append(f"cancellation requested {times} ({'; '.join(entry(s) for s in cancels)})")
        cases = [
            case
            for case in self.store.cases_for_order(self.merchant_id, self.case.company_order_number)
            if case.case_id != self.case.case_id
        ]
        for case in sorted(cases, key=lambda c: c.opened_at):
            issue = "cancellation" if case.trigger == "rejected_cancellation" else "delay"
            ended = (
                f"closed: {(case.closure_reason or 'no reason saved')[:160].rstrip('. ')}"
                if case.closed_at
                else "still open"
            )
            parts.append(f"earlier WASEL {issue} case on {day(case.opened_at)}, {ended}")
        if not parts:
            return None
        return "Earlier on this order: " + "; ".join(parts)

    def _short(self, solution) -> str:
        report = self.report
        lines = [BANNER] if self.policy.simulated else []
        lines.append(f"What happened: {report.cause}")
        # M194 (owner, 2026-11-25): calls WASEL asked for and questions left unanswered reach the
        # short message, not only the full report.
        tried = _wasel_voice(getattr(report, "requests_and_results", None))
        if _says_something(tried):
            lines.append(f"What WASEL tried: {tried}")
        # M215 (owner, 2026-11-26): Story 10's short message named "the requested concierge
        # handoff" without who asked or the Whish payment; the manager held back.
        needed = getattr(report, "decision_needed", None)
        saved = self.store.load_case(self.merchant_id, self.case.case_id).delay_report_required
        if saved == "order_change" and _says_something(needed):
            lines.append(f"Decision needed: {needed}")
        if history := self._order_history():
            lines.append(history)
        # M216: written by code, so the comparison cannot be left out (Story 11's replay gave
        # only the merchant's figure).
        for key, values in (getattr(self, "record_differences_seen", None) or {}).items():
            lines.append(
                f"Company record: {key.replace('_', ' ')} is {values['company_now']} now; the "
                f"merchant first submitted {values['merchant_submitted']}."
            )
        if _says_something(getattr(report, "agreement", None)):
            label = "Agreed plan" if isinstance(report, Report) else "Agreed next step"
            lines.append(f"{label}: {report.agreement}")
        for item in report.differences or ():
            lines.append(
                f"- {base._who(item.first.model_dump(), self.history)}: "
                f"{base._sentence(item.first.text)} "
                f"{base._who(item.second.model_dump(), self.history)}: "
                f"{base._sentence(item.second.text)}"
            )
        if report.record_errors:
            lines.append("On the record: " + " ".join(report.record_errors))
        lines.append(f"Suggestion: {solution}")
        pin = getattr(self, "confirmed_pin_change", None)
        if pin:
            lines = [without_map_links(line) for line in lines]
            lines.extend(part for part in (pin.entrance, pin.url) if part)
        if report.if_no_response:
            fallback = without_map_links(report.if_no_response) if pin else report.if_no_response
            lines.append(f"If they stay silent: {fallback}")
        lines += [
            "",
            PLAN_QUESTION if _plan_report(report) else "What should happen with this order?",
            'Reply "details" for the full report and everyone\'s exact words.',
        ]
        return "\n".join(lines)


def contactable(ask_to: tuple, people: dict) -> tuple:
    """Who an `ask` may go to among the people the case can reach. 2026-11-24 run (owner: "Yes,
    fix those two"): branch staff with no contact were offered, each ask came back `no_contact`
    and the case stalled. The driver stays: `ask` routes to the right holder."""
    return tuple(
        role
        for role in ask_to
        if role == CoordinationRole.PARCEL_HOLDER.value
        or people.get(role, {}).get("can_be_contacted")
    )


# Tools that only read: a read does not use the reply that woke the case.
READ_TOOLS = frozenset({"read_order_details", "read_earlier_cases", "read_transcript"})


class CaseInvestigator(ProgressMixin, EvidenceMixin, base.InvestigatorBase):
    prompt_version = PROMPT_VERSION
    supports_delay_triggers = True

    async def _loop(self, case, tools, context):
        card = "cancellation" if is_cancellation(tools.store, case) else "delay"
        self._trace(case, "rules_card_selected", card=card, prompt_version=PROMPT_VERSION)
        return await super()._loop(case, tools, context)

    # Closing messages after a manager decision (owner, 2026-11-13, after R140).

    def _others_must_act(self, tools, role: str) -> list[str]:
        """Who else the latest manager decision asks to act, so this person is not told the case is
        closed.
        """
        reads = [
            e.data["result"]
            for e in self._events(tools, "call")
            if e.data.get("name") == "read_decision"
        ]
        acting = (reads[-1] or {}).get("who_must_act") or [] if reads else []
        return [other for other in acting if other != role]

    async def _call(self, tools, name, content, check=None, schema=None):
        if name == "write_message" and content.get("kind") == "closing":
            # A closing message does not ask for the details check (owner, 2026-11-14, after R143).
            content = {
                **content,
                "others_must_act": self._others_must_act(tools, content["to"]),
                "also_ask_to_confirm": False,
            }
        return await super()._call(tools, name, content, check, schema)

    async def _send(
        self, case, tools, role, holder_step, written, kind, asks_to_act=None, *, after=None
    ) -> list[str]:
        if kind == "closing" and not asks_to_act and self._others_must_act(tools, role.value):
            # The case is not finished while someone else must still act.
            written = base.Written(
                text=base._without_closed(written.text),
                arabic_text=written.arabic_text and base._without_closed(written.arabic_text),
            )
        if after:
            # The validated destination owns the map link, even if the writer included one.
            written = base.Written(
                text=without_map_links(written.text),
                arabic_text=written.arabic_text and without_map_links(written.arabic_text),
            )
        return await super()._send(
            case, tools, role, holder_step, written, kind, asks_to_act, after=after
        )

    # The decider reads replies itself; code keeps them word for word.

    async def _read_replies(self, tools) -> None:
        """M156 (AM2): with the points design, the memory writer reads replies that arrived since
        it last read the case, once per wake; code accepts only updates whose quote is found word
        for word in the cited new reply."""
        if not self._points_mode():
            return None
        numbers = self._message_numbers(tools)
        upto = max((e.data["upto"] for e in self._events(tools, "memory_read")), default=0)
        participants = tools._participants()
        new = {}
        for message in tools._messages():
            number = numbers[str(message.message_id)]
            if isinstance(message, InboundMessage) and number > upto and message.text.strip():
                new[number] = (participants[message.thread_id].role.value, message.text)
        if not new:
            return None
        points = self._points(tools)
        served = {e.data["question"]: e.data["point"] for e in self._events(tools, "point_asked")}
        content = {
            "points": [
                {"id": p.id, "label": p.label, "state": p.state, "who_could_know": list(p.who)}
                | ({"quote": p.quote} if p.quote else {})
                for p in points.values()
            ],
            "questions": [
                {
                    "id": e.data["id"],
                    "to": e.data["to"],
                    "question": e.data["question"],
                    "point": served.get(e.data["id"]),
                }
                for e in self._events(tools, "open_asked")
            ],
            "new_replies": [
                {"number": n, "from": who, "text": text} for n, (who, text) in sorted(new.items())
            ],
        }
        texts = {n: text for n, (_, text) in new.items()}

        def check(write):
            problems = case_points.check_updates(case_points.with_ids(write, points), points, texts)
            return "; ".join(problems) if problems else None

        written = await self._call(tools, "write_memory", content, check=check)
        written = case_points.with_ids(written, points)
        senders = {n: who for n, (who, _) in new.items()}
        asked = {(e.data["point"], e.data["to"]) for e in self._events(tools, "point_asked")}
        kept, dropped = case_points.screen(written, points, senders, asked)
        for update in kept:
            self._trace(tools.case, "point_update", by="writer", **update.model_dump(mode="json"))
        for update, why in dropped:
            # Kept for the record and for Insights; the point keeps its state.
            self._trace(
                tools.case,
                "point_update_dropped",
                reason=why,
                **update.model_dump(mode="json"),
            )
        self._trace(tools.case, "memory_read", upto=max(new))
        return None

    def _points_mode(self) -> bool:
        return getattr(self.policy, "coordination_memory", "notes") == "points"

    def _points(self, tools) -> dict:
        """The case points (M156): code's list for this kind of case, folded with saved events."""
        reason = self._reason(tools)
        if is_cancellation(tools.store, tools.case):
            kind, playbook = "cancellation", playbook_for(reason)
        else:
            kind, playbook = "delay", delay_playbook_for(reason)
        trace = tools.store.case_trace(tools.merchant_id, tools.case.case_id)
        added = [
            (e.data["point"], e.data["label"], tuple(e.data["who"]))
            for e in trace
            if e.kind == "point_added"
        ]
        points = case_points.catalogue(kind, playbook, added)
        return case_points.fold(points, [e for e in trace if e.kind.startswith("point_")])

    def _rounds(self, tools) -> dict:
        """Questions each person had before the report (AM4); the Branch Manager is not counted.
        M163 (owner, 2026-11-23): only questions since the latest watched agreed step count, as
        following up that step is a new conversation."""
        trace = tools.store.case_trace(tools.merchant_id, tools.case.case_id)
        watched = max((i for i, e in enumerate(trace) if e.kind == "delay_agreed"), default=-1)
        used: dict = {}
        for event in trace[watched + 1 :]:
            if event.kind != "open_asked":
                continue
            role = event.data["to"]
            if role != CoordinationRole.BRANCH_MANAGER.value:
                used[role] = used.get(role, 0) + 1
        return used

    def _task_rounds(self, tools) -> dict:
        """Questions each person had since the current manager task began (owner, 2026-11-24:
        the asked question plus one follow-up). The Branch Manager is not counted."""
        proposal = tools._proposal()
        if proposal is None:
            return {}
        trace = tools.store.case_trace(tools.merchant_id, tools.case.case_id)
        start = max(
            (
                i
                for i, e in enumerate(trace)
                if e.kind == "manager_task"
                and e.data.get("proposal_id") == str(proposal.proposal_id)
            ),
            default=None,
        )
        if start is None:
            return {}
        used: dict = {}
        for event in trace[start + 1 :]:
            if event.kind != "open_asked":
                continue
            role = event.data["to"]
            if role != CoordinationRole.BRANCH_MANAGER.value:
                used[role] = used.get(role, 0) + 1
        return used

    def _task_limits_apply(self, tools, stage) -> bool:
        return self._points_mode() and stage == "investigating" and bool(self._manager_task(tools))

    def _repeated_customer_check(self, tools, thread, ask) -> bool:
        """M189: carry delivered checks across renewals of the manager's task."""
        requested = case_points.customer_check(ask.question)
        if requested is None or ask.kind != "question":
            return False
        point = self._points(tools).get((ask.point or "").strip())
        if point is None:
            return False
        trace = tools.store.case_trace(tools.merchant_id, tools.case.case_id)
        labels = {point.id}
        added = [e.data["label"] for e in trace if e.kind == "point_added"]
        if point.added and added.count(point.label) == 1:
            labels.add(f"new: {point.label}")
        started = next(e.recorded_at for e in trace if e.kind == "manager_task")
        # A new fact may make it worth checking again. Count only evidence backed by a new
        # incoming message. Repeated quotes and task renewals leave the count in place.
        messages = tools._messages()
        incoming_at = {
            str(m.message_id): m.received_at for m in messages if isinstance(m, InboundMessage)
        }
        received = {
            e.data["number"]: incoming_at[e.data["message_id"]]
            for e in trace
            if e.kind == "open_message_identity" and e.data["message_id"] in incoming_at
        }
        settled = set()
        for event in trace:
            if event.kind != "point_update" or event.data.get("state") != "settled":
                continue
            evidence = (event.data["point"], case_points.normalize(event.data.get("quote") or ""))
            at = received.get(event.data.get("message"))
            if evidence[1] and at is not None and evidence not in settled:
                started = max(started, at)
                settled.add(evidence)

        # The saved send plan ties the point and exact question to its delivered message.
        # Include staff-confirmed sends once, from when staff confirmed delivery.
        confirmed = {
            e.data["message_id"]: e.recorded_at
            for e in trace
            if e.kind == "send_confirmed_by_staff"
        }
        deliveries, replies = [], []
        for message in messages:
            if message.thread_id != thread.thread_id:
                continue
            if isinstance(message, InboundMessage):
                replies.append(message)
                continue
            at = (
                message.claimed_at
                if message.state == OutboundState.SENT
                else confirmed.get(str(message.message_id))
            )
            if at is None or at < started or not message.follow_up:
                continue
            for record in json.loads(message.follow_up).get("records", ()):
                if record["kind"] == "open_asked":
                    deliveries.append((at, record["data"]))

        unanswered = 0
        next_ask = None
        relative_day = re.search(r"\b(?:today|tomorrow|tonight)\b", requested)
        local_day = tools.clock().astimezone(BEIRUT).date()
        for at, question in sorted(deliveries, key=lambda item: item[0], reverse=True):
            end, next_ask = next_ask, at
            if relative_day and at.astimezone(BEIRUT).date() != local_day:
                break
            about = question["about"].strip()
            if about.lower().startswith("new:"):
                about = f"new: {about[4:].strip()}"
            if about not in labels or (
                case_points.customer_check(question["question"]) != requested
            ):
                continue
            answers = [
                r for r in replies if at <= r.received_at and (end is None or r.received_at < end)
            ]
            if not answers or not case_points.check_non_answer(
                answers[-1].text, [r.text for r in replies if r.received_at < at]
            ):
                break
            unanswered += 1
            if unanswered >= case_points.ASKS_AFTER_A_NON_ANSWER:
                return True
        return False

    def _limits_apply(self, tools, stage) -> bool:
        return (
            self._points_mode()
            and stage == "investigating"
            and tools._proposal() is None
            and not self._manager_task(tools)
        )

    async def _ask_with_points(self, case, tools, stage, asks) -> list[str] | None:
        """Question limits before a question goes out (AM4). Returns problems, or None to go on
        with the asks (each then names a point the caller records)."""
        if self._task_limits_apply(tools, stage):
            used = self._task_rounds(tools)
            over = [
                ask.to
                for ask in asks
                if ask.to != CoordinationRole.BRANCH_MANAGER.value
                and used.get(ask.to, 0) >= case_points.TASK_ROUNDS_PER_PERSON
            ]
            if over:
                return [
                    refuse(
                        "task_question_limit",
                        f"{over[0]} already had the manager's question and one follow-up in this "
                        "task: tell the manager what you have (`update_manager`).",
                    )
                ]
            return None
        if not self._limits_apply(tools, stage):
            return None
        points = self._points(tools)
        if sum(self._rounds(tools).values()) >= case_points.ROUNDS_PER_CASE:
            issue = (
                f"The case reached {case_points.ROUNDS_PER_CASE} questions before a report "
                "(safety stop)."
            )
            self._trace(case, "open_handoff", issue=issue, next_owner="staff")
            tools.store.flag_case(
                tools.merchant_id, case.case_id, reason="question_limit", at=tools.clock()
            )
            tools.finished = "flagged"
            return []
        problems = []
        for ask in asks:
            if ask.kind == "request" and not self._may_request_again(tools):
                problems.append(
                    refuse(
                        "call_requested",
                        "The driver was already asked to try again, and nobody else has given "
                        "anything new since: wait for the result, or report what they said.",
                    )
                )
                continue
            named = (ask.point or "").strip()
            if not named:
                problems.append(
                    refuse(
                        "point_missing",
                        "Name in `point` the open point this question serves (an `id` from "
                        "`points`), or `new: <the fact>`.",
                    )
                )
                continue
            if named.lower().startswith("new:"):
                label = named[4:].strip()
                if not label:
                    problems.append(
                        refuse("point_missing", "`new:` needs the fact the question is for.")
                    )
                continue
            point = points.get(named)
            if point is None:
                problems.append(
                    refuse(
                        "point_unknown",
                        f"{named} is not a point of this case; use an `id` from `points` or "
                        "a test `id` from `playbook`, or `new: <the fact>`.",
                    )
                )
                continue
            # M211: a person who cannot say leaves the point unavailable from them; a call to the
            # customer asks someone else (the one call request per case still applies, M166).
            unavailable_call = ask.kind == "request" and point.state == "unavailable"
            if point.state in case_points.DONE and not unavailable_call:
                problems.append(
                    refuse(
                        "point_settled",
                        f"Point {named} is {point.state}"
                        + (f" (message {point.message}: “{point.quote}”)" if point.quote else "")
                        + ": do not ask about it again; use what it holds.",
                    )
                )
                continue
            role = ask.to
            asked_this = [
                e
                for e in self._events(tools, "point_asked")
                if e.data["point"] == named and e.data["to"] == role
            ]
            # M167: one question per point and person; their reply is their answer. A call
            # request is another act, kept to one per case (M166).
            # M187: their own reply left the point vague (it did not answer): one clear re-ask.
            vague_from_them = (
                point.state == "vague"
                and self._senders(tools).get(point.message, {}).get("from") == role
            )
            allowed = (
                case_points.ASKS_AFTER_A_NON_ANSWER
                if vague_from_them
                else case_points.ASKS_PER_POINT_AND_PERSON
            )
            if ask.kind != "request" and len(asked_this) >= allowed:
                problems.append(
                    refuse(
                        "point_asked_before",
                        f"The {role} was already asked about {named}: their reply is their "
                        "answer, and what it leaves open goes in the report as they said it. "
                        "Ask them again only with new information that could let them answer, "
                        "naming it in `new:`.",
                    )
                )
                continue
            past_rounds_retry = ask.kind == "request" and self._retry_past_rounds(tools, stage)
            if (
                self._rounds(tools).get(role, 0) >= case_points.ROUNDS_PER_PERSON
                and not past_rounds_retry
            ):
                self._trace(
                    case,
                    "point_update",
                    by="code",
                    point=named,
                    state="unavailable",
                    why=f"the {role} reached the question limit before the report",
                )
                problems.append(
                    refuse(
                        "rounds_used",
                        f"The {role} has had {case_points.ROUNDS_PER_PERSON} questions, the limit "
                        "before the report: what they have not said goes into the report as "
                        "unknown.",
                    )
                )
        return problems or None

    def _new_from_others_since(self, tools, since) -> bool:
        """Someone other than the driver gave a new fact after `since` (M168, M169). Owner,
        2026-11-24 ("Yes, do both"): a reply counts only when the memory writer settled a case
        point from it; an "ok" or "I don't know" no longer reopens a try-again request."""
        participants = tools._participants()
        numbers = self._message_numbers(tools)
        replies = {
            numbers[str(message.message_id)]
            for message in tools._messages()
            if isinstance(message, InboundMessage)
            and message.received_at > since
            and message.text.strip()
            and participants[message.thread_id].role != CoordinationRole.PARCEL_HOLDER
            and str(message.message_id) in numbers
        }
        return any(
            event.data.get("by") != "code"
            and event.data.get("state") == "settled"
            and event.data.get("message") in replies
            for event in self._events(tools, "point_update")
        )

    def _retry_past_rounds(self, tools, stage) -> bool:
        """M169 (owner, 2026-11-23): once the driver used their rounds, a try-again request stays
        open while someone else replied after WASEL's last question or request to the driver; it
        asks them to act, not another question. The case stop still applies."""
        if not self._limits_apply(tools, stage):
            return False
        if sum(self._rounds(tools).values()) >= case_points.ROUNDS_PER_CASE:
            return False
        to_driver = [
            e
            for e in self._events(tools, "open_asked")
            if e.data.get("to") == CoordinationRole.PARCEL_HOLDER.value
        ]
        if not to_driver or not self._may_request_again(tools):
            return False
        return self._new_from_others_since(tools, to_driver[-1].recorded_at)

    def _may_request_again(self, tools) -> bool:
        """M166: one try-again request per case. M168 (owner, 2026-11-23): another one once
        someone other than the driver has replied since the last request, as their reply may
        hold a new detail (a floor, an entrance) the driver can use."""
        requests = [
            e for e in self._events(tools, "open_asked") if e.data.get("question_kind") == "request"
        ]
        if not requests:
            return True
        return self._new_from_others_since(tools, requests[-1].recorded_at)

    def _step_result_owed(self, tools):
        """Owner, 2026-11-24 ("Yes, build that"): the driver was asked to try again and replied
        without its result (such as "not yet"). Their reply ended the no-reply timer, yet the
        result is still owed, so WASEL may wait for it once on a fresh timer instead of asking
        for a promise. Returns the driver's thread, or None."""
        requests = self._result_asks(tools)
        if not requests:
            return None
        request = requests[-1]
        thread = request.data.get("thread_id")
        if any(
            e.data.get("question") == request.data["id"]
            for e in self._events(tools, "step_result_wait")
        ):
            return None  # one wait per request; then the timer leads to the report
        if any(str(t) == thread for t in tools._waiting_threads()):
            return None  # the ordinary timer still runs
        replied = any(
            isinstance(m, InboundMessage)
            and str(m.thread_id) == thread
            and m.received_at > request.recorded_at
            and m.text.strip()
            for m in tools._messages()
        )
        if not replied:
            return None
        served = [
            e.data["point"]
            for e in self._events(tools, "point_asked")
            if e.data.get("question") == request.data["id"]
        ]
        points = self._points(tools)
        if any(points[p].state in case_points.DONE for p in served if p in points):
            return None  # their reply gave the result
        if request.data.get("question_kind") != "request" and any(
            points[p].state == "vague" for p in served if p in points
        ):
            return None  # M187: a reply that did not answer gets one re-ask, not a wait
        return thread

    def _result_asks(self, tools) -> list:
        """The asks whose result can be owed: try-again requests, and on a rejected cancellation
        the last driver's call to the customer, which is an `ask` (M193) about what the customer
        says. Owner, 2026-11-26 ("Fixes 1 and 4 first"): story 3's driver said he had not called,
        the point stayed open with nothing to wait for, and the case was handed to staff."""
        calls = set()
        if is_cancellation(tools.store, tools.case):
            calls = {
                e.data.get("question")
                for e in self._events(tools, "point_asked")
                if e.data.get("point") in self.CUSTOMER_CALL_POINTS
            }
        return [
            e
            for e in self._events(tools, "open_asked")
            if e.data.get("question_kind") == "request"
            or (e.data.get("to") == CoordinationRole.PARCEL_HOLDER.value and e.data["id"] in calls)
        ]

    # The cancellation points a driver's call to the customer answers: what the customer said,
    # and their limit for the next delivery.
    CUSTOMER_CALL_POINTS = frozenset({"A3", "A6"})

    def _facts(self, tools) -> list[dict]:
        participants = tools._participants()
        steps = self._thread_steps(tools)
        facts = []
        for message in tools._messages():
            if not isinstance(message, InboundMessage) or not message.text.strip():
                continue
            role = participants[message.thread_id].role
            if role not in base.PEOPLE_ROLES:
                continue
            facts.append(
                {
                    "id": f"F{len(facts) + 1}",
                    "thread_id": str(message.thread_id),
                    "role": role.value,
                    "holder_step": steps.get(str(message.thread_id)),
                    "of": "self",
                    "text": message.text,
                    "replaced_by": None,
                }
            )
        return facts

    def _said_lines(self, tools) -> tuple:
        """Each reply, word for word, with the question it answered (owner, after R122)."""
        lines = (
            [
                'Merchant, rejecting the cancellation: "'
                f'{cancellation_opening(tools).statement.text.strip()}"'
            ]
            if is_cancellation(tools.store, tools.case)
            else []
        )
        asked = self._events(tools, "open_asked")
        participants = tools._participants()
        steps = self._thread_steps(tools)
        only = self._holder_steps(tools)
        for message in tools._messages():
            if not isinstance(message, InboundMessage) or not message.text.strip():
                continue
            role = participants[message.thread_id].role
            if role not in base.PEOPLE_ROLES:
                continue
            step = steps.get(str(message.thread_id))
            if role == CoordinationRole.PARCEL_HOLDER:
                held = step if step is not None else (only[0] if len(only) == 1 else None)
                label = base.holder_label(tools.history, held)
            else:
                label = base.ROLE_LABEL[role.value]
            label += f" (step {step})" if step is not None else ""
            before = [
                e
                for e in asked
                if e.data["thread_id"] == str(message.thread_id)
                and e.recorded_at <= message.received_at
            ]
            question = f', asked "{before[-1].data["question"]}"' if before else ""
            lines.append(f'{label}{question}: "{message.text.strip()}"')
        return tuple(lines)

    # Evidence: messages by number, notes citing them, and the question ledger

    def _bad_refs(self, tools, step) -> list[int]:
        known = set(self._senders(tools))
        refs = [ref for note in step.notes for ref in note.refs] + [
            ref for entry in step.ledger for ref in entry.refs
        ]
        return sorted({ref for ref in refs if ref not in known})

    def _invalid_evidence(self, tools, step):
        sources = self._senders(tools)
        if any(
            "from" not in sources.get(ref, {})
            for note in step.notes
            if note.kind == "said"
            for ref in note.refs
        ):
            return [
                "A said note must cite incoming words or rejection message 0, not an outgoing "
                "question."
            ]
        questions = {q["id"]: q for q in self._ledger(tools)}
        for entry in step.ledger:
            question = questions.get(question_id(entry.question))
            if entry.known and (not entry.addressed or not question or not question["replied"]):
                return ["A known answer requires an addressed question and an actual reply."]
            if question and any(
                sources.get(ref, {}).get("thread_id") != question["thread_id"]
                or "from" not in sources.get(ref, {})
                for ref in entry.refs
            ):
                return [
                    "Question evidence must cite an incoming reply from that question's person."
                ]
        return []

    def _ledger(self, tools) -> list[dict]:
        """Every question asked: code says whether a reply came since; the decider's latest reading
        says the rest.
        """
        readings = {}
        for event in self._events(tools, "open_step"):
            for entry in event.data["step"].get("ledger") or ():
                readings[question_id(entry["question"])] = entry
        ledger = []
        for event in self._events(tools, "open_asked"):
            data = event.data
            replied = any(
                isinstance(m, InboundMessage)
                and str(m.thread_id) == data["thread_id"]
                and m.received_at >= event.recorded_at
                for m in tools._messages()
            )
            reading = readings.get(data["id"], {})
            ledger.append(
                {
                    "id": data["id"],
                    "to": data["to"],
                    "about": data["about"],
                    "question": data["question"],
                    "thread_id": data["thread_id"],
                    "holder_step": data.get("holder_step"),
                    "replied": replied,
                    "addressed": reading.get("addressed"),
                    "known": reading.get("known"),
                    "part_unknown": reading.get("part_unknown"),
                    "refs": reading.get("refs", []),
                    "state": "waiting"
                    if not replied
                    else "not_interpreted"
                    if not reading
                    else "known"
                    if reading.get("known")
                    else "partial_or_uncertain"
                    if reading.get("addressed")
                    else "not_addressed",
                }
            )
        return ledger

    def _open_file(self, tools, stage, not_done) -> dict:
        view = self._case_file(tools, stage, [])
        view["messages"] = self._evidence_messages(tools, view["messages"])
        for key in (
            "checklist",
            "your_chain",
            "facts",
            "asked",
            "open_questions",
            "ways_forward",
            "your_last_scenarios",
            "your_last_thinking",
            "your_last_cause",
            "messages_to_people_before_report",
            "held_for_you",
            "not_done",
            "questions_to_you",
        ):
            view.pop(key, None)
        holder = view.pop("holder_on_record", None)
        view["role_limits"] = base.role_limits_for(tools.store, tools.case)
        if self._points_mode():
            view["role_limits"] = points_role_limits(view["role_limits"])
        if holder:
            view["record_shows"] = {
                "parcel_with": holder,
                "note": "What the company system shows; use it as the starting point. When the "
                "accounts do not "
                "explain the failure, consider whether a recorded fact behind your next step "
                "needs checking.",
            }
        view["playbook"] = playbook_for(self._reason(tools), points=self._points_mode())
        if not is_cancellation(tools.store, tools.case):
            view["rules_card"] = "delay"
            view["playbook"] = delay_playbook_for(self._reason(tools), points=self._points_mode())
            current = tools.store.load_case(tools.merchant_id, tools.case.case_id)
            view["agreed_next_step"] = (
                current.delay_watch.model_dump(mode="json") if current.delay_watch else None
            )
            # M149 (R197): during a manager task the report is already with the manager.
            if not self._manager_task(tools):
                view["report_required"] = current.delay_report_required
        cached = self._cached_checks(tools)
        view["tool_results"] = {tool: data["result"] for tool, data in cached.items()}
        if tools.saved_orders is not None and tools.saved_order_at_start:
            # Experiment (2026-11-25): the saved order in view from the start, off by default.
            record = (getattr(tools, "open_detail_values", None) or {}).get("current") or {}
            current = {k: v for k, v in record.items() if v is not None}
            view["wasel_saved_order"] = tools.saved_order_section(current)
        # R177: when each result was read, so a fresh one is not read again.
        view["tool_results_read_at"] = {
            tool: base._local_time(data["read_at"]) for tool, data in cached.items()
        }
        view["stale_tool_results"] = sorted(
            {e.data["tool"] for e in self._events(tools, "open_check") if not e.data.get("refused")}
            - cached.keys()
        )
        # G7: a send staff later resent or marked as sent is no longer an issue.
        confirmed = {e.data["message_id"] for e in self._events(tools, "send_confirmed_by_staff")}
        view["send_issues"] = [
            e.data
            for e in self._events(tools, "open_send_issue")
            if e.data["message_id"] not in confirmed
        ]
        view["your_notes"] = self._notes_view(tools)
        view["questions_asked"] = self._ledger(tools)
        if self._points_mode():
            self._points_view(tools, view)
        view["your_last_thinking"] = self._last(tools, "thinking")
        if not_done:
            view["not_done"] = not_done
        return view

    def _record_point_asked(self, case, tools, named) -> None:
        asked = self._events(tools, "open_asked")[-1].data
        if named.lower().startswith("new:"):
            count = len(self._events(tools, "point_added"))
            pid = f"X{count + 1}"
            self._trace(
                case, "point_added", point=pid, label=named[4:].strip()[:200], who=[asked["to"]]
            )
            named = pid
        self._trace(case, "point_asked", point=named, question=asked["id"], to=asked["to"])

    # AM5: the newest messages stay in full; older ones are summed up in the points.
    RECENT_MESSAGES = 6

    def _points_view(self, tools, view) -> None:
        points = self._points(tools)
        view["points"] = case_points.view(points)
        if isinstance(view.get("playbook"), dict) and view["playbook"].get("report_topics_only"):
            view["playbook"] = {
                **view["playbook"],
                "report_topics_only": [
                    {**topic, "note": RECEIVING_NOTE} if topic.get("id") == "C2" else topic
                    for topic in view["playbook"]["report_topics_only"]
                ],
            }
        # M157 (T6): the decision writes no notes or readings; the points hold what is known.
        view.pop("your_notes", None)
        served = {e.data["question"]: e.data["point"] for e in self._events(tools, "point_asked")}
        view["questions_asked"] = [
            {
                "id": q["id"],
                "to": q["to"],
                "question": q["question"],
                "point": served.get(q["id"]),
                "replied": q["replied"],
            }
            for q in view["questions_asked"]
        ]
        used = self._rounds(tools)
        view["question_rounds"] = {
            "limit_per_person": case_points.ROUNDS_PER_PERSON,
            "limit_per_case": case_points.ROUNDS_PER_CASE,
            "used": used,
            "applies": tools._proposal() is None and not self._manager_task(tools),
        }
        if self._manager_task(tools):
            # Owner, 2026-11-24: in a manager task, the asked question plus one follow-up.
            view["question_rounds"]["manager_task"] = {
                "limit_per_person": case_points.TASK_ROUNDS_PER_PERSON,
                "used": self._task_rounds(tools),
            }
        if getattr(tools, "show_all_messages", False):
            return
        cited = {
            p.message for p in points.values() if p.message and p.state not in case_points.DONE
        }
        messages = view["messages"]
        keep = {m["number"] for m in messages[-self.RECENT_MESSAGES :]} | cited | {0}
        shown = [m for m in messages if m["number"] in keep]
        if len(shown) < len(messages):
            view["messages_left_out"] = len(messages) - len(shown)
        view["messages"] = shown

    def _last(self, tools, key):
        steps = self._events(tools, "open_step")
        return steps[-1].data["step"].get(key) if steps else None

    def _report_case(self, tools) -> dict:
        shown = getattr(tools, "show_all_messages", False)
        if self._points_mode():
            # T6: the report writer reads the points, the quotes and every message in full.
            tools.show_all_messages = True
        view = self._open_file(tools, "investigating", [])
        tools.show_all_messages = shown
        for key in ("stage", "your_last_thinking", "playbook"):
            view.pop(key, None)
        if self._points_mode():
            for key in ("question_rounds", "messages_left_out"):
                view.pop(key, None)
        view["handoff_issues"] = [e.data["issue"] for e in self._events(tools, "open_handoff")]
        view["decision_basis"] = self._last(tools, "thinking")
        if getattr(tools, "agreed_plan", None):
            # M190: the plan people agreed on a cancellation, for the manager's yes or no.
            view["agreed_plan"] = tools.agreed_plan
        view["everything_said"] = [
            {"role": c.role.value, "words": c.statement.text} for c in tools._claims()
        ]
        decided = [
            p
            for p in tools.store.case_proposals(tools.merchant_id, tools.case.case_id)
            if p.decision_words
        ]
        if decided:
            # R179: a report after a decision leads with what changed since it.
            view["earlier_decision"] = {
                "decision": decided[-1].decision_words,
                "decided_at": base._local_time(decided[-1].decided_at),
            }
        return view

    def _early_driver_reply(self, tools, stage) -> dict | None:
        """Identify a new reply from the driver on the current decision watch."""
        role = CoordinationRole.PARCEL_HOLDER
        if stage != "decided" or tools.wake.reason not in (WakeReason.REPLY, reply_from(role)):
            return None
        route = tools.holder_route()
        if route.role != role or route.contact is None:
            return None
        inbound = [message for message in tools._messages() if isinstance(message, InboundMessage)]
        if not inbound:
            return None
        reply = inbound[-1]
        if tools.store.load_thread(reply.thread_id).recipient != route.contact:
            return None
        earlier_replies = {message.message_id for message in inbound[:-1]}
        proposal = tools._proposal()
        if proposal is None or not any(
            commitment.proposal_id == proposal.proposal_id
            and commitment.thread_id == reply.thread_id
            and commitment.state == CommitmentState.WILL_APPLY
            and commitment.source_message_id in earlier_replies
            for commitment in tools.store.case_commitments(tools.merchant_id, tools.case.case_id)
        ):
            return None
        check = next(
            (
                deadline
                for deadline in tools.store.case_deadlines(tools.merchant_id, tools.case.case_id)
                if deadline.kind == DeadlineKind.DECISION_NOT_SEEN
                and deadline.state == DeadlineState.PENDING
                and reply.received_at < deadline.due_at
            ),
            None,
        )
        if check is None:
            return None
        return {
            "message": self._message_numbers(tools)[str(reply.message_id)],
            "approved_plan": proposal.decision_words,
            "check_at": self._local(check.due_at),
        }

    async def _decision_after_task(self, case, tools, stage) -> WakeOutcome | None:
        """A manager message while a manager task is active is read as a decision first (owner,
        2026-11-14, after R146): a new task replaces the old one; anything unclear goes to the
        decider as before. A decision is saved as its own record and carried out like one on the
        report (M148): a decline or takeover closes; an approved step is asked about or watched.
        """
        if (
            stage != "investigating"
            or not self._manager_task(tools)
            or tools.wake.reason != reply_from(CoordinationRole.BRANCH_MANAGER)
        ):
            return None
        number, message = self._latest_from(tools, CoordinationRole.BRANCH_MANAGER)
        if message is None:
            return None
        proposal = tools._proposal()
        already = {e.data.get("message_id") for e in self._events(tools, "open_decision_read")}
        if (
            getattr(proposal, "decision_message_id", None) == message.message_id
            or str(message.message_id) in already
        ):
            return None  # this reply was already read as the decision or task
        self._trace(case, "open_decision_read", message_id=str(message.message_id))
        read = await self._call(
            tools,
            "read_decision",
            {
                "report": proposal.text,
                "manager_reply": message.text,
                "role_limits": base.role_limits_for(tools.store, tools.case),
                "now_local": local_now(tools.clock()),
            },
        )
        if read.kind == "unclear":
            return None
        quote = read.quote if read.quote and read.quote in message.text else message.text
        if read.kind == "task":
            self._trace(
                case, "manager_task", proposal_id=str(proposal.proposal_id), task=read.task or quote
            )
            return None
        # M148: the decision gets its own record, so the yes question, the watch, the check, the
        # step reader, the follow-up and later reports read the manager's decision, not the task.
        try:
            decided = tools.record_decision_after_task(number, quote, read.kind)
        except (ToolRefused, MemoryConflict) as refusal:
            self._trace(case, "open_result", result=str(refusal))
            return WakeOutcome("failed", "decision_not_recorded")
        self._trace(
            case,
            "open_decision_after_task",
            decision=read.kind,
            quote=quote,
            task_proposal_id=str(proposal.proposal_id),
            proposal_id=str(decided.proposal_id),
        )
        return await self._carry_out_decision(case, tools, read, number, quote, "open_result")

    async def _steps(self, case, tools, stage) -> WakeOutcome:
        decided = await self._decision_after_task(case, tools, stage)
        if decided is not None:
            return decided
        if self._points_mode():
            return await self._tool_steps(case, tools, stage)
        not_done: list[str] = []
        refused_in_a_row = 0
        for _ in range(base.MAX_STEPS_PER_WAKE):
            view = self._open_file(tools, stage, not_done)
            early_reply = self._early_driver_reply(tools, stage)
            if early_reply is not None:
                view["early_driver_reply"] = early_reply
            step = await self._call(tools, "decide", view)
            bad = self._bad_refs(tools, step)
            asked = {event.data["id"] for event in self._events(tools, "open_asked")}
            unknown = sorted(
                {
                    entry.question
                    for entry in step.ledger
                    if question_id(entry.question) not in asked
                }
            )
            if bad:
                not_done = [
                    (
                        f"Message numbers {', '.join(map(str, bad))} are not in this case. Cite "
                        f"only the "
                        "`number` of a message in `messages`."
                    )
                ]
            elif unknown:
                # R118: the decider named questions by their text, so its readings never matched
                # (owner, 2026-11-12).
                not_done = [
                    (
                        f"ledger names {', '.join(unknown)}, which are not question ids. Use the "
                        f"`id` of a "
                        "question in `questions_asked`, such as Q1."
                    )
                ]
            elif evidence_problems := self._invalid_evidence(tools, step):
                not_done = evidence_problems
            else:
                self._trace(case, "open_step", step=step.model_dump(mode="json"), stage=stage)
                # Tracing 2e: each action the agent chose is a step; a rule refusing it says why.
                with tracing.step(
                    f"act:{step.next}",
                    layer="agent",
                    stage=stage,
                    check=getattr(step, "check", None),
                ) as acting:
                    not_done = await self._act(case, tools, step, stage, early_reply)
                    if not_done:
                        tracing.refused(acting, "; ".join(not_done), raw="ToolRefused")
                self._trace(case, "open_result", result="; ".join(not_done) if not_done else "done")
            if not_done and (bad or unknown):
                tracing.current().add_event("decision_refused", {"reason": not_done[0][:300]})
            refused_in_a_row = refused_in_a_row + 1 if not_done else 0
            if refused_in_a_row >= MAX_REFUSED_IN_A_ROW:
                self._trace(
                    case,
                    "open_handoff",
                    issue="Three actions in a row were refused: " + "; ".join(not_done),
                    next_owner="staff",
                )
                return WakeOutcome("stalled", "agent_actions_refused")
            if tools.finished is not None:
                return WakeOutcome(tools.finished)
            if not not_done and step.next == "wait":
                return WakeOutcome("stalled", "nothing_to_wait_for")
        return WakeOutcome("stalled", "step_limit")

    # M157: the points design's tools. Each decision is thinking plus one action from the tools
    # the stage allows; every action returns its result, which the next decision sees.

    def _reply_owed(self, tools) -> bool:
        """T2: someone owes a reply, or the manager's decision or the decided step is awaited."""
        if any(tools._awaiting_reply(thread) for thread in tools._waiting_threads()):
            return True
        if tools._proposal() is not None or is_watching(tools.store, tools.case):
            return True
        if self._step_result_owed(tools) is not None:
            return True
        # Owner, 2026-11-26 ("Yes, fix both"): the one wait for a step's result is running on the
        # driver's thread. A later reply from someone else (story 1's merchant) used to leave no
        # wait to offer, so the case reported before the driver's call came back.
        waits = {str(e.data.get("thread_id")) for e in self._events(tools, "step_result_wait")}
        if any(str(thread) in waits for thread in tools._waiting_threads()):
            return True
        return bool(tools.store.load_case(tools.merchant_id, tools.case.case_id).flagged_at)

    def _people_for(self, tools, view) -> tuple[str, tuple, tuple, bool]:
        """The case's card and who an ask or an answer may go to (as the "notes" schemas)."""
        card = "cancellation" if is_cancellation(tools.store, tools.case) else "delay"
        staff = "branch_holder_contact" in view.get("people", {}) or "branch_staff" in view.get(
            "role_limits", {}
        )
        return (card, *actions.people_for(card, staff))

    def _askable(self, tools, stage, ask_to) -> tuple:
        """T2 with points: a person leaves `ask` once they used their rounds, and everyone does
        once the case reached its question limit."""
        if self._task_limits_apply(tools, stage):
            used = self._task_rounds(tools)
            return tuple(
                role
                for role in ask_to
                if role == CoordinationRole.BRANCH_MANAGER.value
                or used.get(role, 0) < case_points.TASK_ROUNDS_PER_PERSON
            )
        if not self._limits_apply(tools, stage):
            return ask_to
        used = self._rounds(tools)
        if sum(used.values()) >= case_points.ROUNDS_PER_CASE:
            return ()
        return tuple(
            role
            for role in ask_to
            if role == CoordinationRole.BRANCH_MANAGER.value
            or used.get(role, 0) < case_points.ROUNDS_PER_PERSON
        )

    def _offered(self, tools, stage, view, early_reply) -> tuple[tuple, dict]:
        card, ask_to, answer_to, custody_gap = self._people_for(tools, view)
        retry_open = "parcel_holder" in ask_to and self._retry_past_rounds(tools, stage)
        ask_to = self._askable(tools, stage, ask_to)
        ask_to = contactable(ask_to, view.get("people", {}))
        current = tools.store.load_case(tools.merchant_id, tools.case.case_id)
        names = actions.offered(
            stage,
            card=card,
            manager_task=bool(self._manager_task(tools)),
            reply_owed=self._reply_owed(tools),
            report_required=card == "delay"
            and bool(current.delay_report_required)
            and tools._proposal() is None,
            ask_to=ask_to,
            early_reply=early_reply is not None,
            retry_open=retry_open,
        )
        variant = {
            "card": card,
            "ask_to": ask_to or ("merchant",),  # unused when ask is not offered
            "answer_to": answer_to,
            "custody_gap": custody_gap,
        }
        return names, variant

    def _mark_waking_reply(self, tools, view, *, handled: bool) -> None:
        """Owner, 2026-11-26 ("Yes, fix both"): a wake named "reply from merchant" stayed in every
        decision of the wake. After the first action used that reply and asked a new question,
        the newest merchant-thread message was WASEL's own, so Luna took the wake for a reply
        missing from its view and re-read the transcript until the step limit. Name the reply
        and say when an earlier action of this wake has already used it."""
        wake = view.get("wake")
        if not isinstance(wake, dict) or not str(wake.get("reason", "")).startswith("reply_from"):
            return
        numbers = self._message_numbers(tools)
        replies = [
            numbers[str(m.message_id)]
            for m in tools._messages()
            if isinstance(m, InboundMessage) and str(m.message_id) in numbers
        ]
        if replies:
            wake["reply_message"] = replies[-1]
        if handled:
            wake["handled"] = (
                "Your earlier action in this wake already used that reply; the newest message in "
                "that person's thread may be your own. Decide from what is new."
            )

    def _last_action(self, tools) -> dict | None:
        results = self._events(tools, "action_result")
        return results[-1].data if results else None

    async def _tool_steps(self, case, tools, stage) -> WakeOutcome:
        # M177: waiting for a relevant reply does not require contacting every earlier holder.
        tools.checked_everyone_asked = True
        refused_in_a_row = 0
        acted = False  # an action other than a read went through in this wake
        for _ in range(base.MAX_STEPS_PER_WAKE):
            view = self._open_file(tools, stage, [])
            self._mark_waking_reply(tools, view, handled=acted)
            early_reply = self._early_driver_reply(tools, stage)
            if early_reply is not None:
                view["early_driver_reply"] = early_reply
            names, variant = self._offered(tools, stage, view, early_reply)
            view["your_tools"] = actions.describe(names, variant["card"])
            if (last := self._last_action(tools)) is not None:
                view["last_action"] = last
            schema = actions.decision_model(names, **variant)
            decision = await self._call(tools, "decide", view, schema=schema)
            action = decision.action
            step = {
                "thinking": decision.thinking,
                "next": action.tool,
                "action": action.model_dump(mode="json"),
            }
            if action.tool == "ask":
                step["ask"] = [{"to": action.to}]  # the case page names who was asked
            self._trace(
                case,
                "open_step",
                step=step,
                stage=stage,
                tools=list(names),
                tools_version=actions.TOOLS_VERSION,
            )
            with tracing.step(
                f"act:{action.tool}",
                layer="agent",
                stage=stage,
                tools_version=actions.TOOLS_VERSION,
            ) as acting:
                result = await self._do(case, tools, action, stage, names)
                if result.outcome == "refused":
                    tracing.refused(acting, result.detail, source=Source.REFUSAL, raw=result.code)
            self._trace(case, "action_result", **result.model_dump(mode="json"))
            self._trace(
                case, "open_result", result=result.detail if result.outcome == "refused" else "done"
            )
            refused_in_a_row = refused_in_a_row + 1 if result.outcome == "refused" else 0
            acted = acted or (result.outcome != "refused" and action.tool not in READ_TOOLS)
            if refused_in_a_row >= MAX_REFUSED_IN_A_ROW:
                self._trace(
                    case,
                    "open_handoff",
                    issue="Three actions in a row were refused: " + result.detail,
                    next_owner="staff",
                )
                return WakeOutcome("stalled", "agent_actions_refused")
            if tools.finished is not None:
                return WakeOutcome(tools.finished)
            if action.tool == "wait_for_reply" and result.outcome != "refused":
                return WakeOutcome("stalled", "nothing_to_wait_for")
        return WakeOutcome("stalled", "step_limit")

    # The code a refusal gets when its rule gave only text (a tool's own refusal).
    DEFAULT_CODES = {
        "read_order_details": "read_refused",
        "read_earlier_cases": "read_refused",
        "ask": "send_refused",
        "request_call": "send_refused",
        "answer_person": "send_refused",
        "update_manager": "send_refused",
        "report_to_manager": "report_refused",
        "watch_agreed_step": "watch_refused",
        "wait_for_reply": "wait_refused",
        "close_on_company_step": "close_refused",
    }

    async def _do(self, case, tools, action, stage, names) -> actions.ActionResult:
        """Carry out one action and say what happened (T5)."""
        numbers = self._message_numbers(tools)
        before = set(numbers.values())
        if action.tool not in names:
            problems = [refuse("not_offered", f"{action.tool} is not offered in stage {stage}.")]
        else:
            problems = await self._carry_out(case, tools, action, stage)
        sent = sorted(
            number
            for message_id, number in self._message_numbers(tools).items()
            if number not in before
            and any(
                isinstance(m, OutboundMessage) and str(m.message_id) == message_id
                for m in tools._messages()
            )
        )
        message = sent[-1] if sent else None
        if problems:
            first = problems[0]
            code = getattr(first, "code", None) or self.DEFAULT_CODES.get(
                action.tool, "not_offered"
            )
            return actions.ActionResult(
                tool=action.tool,
                outcome="refused",
                code=code,
                detail="; ".join(problems)[:800],
                message=message,
            )
        if tools.finished == "flagged" and action.tool != "hand_to_staff":
            # The safety stop on questions handed the case to staff instead.
            return actions.ActionResult(
                tool=action.tool,
                outcome="refused",
                code="case_question_limit",
                detail="The case reached its question limit and went to staff.",
            )
        detail = {
            "read_transcript": "Every message is now in `messages`.",
            "hand_to_staff": "Handed to staff.",
            "close_on_company_step": "The case is closed.",
            "read_order_details": "Read; the result is in `tool_results`.",
            "read_earlier_cases": "Read; the result is in `tool_results`.",
        }.get(action.tool, "Done.")
        if message is not None:
            detail = f"Sent as message {message}."
        outcome = "done"
        if tools.finished in ("waiting", "watching"):
            outcome = "waiting"
            waiting = "Watching the agreed step." if tools.finished == "watching" else "Waiting."
            detail = waiting if detail == "Done." else f"{detail} {waiting}"
        return actions.ActionResult(
            tool=action.tool, outcome=outcome, detail=detail, message=message
        )

    async def _carry_out(self, case, tools, action, stage) -> list[str]:
        tool = action.tool
        delay = not is_cancellation(tools.store, tools.case)
        if tool in ("read_order_details", "read_earlier_cases"):
            check = tool.removeprefix("read_")
            return await self._read_check(case, tools, check, action.refresh_reason)
        if tool == "read_transcript":
            tools.show_all_messages = True
            return []
        pin = None
        if reference := getattr(action, "confirmed_pin", None):
            if tool != "report_to_manager":
                role = CoordinationRole.PARCEL_HOLDER
                if (tool == "answer_person" and action.to != role) or tools.holder_route(
                    action.holder_step
                ).role != role:
                    return [
                        "Send a confirmed destination only to the driver, or report a changed "
                        "address to the Branch Manager."
                    ]
            pin = self._confirmed_pin(tools, reference, changed_address=tool == "report_to_manager")
            if isinstance(pin, str):
                return [pin]
        if tool in ("ask", "request_call"):
            point = action.point
            known = self._points(tools) if self._points_mode() else {}
            # A point written as "A4: what it is" or "A4 — …" names A4 (live runs, 2026-11-23).
            lead = re.match(r"\s*([A-Z]\d{1,2})\s*[:—–-]\s", point or "")
            if lead and lead.group(1) in known:
                point = lead.group(1)
            if tool == "request_call" and point.strip() not in known:
                # M166: a try again is its own act; a free description becomes a new point rather
                # than a refusal (live replay, 2026-11-23: "C_PHONE: whether …").
                text = point.strip()
                if not text.lower().startswith("new:"):
                    point = f"new: {text or 'the result of trying again on this trip'}"
            question = _Question(
                to="parcel_holder" if tool == "request_call" else action.to,
                holder_step=action.holder_step,
                kind="request" if tool == "request_call" else "question",
                about=point,
                question=action.request if tool == "request_call" else action.question,
                point=point,
                custody_gap=getattr(action, "custody_gap", None),
                delivery_details=pin.lines() if pin else None,
            )
            guarded = await self._ask_with_points(case, tools, stage, [question])
            if guarded is not None:
                return guarded
            problems = await self._ask(
                case, tools, question, manager_task=self._task_limits_apply(tools, stage)
            )
            if not problems:
                self._record_point_asked(case, tools, question.point.strip())
            return problems
        if tool in ("answer_person", "update_manager"):
            to = action.to if tool == "answer_person" else CoordinationRole.BRANCH_MANAGER.value
            holder_step = getattr(action, "holder_step", None)
            role, _ = tools.holder_target(CoordinationRole(to), holder_step)
            if (
                role == CoordinationRole.BRANCH_STAFF
                and not delay
                and not self._has_spoken(tools, role)
            ):
                return [
                    refuse(
                        "staff_not_asked",
                        "On a rejected cancellation, branch staff get no message until they are "
                        "asked for a custody fact; the manager's decision reaches them on its own.",
                    )
                ]
            message = base.Message(
                role=CoordinationRole(to),
                holder_step=holder_step,
                kind="answer" if tool == "answer_person" else "manager_update",
                need=action.note,
            )
            details = (pin.lines(), pin.lines()) if pin else None
            return await self._deliver(case, tools, message, action.note, after=details)
        if tool == "report_to_manager":
            reason = "order_change" if pin else getattr(action, "report_reason", None)
            if delay and reason:
                tools.store.require_delay_report(tools.merchant_id, case.case_id, reason)
            tools.agreed_plan = None
            if not delay and getattr(action, "agreement", None) is not None:
                # M190: a cancellation puts the agreed plan to the manager, checked like a watch.
                checked = await self._checked_agreement(tools, action.agreement)
                if not isinstance(checked, dict):
                    return checked
                tools.agreed_plan = {
                    "next_step": checked["next_step"],
                    "agreed_by": [
                        {
                            "role": tools._participants()[source.thread_id].role.value,
                            "words": source.quote,
                        }
                        for source in checked["sources"]
                    ],
                    "latest": base._local_time(checked["latest_at"])
                    if checked["latest_at"]
                    else None,
                    "time_words": checked["time_words"],
                }
                self._trace(case, "plan_agreed", agreement=tools.agreed_plan)
            await self._send_confirmations(case, tools, contacted_holders_only=True)
            _, refused = await self._report(case, tools, confirmed_pin=pin)
            return refused
        if tool == "hand_to_staff":
            self._trace(case, "open_handoff", issue=action.issue, next_owner="staff")
            tools.store.flag_case(
                tools.merchant_id,
                tools.case.case_id,
                reason=f"handoff: {action.issue}"[:300],
                at=tools.clock(),
            )
            tools.finished = "flagged"
            return []
        current = tools.store.load_case(tools.merchant_id, case.case_id)
        if (
            delay
            and current.delay_report_required
            and tools._proposal() is None
            and tool in ("watch_agreed_step", "close_on_company_step")
        ):
            return [
                refuse(
                    "report_required",
                    "This delay must report to the Branch Manager: "
                    + current.delay_report_required,
                )
            ]
        if tool == "watch_agreed_step":
            return await self._quiet_wait(case, tools, action)
        if tool == "close_on_company_step":
            _, refused = await self._run(
                tools,
                AgentAction(
                    thought="open",
                    tool="close_case",
                    basis="company_step",
                    reason=action.reason,
                    step_sequence=action.step_sequence,
                ),
            )
            return refused
        if not is_watching(tools.store, case):
            await self._send_confirmations(case, tools, contacted_holders_only=True)
        owed = self._step_result_owed(tools) if tool == "wait_for_reply" else None
        if owed is not None:
            request = self._result_asks(tools)[-1]
            tools._schedule_silence(
                CoordinationRole.PARCEL_HOLDER, tools.store.load_thread(UUID(owed))
            )
            self._trace(case, "step_result_wait", question=request.data["id"], thread_id=owed)
        _, refused = await self._run(
            tools,
            AgentAction(thought="open", tool="wait", reason=(decision_reason(tools) or "wait")),
        )
        return refused

    async def _act(self, case, tools, step, stage, early_reply=None) -> list[str]:
        if stage == "following_up":
            # M142: the decided step is overdue; talk with the people, then report anew.
            # R182: a step the record now shows done, even late, may close the case; the close
            # tool still requires a newer company step showing it.
            if step.next not in ("check", "ask", "tell", "wait", "handoff", "report", "close"):
                return [
                    "The decided step is overdue (stage following_up): check, ask, tell, wait, "
                    "report, handoff, or close on a newer company step showing it happened. Any "
                    "change goes to the Branch Manager in a new report."
                ]
        elif step.next == "report" and early_reply is not None:
            if not any(
                note.kind == "said" and early_reply["message"] in note.refs for note in step.notes
            ):
                return ["Cite the new driver's reply in a said note before reporting the change."]
        elif stage != "investigating" and step.next not in ("tell", "wait", "handoff"):
            return [
                f"The report is with the Branch Manager (stage {stage}): only tell, wait or "
                f"handoff."
            ]
        if step.next == "report" and stage == "investigating" and self._manager_task(tools):
            # M149 (R197): a second report with the same facts sent the manager's later decision
            # past the decision-after-task reading (M148). New facts go to them with tell.
            return [
                "The Branch Manager already has your report and gave you a task "
                "(manager_instruction): do what they asked and tell them the answer. Do not "
                "report again."
            ]
        delay = not is_cancellation(tools.store, tools.case)
        if delay and getattr(step, "report_reason", None):
            tools.store.require_delay_report(tools.merchant_id, case.case_id, step.report_reason)
        current = tools.store.load_case(tools.merchant_id, case.case_id)
        if (
            delay
            and current.delay_report_required
            and tools._proposal() is None
            and step.next in ("quiet_wait", "close", "wait")
            # M129: the report is refused while a reply is owed, so waiting for it stays allowed.
            and not (step.next == "wait" and tools._replies_owed())
        ):
            return [
                "This delay must report to the Branch Manager: " + current.delay_report_required
            ]
        if step.next == "quiet_wait":
            return await self._quiet_wait(case, tools, step)
        if step.next == "check" and step.check == "transcript":
            # M156 (AM5): a lookup of the points design, which since M157 has its own tool.
            return ["Every message is already in `messages`."]
        if step.next == "check":
            if step.check is None:
                return ["next is check, but check is empty."]
            return await self._read_check(case, tools, step.check, step.refresh_reason)
        if step.next == "ask":
            if not step.ask:
                return ["next is ask, but ask is empty."]
            if len({ask.to for ask in step.ask}) < len(step.ask):
                return ["One question per person: two asks must go to different people."]
            problems = []
            for ask in step.ask:
                problems += await self._ask(case, tools, ask)
            return problems
        if step.next == "tell":
            if step.tell is None:
                return ["next is tell, but tell is empty."]
            role, _ = tools.holder_target(CoordinationRole(step.tell.to), step.tell.holder_step)
            if (
                role == CoordinationRole.BRANCH_STAFF
                and is_cancellation(tools.store, case)
                and not self._has_spoken(tools, role)
            ):
                return [
                    refuse(
                        "staff_not_asked",
                        "On a rejected cancellation, branch staff get no message until they are "
                        "asked for a custody fact; the manager's decision reaches them on its own.",
                    )
                ]
            message = base.Message(
                role=CoordinationRole(step.tell.to),
                holder_step=step.tell.holder_step,
                kind=step.tell.kind,
                need=step.tell.note,
            )
            return await self._deliver(case, tools, message, step.tell.note)
        if step.next == "report":
            await self._send_confirmations(case, tools)
            _, refused = await self._report(case, tools)
            return refused
        if step.next == "handoff":
            if step.handoff is None:
                return ["next is handoff, but handoff is empty."]
            self._trace(
                case, "open_handoff", issue=step.handoff.issue, next_owner=step.handoff.next_owner
            )
            tools.store.flag_case(
                tools.merchant_id,
                tools.case.case_id,
                reason=f"handoff: {step.handoff.issue}"[:300],
                at=tools.clock(),
            )
            tools.finished = "flagged"
            return []
        if step.next == "close":
            if step.closing is None:
                return ["closing is required to close the case."]
            _, refused = await self._run(
                tools,
                AgentAction(
                    thought="open",
                    tool="close_case",
                    basis="company_step",
                    reason=step.closing.reason,
                    step_sequence=step.closing.step_sequence,
                ),
            )
            return refused
        if not is_watching(tools.store, case):
            await self._send_confirmations(case, tools)
        _, refused = await self._run(
            tools, AgentAction(thought="open", tool="wait", reason=(step.thinking or "wait")[:500])
        )
        return refused

    async def _read_check(self, case, tools, check, refresh_reason) -> list[str]:
        """A data read (order details, earlier cases, order steps), reused while fresh."""
        previous = [
            e
            for e in self._events(tools, "open_check")
            if e.data["tool"] == check and not e.data.get("refused")
        ]
        if previous and check in self._cached_checks(tools) and not (refresh_reason or "").strip():
            self._trace(
                case,
                "open_check",
                tool=check,
                result=previous[-1].data["result"],
                refused=[],
                reused=True,
                input_version=self._check_version(tools),
            )
            return [
                refuse(
                    "already_read",
                    "That tool result is already available. Choose a useful next action, or "
                    "explain a fresh read.",
                )
            ]
        read_this_turn = tools.__dict__.setdefault("read_this_turn", set())
        if check in read_this_turn and check in self._cached_checks(tools):
            # R177: the agent re-read an unchanged record eight times and never moved on.
            return [
                refuse(
                    "already_read",
                    f"You already read {check} in this turn and nothing has changed since; "
                    "another read shows the same. Act on what it shows: choose a different action.",
                )
            ]
        result, refused = await self._run(
            tools, AgentAction(thought="open", tool=base.CHECK_TOOLS[check])
        )
        if not refused:
            read_this_turn.add(check)
        self._trace(
            case,
            "open_check",
            tool=check,
            result=result,
            refused=refused,
            refresh_reason=refresh_reason,
            input_version=self._check_version(tools),
        )
        return refused

    async def _quiet_wait(self, case, tools, step):
        if is_cancellation(tools.store, case):
            return [
                refuse(
                    "not_offered",
                    "Cancellation cases cannot wait quietly; put an agreed plan to the Branch "
                    "Manager with report_to_manager (M190), or close under M28.",
                )
            ]
        agreement = getattr(step, "agreement", None)
        if agreement is None:
            return ["quiet_wait needs the agreed next step and exact incoming source quotes."]
        try:
            tools._require_replies_in()
            await tools._require_unchanged()
            checked = await self._checked_agreement(tools, agreement)
            if not isinstance(checked, dict):
                return checked
            now = tools.clock()
            latest = checked["latest_at"]
            watch = DelayWatch(
                next_step=agreement.next_step,
                sources=checked["sources"],
                agreed_at_step=tools.history.current_step.sequence,
                trigger_references=tuple(
                    t.trigger_reference
                    for t in tools.store.case_triggers(tools.merchant_id, case.case_id)
                ),
                agreed_at=now,
                latest_at=latest,
                time_words=(agreement.time_words or "").strip()[:300] or None,
                check_at=check_time(latest, now, tools.policy.coordination_timings),
            )
            tools.store.watch_delay(tools.merchant_id, case.case_id, watch, at=tools.clock())
            self._trace(case, "delay_agreed", agreement=watch.model_dump(mode="json"))
            tools.finished = "watching"
            return []
        except (ToolRefused, MemoryConflict) as refusal:
            return [refuse("watch_refused", str(refusal))]

    async def _checked_agreement(self, tools, agreement) -> dict | list:
        """An agreement's quotes, time and commitment, checked the same way for a delay watch and
        for a cancellation's plan put to the manager (M190). Returns the checked agreement, or the
        refusals."""
        numbers = self._message_numbers(tools)
        incoming = {
            numbers[str(m.message_id)]: m
            for m in tools._messages()
            if isinstance(m, InboundMessage)
        }
        sources = []
        for ref in agreement.sources:
            message = incoming.get(ref.message)
            if message is None or not ref.quote.strip() or ref.quote not in message.text:
                return [
                    refuse(
                        "quote_not_found",
                        "Agreement quotes must be exact words from incoming messages in this case.",
                    )
                ]
            sources.append(
                DelayAgreementSource(
                    message_id=message.message_id,
                    thread_id=message.thread_id,
                    actor_reference=tools.store.load_thread(
                        message.thread_id
                    ).recipient.recipient_reference,
                    quote=ref.quote,
                )
            )
        latest = read_local(agreement.latest, tools.clock(), NOW_TOLERANCE)
        if agreement.latest and latest is None:
            return [
                refuse(
                    "bad_time",
                    "agreement.latest must be a future local time within 30 days, written "
                    "YYYY-MM-DD HH:MM, or null when the words give no time.",
                )
            ]
        refused = await self._commitment_refused(tools, agreement, incoming, numbers)
        if refused:
            return refused
        return {
            "next_step": agreement.next_step,
            "sources": tuple(sources),
            "latest_at": latest,
            "time_words": (agreement.time_words or "").strip()[:300] or None,
        }

    async def _commitment_refused(self, tools, agreement, incoming, numbers) -> list[str]:
        """M183 (owner, 2026-11-24): in the points design a delay watch needs a commitment by the
        person who will act, or a step the holder reports as scheduled (M182). A separate call
        reads the cited words with WASEL's question just before each. If that call fails, the
        watch goes ahead and the failure is traced ("Yes, still watch"); the M179 follow-up
        remains the safety net."""
        if not self._points_mode():
            return []
        participants = tools._participants()
        messages = list(tools._messages())
        cited = []
        for ref in agreement.sources:
            message = incoming[ref.message]
            asked = None
            for earlier in messages:
                if getattr(earlier, "message_id", None) == message.message_id:
                    break
                if isinstance(earlier, OutboundMessage) and earlier.thread_id == message.thread_id:
                    asked = earlier.request.text
            participant = participants.get(message.thread_id)
            cited.append(
                {
                    "from": participant.role.value if participant else None,
                    "wasel_asked_before": asked,
                    "reply": message.text,
                    "quote": ref.quote,
                }
            )
        content = {
            "next_step": agreement.next_step,
            "time_words": agreement.time_words,
            "cited": cited,
        }
        try:
            read = await self._call(tools, "read_commitment", content)
        except Exception as error:  # noqa: BLE001 - owner: a failed check still watches
            self._trace(
                tools.case,
                "commitment_check_failed",
                error=f"{type(error).__name__}: {error}"[:300],
            )
            return []
        self._trace(tools.case, "commitment_checked", read=read.model_dump(mode="json"))
        if read.kind in ("commitment", "scheduled"):
            return []
        return [
            refuse(
                "not_committed",
                "The cited words show availability or an offer, not agreement to this step ("
                + read.why
                + "). Ask the person who will act once whether they will take it (M178).",
            )
        ]

    def _has_spoken(self, tools, role) -> bool:
        participants = tools._participants()
        return any(
            isinstance(m, InboundMessage)
            and m.thread_id in participants
            and participants[m.thread_id].role == role
            for m in tools._messages()
        )

    def _cancellation_staff_problems(self, tools, ask) -> list[str]:
        """M94: on a rejected cancellation staff are asked last, and only for custody facts."""
        if not (getattr(ask, "custody_gap", None) or "").strip():
            return [
                refuse(
                    "staff_custody_gap",
                    "On a rejected cancellation, ask branch staff only for a fact about where the "
                    "parcel is or its condition that the record and the people who held it cannot "
                    "give; name that fact in custody_gap.",
                )
            ]
        asked = {e.data["thread_id"] for e in self._events(tools, "open_asked")}
        messages = tools._messages()
        waiting = []
        for step in self._holder_steps(tools):
            contact = tools._contact(CoordinationRole.PARCEL_HOLDER, step)
            thread = tools.store.find_thread(contact) if contact is not None else None
            if contact is None:
                continue
            if thread is None or str(thread.thread_id) not in asked:
                waiting.append(f"step {step} (not asked yet)")
                continue
            answered = any(
                isinstance(m, InboundMessage) and m.thread_id == thread.thread_id for m in messages
            )
            reminded = any(
                isinstance(m, OutboundMessage)
                and m.thread_id == thread.thread_id
                and m.state == OutboundState.SENT
                and m.dedupe_key.startswith("reminder:")
                for m in messages
            )
            if not (answered or reminded):
                waiting.append(f"step {step} (no answer or reminder yet)")
        if waiting:
            return [
                refuse(
                    "staff_asked_early",
                    "On a rejected cancellation, branch staff are asked only after each reachable "
                    "person who held the parcel was asked and answered or was reminded: "
                    + ", ".join(waiting)
                    + ".",
                )
            ]
        return []

    async def _ask(self, case, tools, ask, *, manager_task=False) -> list[str]:
        """The question goes out as the decider wrote it. Code adds the order number and fixed
        parts; a translate call gives the Arabic when the person's language is not known yet
        (owner, 2026-11-12).
        """
        role = CoordinationRole(ask.to)
        holder_step = ask.holder_step
        if role == CoordinationRole.BRANCH_MANAGER and holder_step is None:
            holder_step = tools.history.current_step.sequence
        role, holder_step = tools.holder_target(role, holder_step)
        if role == CoordinationRole.BRANCH_MANAGER and tools.holder_route().role != role:
            return [
                refuse(
                    "use_staff_contact",
                    "The current holder has a staff contact; use it before manager fallback.",
                )
            ]
        if role == CoordinationRole.BRANCH_STAFF and ask.kind == "request":
            return [
                refuse(
                    "staff_facts_only",
                    "Branch staff provide facts only; ask a question, not an action request.",
                )
            ]
        if role == CoordinationRole.BRANCH_STAFF and is_cancellation(tools.store, case):
            problems = self._cancellation_staff_problems(tools, ask)
            if problems:
                return problems
        try:
            tools._require_clear_holder(role, holder_step)
        except ToolRefused as refusal:
            return [refuse("send_refused", str(refusal))]
        contact = tools._contact(role, holder_step)
        if contact is None:
            if role == CoordinationRole.MERCHANT and not is_cancellation(tools.store, case):
                tools.store.flag_case(
                    tools.merchant_id, case.case_id, reason="no_merchant_contact", at=tools.clock()
                )
                self._trace(case, "contact_unreachable", role=role.value)
                tools.store.require_delay_report(
                    tools.merchant_id, case.case_id, "cannot_or_silent"
                )
            # M151 (R200): say why, and what to do instead, so the decider does not retry.
            return [
                refuse(
                    "no_contact",
                    f"No contact for {ask.to}: they cannot be contacted in this case. Ask someone "
                    "`people` says can be contacted, or put what only they know in the report as "
                    "unknown, with who could know.",
                )
            ]
        thread = tools.store.find_thread(contact)
        if (
            thread is not None
            and tools._awaiting_reply(thread.thread_id)
            and not self._only_details_check_waiting(tools, thread)
        ):
            return [
                refuse(
                    "reply_pending",
                    f"The {ask.to} has not answered your last question yet: one open question per "
                    f"person.",
                )
            ]
        if (
            manager_task
            and thread is not None
            and self._repeated_customer_check(tools, thread, ask)
        ):
            return [
                refuse(
                    "task_check_repeated",
                    f"The {role.value} has already been asked twice to make this customer check "
                    "and has given no result. Tell the manager what remains unconfirmed "
                    "(`update_manager`), or pursue a different useful question.",
                )
            ]
        text = ask.question.strip()
        if len(text) > MAX_QUESTION_CHARS:
            return [
                refuse(
                    "question_too_long",
                    f"Ask one thing: your question to the {ask.to} is {len(text)} characters; at "
                    f"most "
                    f"{MAX_QUESTION_CHARS}.",
                )
            ]
        # M154 (owner, 2026-11-21): the line goes on one question per person, not every one.
        fixed = (
            thread is not None
            and self._unconfirmed(tools, thread)
            and not self._asked_to_confirm_again(tools, thread)
        )
        language = tools._language_of(role, thread)
        arabic = None
        if language is None:
            arabic = (await self._call(tools, "translate", {"text": text})).arabic_text
        elif language == "Arabic" and not ARABIC_LETTER.search(text):
            # M212: a person who writes in Arabic is asked in Arabic.
            text = (await self._call(tools, "translate", {"text": text})).arabic_text
        if fixed and arabic:
            text, arabic = f"{text} {CONFIRM_AGAIN[0]}", f"{arabic} {CONFIRM_AGAIN[1]}"
        elif fixed:
            # Quick-set rerun 2026-11-21: a known language gets the line in the question's language.
            text = f"{text} {CONFIRM_AGAIN[1 if ARABIC_LETTER.search(text) else 0]}"
        asked = {
            "to": role.value,
            "about": ask.about,
            "question": ask.question,
            "question_kind": ask.kind,
            "holder_step": holder_step,
        }
        # G7: if this send is not confirmed, staff confirming it later records the question
        # (its id and person then).
        # 2026-11-24 run: a stray letter in the decider's own text failed this check outside the
        # refusal path and ended the wake; now it is refused so the decider can rewrite it.
        try:
            written = base.Written(text=text, arabic_text=arabic)
        except ValidationError as error:
            reason = "; ".join(e["msg"] for e in error.errors())[:300]
            return [refuse("bad_text", f"Rewrite the message: {reason}.")]
        details = getattr(ask, "delivery_details", None)
        tools.after_send_records = ({"kind": "open_asked", "data": asked},)
        try:
            problems = await self._send(
                case,
                tools,
                role,
                holder_step,
                written,
                ask.kind,
                after=(details, details) if details else None,
            )
        except (ToolRefused, MemoryConflict) as refusal:
            return [refuse("send_refused", str(refusal))]
        finally:
            tools.after_send_records = ()
        if problems:
            return problems
        sent = tools.store.find_thread(contact)
        count = len(self._events(tools, "open_asked"))
        self._trace(case, "open_asked", id=f"Q{count + 1}", thread_id=str(sent.thread_id), **asked)
        return []

    def _asked_to_confirm_again(self, tools, thread) -> bool:
        """Whether an earlier question to this person already carried the details-check line."""
        return any(
            isinstance(m, OutboundMessage) and any(line in m.request.text for line in CONFIRM_AGAIN)
            for m in tools.store.thread_messages(thread.thread_id)
        )

    def _only_details_check_waiting(self, tools, thread) -> bool:
        """Owner, 2026-11-21 ("Let details check not block"): everything sent to this person
        since their last reply is the details check or its reminder, so no question is open."""
        since_reply = []
        for message in tools.store.thread_messages(thread.thread_id):
            if isinstance(message, InboundMessage):
                since_reply = []
            elif isinstance(message, OutboundMessage):
                since_reply.append(message)
        if not since_reply:
            return False
        # G7: a message staff resent or marked as sent counts as the one it stands for.
        confirmed = tools.store.staff_confirmed(thread.thread_id)
        return all(
            confirmed.get(m.message_id, m.dedupe_key).startswith(("wake:confirm:", "reminder:"))
            for m in since_reply
        )

    def _suggestion_problem(self, tools, report) -> str | None:
        """Quick-set rerun 2026-11-21 (owner: code): the suggestion asked the manager to have WASEL
        seek the driver's account after WASEL had asked the driver and reminded them. A suggestion
        naming WASEL together with someone WASEL already asked in this case is sent back.
        """
        suggestion = report.suggestion.lower()
        if not re.search(r"\bwasel\b", suggestion):
            return None
        asked = {e.data["to"] for e in self._events(tools, "open_asked")}
        for role, words in ASKED_WORDS.items():
            if role in asked and any(re.search(rf"\b{word}", suggestion) for word in words):
                return (
                    f"`suggestion` asks WASEL to contact the {words[0]}, but WASEL already asked "
                    f"the {words[0]} in this case: their answer, or their silence, is in this "
                    "report. Write a move the Branch Manager can make, without naming WASEL."
                )
        return None

    async def _report(self, case, tools, *, confirmed_pin: AttributedPin | None = None):
        """The report, covering each part. The application refuses it while someone owes a reply,
        unless their silence deadline passed.
        """
        try:
            tools._require_replies_in()
        except ToolRefused as refusal:
            return None, [refuse("replies_owed", str(refusal))]
        content = self._report_case(tools)
        try:
            # M216 (owner, 2026-11-26): Story 11's report never set the record (53) against what
            # the merchant submitted (35); the decider had not read the order details.
            differences = await tools.record_differences()
        except DependencyFailure:
            differences = {}  # the report goes out without it; the decider can still read it
        tools.record_differences_seen = differences
        if differences:
            content["company_record_differences"] = differences
            self._trace(case, "record_differences", differences=differences)
        report = await self._call(
            tools,
            "write_report",
            content,
            check=lambda written: self._suggestion_problem(tools, written),
        )
        tools.report, tools.state_bundle = report, {"open_questions": []}
        tools.confirmed_pin_change = confirmed_pin
        solution = report.suggestion
        if confirmed_pin:
            solution = (
                f"Approve or decline delivery at {confirmed_pin.address}. "
                f"The customer confirmed this address and pin through the {confirmed_pin.relay}."
            )
        tools.said_lines, tools.not_asked = self._said_lines(tools), ()
        causes = tools._causes()
        _, refused = await self._run(
            tools,
            AgentAction(
                thought="open",
                tool="update_theory",
                cause_number=causes[0].number if causes else None,
                cause_description=report.cause[:400],
                cause_state=CauseState.OPEN,
                evidence_refs=(),
            ),
        )
        if refused:
            return None, refused
        tools.__class__ = InvestigationReportTools  # the report layout with every covered part
        if self._points_mode():
            # T6: what is still unknown comes from the points, not from notes.
            unknowns = tuple(
                f"{point.label} ({point.state})"
                for point in self._points(tools).values()
                if (point.core and point.state not in ("settled", "disputed"))
                or point.state == "unavailable"
            )
        else:
            unknowns = tuple(
                note["text"] for note in self._notes_view(tools) if note["kind"] == "unknown"
            )
        return await self._run(
            tools,
            AgentAction(
                thought="open",
                tool="propose_to_manager",
                what_happened=f"{report.cause} {report.this_trip}"[:900],
                proposed_solution=solution,
                claim_numbers=tuple(range(1, len(tools._claims()) + 1)),
                unknowns=unknowns,
                established=(),
                cause_tests=(),
                does_not_fit=(),
            ),
        )


def investigation_coordinator(
    store,
    messaging,
    company,
    policy,
    clock=None,
    *,
    actor_reference,
    calls,
    limits,
    allowance,
    router=None,
    diagnostics=None,
):
    """The shared investigator coordinator for rejected cancellations and delays/clocks."""
    timing = {"clock": clock} if clock else {}
    return base.InvestigationCoordinator(
        store,
        messaging,
        company,
        policy,
        lambda messenger: CaseInvestigator(
            store,
            messenger,
            company,
            policy,
            limits=limits,
            allowance=allowance,
            calls=calls,
            diagnostics=diagnostics,
            **timing,
        ),
        actor_reference=actor_reference,
        router=router,
        calls=calls,
        limits=limits,
        allowance=allowance,
        **timing,
    )
