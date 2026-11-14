"""An independent reviewer that audits the agent's run before a proposal goes out (M62, M63).

It makes two model calls. The first sees only the evidence and forms its own view, so it has
something of its own to check against. The second also sees the agent's whole path, and checks
each step and the conclusion. It accepts, or says what is wrong and how to fix it, and the agent
goes back to work. The reviewer sends nothing and changes nothing; the agent writes the conclusion.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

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
# A model that returns something unusable is told why and tried again.
OUTPUT_ATTEMPTS = 3


class BlindConclusion(Record):
    thinking: str
    conclusion: Literal["best_explanation", "could_not_determine"]
    cause: str | None = None
    evidence: tuple[str, ...] = ()
    why_undetermined: str | None = None
    what_would_settle: str | None = None


class StepCheck(Record):
    step: int
    call_appropriate: bool
    # Null when this step had no new result to interpret.
    interpreted_correctly: bool | None = None
    next_action_right: bool
    problem: str | None = None


class ReviewVerdict(Record):
    """The audit, accept or send back, and the reviewer's own view for the manager if needed."""

    thinking: str
    steps: tuple[StepCheck, ...]
    conclusion_matches_evidence: bool
    verdict: Literal["accept", "send_back"]
    findings: tuple[str, ...] = ()
    how_to_fix: str | None = None
    conclusion: Literal["best_explanation", "could_not_determine"]
    cause: str | None = None
    why_undetermined: str | None = None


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
        self, case_file: dict, agent_path: list[dict], *, send_backs_left: int, context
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
                "send_backs_left": send_backs_left,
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
