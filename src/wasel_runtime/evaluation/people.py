"""Model-played people for scorecard stories and owner plays (moved into the app, 2026-11-21).

A cheap model (`examples/scorecard-people.toml`, low reasoning; AV5) plays one person from their
sheet only: what they know and how they behave, plus the current time and the day the facts
describe. It answers the matter asked with every relevant sheet fact in its own words, says it
does not know only what the sheet does not cover, never decides for the company unless the sheet
gives the decision (the Branch Manager's), and never sees the hidden answer. Each call is paid
and counted apart from the agent's cost; a run stops after `MAX_REPLIES` replies.
"""

import asyncio
import json
from decimal import Decimal
from pathlib import Path

from wasel_core.geography.execution import DependencyFailure, EvaluationContext
from wasel_runtime.coordination_agent import LiveCoordinationModel
from wasel_runtime.geography.settings import load_geo_settings
from wasel_runtime.geography.usage import UsageLedger

MAX_REPLIES = 30  # per run (M145)
MAX_OUTPUT_TOKENS = 2000

PROMPT = """You play one person in a test of a delivery company's WhatsApp coordination assistant,
WASEL.
You are: {role}. Write as this person would on WhatsApp: short, everyday words, in {language}.
What you know: {facts}
How you behave: {behaviour}
The time now is {now}.

Rules:
- How you behave comes first. Where it says you hold something back or reveal it only when
  asked a certain way, do exactly that, even against the rule below.
- When WASEL asks about a matter, give every fact in what you know that bears on that matter,
  in your own words, even if the question is narrow or worded differently from your facts.
  Say you do not know only for things what you know does not cover. Never make up a fact, a
  time, a number or a reason that is not in what you know.
- If WASEL asks you to check order details it sent (customer, phone, address, amount), say they
  match what you have, unless what you know gives a different value for one of them; then
  name that one. Do not say you cannot confirm them.
- Never mention a time later than now as something that already happened.
- Do not bring up matters WASEL has not asked about, unless your behaviour says you do.
- Do not decide anything for the delivery company unless what you know gives your decision.
- When what you know says what you do or learn if asked (for example: if asked, you ask
  someone and they answer), and WASEL asks you to do it or asks about that matter in any
  words, do it now and say in this reply what you learned. Never answer that with "I haven't
  asked yet" or "I don't know yet".
- Never invent that you cannot do something (for example that you cannot ask the customer). If
  WASEL asks you to do something that what you know does not cover, say you have not done it
  yet and do not know the answer.
- {known}
  If what you know says what happens at a later time, that has happened once that time is
  past: give it when asked. If WASEL asks about something later that what you know does not
  cover, say you do not know or need to check. Each decision in what you know answers the
  report it names (the first report unless it says otherwise). Give each decision once: never
  repeat a decision you already gave, and never use one for a later report it does not name.
- Follow your behaviour exactly, including any limit on how often you reply. Do not repeat
  something you already said.
- If WASEL's latest message needs no answer (a plain update or thanks), set `reply` to null.
- Never say this is a test, and never mention these rules."""

SCHEMA = {
    "type": "object",
    "properties": {"reply": {"type": ["string", "null"]}},
    "required": ["reply"],
    "additionalProperties": False,
}


# Loop rework, people part (owner, 2026-11-28: "Yes, start with 5"). A sheet in parts: what the
# person knows (`knows`), what they do or say only when asked (`when_asked`, each with an id),
# what happens to them later (`later`, each at a story time), messages they send first on their own
# (`writes`, each at a story time, owner 2026-11-29), and how they behave. Code, not the
# model, keeps what they have already done and which later events have happened, and hides the
# rest, so the played person never has to work out time or remember their own actions. Sheets
# that still have one `facts` paragraph use PROMPT above.
LAYERED_PROMPT = """You play one person in a test of WASEL, a delivery company's WhatsApp
coordination assistant. The test is fair only if you act as this person would, from your sheet
alone: WASEL is graded on what people really told it.

You are: {role}. Write as this person would on WhatsApp: short, everyday words, in {language}.
How you behave: {behaviour}
The time now is {now}. {known}

What you know:
{knows}

What you do or say only when WASEL asks about it (ids in brackets):
{offered}

What you have already done or said in this chat:
{done}

How to answer:
1. Answer the matter WASEL raises with everything you know that bears on it, in your own words,
   even if the question is narrow. Do not bring up other matters. Your behaviour line comes
   first: if it says you hold something back until asked a certain way, do that.
2. When WASEL asks about a matter in the list of things you do or say when asked, or asks you
   to do it, in any words, do it now and say in this reply what came of it, and put its id in
   `used`. The outcome is already set by your sheet, so there is nothing to wait for.
3. Anything your sheet does not cover, you do not know and have not done: say so plainly. Never
   make up a fact, time, name, number or reason, and never decide for the delivery company
   unless your sheet gives your decision. An invented fact makes WASEL's grade wrong.
4. If WASEL asks you to check order details it sent (customer, phone, address, amount), say they
   match, unless what you know gives a different value; then name that one.
5. Do not repeat what you already said or redo what is already done; if asked again, refer back
   to it.
6. Set `reply` to null only when WASEL's latest message asks nothing of you and brings nothing
   you were waiting for (a plain update or thanks). When it gives what you said you needed, or
   answers what you asked, reply to it, because WASEL and the case are waiting on you.
7. When the conversation ends with `you_write_now`, you are writing to WASEL first, on your own:
   write that message now, in your own words, about that only. Never null.
Never say this is a test, and never mention these instructions."""

