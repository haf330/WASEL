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

    def can_reply(self) -> bool:
        return self.replies < MAX_REPLIES

    async def answer(
        self, role: str, sheet: dict, conversation: list[dict], now: str, known_on: str = None
    ):
        """The person's next message, or None when WASEL's latest message needs no answer.
        `known_on` is the day the facts describe, so their "today" and "tomorrow" are read
        from it rather than from now."""
        if not self.can_reply():
            raise RuntimeError(f"the model-played people reached their {MAX_REPLIES} replies")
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

    async def _call(self, system, user):
        # A provider hiccup or bad JSON from a played person must not end the run.
        for pause in (5, 20, None):
            try:
                return await self._call_once(system, user)
            except json.JSONDecodeError:
                if pause is None:
                    raise
            except DependencyFailure as failure:
                # 2026-11-24 run: an empty reply (`invalid_model_response`) ended the whole run.
                retry = failure.temporary or failure.code == "invalid_model_response"
                if not retry or pause is None:
                    raise
            await asyncio.sleep(pause)

    async def _call_once(self, system, user):
        context = EvaluationContext(self.settings.limits, self.ledger)
        context.start_model()
        model = LiveCoordinationModel(
            self.settings,
            transport=self.transport,
            schema=SCHEMA,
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
