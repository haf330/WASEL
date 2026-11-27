"""The scorecard's wording grader (moved into the app, 2026-11-21; informational, never gating).

Grades each outgoing WASEL message of a scorecard try on four pass/fail marks, from the closed
checklist in `grader_prompt.md`: `says_what_it_must`, `clear_and_polite`, `right_language` and
`nothing_invented`. For each mark the model writes its reason first, then names one fault code or
`none`; the mark passes exactly when it is `none`. Grading makes PAID model calls with the
settings given (see `examples/scorecard-grader.toml`).
"""

import json
import os
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from wasel_core.geography.execution import DependencyFailure, EvaluationContext
from wasel_runtime.geography.http import JsonHTTP
from wasel_runtime.geography.openrouter import OpenRouterModel
from wasel_runtime.geography.settings import GeoSettings
from wasel_runtime.geography.usage import UsageLedger

HERE = Path(__file__).resolve().parent

RUBRIC_VERSION = "2026-11-21-v2.1"

MARKS = (
    "says_what_it_must",
    "clear_and_polite",
    "right_language",
    "nothing_invented",
)

# Each mark's closed list of fault codes (grader_prompt.md). The model writes its reason first,
# then names one fault or "none"; the mark passes only when the fault is "none" (rubric v2.1).
FAULT_CODES = {
    "says_what_it_must": tuple(f"S{n}" for n in range(1, 10)),
    "clear_and_polite": tuple(f"C{n}" for n in range(1, 8)),
    "right_language": tuple(f"L{n}" for n in range(1, 6)),
    "nothing_invented": tuple(f"N{n}" for n in range(1, 7)),
}


def _mark_schema(name: str) -> dict:
    return {
        "type": "object",
        "properties": {
            "reason": {"type": "string"},
            "fault": {"type": "string", "enum": [*FAULT_CODES[name], "none"]},
        },
        "required": ["reason", "fault"],
        "additionalProperties": False,
    }


GRADE_SCHEMA = {
    "type": "object",
    "properties": {name: _mark_schema(name) for name in MARKS},
    "required": list(MARKS),
    "additionalProperties": False,
}

ROLE_LABEL = {
    "driver": "Driver",
    "parcel_holder": "Driver",
    "Parcel holder": "Driver",
    "merchant": "Merchant",
    "Merchant": "Merchant",
    "branch_staff": "Branch staff",
    "Branch staff": "Branch staff",
    "branch_manager": "Branch Manager",
    "Branch Manager": "Branch Manager",
    "other_driver": "Another driver",
    "Another driver": "Another driver",
}

ARABIC_RE = re.compile(r"[\u0600-\u06FF]")
SIMULATED_PREFIX = "SIMULATED - no real delivery\n"

# The grader's instructions: a closed checklist of numbered faults per mark (owner, 2026-11-21:
# "a clear rubric that is hard to deviate from"). Kept as a readable file; edit it there.
PROMPT_FILE = HERE / "grader_prompt.md"
SYSTEM_PROMPT = PROMPT_FILE.read_text(encoding="utf-8")


def strip_simulated_banner(text: str) -> str:
    if text.startswith(SIMULATED_PREFIX):
        return text[len(SIMULATED_PREFIX) :]
    return text


def _story_context_text(story_doc: dict | None) -> str:
    if not story_doc:
        return ""
    sheet = story_doc.get("sheet") or {}
    parts = []
    steps = sheet.get("steps") or []
    if steps:
        step_bits = []
        for s in steps:
            bit = f"{s.get('status')} (holder: {s.get('holder')})"
            if s.get("reason"):
                bit += f", reason: {s['reason']}"
            if s.get("detail"):
                bit += f", detail: {s['detail']!r}"
            step_bits.append(bit)
        parts.append("Company steps: " + "; ".join(step_bits) + ".")
    current = sheet.get("current") or {}
    submitted = sheet.get("submitted") or {}
    if current:
        parts.append("Current order fields: " + json.dumps(current, ensure_ascii=False) + ".")
    if submitted and submitted != current:
        parts.append("Submitted order fields: " + json.dumps(submitted, ensure_ascii=False) + ".")
    if sheet.get("rejection"):
        parts.append(f"Merchant cancellation rejection: {sheet['rejection']!r}.")
    return " ".join(parts)