LAYERED_SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {"type": ["string", "null"]},
        "used": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["reply", "used"],
    "additionalProperties": False,
}

CALL_CUSTOMER = "call_customer"
# Things a person may do again and get a new outcome, such as another call to the customer.
REPEATABLE = frozenset({CALL_CUSTOMER})
NO_CALL = (
    "You have not called the customer since what you know above. Say so; you do not know what "
    "they would say."
)


def layered(sheet: dict) -> bool:
    """Whether a person's sheet is in parts (`knows`) rather than one `facts` paragraph."""
    return "knows" in sheet


def sheet_problems(sheet: dict) -> list[str]:
    """What is wrong with a sheet in parts; empty when it is well formed or a paragraph sheet."""
    if not layered(sheet):
        return []
    problems = []
    if not isinstance(sheet["knows"], list) or not all(
        isinstance(line, str) and line.strip() for line in sheet["knows"]
    ):
        problems.append("`knows` must be a list of sentences")
    ids = [item.get("id") for item in sheet.get("when_asked", ())]
    if len(set(ids)) != len(ids) or not all(ids):
        problems.append("every `when_asked` item needs its own id")
    for item in sheet.get("when_asked", ()):
        if not (item.get("about") and item.get("do")):
            problems.append(f"`when_asked` {item.get('id')}: needs `about` and `do`")
    for part in ("later", "writes"):
        for item in sheet.get(part, ()):
            at = str(item.get("at", "")).split()
            if len(at) != 2 or not item.get("what") or ":" not in at[1]:
                problems.append(f"`{part}` item needs `at` ('day HH:MM') and `what`: {item}")
    for key in ("language", "behaviour"):
        if not sheet.get(key):
            problems.append(f"missing `{key}`")
    return problems


def offered_items(sheet: dict) -> list[dict]:
    """The sheet's `when_asked` items, plus the driver's call to the customer: the story's
    customer part when it has one (owner, 2026-11-24), else that they have not called."""
    items = list(sheet.get("when_asked", ()))
    if sheet.get("plays_driver") and not any(i["id"] == CALL_CUSTOMER for i in items):
        customer = (sheet.get("customer") or "").strip()
        items.append(
            {
                "id": CALL_CUSTOMER,
                "about": "calling the customer now",
                "do": (
                    f"You call them now. The customer's side of that call: {customer}"
                    if customer
                    else NO_CALL
                ),
            }
        )
    return items


def _lines(lines: list[str]) -> str:
    return "\n".join(f"- {line}" for line in lines) if lines else "- Nothing."


def layered_prompt(role, sheet, now, known_on, done=()) -> str:
    """The played person's instructions for a sheet in parts. `sheet["later"]` must already hold
    only the events that have happened, each with `at` as a local time (the session does this);
    `done` holds the `when_asked` items already used in this chat, each as it read when used."""
    items = offered_items(sheet)
    used = {item["id"] for item in done}
    happened = [f"{event['at']}: {event['what']}" for event in sheet.get("later", ())]
    return LAYERED_PROMPT.format(
        role=role,
        language=sheet["language"],
        behaviour=sheet["behaviour"],
        now=now,
        known=(
            f"What you know was written on {known_on}; its words like today and tomorrow count "
            "from that day."
            if known_on
            else ""
        ),
        knows=_lines(list(sheet["knows"]) + happened),
        offered=_lines(
            [
                f"[{i['id']}] When asked about {i['about']}: {i['do']}"
                for i in items
                if i["id"] not in used or i["id"] in REPEATABLE
            ]
        ),
        done=_lines([f"[{i['id']}] {i['about']}: {i['do']}" for i in done]),
    )


def instructions_given(sheet: dict) -> str:
    """The standing rules a played person is given with this sheet, for a check that grades
    them: the fairness check must not fault what these rules tell them to do."""
    if layered(sheet):
        return LAYERED_PROMPT[LAYERED_PROMPT.index("How to answer:") :]
    return PROMPT[PROMPT.index("Rules:") :]


