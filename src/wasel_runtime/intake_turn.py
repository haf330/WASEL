# ruff: noqa: E501  (messages and instructions moved verbatim from the playground)
"""The order-entry turn (CR-4b step 2): moved unchanged from the workspace playground.

One merchant message runs a bounded loop of model calls with tool calls (propose order changes,
optionally look up an address), the semantic review and at most one repair, then a final
reply. At most six calls per message; geography has its own allowance. Each call is recorded
with its reported cost (`IntakeUsage`), and a conservative amount is reserved in the
application's usage ledger when one is supplied; there is no spending limit (owner, CR12).

The host supplies the session (an `Intake`), `host.conversation(session)` (its
`SingleOrderConversation`), `host.view(session)`, `host.endpoint`, `host.intake_only` and
`host.routing_runtime`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
from pydantic import ValidationError

import wasel_core.intake as intake_package
from wasel_core import tracing
from wasel_core.conversation.topics import NewerMessage
from wasel_core.geography.execution import LimitReached
from wasel_core.intake.semantic import AuditReport, ReviewUnavailable, audit_schema
from wasel_core.intake.state import TOOL, Proposal
from wasel_core.intake.tools import LOOKUP_TOOL, AddressLookup, decode_proposal
from wasel_core.memory.database import enable_wal_mode

INTAKE = Path(intake_package.__file__).parent
PROMPT = (INTAKE / "instructions.md").read_text(encoding="utf-8")
COLLECTION_PROMPT = (INTAKE / "collection_instructions.md").read_text()

MODEL = "openai/gpt-6-luna"
PROVIDER = "azure"
BACKUP_MODEL = "openai/gpt-6-luna"
BACKUP_PROVIDER = "azure"
# K1 (owner, 2026-11-17): the order model's routes in order. Owner direction the same day:
# privacy must not restrict capabilities, so OpenAI comes first even though OpenRouter does
# not list it as zero-data-retention; Azure regions follow. K2: a different model family as
# the last route, used only when a host turns it on.
ROUTES = (
    ("openai/gpt-6-luna", "openai"),
    ("openai/gpt-6-luna", "azure"),
    ("openai/gpt-6-luna", "azure/eu"),
    ("openai/gpt-6-luna", "azure/us"),
)
LAST_RESORT = ("anthropic/claude-haiku-5.5", "google-vertex/europe")
RATE_LIMIT_PAUSE = 3  # seconds before the one retry on the same route after HTTP 429
REVIEW_PROMPT = (INTAKE / "semantic_instructions.md").read_text(encoding="utf-8")
INPUT_PRICE = Decimal("0.75")
OUTPUT_PRICE = Decimal("3.75")
MAX_TOKENS = 2400
MAX_CONTEXT_BYTES = 48000
GEOGRAPHIC_CALLS_PER_TURN = 12
MAX_CALL_SECONDS = 35
CALL_RESERVATION = Decimal("0.06")
LIMIT = Decimal("2")


def shared_context(value):
    """Losslessly factor repeated audit structures; retain every source/history entry."""
    counts, keys = {}, set()

    def key(item):
        return json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    def collect(item):
        if isinstance(item, (dict, list)):
            encoded = key(item)
            if len(encoded.encode()) >= 200:
                counts[encoded] = counts.get(encoded, 0) + 1
            if isinstance(item, dict):
                keys.update(item)
                children = item.values()
            else:
                children = item
            for child in children:
                collect(child)

    collect(value)
    marker = "$shared_context"
    while marker in keys:
        marker += "_"
    references, table = {}, {}

    def encode(item):
        if not isinstance(item, (dict, list)):
            return item
        encoded = key(item)
        if counts.get(encoded, 0) > 1:
            if encoded in references:
                return {marker: references[encoded]}
            reference = "value-" + str(len(references) + 1)
            references[encoded] = reference
            table[reference] = children(item)
            return {marker: reference}
        return children(item)

    def children(item):
        if isinstance(item, dict):
            return {name: encode(child) for name, child in item.items()}
        return [encode(child) for child in item]

    encoded = encode(value)
    return {
        "encoding": "Lossless shared values. Expand each single-key reference object using shared_values. Every source and history entry is retained; references are storage aliases, not new evidence.",
        "reference_key": marker,
        "shared_values": table,
        "request": encoded,
    }


def conversational_state(state):
    """Expose current workflow decisions; full audit history stays with the reviewer."""
    value = {
        k: v
        for k, v in state.items()
        if k not in ("transcript", "trace", "canonical_order", "check_request")
    }
    if "semantic_review" in value:
        review = value["semantic_review"]
        attempts = review.get("attempts", [])
        outstanding = set(review.get("outstanding_fields", []))
        value["semantic_review"] = {k: v for k, v in review.items() if k != "attempts"} | {
            "latest_attempt": attempts[-1] if attempts else None,
            "outstanding_evidence": [
                field
                for attempt in attempts
                for field in (attempt.get("report") or {}).get("fields", [])
                if field["field"] in outstanding and field["verdict"] != "supported"
            ],
        }
    return value


def locating_fingerprint(state):
    """Identify address clues only; unrelated order changes cannot trigger a repeat search."""
    details = state["details"]
    clues = {
        name: details.get(name) for name in ("original_address", "clarified_address", "map_link")
    }
    observations = []
    for item in state.get("address_observations", []):
        clue = {name: item[name] for name in ("excerpt", "question_options") if name in item}
        if clue and clue not in observations:
            observations.append(clue)
    clues["observations"] = observations
    if not any(clues.values()):
        return None
    clues["country"] = state["defaults"].get("delivery_country")
    return hashlib.sha256(json.dumps(clues, sort_keys=True).encode()).hexdigest()


# SV38: how long each call took, so slow replies can be explained. Added to older files.
TIMING_COLUMNS = {
    "phase": "TEXT",  # proposal (reads the message), reply, or review
    "started_at": "TEXT",  # real UTC time the request was sent
    "seconds": "REAL",  # request sent to answer received (or failure)
    "check_seconds": "REAL",  # route checks (public metadata) run just before, if any
    "cached_tokens": "INTEGER",  # prompt tokens the provider reported as reused
    "refused": "TEXT",  # SV45: why our checks refused this reading and asked again, if so
}


class IntakeUsage:
    """Every call recorded with its reported cost and timing; no spending limit (owner, CR12).

    Replaces the playground's USD 2 budget. With `ledger` (the application's `UsageLedger`),
    each call also reserves `CALL_RESERVATION` there before dispatch, like other model calls.
    """

    def __init__(self, path: Path, ledger=None, *, timeout_seconds: float = 5.0, wal: bool = True):
        self.path, self.ledger = path, ledger
        self.timeout_seconds = timeout_seconds
        self.lock_wait_failures = 0
        self._stats_lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect(write=True, create=True) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS attempts(id INTEGER PRIMARY KEY, status TEXT, "
                "model TEXT, provider TEXT, reported TEXT, prompt_tokens INTEGER, "
                "completion_tokens INTEGER)"
            )
            present = {row[1] for row in db.execute("PRAGMA table_info(attempts)")}
            for name, kind in TIMING_COLUMNS.items():
                if name not in present:
                    db.execute(f"ALTER TABLE attempts ADD COLUMN {name} {kind}")
        if wal:
            enable_wal_mode(self.path, timeout_seconds=self.timeout_seconds)

    @contextmanager
    def _connect(self, *, write: bool = False, create: bool = False):
        if create:
            db = sqlite3.connect(self.path, timeout=self.timeout_seconds)
        else:
            db = sqlite3.connect(
                f"{self.path.resolve().as_uri()}?mode=rw", uri=True, timeout=self.timeout_seconds
            )
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()
        except sqlite3.Error as error:
            db.rollback()
            code = getattr(error, "sqlite_errorcode", 0) & 0xFF
            if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                with self._stats_lock:
                    self.lock_wait_failures += 1
            raise
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def view(self):
        with self._connect() as db:
            rows = db.execute("SELECT reported FROM attempts").fetchall()
        known = [Decimal(row[0]) for row in rows if row[0] is not None]
        return {
            "limit_usd": "none",
            "reported_usd": str(sum(known, Decimal("0"))),
            "calls": len(rows),
            "unknown_cost_calls": len(rows) - len(known),
            "per_call_reservation_usd": str(CALL_RESERVATION),
        }

    def reserve(self, model=MODEL, provider=PROVIDER, *, phase=None, check_seconds=None):
        if self.ledger is not None:
            self.ledger.reserve(CALL_RESERVATION)
        with self._connect(write=True) as db:
            cursor = db.execute(
                "INSERT INTO attempts(status,model,provider,phase,started_at,check_seconds) "
                "VALUES('reserved',?,?,?,?,?)",
                (model, provider, phase, datetime.now(UTC).isoformat(), check_seconds),
            )
            return cursor.lastrowid

    def elapsed(self, attempt, seconds):
        """The time of a call that failed before `finish`; never overwrites a recorded time."""
        with self._connect(write=True) as db:
            db.execute(
                "UPDATE attempts SET seconds=? WHERE id=? AND seconds IS NULL", (seconds, attempt)
            )

    def refused(self, attempt, reason):
        """SV45: the code refused this call's answer and asked the model again."""
        with self._connect(write=True) as db:
            db.execute("UPDATE attempts SET refused=? WHERE id=?", (reason, attempt))

    def finish(self, attempt, reply, seconds=None):
        usage = reply.get("usage") or {}
        details = usage.get("prompt_tokens_details")
        cached = details.get("cached_tokens") if isinstance(details, dict) else None
        cost = usage.get("cost")
        amount = Decimal(str(cost)) if cost is not None else None
        if amount is not None and (not amount.is_finite() or amount < 0):
            raise ValueError("Invalid usage cost returned by model provider.")
        with self._connect(write=True) as db:
            row = db.execute("SELECT status FROM attempts WHERE id=?", (attempt,)).fetchone()
            if row is None or row[0] != "reserved":
                raise ValueError("Usage attempt is missing or already settled.")
            db.execute(
                "UPDATE attempts SET status='returned',reported=?,prompt_tokens=?,"
                "completion_tokens=?,seconds=?,cached_tokens=? WHERE id=?",
                (
                    str(amount) if amount is not None else None,
                    usage.get("prompt_tokens"),
                    usage.get("completion_tokens"),
                    seconds,
                    cached if isinstance(cached, int) else None,
                    attempt,
                ),
            )


