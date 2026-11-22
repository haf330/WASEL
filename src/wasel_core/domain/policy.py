"""Deployment-supplied shared settings; no per-merchant rule engine."""

from typing import Literal, Self

from pydantic import Field, StrictBool, model_validator

from wasel_core.domain.accounts import AccountOrderDefaults
from wasel_core.domain.geographic_resolution import CompanyGeoSnapshot
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.domain.records import Record, Text


class StatusMapping(Record):
    original_status: Text
    interpretation: Text


class BranchRecipient(Record):
    """Deployment-chosen pickup recipient (branch manager or customer service)."""

    branch_id: Text
    recipient: MessageRecipient


class BranchCoordinationLimits(Record):
    """Per-branch hours before a late or no-action case opens (owner M8, 2026-11-02).

    72 hours is the owner's starting value, not a confirmed company rule (T009).
    """

    branch_id: Text
    late_limit_hours: int = Field(default=72, strict=True, gt=0)
    no_action_limit_hours: int = Field(default=72, strict=True, gt=0)


class CoordinationTimings(Record):
    """Silence and wake timings (M12, M27). Guesses to tune, not company rules."""

    reminder_hours: int = Field(default=2, strict=True, gt=0)
    silence_hours: int = Field(default=24, strict=True, gt=0)
    manager_flag_hours: int = Field(default=24, strict=True, gt=0)
    timeline_check_hours: int = Field(default=24, strict=True, gt=0)
    retry_minutes: int = Field(default=15, strict=True, gt=0)
    # M142 (owner, 2026-11-19): timed messages wait for working hours (Beirut), and a promised
    # step is checked soon after the latest time people gave. Starting values, not company rules.
    working_day_start_hour: int = Field(default=8, strict=True, ge=0, le=23)
    working_day_end_hour: int = Field(default=21, strict=True, ge=1, le=24)
    check_after_minutes: int = Field(default=30, strict=True, gt=0, le=240)
    end_of_day_check_minutes: int = Field(default=30, strict=True, gt=0, le=240)

    @model_validator(mode="after")
    def _working_day(self) -> Self:
        if self.working_day_end_hour <= self.working_day_start_hour:
            raise ValueError("the working day must end after it starts")
        if (self.working_day_end_hour - self.working_day_start_hour) * 60 <= (
            self.end_of_day_check_minutes
        ):
            raise ValueError("the end-of-day check must fall inside the working day")
        return self


class CompanyPolicy(Record):
    company_reference: Text
    source_reference: Text
    simulated: StrictBool
    defaults: AccountOrderDefaults
    geography: CompanyGeoSnapshot | None = None
    operations_recipients: tuple[MessageRecipient, ...] = ()
    status_mappings: tuple[StatusMapping, ...] = ()
    pickup_recipients: tuple[BranchRecipient, ...] = ()
    pickup_fallback_recipient: MessageRecipient | None = None
    coordination_limits: tuple[BranchCoordinationLimits, ...] = ()
    branch_managers: tuple[BranchRecipient, ...] = ()
    branch_staff: tuple[BranchRecipient, ...] = ()
    coordination_timings: CoordinationTimings = CoordinationTimings()
    # M156 (owner, 2026-11-22): the coordination agent's memory. "notes" is the design in use;
    # "points" keeps checked case points and question limits. Off until it scores better (AM8).
    coordination_memory: Literal["notes", "points"] = "notes"

    @model_validator(mode="after")
    def check_pickup_recipients(self) -> Self:
        branches = [item.branch_id for item in self.pickup_recipients]
        if len(branches) != len(set(branches)):
            raise ValueError("duplicate pickup branch recipients")
        limits = [item.branch_id for item in self.coordination_limits]
        if len(limits) != len(set(limits)):
            raise ValueError("duplicate branch coordination limits")
        managers = [item.branch_id for item in self.branch_managers]
        if len(managers) != len(set(managers)):
            raise ValueError("duplicate branch managers")
        staff = [item.branch_id for item in self.branch_staff]
        if len(staff) != len(set(staff)):
            raise ValueError("duplicate branch staff contacts")
        return self

    def coordination_limits_for(self, branch_id: str) -> BranchCoordinationLimits:
        """The branch's configured limits, or the 72-hour defaults."""
        for item in self.coordination_limits:
            if item.branch_id == branch_id:
                return item
        return BranchCoordinationLimits(branch_id=branch_id)

    def pickup_recipient_for(self, branch_id: str) -> MessageRecipient | None:
        """Branch mapping first, then the fallback; None means hold, never guess."""
        for item in self.pickup_recipients:
            if item.branch_id == branch_id:
                return item.recipient
        return self.pickup_fallback_recipient

    def branch_manager_for(self, branch_id: str | None) -> MessageRecipient | None:
        """No fallback: without a manager the case is flagged and nothing is sent (M25)."""
        for item in self.branch_managers:
            if item.branch_id == branch_id:
                return item.recipient
        return None

    def branch_staff_for(self, branch_id: str | None) -> MessageRecipient | None:
        """Staff mapping only; holder routing owns the manager fallback (M86)."""
        for item in self.branch_staff:
            if item.branch_id == branch_id:
                return item.recipient
        return None