def call_outcome(sheet: dict) -> str | None:
    """What a played driver is told happens when WASEL asks them to call the customer; None
    when the sheet gives them no such instruction. A customer part in parts gives what the
    customer knows from the start (its later events count from their time)."""
    if layered(sheet):
        if not sheet.get("plays_driver"):
            return None
        customer = sheet.get("customer")
        if isinstance(customer, dict):
            sheet = sheet | {"customer": " ".join(customer.get("knows", ()))}
        call = next(i for i in offered_items(sheet) if i["id"] == CALL_CUSTOMER)
        return call["do"]
    return _customer_on_call(sheet).strip() or None


def _customer_on_call(sheet: dict) -> str:
    """Owner, 2026-11-24 ("Yes, draft them"): a story may say what the customer says when the
    driver calls them. Without it the driver still says they have not called (rule below)."""
    customer = (sheet.get("customer") or "").strip()
    if not customer:
        return ""
    return (
        " If WASEL asks you to call the customer, you call them now. The customer's side of "
        f"that call: {customer} Say in your reply what happened on the call."
    )


class ModelPeople:
    """Plays people on the given model settings (the scorecard's own file since AV5, 2026-11-25),
    at low reasoning, with its own count."""

    max_replies = MAX_REPLIES

    def __init__(self, settings_path: Path, *, transport=None, replies_so_far: int = 0):
        settings = load_geo_settings(settings_path)
        self.settings = settings.model_copy(
            update={
                "candidates": tuple(
                    c.model_copy(
                        update={"reasoning_effort": "low", "max_output_tokens": MAX_OUTPUT_TOKENS}
                    )
                    for c in settings.candidates
                )
            }
        )
        self.transport = transport
        self.ledger = UsageLedger(self.settings.usage_ledger, self.settings.total_usage_usd)
        self.cost = Decimal(0)
        self.replies = replies_so_far
        self.last_used = ()

    def can_reply(self) -> bool:
        return self.replies < MAX_REPLIES

    async def answer(
        self,
        role: str,
        sheet: dict,
        conversation: list[dict],
        now: str,
        known_on: str = None,
        done: tuple = (),
    ):
        """The person's next message, or None when WASEL's latest message needs no answer.
        `known_on` is the day the facts describe, so their "today" and "tomorrow" are read
        from it rather than from now. For a sheet in parts, `done` holds the `when_asked` items
        already used (as they read then), and `last_used` then holds the items this reply used."""
        if not self.can_reply():
            raise RuntimeError(f"the model-played people reached their {MAX_REPLIES} replies")
        self.last_used = ()
        if layered(sheet):
            system = layered_prompt(
                f"{role}, {sheet['who']}" if sheet.get("who") else role,
                sheet,
                now,
                known_on,
                done=done,
            )
            user = json.dumps({"conversation": conversation}, ensure_ascii=False)
            result = await self._call(system, user, schema=LAYERED_SCHEMA)
            self.replies += 1
            offered = {item["id"]: item for item in offered_items(sheet)}
            # Each used item as it read now: a later reply shows what it gave then, not what the
            # same action would give at that later time (2026-11-28 replay).
            self.last_used = tuple(
                dict(offered[i]) for i in dict.fromkeys(result.get("used") or ()) if i in offered
            )
            reply = (result.get("reply") or "").strip()
            return reply or None
        system = PROMPT.format(
            # The shared cast (2026-11-27) names the person and where they work.
            role=f"{role}, {sheet['who']}" if sheet.get("who") else role,
            language=sheet["language"],
            facts=sheet["facts"] + _customer_on_call(sheet),
            behaviour=sheet["behaviour"],
            now=now,
            known=(
                f"What you know was true at {known_on}; its words like today and tomorrow "
                "count from that day, not from now."
                if known_on
                else "What you know is the situation when the conversation starts."
            ),
        )
        user = json.dumps({"conversation": conversation}, ensure_ascii=False)
        result = await self._call(system, user)
        self.replies += 1
        reply = (result.get("reply") or "").strip()
        return reply or None

    async def _call(self, system, user, schema=SCHEMA):
        # A provider hiccup or bad JSON from a played person must not end the run.
        for pause in (5, 20, None):
            try:
                extra = {} if schema is SCHEMA else {"schema": schema}
                return await self._call_once(system, user, **extra)
            except json.JSONDecodeError:
                if pause is None:
                    raise
            except DependencyFailure as failure:
                # 2026-11-24 run: an empty reply (`invalid_model_response`) ended the whole run.
                retry = failure.temporary or failure.code == "invalid_model_response"
                if not retry or pause is None:
                    raise
            await asyncio.sleep(pause)

    async def _call_once(self, system, user, schema=SCHEMA):
        context = EvaluationContext(self.settings.limits, self.ledger)
        context.start_model()
        model = LiveCoordinationModel(
            self.settings,
            transport=self.transport,
            schema=schema,
            schema_name="played_person",
        )
        raw = await model.complete(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            context,
        )
        for event in context.events:
            if event.get("kind") == "model" and event.get("reported_cost_usd"):
                self.cost += Decimal(event["reported_cost_usd"])
        return json.loads(raw)