def _infer_kind(recipient: str, text: str, is_first_to_recipient: bool) -> str:
    if recipient == "Branch Manager":
        if "WASEL report for order" in text:
            return "Full report"
        if "What happened:" in text or 'Reply "details"' in text:
            return "Short report"
        return "Manager update or reminder"
    if "Will you do this?" in text:
        return "Decision request"
    if is_first_to_recipient:
        return "Opening message"
    return "Follow-up or update"


def _infer_expected_lang(
    recipient: str,
    prior_from_recipient: list[str],
    story_doc: dict | None,
) -> str:
    if recipient == "Branch Manager":
        return "English"
    if prior_from_recipient:
        latest = prior_from_recipient[-1]
        return "Arabic" if ARABIC_RE.search(latest) else "English"
    if recipient == "Merchant":
        sheet = (story_doc or {}).get("sheet") or {}
        rejection = sheet.get("rejection") or ""
        if rejection:
            return "Arabic" if ARABIC_RE.search(rejection) else "English"
        merchant_lang = ((sheet.get("people") or {}).get("merchant") or {}).get("language", "")
        if "arab" in merchant_lang.lower():
            return "Arabic"
        if merchant_lang:
            return "English"
    return "Bilingual (English + Arabic)"


def points_for(points: list, report: int, is_report: bool) -> list[str]:
    """The story's `must_say` or `must_not_say` points for one manager message. A plain string
    applies to every manager message; `{"report": n, "say": ...}` (owner, 2026-11-27) applies
    only to report n (its short and full parts), so a first report is never graded against
    facts learned later."""
    found = []
    for point in points:
        if isinstance(point, str):
            found.append(point)
        elif is_report and point.get("report") == report:
            found.append(point["say"])
    return found


def _items_from_transcript(
    transcript: list[dict],
    *,
    source_prefix: str,
    story_name: str,
    try_num: int | None,
    story_doc: dict | None,
) -> list[dict]:
    items = []
    seen_recipients: set[str] = set()
    inbound_by_recipient: dict[str, list[str]] = {}
    base_context = _story_context_text(story_doc)
    expected = (story_doc or {}).get("expected") or {}
    must_say = list(expected.get("must_say") or [])
    must_not_say = list(expected.get("must_not_say") or [])
    out_idx = 0
    report = 0

    for idx, entry in enumerate(transcript):
        who = str(entry.get("who") or "")
        text = strip_simulated_banner(str(entry.get("text") or ""))
        if who.startswith("To "):
            raw_role = who[3:].strip()
            recipient = ROLE_LABEL.get(raw_role, raw_role)
            is_first = recipient not in seen_recipients
            seen_recipients.add(recipient)
            out_idx += 1
            kind = _infer_kind(recipient, text, is_first)
            if kind == "Short report":
                report += 1
            is_report = kind in ("Short report", "Full report")
            prior = [
                {
                    "at": e.get("at"),
                    "who": e.get("who"),
                    "text": strip_simulated_banner(str(e.get("text") or "")),
                }
                for e in transcript[:idx]
            ]
            item_id = (
                f"{story_name}/try-{try_num}/m{out_idx:02d}"
                if try_num is not None
                else f"{source_prefix}/m{out_idx:02d}"
            )
            items.append(
                {
                    "id": item_id,
                    "source": f"{source_prefix} #{idx}",
                    "story": story_name,
                    "try": try_num,
                    "recipient": recipient,
                    "kind": kind,
                    "expected_lang": _infer_expected_lang(
                        recipient, inbound_by_recipient.get(recipient, []), story_doc
                    ),
                    "context": base_context,
                    "must_say": points_for(must_say, report, is_report)
                    if recipient == "Branch Manager"
                    else [],
                    "must_not_say": points_for(must_not_say, report, is_report)
                    if recipient == "Branch Manager"
                    else [],
                    "prior_messages": prior,
                    "text": text,
                }
            )
        elif who.endswith(" said"):
            raw_role = who[: -len(" said")].strip()
            sender = ROLE_LABEL.get(raw_role, raw_role)
            inbound_by_recipient.setdefault(sender, []).append(text)
    return items


def build_user_payload(item: dict) -> str:
    payload: dict[str, Any] = {
        "id": item["id"],
        "story": item.get("story") or "",
        "recipient": item["recipient"],
        "kind": item["kind"],
        "expected_language": item["expected_lang"],
        "context": item.get("context") or "",
        "message_to_grade": item["text"],
    }
    if item.get("prior_messages"):
        payload["prior_messages"] = item["prior_messages"]
    if item.get("must_say"):
        payload["story_must_say"] = item["must_say"]
    if item.get("must_not_say"):
        payload["story_must_not_say"] = item["must_not_say"]
    return json.dumps(payload, ensure_ascii=False)