def _trace_reply(reply) -> None:
    """Tracing step 2b: model, provider, tokens, cost and finish reason on the current try."""
    usage = reply.get("usage") or {}
    choices = reply.get("choices") or [{}]
    tracing.usage(
        tracing.current(),
        {
            "model": reply.get("model"),
            "provider": reply.get("provider"),
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "cached_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
            "reported_cost_usd": None if usage.get("cost") is None else str(usage.get("cost")),
        },
    )
    reason = choices[0].get("finish_reason") if isinstance(choices[0], dict) else None
    if isinstance(reason, str):
        tracing.current().set_attribute("gen_ai.response.finish_reasons", [reason])


class TechnicalFailure(ValueError):
    """Unusable remote review attempt; local guard failures are different."""


class Endpoint:
    def __init__(
        self,
        key,
        budget,
        enabled,
        *,
        model=MODEL,
        provider=PROVIDER,
        backup_model=BACKUP_MODEL,
        backup_provider=BACKUP_PROVIDER,
        routes=None,
        last_resort=None,
        zero_retention_only=True,
    ):
        """`routes` (K1): try each (model, provider) in order; a rate-limited route is retried
        once after a short pause. Without `routes`, the older main/backup pair is used."""
        self.key = key
        self.routes = tuple(routes or ()) + ((last_resort,) if routes and last_resort else ())
        self.pause = time.sleep
        # Owner direction 2026-11-17: hosts may allow routes that keep data (the service does).
        self.zero_retention_only = zero_retention_only
        self.budget = budget
        self.enabled = enabled
        self.model, self.provider = model, provider
        self.backup_model, self.backup_provider = backup_model, backup_provider
        self._verify_lock = threading.RLock()
        self.verified_at = {}
        self.route_names = {}
        self.token_parameters = {}
        self.reasoning_mandatory = {}

    def verify(self, model=None, provider=None, *, audit=False):
        model, provider = model or self.model, provider or self.provider
        # Public metadata request only. No generation and no geographic API.
        with httpx.Client(timeout=15, trust_env=False, follow_redirects=False) as client:
            response = client.get(f"https://openrouter.ai/api/v1/models/{model}/endpoints")
            response.raise_for_status()
            endpoints = response.json()["data"]["endpoints"]
        matches = [e for e in endpoints if e.get("tag") == provider and e.get("status") == 0]
        if not matches:
            raise TechnicalFailure("Selected endpoint is unavailable.")
        if len(matches) != 1:
            raise ValueError("Selected endpoint metadata is ambiguous.")
        endpoint = matches[0]
        required = {"response_format", "structured_outputs"} if audit else {"tools", "tool_choice"}
        supported = set(endpoint["supported_parameters"])
        token_parameter = next(
            (name for name in ("max_tokens", "max_completion_tokens") if name in supported), None
        )
        if token_parameter is None:
            raise ValueError("Selected route lacks a supported output-token bound.")
        if not required <= supported:
            raise ValueError("Selected endpoint does not advertise required tools support.")
        if (
            Decimal(endpoint["pricing"]["prompt"]) * 1_000_000 > INPUT_PRICE
            or Decimal(endpoint["pricing"]["completion"]) * 1_000_000 > OUTPUT_PRICE
        ):
            raise ValueError("Endpoint price exceeds configured ceiling; no model calls allowed.")
        if self.zero_retention_only:
            with httpx.Client(timeout=15, trust_env=False, follow_redirects=False) as client:
                response = client.get("https://openrouter.ai/api/v1/endpoints/zdr")
                response.raise_for_status()
                eligible = response.json()["data"]
            if not any(e.get("model_id") == model and e.get("tag") == provider for e in eligible):
                raise ValueError(
                    "Selected route is not listed for zero-data-retention; no call allowed."
                )
        with httpx.Client(timeout=15, trust_env=False, follow_redirects=False) as client:
            response = client.get("https://openrouter.ai/api/v1/models")
            response.raise_for_status()
            metadata = next((m for m in response.json()["data"] if m["id"] == model), None)
        if metadata is None:
            raise ValueError("Selected model metadata missing; no inference allowed.")
        with self._verify_lock:
            self.reasoning_mandatory[model] = bool(
                (metadata.get("reasoning") or {}).get("mandatory")
            )
            self.route_names[(model, provider)] = endpoint["provider_name"]
            self.token_parameters[(model, provider)] = token_parameter
            self.verified_at[(model, provider, audit)] = time.time()

    def verify_any(self):
        """SV42: the startup check. With a route chain, the first route that passes our checks
        is enough (later turns check routes again as they use them); without one, the main
        route. When none passes, every route's reason is given."""
        if not self.routes:
            return self.verify()
        failures = []
        for model, provider in self.routes:
            try:
                self.verify(model, provider)
                return (model, provider)
            except (ValueError, TechnicalFailure, httpx.HTTPError) as error:
                failures.append(f"{provider}: {str(error)[:120]}")
        raise TechnicalFailure("No order-model route is usable. " + " | ".join(failures)[:900])

    def generate(
        self,
        messages,
        *,
        proposal,
        timeout,
        audit=False,
        backup=False,
        lookup=False,
        force_lookup=False,
        intake_only=False,
    ):
        if not self.enabled or not self.key:
            raise ValueError(
                "Live model is disabled or credentials are missing. Restart with --live and an ignored credentials file."
            )
        options = dict(
            proposal=proposal,
            timeout=timeout,
            audit=audit,
            lookup=lookup,
            force_lookup=force_lookup,
            intake_only=intake_only,
        )
        phase = "review" if audit else "proposal" if proposal else "reply"
        # Tracing step 2b: one step per order-chat model call, one child step per try.
        with tracing.step(
            f"model_call:order_chat:{phase}",
            layer="model_provider",
            **{"gen_ai.operation.name": "chat", "gen_ai.system": "openrouter"},
        ) as call:
            tracing.content(call, "input", json.dumps(messages, ensure_ascii=False))
            if not self.routes:
                model = self.backup_model if backup else self.model
                provider = self.backup_provider if backup else self.provider
                with tracing.step("model_try", layer="model_provider", provider=provider) as one:
                    tracing.attempt(one, 1)
                    return self._generate(messages, model, provider, **options)
            failures = []
            number, previous = 0, None
            for model, provider in self.routes:
                checking = time.perf_counter()
                try:
                    self._ready(model, provider, audit)
                except (ValueError, TechnicalFailure, httpx.HTTPError) as error:
                    failures.append(f"{provider}: not usable ({str(error)[:120]})")
                    call.add_event(
                        "route_skipped", {"provider": provider, "reason": str(error)[:200]}
                    )
                    continue  # never call a route that fails our checks
                checked = time.perf_counter() - checking
                for retry in (False, True):
                    number += 1
                    try:
                        with tracing.step(
                            "model_try",
                            layer="model_provider",
                            provider=provider,
                            fallback_from=previous if previous != provider else None,
                        ) as one:
                            tracing.attempt(one, number)
                            message, usage = self._generate(
                                messages,
                                model,
                                provider,
                                **options,
                                check_seconds=None if retry or checked < 0.001 else checked,
                            )
                        call.set_attribute("wasel.tries", number)
                        return message, usage | {"route_failures": failures}
                    except TechnicalFailure as error:
                        failures.append(f"{provider}: {str(error)[:160]}")
                        previous = provider
                        if retry or "HTTP 429" not in str(error):
                            break
                        call.add_event("retry_wait", {"seconds": float(RATE_LIMIT_PAUSE)})
                        self.pause(RATE_LIMIT_PAUSE)
            call.set_attribute("wasel.tries", number)
            tracing.mark_current("dependency", "temporarily_unavailable")
            raise TechnicalFailure("All model routes failed. " + " | ".join(failures)[:900])

    def _ready(self, model, provider, audit):
        with self._verify_lock:
            if time.time() - self.verified_at.get((model, provider, audit), 0) > 3600:
                self.verify(model, provider, audit=audit)

    def _generate(
        self,
        messages,
        model,
        provider,
        *,
        proposal,
        timeout,
        audit,
        lookup,
        force_lookup,
        intake_only=False,
        check_seconds=None,
    ):
        checking = time.perf_counter()
        did_verify = False
        with self._verify_lock:
            verified = self.verified_at.get((model, provider, audit), 0)
            if time.time() - verified > 3600:
                did_verify = True
                try:
                    self.verify(model, provider, audit=audit)
                except httpx.HTTPError as error:
                    tracing.mark_current("dependency", "temporarily_unavailable")
                    raise TechnicalFailure("Endpoint metadata service unavailable") from error
            token_parameter = self.token_parameters.get((model, provider), "max_tokens")
            reasoning_mandatory = self.reasoning_mandatory.get(model, True)
            expected_provider = self.route_names.get((model, provider), "").casefold()
        if did_verify:
            check_seconds = (check_seconds or 0) + time.perf_counter() - checking
        # Repeating identical pricing metadata does not reset/reserve any usage.
        body = {
            "model": model,
            "messages": messages,
            "provider": {
                "only": [provider],
                "allow_fallbacks": False,
                "require_parameters": True,
            }
            | ({"data_collection": "deny", "zdr": True} if self.zero_retention_only else {}),
            "max_tokens": MAX_TOKENS,
            "tools": [LOOKUP_TOOL] if force_lookup else [TOOL, LOOKUP_TOOL] if lookup else [TOOL],
            "tool_choice": {"type": "function", "function": {"name": "lookup_address"}}
            if force_lookup
            else "required"
            if lookup
            else (
                {"type": "function", "function": {"name": "propose_order_changes"}}
                if proposal
                else "none"
            ),
        }
        if intake_only and proposal:
            # Collection mode (the host's `intake_only`): no address or place judgments.
            import copy

            tool = copy.deepcopy(TOOL)
            fields = tool["function"]["parameters"]["properties"]
            for name in list(fields):
                if name.startswith("address_") or name.startswith("place_"):
                    fields.pop(name)
            tool["function"]["parameters"]["required"] = [
                name
                for name in tool["function"]["parameters"].get("required", [])
                if name in fields
            ]
            body["tools"] = [tool]
        if token_parameter != "max_tokens":
            body[token_parameter] = body.pop("max_tokens")
        if proposal and model == "openai/gpt-6-luna":
            # Luna Chat Completions function calling requires reasoning none.
            body["reasoning"] = {"effort": "none"}
        if not proposal and not audit:
            body.pop("tools")
            body.pop("tool_choice")
            body["messages"] = [dict(item) for item in messages]
            body["messages"][0]["content"] += (
                "\nThis is the FINAL REPLY phase. The proposal tool has finished. "
                "Return one concise merchant-facing reply, with no tool call or JSON. "
                "Read the actual final tool result. Do not mention internal semantic review."
            )
        if audit:
            body.pop("tools")
            body.pop("tool_choice")
            if not reasoning_mandatory:
                body["reasoning"] = {"enabled": False}
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "order_semantic_audit",
                    "strict": True,
                    "schema": audit_schema(strict_objects=model.startswith("openai/")),
                },
            }
        request_bytes = len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode())
        if request_bytes > MAX_CONTEXT_BYTES:
            tracing.mark_current("dependency", "model_input_limit")
            raise ValueError(
                f"Conversation context limit reached ({request_bytes} bytes; audit={audit}); no silent truncation. Export and start a new conversation."
            )
        phase = "review" if audit else "proposal" if proposal else "reply"
        attempt = self.budget.reserve(model, provider, phase=phase, check_seconds=check_seconds)
        sent = time.perf_counter()
        try:
            with httpx.Client(
                timeout=min(timeout, MAX_CALL_SECONDS), trust_env=False, follow_redirects=False
            ) as client:
                response = client.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    json=body,
                    headers={
                        "Authorization": "Bearer " + self.key,
                        "X-OpenRouter-Title": "WASEL local intake experiment",
                    },
                )
            if not response.is_success:
                try:
                    reported = response.json().get("error", {})
                    detail = str(reported.get("message", ""))[:350]
                    raw = (reported.get("metadata") or {}).get("raw")
                    if isinstance(raw, str):
                        parsed = json.loads(raw)
                        detail += " " + str((parsed.get("error") or {}).get("message", ""))[:500]
                except (ValueError, AttributeError, TypeError):
                    detail = ""
                failure = ValueError if response.status_code in (401, 403) else TechnicalFailure
                tracing.current().set_attribute("http.response.status_code", response.status_code)
                tracing.mark_current(
                    "dependency",
                    "provider_access_denied"
                    if response.status_code in (401, 403)
                    else "temporarily_unavailable"
                    if response.status_code == 429 or response.status_code >= 500
                    else "model_refused_or_invalid_response",
                )
                raise failure(
                    f"Model request failed (HTTP {response.status_code}). {detail} No automatic retry or fallback. Reserved cost remains held."
                )
            reply = response.json()
            seconds = time.perf_counter() - sent
            self.budget.finish(attempt, reply, seconds=seconds)
        except (httpx.HTTPError, json.JSONDecodeError):
            tracing.mark_current("dependency", "temporarily_unavailable")
            raise TechnicalFailure(
                "Model connection failed or returned unusable data. No automatic retry. Reserved cost remains held; external usage may be unknown."
            ) from None
        finally:
            # A failed call keeps its time too (a no-op once `finish` recorded it).
            self.budget.elapsed(attempt, time.perf_counter() - sent)
        if (
            reply.get("model") != model
            or str(reply.get("provider", "")).casefold() != expected_provider
        ):
            tracing.mark_current("dependency", "unexpected_model")
            raise ValueError("Unexpected returned model/provider; result not applied.")
        choices = reply.get("choices", [])
        _trace_reply(reply)
        if len(choices) != 1 or choices[0].get("finish_reason") in ("length", "content_filter"):
            tracing.mark_current("dependency", "invalid_model_output")
            raise TechnicalFailure(
                f"Model output unusable ({choices[0].get('finish_reason') if choices else 'no choice'}); no automatic retry."
            )
        message = choices[0]["message"]
        if message.get("refusal"):
            tracing.mark_current("dependency", "model_refusal")
            raise TechnicalFailure("Model refused this request; no changes assumed.")
        tracing.content(tracing.current(), "output", json.dumps(message, ensure_ascii=False))
        return message, {
            "finish_reason": choices[0].get("finish_reason"),
            "returned_tool_count": len(message.get("tool_calls") or []),
            "content_type": type(message.get("content")).__name__,
            "attempt": attempt,
            "route": provider,
            "phase": phase,
            "seconds": round(seconds, 3),
            "instruction_fingerprint": hashlib.sha256(
                json.dumps(
                    [m.get("content") for m in body["messages"] if m.get("role") == "system"]
                ).encode()
            ).hexdigest(),
            "model": reply["model"],
            "provider": reply["provider"],
            "reported_cost_usd": str((reply.get("usage") or {}).get("cost")),
            "prompt_tokens": (reply.get("usage") or {}).get("prompt_tokens"),
            "completion_tokens": (reply.get("usage") or {}).get("completion_tokens"),
        }


