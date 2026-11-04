"""An independent reviewer that writes the proposal's conclusion (M59).

It makes two model calls. The first sees only the evidence and forms its own conclusion, so it
cannot simply agree with the agent. The second also sees the agent's whole path, and compares. The
reviewer sends nothing and changes nothing: code carries out what comes back, under the same rules.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError

from wasel_core.domain.coordination import CoordinationRole
from wasel_core.domain.records import Record
from wasel_core.geography.execution import DependencyFailure

_HERE = Path(__file__).parent
BLIND_INSTRUCTIONS = (_HERE / "review_blind_instructions.md").read_text(encoding="utf-8")
COMPARE_INSTRUCTIONS = (_HERE / "review_compare_instructions.md").read_text(encoding="utf-8")
# What the blind call may see. The agent's causes, thinking and draft are deliberately left out.
EVIDENCE_KEYS = (
    "now",
    "case",
    "people",
    "not_yet_answered_by",
    "messages",
    "claims",
    "evidence",
    "order_details",
    "earlier_cases",
)
# Not every model's route enforces a schema's length limits, so a long answer gets told and retried.
OUTPUT_ATTEMPTS = 3


class BlindConclusion(Record):
    """Never shown to anyone directly, so its length is not limited."""

    thinking: str
    conclusion: Literal["best_explanation", "could_not_determine"]
    cause: str | None = None
    evidence: tuple[str, ...] = ()
    why_undetermined: str | None = None
    what_would_settle: str | None = None


class GoBackQuestion(Record):
    role: CoordinationRole
    holder_step: int | None = None
    text: str = Field(max_length=1500)
    arabic_text: str | None = Field(default=None, max_length=1500)
    what_answer_changes: str = Field(max_length=400)


class ReviewVerdict(Record):
    """The final conclusion is always filled, so it can be used if a go-back cannot happen."""

    thinking: str
    verdict: Literal["agree", "disagree", "go_back"]
    conclusion: Literal["best_explanation", "could_not_determine"]
    cause: str | None = Field(default=None, max_length=800)
    evidence: tuple[str, ...] = ()
    why_undetermined: str | None = Field(default=None, max_length=1000)
    what_would_settle: str | None = Field(default=None, max_length=600)
    proposed_solution: str = Field(max_length=800)
    question: GoBackQuestion | None = None


@dataclass(frozen=True)
class Review:
    blind: BlindConclusion
    verdict: ReviewVerdict


def evidence_only(case_file: dict) -> dict:
    return {key: case_file[key] for key in EVIDENCE_KEYS if key in case_file}


class Reviewer:
    def __init__(self, blind_model, compare_model) -> None:
        self.blind_model, self.compare_model = blind_model, compare_model

    async def review(
        self, case_file: dict, agent_path: list[dict], *, go_back_allowed: bool, context
    ) -> Review:
        evidence = evidence_only(case_file)
        blind = await self._call(
            self.blind_model, BLIND_INSTRUCTIONS, evidence, BlindConclusion, context
        )
        verdict = await self._call(
            self.compare_model,
            COMPARE_INSTRUCTIONS,
            {
                "evidence": evidence,
                "your_blind_conclusion": blind.model_dump(mode="json"),
                "agent_path": agent_path,
                "go_back_allowed": go_back_allowed,
            },
            ReviewVerdict,
            context,
        )
        return Review(blind, verdict)

    @staticmethod
    async def _call(model, instructions, content, schema, context):
        messages = [
            {"role": "system", "content": instructions},
            {"role": "user", "content": json.dumps(content, ensure_ascii=False, default=str)},
        ]
        for _ in range(OUTPUT_ATTEMPTS):
            context.start_model()
            raw = await model.complete(messages, context)
            try:
                decoded, _end = json.JSONDecoder().raw_decode(raw.strip())
                return schema.model_validate(decoded)
            except ValidationError as error:
                problems = "; ".join(
                    f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
                    for item in error.errors()
                )
            except ValueError:
                problems = "Return one JSON object matching the schema."
            messages = [
                messages[0],
                messages[1],
                {"role": "assistant", "content": raw},
                {"role": "user", "content": f"Your answer was not accepted. Fix: {problems}"},
            ]
        raise DependencyFailure("invalid_review_output")