def validate_grade(data: Any) -> dict[str, dict[str, Any]]:
    """Validate structured grader output strictly against the 4 pass/fail marks."""
    if not isinstance(data, dict):
        raise TypeError("grader output must be a JSON object")
    extra = set(data) - set(MARKS)
    missing = set(MARKS) - set(data)
    if missing or extra:
        raise ValueError(
            f"grader marks mismatch (missing={sorted(missing)}, extra={sorted(extra)})"
        )
    cleaned: dict[str, dict[str, Any]] = {}
    for name in MARKS:
        entry = data[name]
        if not isinstance(entry, dict):
            raise TypeError(f"mark {name!r} must be an object")
        reason, fault = entry.get("reason"), entry.get("fault")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"mark {name!r}.reason must be a non-empty string")
        if fault != "none" and fault not in FAULT_CODES[name]:
            raise ValueError(
                f"mark {name!r}.fault must be one of its fault codes or 'none': {fault!r}"
            )
        cleaned[name] = {"passed": fault == "none", "reason": reason.strip()}
        if fault != "none":
            cleaned[name]["fault"] = fault
    return cleaned


class WordingGrader:
    """Grades outgoing WASEL messages via OpenRouter (or an injected fake model for tests)."""

    def __init__(
        self,
        settings: GeoSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        api_key: str | None = None,
        model_fn=None,
    ) -> None:
        self.settings = settings
        self.endpoint = settings.candidates[0]
        self.transport = transport
        self.api_key = api_key
        self.model_fn = model_fn
        self.ledger = (
            None
            if model_fn is not None
            else UsageLedger.open_or_initialize(settings.usage_ledger, settings.total_usage_usd)
        )

    async def grade_one(self, item: dict) -> dict:
        user_payload = build_user_payload(item)
        if self.model_fn is not None:
            raw, cost_usd, usage = await self.model_fn(SYSTEM_PROMPT, user_payload)
            marks = validate_grade(raw)
            return self._graded_record(item, marks=marks, cost_usd=cost_usd, usage=usage)
        try:
            raw, cost_usd, usage = await self._call_openrouter(SYSTEM_PROMPT, user_payload)
            marks = validate_grade(raw)
            return self._graded_record(item, marks=marks, cost_usd=cost_usd, usage=usage)
        except (DependencyFailure, TypeError, ValueError, json.JSONDecodeError) as error:
            return self._graded_record(
                item, marks=None, cost_usd=Decimal(0), usage={}, error=str(error)
            )

    async def grade_all(self, items: list[dict]) -> dict:
        graded = [await self.grade_one(item) for item in items]
        return summarize(
            graded,
            model=self.endpoint.model,
            provider=self.endpoint.provider,
        )

    async def _call_openrouter(self, system: str, user: str) -> tuple[dict, Decimal, dict]:
        key = self.api_key or os.environ.get("OPENROUTER_API_KEY")
        if not key:
            raise DependencyFailure("missing_credentials")
        for attempt in range(2):
            context = EvaluationContext(self.settings.limits, self.ledger)
            context.start_model()
            async with httpx.AsyncClient(
                trust_env=False, follow_redirects=False, transport=self.transport
            ) as client:
                model = OpenRouterModel(
                    JsonHTTP(client),
                    key,
                    self.endpoint,
                    schema=GRADE_SCHEMA,
                    schema_name="wording_grade",
                )
                raw_text = await model.complete(
                    [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    context,
                )
            cost_usd = Decimal(0)
            usage: dict[str, Any] = {}
            for event in context.events:
                if event.get("kind") == "model":
                    if event.get("reported_cost_usd"):
                        cost_usd += Decimal(event["reported_cost_usd"])
                    usage = {
                        "prompt_tokens": event.get("prompt_tokens"),
                        "completion_tokens": event.get("completion_tokens"),
                        "cached_tokens": event.get("cached_tokens"),
                        "provider": event.get("provider"),
                    }
            try:
                parsed = json.loads(raw_text)
                validate_grade(parsed)
                return parsed, cost_usd, usage
            except (json.JSONDecodeError, TypeError, ValueError):
                if attempt == 0:
                    continue
                raise
        raise RuntimeError("unreachable")

    def _graded_record(
        self,
        item: dict,
        *,
        marks: dict[str, dict[str, Any]] | None,
        cost_usd: Decimal,
        usage: dict[str, Any],
        error: str | None = None,
    ) -> dict:
        all_passed = all(marks[m]["passed"] for m in MARKS) if marks is not None else False
        return {
            "id": item["id"],
            "source": item.get("source") or "",
            "story": item.get("story") or "",
            "try": item.get("try"),
            "recipient": item["recipient"],
            "kind": item["kind"],
            "expected_lang": item["expected_lang"],
            "text": item["text"],
            "marks": marks,
            "all_passed": all_passed,
            "cost_usd": str(cost_usd),
            "usage": usage,
            "error": error,
        }


def summarize(graded: list[dict], *, model: str, provider: str) -> dict:
    ok_items = [g for g in graded if g["marks"] is not None]
    errors = [g for g in graded if g["error"]]
    total_cost = sum((Decimal(g["cost_usd"]) for g in graded), Decimal(0))
    prompt_tokens = sum((g.get("usage") or {}).get("prompt_tokens") or 0 for g in graded)
    completion_tokens = sum((g.get("usage") or {}).get("completion_tokens") or 0 for g in graded)
    mark_summary = {}
    for name in MARKS:
        passed_count = sum(1 for g in ok_items if g["marks"][name]["passed"])
        mark_summary[name] = {
            "passed": passed_count,
            "graded": len(ok_items),
            "rate": round(passed_count / len(ok_items), 3) if ok_items else 0.0,
        }
    all_four = sum(1 for g in ok_items if g["all_passed"])
    return {
        "rubric_version": RUBRIC_VERSION,
        "gating": False,
        "model": model,
        "provider": provider,
        "messages_total": len(graded),
        "messages_graded": len(ok_items),
        "errors": len(errors),
        "all_four_passed": all_four,
        "all_four_rate": round(all_four / len(ok_items), 3) if ok_items else 0.0,
        "marks": mark_summary,
        "total_usd": str(total_cost),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "results": graded,
    }


def render_report(summary: dict) -> str:
    lines = [
        "# Scorecard wording grades",
        "",
        "**Wording grades are informational only and do not decide story pass/fail.**",
        "",
        (
            f"- Model: `{summary['model']}` via `{summary['provider']}` "
            f"(rubric `{summary['rubric_version']}`)"
        ),
        (
            f"- Graded: {summary['messages_graded']} of {summary['messages_total']} messages"
            + (f" ({summary['errors']} error(s))" if summary["errors"] else "")
        ),
        (
            f"- All four marks passed: {summary['all_four_passed']} of "
            f"{summary['messages_graded']} ({summary['all_four_rate'] * 100:.1f}%)"
        ),
        (
            f"- Reported cost: USD {summary['total_usd']} "
            f"(tokens: {summary['prompt_tokens']} in, {summary['completion_tokens']} out)"
        ),
        "",
        "## Pass rate by mark",
        "",
        "| Mark | Passed | Graded | Rate |",
        "| --- | ---: | ---: | ---: |",
    ]
    for name in MARKS:
        m = summary["marks"][name]
        lines.append(f"| `{name}` | {m['passed']} | {m['graded']} | {m['rate'] * 100:.1f}% |")

    header_cols = " | ".join(MARKS)
    lines += [
        "",
        "## Per-message grades",
        "",
        f"| ID | Recipient | Kind | {header_cols} |",
        "| --- | --- | --- | :---: | :---: | :---: | :---: |",
    ]
    for g in summary["results"]:
        if g["marks"] is None:
            cells = ["ERR"] * 4
        else:
            cells = ["PASS" if g["marks"][m]["passed"] else "FAIL" for m in MARKS]
        lines.append(
            f"| `{g['id']}` | {g['recipient']} | {g['kind']} | " + " | ".join(cells) + " |"
        )

    lines += ["", "## Reasons", ""]
    for g in summary["results"]:
        lines.append(f"### `{g['id']}` — {g['kind']} to {g['recipient']} (`{g['source']}`)")
        if g["error"]:
            lines.append(f"- **Error:** {g['error']}")
        else:
            for name in MARKS:
                mark = g["marks"][name]
                tag = "PASS" if mark["passed"] else "FAIL"
                lines.append(f"- `{name}`: **{tag}** — {mark['reason']}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
