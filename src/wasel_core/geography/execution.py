"""Per-invocation limits/diagnostics and a shared, conservative usage allowance."""

import hashlib
import json
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Annotated
from uuid import uuid4

from pydantic import Field

from wasel_core.domain.geo import GeoResolution
from wasel_core.domain.records import Record

PositiveInt = Annotated[int, Field(strict=True, gt=0)]
NonnegativeInt = Annotated[int, Field(strict=True, ge=0)]
Seconds = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class GeographicLimits(Record):
    total_seconds: Seconds = 60
    model_seconds: Seconds = 30
    evidence_seconds: Seconds = 10
    model_attempts: PositiveInt = 6
    output_corrections: NonnegativeInt = 1
    model_retries: NonnegativeInt = 1
    evidence_lookups: PositiveInt = 4
    findings: PositiveInt = 5
    evidence_retries: NonnegativeInt = 1
    evidence_http_requests: PositiveInt = 4


class DependencyFailure(Exception):
    """A safe, classified expected failure, never a raw remote exception/message."""

    def __init__(self, code: str, *, temporary: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.temporary = temporary


class LimitReached(DependencyFailure):
    pass


@dataclass
class UsageAllowance:
    """Charge reported costs and hold upper bounds for pending or unknown calls."""

    limit_usd: Decimal = Decimal("10")
    reserved_usd: Decimal = Decimal("0")
    _pending: dict[str, Decimal] = field(default_factory=dict, init=False, repr=False)

    def reserve(self, upper_bound: Decimal) -> str:
        if not upper_bound.is_finite() or upper_bound < 0:
            raise ValueError("usage upper bound must be finite and nonnegative")
        if self.reserved_usd + upper_bound > self.limit_usd:
            raise LimitReached("usage_budget_exhausted")
        reservation = uuid4().hex
        self._pending[reservation] = upper_bound
        self.reserved_usd += upper_bound
        return reservation

    def settle(self, reservation: str, actual: Decimal) -> None:
        if not actual.is_finite() or actual < 0:
            raise ValueError("usage cost must be finite and nonnegative")
        upper_bound = self._pending.pop(reservation, None)
        if upper_bound is not None:
            self.reserved_usd += actual - upper_bound


@dataclass
class EvaluationContext:
    limits: GeographicLimits
    allowance: UsageAllowance | None = None
    started: float = field(default_factory=time.monotonic)
    reference: str = field(default_factory=lambda: str(uuid4()))
    model_attempts: int = 0
    model_retries: int = 0
    checkpoint: GeoResolution | None = None
    corrections: int = 0
    evidence_lookups: int = 0
    evidence_attempts: int = 0
    evidence_http_requests: int = 0
    events: list[dict] = field(default_factory=list)
    # Ephemeral display metadata, deliberately excluded from routine diagnostics.
    source_attributions: dict[str, dict] = field(default_factory=dict)

    def remaining(self, cap: float | None = None) -> float:
        remaining = self.limits.total_seconds - (time.monotonic() - self.started)
        if remaining <= 0:
            raise LimitReached("evaluation_timeout")
        return min(remaining, cap) if cap is not None else remaining

    def start_model(self) -> None:
        self.remaining()
        if self.model_attempts >= self.limits.model_attempts:
            raise LimitReached("model_call_limit")
        self.model_attempts += 1

    def start_lookup(self) -> None:
        self.remaining()
        if self.evidence_lookups >= self.limits.evidence_lookups:
            raise LimitReached("evidence_call_limit")
        self.evidence_lookups += 1

    def record(self, kind: str, **metadata) -> None:
        self.events.append({"kind": kind, **metadata})


# Carries this invocation's budget through the unchanged evidence-port signature.
# Context variables isolate concurrent asyncio evaluations; reset by the resolver.
active_evaluation: ContextVar[EvaluationContext | None] = ContextVar(
    "wasel_geographic_evaluation", default=None
)


def configuration_fingerprint(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
