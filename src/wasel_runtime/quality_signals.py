"""Agent quality's early signs and case mix (operations monitoring plan step 4; owner,
2026-12-03).

- **Leading signs per case**: wakes, questions asked, repeat questions, tool calls the gates
  refused, drafts the second reader rejected, and failed wakes that had to be tried again. Read
  from each case's saved trace and messages; a rise often comes before failures.
- **Case mix**: the share of each kind of case and each language this week, beside the tuning
  stories (every approved story not held out). A kind the tuning set never plays is "not in
  tuning": new failures there need new tuning stories.

Worked out from saved records when a page is read; no model call.
"""

import json
import re
from collections import Counter
from functools import cache
from statistics import mean

from wasel_runtime.evaluation import runner

SIGNS = (
    ("wakes", "Wakes", "times the agent woke up to work on the case"),
    ("questions", "Questions asked", "messages from WASEL to a person that ask something"),
    ("repeats", "Repeat questions", "the same question sent again to the same person"),
    ("refused", "Tool calls refused", "actions the agent's gates refused"),
    ("rejected", "Drafts rejected", "drafts the second reader sent back"),
    ("retries", "Retries", "wakes that failed and had to be tried again"),
)
WAKES = ("case_wake_started", "wake_started")
RETRIES = ("case_wake_failed", "wake_failed")
_ARABIC = re.compile(r"[؀-ۿ]")
_QUESTION = re.compile(r"[?؟]")

# Case triggers as the tuning stories name their entry (`sheet.entry`).
ENTRY = {
    "delay": "delay",
    "rejected_cancellation": "rejection",
    "late_limit": "clock",
    "no_action_limit": "clock",
}
ENTRY_NAMES = {"delay": "Delivery delay", "rejection": "Rejected cancellation", "clock": "Clock"}
NEW_KIND_SHARE = 0.10  # alert "case-mix-moved": a kind not in tuning reaches 10% of the week


def _words(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold()).split())


def signs(trace, messages) -> dict[str, int]:
    """One case's leading signs from its trace events and messages."""
    from wasel_core.domain.coordination import InboundMessage

    kinds = Counter(event.kind for event in trace)
    asked: Counter = Counter()
    for message in messages:
        if isinstance(message, InboundMessage) or message.dedupe_key.startswith("staff:"):
            continue
        text = message.request.text
        if _QUESTION.search(text):
            asked[(str(message.thread_id), _words(text))] += 1
    return {
        "wakes": sum(kinds[k] for k in WAKES),
        "questions": sum(asked.values()),
        "repeats": sum(n - 1 for n in asked.values()),
        "refused": kinds["case_tool_refused"],
        "rejected": kinds["reader_rejected"],
        "retries": sum(kinds[k] for k in RETRIES),
    }


def language(messages) -> str:
    """The language people wrote in: Arabic, English, both, or "no reply"."""
    from wasel_core.domain.coordination import InboundMessage

    seen = {
        "Arabic" if _ARABIC.search(m.text) else "English"
        for m in messages
        if isinstance(m, InboundMessage) and m.text.strip()
    }
    if not seen:
        return "No reply"
    return "Both" if len(seen) > 1 else seen.pop()


def by_version(rows: list[dict]) -> list[dict]:
    """Average signs per case for each version, newest last (the order rows come in)."""
    versions: dict[str, list[dict]] = {}
    for row in rows:
        versions.setdefault(row["version"] or "unknown", []).append(row["signs"])
    return [
        {
            "version": version,
            "cases": len(found),
            "average": {key: mean(s[key] for s in found) for key, _, _ in SIGNS},
        }
        for version, found in versions.items()
    ]


@cache
def tuning_mix() -> dict:
    """The tuning stories' share of each entry kind and each people's language (cached: the
    stories ship with the app)."""
    held = set(runner.held_out())
    kinds, languages, stories = Counter(), Counter(), 0
    for path in sorted(runner.STORIES.glob("*.json")):
        story = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(story, dict) or story.get("story") in held or "sheet" not in story:
            continue
        stories += 1
        sheet = story["sheet"]
        kinds[sheet.get("entry") or sheet.get("family") or "other"] += 1
        spoken = {p.get("language") for p in (sheet.get("people") or {}).values()}
        spoken.discard(None)
        languages["Both" if len(spoken) > 1 else (spoken.pop() if spoken else "English")] += 1
    return {"stories": stories, "kinds": kinds, "languages": languages}


def case_mix(rows: list[dict]) -> dict:
    """This period's kinds and languages beside the tuning set, and the kinds not in tuning."""
    tuning = tuning_mix()
    kinds = Counter(ENTRY.get(r["trigger"], r["trigger"]) for r in rows)
    languages = Counter(r["language"] for r in rows if r["language"] != "No reply")
    total = len(rows)
    untuned = {k: n for k, n in kinds.items() if k not in tuning["kinds"]}
    return {
        "cases": total,
        "kinds": [
            (ENTRY_NAMES.get(k, k), n, tuning["kinds"][k], k not in tuning["kinds"])
            for k, n in sorted(
                (kinds | Counter({k: 0 for k in tuning["kinds"]})).items(),
                key=lambda kv: (-kv[1], kv[0]),
            )
        ],
        "languages": [
            (name, languages[name], tuning["languages"][name])
            for name in ("English", "Arabic", "Both")
        ],
        "language_cases": sum(languages.values()),
        "tuning_stories": tuning["stories"],
        "untuned": untuned,
        "untuned_share": max(untuned.values()) / total if untuned and total else 0.0,
    }