def plain_turn(proposal, result, flow, audits_before, corrections, lookups) -> bool:
    """SV44: may the reading's drafted reply be sent? Only when nothing happened after the
    reading that the draft could not know: every proposed change saved as proposed (a listed
    unresolved field may only be one still missing), nothing refused or repaired, no lookup or correction round, no review, no summary, no approval,
    finish or cancel reading and no notice for the merchant. Otherwise the reply is written
    by its own call from the actual result, as before."""
    state = flow.snapshot()
    review = state.get("review") or {}
    proposed = {change.field for change in proposal.changes}
    return bool(
        proposal.draft_reply.strip()
        and not corrections
        and not lookups
        and not result.get("rejected")
        and not result.get("address_fallback_refused")
        and "repair" not in result
        and set(result.get("accepted", ())) == proposed
        and len(flow.semantic_audits) == audits_before
        and not flow.semantic_hold
        and not flow.correction_pending
        and not review.get("notice")
        and review.get("status") == "collecting"
        and not review.get("summary")
        and state.get("status") != "ready_for_checking"
        and proposal.review_decision == "none"
        and proposal.intent in ("no_change", "continue")
        and not proposal.issues
        # SV49: the reading may list fields that are simply still missing; a listed field
        # that already has a saved value is a real open question, answered separately.
        and not any(state.get("details", {}).get(name) for name in proposal.unresolved_fields)
        and not proposal.resolutions
    )


def run_turn(host, session, text, earlier=()):
    """One merchant message through the order turn. Returns `host.view(session)`, called at
    the same points as before the move (a display failure inside the turn is handled there).

    MB1: `earlier` holds the texts sent just before `text` in the same burst; they are read
    with it as one turn. A host may set `session.newer_message` (stop before confirming when
    the merchant wrote again) and `session.skip_reply` (do not write a reply that is already
    out of date)."""
    prompt = COLLECTION_PROMPT if host.intake_only else PROMPT
    flow = host.conversation(session)
    if flow.submission_started or flow.confirmed_saved:
        # The existing gate refuses further intake; viewing evidence never resends.
        flow.begin_turn("closed", text)
    if session.cancelled:
        raise ValueError("This conversation was cancelled. Start a new conversation.")
    # No spending limit (CR12); the six-call ceiling per message below still applies.
    if len("".join((*earlier, text)).encode()) > 6000 or len(session.transcript) >= 80:
        raise ValueError("Message/conversation limit reached. Export and start a new conversation.")
    if len(session.history) and session.last_error:
        # Rebuild the textual context from existing visible turns, avoiding half tool exchanges.
        session.history = []
    first = 1 + sum(m["role"] == "merchant" for m in session.transcript)
    earlier = tuple((f"m{first + n}", value) for n, value in enumerate(earlier))
    message_id = "m" + str(first + len(earlier))
    flow = host.conversation(session)
    calls_used = 0
    backup_used = False
    session.semantic_calls = getattr(session, "semantic_calls", [])
    session.model_normalizations = []

    def repeated_proposal(count):
        session.model_normalizations.append({"kind": "identical_proposal_copies", "count": count})

    refusals = []

    def note_refusal(usage, reason):
        # SV45: keep why a reading was refused, with its call, so the cause can be found.
        refusals.append(reason)
        budget = getattr(host.endpoint, "budget", None)
        if usage.get("attempt") is not None and hasattr(budget, "refused"):
            budget.refused(usage["attempt"], json.dumps(reason, ensure_ascii=False)[:2000])

    def generate(
        messages,
        *,
        proposal=False,
        audit=False,
        backup=False,
        timeout=MAX_CALL_SECONDS,
        lookup=False,
        force_lookup=False,
    ):
        nonlocal calls_used, backup_used
        if calls_used >= 6:
            raise ValueError("Six-call turn limit reached; no extra call made.")
        calls_used += 1
        session.model_calls_this_turn = calls_used
        kwargs = {"lookup": True} if lookup else {}
        if host.intake_only:
            kwargs["intake_only"] = True
        if force_lookup:
            kwargs["force_lookup"] = True
        try:
            return host.endpoint.generate(
                messages,
                proposal=proposal,
                audit=audit,
                backup=backup,
                timeout=timeout,
                **kwargs,
            )
        except TechnicalFailure:
            chained = bool(getattr(host.endpoint, "routes", None))  # K1: already tried all
            if chained or not host.intake_only or backup or backup_used or calls_used >= 6:
                raise
            backup_used = True
            calls_used += 1
            session.model_calls_this_turn = calls_used
            return host.endpoint.generate(
                messages, proposal=proposal, audit=audit, backup=True, timeout=timeout, **kwargs
            )

    geographic_calls_used = 0

    def geographic_model_guard():
        nonlocal geographic_calls_used
        # The tool-loop resolver searches in several short model steps. It has
        # its own per-turn allowance so the merchant turn's six calls stay intact.
        if geographic_calls_used >= GEOGRAPHIC_CALLS_PER_TURN:
            raise LimitReached("conversation_model_call_limit")
        geographic_calls_used += 1
        session.geographic_model_calls_this_turn = geographic_calls_used

    async def audit(request):
        nonlocal backup_used
        messages = [
            {"role": "system", "content": REVIEW_PROMPT},
            {
                "role": "user",
                "content": json.dumps(
                    # The reviewer's own instructions carry the definitions it needs
                    # (2026-11-16); the intake instructions are no longer resent.
                    shared_context(request),
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            },
        ]
        for backup in (False, True):
            if backup and (backup_used or getattr(host.endpoint, "routes", None)):
                break  # K1: a route chain has already tried every route
            if backup:
                backup_used = True
            try:
                message, usage = generate(messages, audit=True, backup=backup)
                session.semantic_calls.append(
                    usage | {"input_fingerprint": request["input_fingerprint"]}
                )
                try:
                    report = AuditReport.model_validate_json(message.get("content", ""))
                    return report.check(request)
                except (ValidationError, ValueError, TypeError) as error:
                    raise TechnicalFailure("Unusable structured semantic review") from error
            except TechnicalFailure:
                session.semantic_calls.append(
                    {
                        "technical_failure": True,
                        "backup": backup,
                        "input_fingerprint": request["input_fingerprint"],
                    }
                )
        raise ReviewUnavailable()

    async def repair(request, report):
        messages = [
            {"role": "system", "content": prompt},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "semantic_request": request,
                        "review_findings": report.model_dump(mode="json"),
                        "instruction": "One repair attempt: verify findings against original sources. Correct clear errors using propose_order_changes; retain actual uncertainty for merchant clarification. Do not mention internal review.",
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            },
        ]
        # K4 (owner, 2026-11-17): a rejected answer gets one correction with the reason.
        for correction in (False, True):
            message, usage = generate(messages, proposal=True)
            session.semantic_calls.append(
                usage | {"phase": "intake_repair_correction" if correction else "intake_repair"}
            )
            tool_calls = message.get("tool_calls") or []
            try:
                if (
                    len(tool_calls) != 1
                    or tool_calls[0].get("function", {}).get("name") != "propose_order_changes"
                ):
                    raise ValueError("Expected exactly one repair proposal")
                return decode_proposal(
                    tool_calls[0]["function"]["arguments"], on_repeated=repeated_proposal
                )
            except (ValueError, ValidationError) as error:
                if correction or not tool_calls:
                    raise
                reason = (
                    [
                        {"field": ".".join(map(str, e["loc"])), "reason": e["type"]}
                        for e in error.errors()
                    ]
                    if isinstance(error, ValidationError)
                    else [{"reason": str(error).split("\n")[0][:350]}]
                )
                session.model_normalizations.append(
                    {"kind": "repair_validation_feedback", "count": 1}
                )
                note_refusal(usage, reason)
                messages = [
                    *messages,
                    {
                        "role": "assistant",
                        "content": message.get("content"),
                        "tool_calls": tool_calls[:1],
                    },
                    {
                        "role": "tool",
                        "tool_call_id": tool_calls[0].get("id", "repair"),
                        "content": json.dumps(
                            {
                                "validation_error": reason,
                                "changes_applied": False,
                                "instruction": "No changes have been saved. One correction remains. Return exactly one propose_order_changes call that fixes the reported problem, citing exact merchant quotes as evidence; omit any action you cannot support.",
                            },
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                    },
                ]

    # SV1 (A2): a host may keep the second-model review on in the collection profile.
    reviewed = getattr(host, "semantic_review", not host.intake_only)
    flow.semantic_reviewer = audit if reviewed else None
    flow.repair = repair
    turn = flow.begin_turn(message_id, text, earlier=earlier)
    before = flow.snapshot()
    # Every invocation gets visible messages plus current state, never hidden future cases.
    visible = [{"id": m["id"], "role": m["role"], "text": m["text"]} for m in session.transcript]
    context = {
        "current_state": conversational_state(before),
        "conversation": visible,
    }
    if earlier:
        context["current_turn_messages"] = [identity for identity, _ in earlier] + [message_id]
    messages = [
        {"role": "system", "content": prompt},
        {
            "role": "user",
            "content": json.dumps(
                shared_context(context), ensure_ascii=False, separators=(",", ":")
            ),
        },
    ]
    applied = False
    session.model_calls_this_turn = 0
    session.geographic_model_guard = geographic_model_guard
    try:
        planning_corrections = 0
        force_lookup_next = False
        initial_lookups = len(getattr(session, "address_lookups", []))
        required_context = None
        for planning_step in range(3):
            force_lookup = force_lookup_next
            force_lookup_next = False
            allow_lookup = (
                host.routing_runtime is not None
                and not host.intake_only
                and planning_step < 2
                and not planning_corrections
            )
            allow_lookup = allow_lookup or force_lookup
            message, usage = generate(
                messages, proposal=True, lookup=allow_lookup, force_lookup=force_lookup
            )
            calls = message.get("tool_calls") or []
            if len(calls) != 1:
                raise ValueError("Expected one tool action at a time; no state change assumed")
            toolcall = calls[0]
            function = toolcall.get("function", {})
            if force_lookup and function.get("name") != "lookup_address":
                raise ValueError("Required geographic lookup was not returned; no proposal applied")
            if function.get("name") == "propose_order_changes":
                failure = None
                preview = None
                try:
                    proposal = decode_proposal(function["arguments"], on_repeated=repeated_proposal)
                    preview = session.preview(proposal)
                    if preview["rejected"]:
                        failure = preview["rejected"]
                except (ValueError, ValidationError, KeyError, TypeError) as error:
                    if planning_corrections or planning_step >= 2:
                        raise
                    failure = (
                        [
                            {"field": ".".join(map(str, e["loc"])), "reason": e["type"]}
                            for e in error.errors()
                        ]
                        if isinstance(error, ValidationError)
                        else [{"reason": str(error).split("\n")[0][:350]}]
                    )
                context_key = locating_fingerprint(preview["state"]) if preview else None
                searches = getattr(session, "address_lookups", [])
                needs_search = (
                    host.routing_runtime is not None
                    and not host.intake_only
                    and preview
                    and proposal.intent != "cancel"
                    and (
                        before["address_quality"] == "needs_detail"
                        or preview["state"]["address_quality"] == "needs_detail"
                    )
                    and not preview["state"].get("selected_place")
                    and context_key
                    and len(searches) == initial_lookups
                    and not any(
                        entry.get("address_context_fingerprint") == context_key
                        for entry in searches
                    )
                )
                if needs_search:
                    if planning_step != 0:
                        raise ValueError(
                            "Geographic lookup required but planning limit cannot fit lookup and final proposal; no extra call made"
                        )
                    required_context = context_key
                    force_lookup_next = True
                    if failure:
                        planning_corrections += 1
                        note_refusal(usage, failure)
                    session.model_normalizations.append(
                        {"kind": "geographic_lookup_handoff", "count": 1}
                    )
                    messages.extend(
                        [
                            {
                                "role": "assistant",
                                "content": message.get("content"),
                                "tool_calls": calls,
                            },
                            {
                                "role": "tool",
                                "tool_call_id": toolcall["id"],
                                "content": json.dumps(
                                    {
                                        "changes_applied": False,
                                        "geographic_lookup_required": True,
                                        "validation_error": failure or [],
                                        "instruction": "Before asking for more locating detail, investigate the available address/place clues. The next action must be lookup_address. Form a necessary place-only query from original merchant sources and context, preserving uncertainty. No identity, phone, price or weight. After the lookup, return the final source-evidenced proposal with independent valid facts and any corrections. Search results are candidates, not destination selection or completion.",
                                    },
                                    ensure_ascii=False,
                                ),
                            },
                        ]
                    )
                    continue
                if failure and not planning_corrections and planning_step < 2:
                    planning_corrections += 1
                    session.model_normalizations.append(
                        {"kind": "local_proposal_validation_feedback", "count": 1}
                    )
                    note_refusal(usage, failure)
                    messages.append(
                        {
                            "role": "assistant",
                            "content": message.get("content"),
                            "tool_calls": calls,
                        }
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": toolcall["id"],
                            "content": json.dumps(
                                {
                                    "validation_error": failure,
                                    "changes_applied": False,
                                    "instruction": "No changes have been saved. One local correction remains within the same turn budget. Read the original sources and fix the proposal. Preserve exact numeric tokens, including trailing zeros; do not invent evidence or waive guards. If order_price evidence is an entire message containing unrelated numbers, cite the shortest exact price phrase from the original merchant message, including its currency when supplied; do not cite the full order. A yes to a prior price question refers to that question: reuse the original exact price phrase with its original message ID, not yes as the price. Keep all genuinely conflicting cited prices and currencies unresolved. Missing/code-invalid fields do not need duplicate issue entries with empty evidence.",
                                },
                                ensure_ascii=False,
                                separators=(",", ":"),
                            ),
                        }
                    )
                    continue
                break
            if function.get("name") != "lookup_address" or not allow_lookup:
                raise ValueError("Unavailable or out-of-budget conversation tool")
            lookup = AddressLookup.model_validate_json(function["arguments"])
            limit = getattr(
                getattr(host.routing_runtime, "geography_settings", None), "limits", None
            )
            request = lookup.request(session, result_limit=min(getattr(limit, "findings", 5), 5))
            sources, diagnostics = {}, []
            report = asyncio.run(
                host.routing_runtime.lookup_evidence(
                    request, diagnostics=diagnostics.append, attribution=sources.update
                )
            )
            if turn != flow.turn or not report.matches_request(request):
                raise ValueError("Geographic evidence does not match the current tool request")
            presentation = "places-" + message_id + "-" + str(planning_step + 1)
            if report.findings:
                session.present_places(report.findings, presentation_reference=presentation)
                text_parts = ["Google Maps place information:"]
                for place in report.findings:
                    text_parts += [place.label, str(place.map_link or "")]
                session.transcript.append(
                    {"id": presentation, "role": "agent", "text": "\n".join(text_parts)}
                )
            entry = {
                "required_handoff": force_lookup,
                "address_context_fingerprint": required_context or locating_fingerprint(before),
                "request": request.model_dump(mode="json"),
                "result": report.model_dump(mode="json"),
                "presentation_reference": presentation if report.findings else None,
                "diagnostics": diagnostics[-1] if diagnostics else None,
                "sources": sources.get("sources", []),
                "usage": usage,
            }
            session.address_lookups = [*getattr(session, "address_lookups", []), entry]
            messages.append(
                {"role": "assistant", "content": message.get("content"), "tool_calls": calls}
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": toolcall["id"],
                    "content": json.dumps(
                        {
                            "result": entry["result"],
                            "presentation_reference": entry["presentation_reference"],
                            "instruction": "Evidence was displayed as candidate information. It is not an accepted merchant destination. A selection must refer to a presentation visible BEFORE the current merchant message.",
                        },
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                }
            )
        else:
            raise ValueError("Conversation planning limit reached before an order proposal")
        session.submission_language = proposal.response_language
        lookups = len(getattr(session, "address_lookups", [])) - initial_lookups
        audits_before = len(flow.semantic_audits)
        if (
            proposal.review_decision == "approve"
            and getattr(session, "newer_message", lambda: False)()
        ):
            # B6: nothing has been applied or saved; the host reads the messages together.
            raise NewerMessage()
        result = asyncio.run(flow.apply(proposal, turn=turn))
        applied = True
        if flow.submission_started or flow.confirmed_saved:
            return host.view(session)
        for entry in getattr(session, "address_lookups", [])[initial_lookups:]:
            entry["address_context_fingerprint"] = locating_fingerprint(result["state"])
        review = flow.review()
        summary_added = False
        if review and review.summary:
            summary_id = "summary-" + str(review.summary.message_reference)
            if not any(item["id"] == summary_id for item in session.transcript):
                session.transcript.append(
                    {
                        "id": summary_id,
                        "role": "agent",
                        "text": (
                            "فحوص شركة محاكاة · راجع هذا الطلب:\n"
                            if proposal.response_language == "ar"
                            else "SIMULATED COMPANY CHECKS · Review this order:\n"
                        )
                        + review.summary.text,
                    }
                )
                summary_added = True
        session.trace[-1]["proposal_usage"] = usage
        if refusals:
            session.trace[-1]["refused_readings"] = refusals
        if summary_added and flow.snapshot()["review"]["status"] == "awaiting_approval":
            # The exact summary is already displayed and its own closing line asks for
            # confirmation (SV35: no second "please confirm" message). Its next step belongs
            # to the workflow, not another model call that can narrate private routing/check
            # metadata (CR15). Only an address warning is added.
            if not host.intake_only and session.address_quality == "no_more_detail":
                address_notice = (
                    "العنوان ما زال غير مكتمل ويحتاج إلى مراجعة."
                    if proposal.response_language == "ar"
                    else "The address is still incomplete and needs review."
                )
                session.transcript.append(
                    {"id": "a" + message_id[1:], "role": "agent", "text": address_notice}
                )
            return host.view(session)
        if getattr(session, "skip_reply", lambda: False)():
            # B5: the merchant wrote again; the next turn's reply covers this one too.
            session.trace[-1]["reply_skipped"] = True
            return host.view(session)
        if plain_turn(proposal, result, flow, audits_before, planning_corrections, lookups):
            # SV44 (step 3, option A): the reading already wrote the reply, and the code
            # saved exactly what that reading proposed, so the draft still fits the result.
            session.transcript.append(
                {"id": "a" + message_id[1:], "role": "agent", "text": proposal.draft_reply.strip()}
            )
            session.trace[-1]["reply_from_draft"] = True
            if session.address_quality == "needs_detail":
                session.address_challenged = True
            return host.view(session)
        # The reply needs the full visible conversation and actual settled result,
        # not duplicate planning exchanges and derived company-check request payloads.
        # No merchant/source message is removed; the same byte ceiling still applies.
        reply_result = {k: v for k, v in result.items() if k not in ("state", "repair")} | {
            "state": conversational_state(result["state"])
        }
        messages = [
            {"role": "system", "content": prompt},
            {
                "role": "user",
                "content": json.dumps(
                    {"conversation": session.transcript},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            },
            {"role": "assistant", "content": message.get("content"), "tool_calls": calls},
            {
                "role": "tool",
                "tool_call_id": toolcall["id"],
                "content": json.dumps(
                    shared_context(reply_result), ensure_ascii=False, separators=(",", ":")
                ),
            },
        ]
        message, reply_usage = generate(messages, proposal=False)
        reply = message.get("content")
        if message.get("tool_calls"):
            reply = None
        if not isinstance(reply, str) or not reply.strip():
            raise ValueError(
                "No usable natural reply returned; see the applied state and tool log."
            )
        session.transcript.append({"id": "a" + message_id[1:], "role": "agent", "text": reply})
        session.trace[-1]["reply_usage"] = reply_usage
        if session.address_quality == "needs_detail":
            # This records a returned question opportunity, not proof of semantic quality.
            session.address_challenged = True
    except Exception as error:
        if not flow.submission_started and not isinstance(
            error, (ValueError, ValidationError, KeyError, TypeError)
        ):
            raise
        if not applied and not flow.submission_started:
            flow.fail_turn()
        if flow.submission_started or flow.confirmed_saved:
            safe = "Synthetic submission/reporting interrupted. Review the available outcome evidence; verification may be needed. No resend was attempted."
        elif isinstance(error, ValidationError):
            known = set(Proposal.model_fields) | {
                "message_id",
                "excerpt",
                "field",
                "value",
                "kind",
                "evidence",
            }
            codes = [
                ".".join(
                    str(part) if isinstance(part, int) or part in known else "unknown_field"
                    for part in item["loc"]
                )
                + ":"
                + item["type"]
                for item in error.errors()
            ]
            safe = "Invalid model action: " + ", ".join(codes)[:350]
        else:
            safe = str(error).split("\n")[0][:400]
        session.last_error = safe
        session.transcript.append({"id": "error-" + message_id, "role": "system", "text": safe})
    finally:
        session.geographic_model_guard = None
    return host.view(session)
