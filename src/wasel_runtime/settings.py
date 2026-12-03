"""Strict TOML startup configuration; immutable snapshots, no live reload or secret fields."""

import ipaddress
import tomllib
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, StrictBool, model_validator

from wasel_core.conversation.topics import BurstTimings, RetryTimings, TakeoverTimings
from wasel_core.domain.accounts import AccountOrderDefaults
from wasel_core.domain.geographic_resolution import CompanyGeoSnapshot
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.domain.policy import (
    BranchCoordinationLimits,
    BranchRecipient,
    CompanyPolicy,
    CoordinationTimings,
    StatusMapping,
)
from wasel_core.domain.records import Record, Text

Positive = Annotated[int, Field(strict=True, gt=0)]
LocalNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def parse_local_cidrs(cidrs: tuple[str, ...] | list[str]) -> tuple[LocalNetwork, ...]:
    """Validate optional private/loopback/link-local CIDRs for `/operations` bridge access."""
    networks: list[LocalNetwork] = []
    for raw in cidrs:
        network = ipaddress.ip_network(raw, strict=False)
        if (
            network.prefixlen == 0
            or network.is_global
            or not (network.is_private or network.is_loopback or network.is_link_local)
        ):
            raise ValueError(f"operations_client_cidrs requires private or loopback CIDR: {raw}")
        networks.append(network)
    return tuple(networks)


class RetentionSettings(Record):
    cases_days: Positive | None = None
    messages_days: Positive | None = None
    audit_days: Positive | None = None
    journals_days: Positive | None = None


class CompanyConnectionSettings(Record):
    """SV53 (decisions CC4–CC7): coordination reads the company through WASEL's proposed
    contract. The credential is read from the environment variable named here, never from
    the file. Alerts go to the existing `operations_recipients`."""

    base_url: Text
    token_variable: Text = "WASEL_COMPANY_TOKEN"
    events_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 60
    catch_up_hours: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 24
    alert_after_minutes: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 5


class FrinzoSettings(Record):
    """FZ1–FZ8 (owner, 2026-11-18): messages go through Frinzo in WASEL's proposed format
    (M1/M2/W1) until Frinzo's real format is known. Secrets are read from the environment
    variables named here, never from the file."""

    base_url: Text
    business_number_id: Text
    token_variable: Text = "WASEL_FRINZO_TOKEN"
    webhook_secret_variable: Text = "WASEL_FRINZO_WEBHOOK_SECRET"
    signature_header: Text = "X-Frinzo-Signature"
    timeout_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 15
    answer_hours: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 24  # CC8 / FZ5
    apology_minutes: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 60  # FZ5


class SignInSettings(Record):
    """GA1-GA4 (owner, 2026-11-25): sign-in for the hosted service. The grader account's
    password is published for course graders, so only its hash is kept here; staff accounts and
    the session secret come from the environment (`wasel_runtime.access`)."""

    # The names the service answers on; other Host headers are refused. `WASEL_PUBLIC_HOSTS`
    # (comma-separated) adds to them, so a deployment need not edit the generated settings.
    public_hosts: tuple[Text, ...] = ()
    grader_name: Text = "grader"
    grader_password_hash: Text
    session_hours: Annotated[int, Field(strict=True, ge=1, le=24 * 30)] = 24 * 7


class ServiceSettings(Record):
    """SV1: the single service (owner decisions A2, B1, C1 in the workspace build plan)."""

    # Model-usage records, apart from business records. Default: `usage/` beside the database.
    usage_directory: Path | None = None
    semantic_review: StrictBool = True
    lookup_wait_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 60
    worker_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 1
    max_turn_workers: Annotated[int, Field(strict=True, ge=1, le=64)] = 8
    max_coordination_workers: Annotated[int, Field(strict=True, ge=1, le=32)] = 4
    # SV2 / S2: the web entry listens on `host` (default localhost) and this port.
    host: Literal["127.0.0.1", "::1", "0.0.0.0"] = "127.0.0.1"
    port: Annotated[int, Field(strict=True, ge=0, le=65535)] = 8780
    log_level: Literal["critical", "error", "warning", "info", "debug"] = "info"
    # Optional private/bridge CIDRs allowed to reach `/operations` alongside loopback clients
    # (Host header still requires localhost/127.0.0.1).
    operations_client_cidrs: tuple[Text, ...] = ()
    # SV3: the pickup model's own settings file; without it pickup is not offered.
    pickup_model_settings: Path | None = None
    # SV4: the coordination agent. Its model settings file, the company account it reads
    # with, and the merchants whose orders it watches. Without the first, it is not started.
    coordination_model_settings: Path | None = None
    coordination_design: Literal["investigator", "case-agent"] = "investigator"
    coordination_actor: Text | None = None
    coordination_merchants: tuple[Text, ...] = ()
    coordination_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 60
    # SV8 (J1): the real geographic resolver's routing settings file (for example
    # `routing-intake.toml`). Without it the worker treats geography as unresolved.
    geography_settings: Path | None = None
    # K2 (owner, 2026-11-17): Claude Haiku 5.5 as the order model's last route. On by default
    # since 2026-11-24 (owner: OpenAI, then Azure, then Claude Haiku everywhere).
    order_model_last_resort: StrictBool = True
    bursts: BurstTimings = BurstTimings()
    takeover: TakeoverTimings = TakeoverTimings()  # SN2: staff on the same number
    retries: RetryTimings = RetryTimings()  # K3: automatic retries of failed turns
    # SV53: without it, coordination reads the simulator as before.
    company_connection: CompanyConnectionSettings | None = None
    # FZ1: without it, messages are saved by the local channel as before.
    frinzo: FrinzoSettings | None = None
    # Tracing (owner, 2026-11-20): every step recorded in `usage/spans.sqlite3`. Model inputs
    # and outputs are kept only with `tracing_content` (invented data; real-data policy open).
    tracing: StrictBool = True
    tracing_content: StrictBool = True
    # 2h: also send spans to Langfuse (EU cloud) when LANGFUSE_PUBLIC_KEY and
    # LANGFUSE_SECRET_KEY are set; without the keys nothing is sent. Off unless the settings
    # turn it on (owner, 2026-11-29: only chosen runs, to stay on the free plan); the hosted
    # settings in `deploy/` turn it on.
    tracing_langfuse: StrictBool = False
    # Monitoring (owner, 2026-11-22, plan M1/M4): send counts and timings to Grafana Cloud when
    # GRAFANA_OTLP_ENDPOINT, GRAFANA_INSTANCE_ID and GRAFANA_OTLP_TOKEN are set; without them
    # nothing is sent. Alerts stay off until `monitoring_alerts` marks the service as really
    # hosted (a laptop going to sleep would otherwise read as "the service stopped").
    monitoring_grafana: StrictBool = True
    monitoring_alerts: StrictBool = False
    # Owner, 2026-12-03: case alerts (needs you waiting, checks overdue, stuck cases, broken
    # rules, quality drift, cost, case mix, going back) read the open and closed cases. Off on
    # the hosted grader playground, whose cases are all practice: graders leave cases waiting,
    # which would email the owner again and again. Service alerts are unaffected.
    monitoring_case_alerts: StrictBool = True
    # Release plan R4 (owner, 2026-11-22): on for the hosted service. A version with no release
    # record then starts with the coordination agent off until it is released on the page.
    release_gate: StrictBool = False
    # GA4: sign-in, for the hosted service only; without it the pages stay this-machine-only.
    sign_in: SignInSettings | None = None
    # GA5-GA7: the hosted playground's pretend company (`python -m wasel_runtime.playground
    # write`): branches, routes and drivers for stories, and other shops' orders run in the
    # background at about this many a day (0: none).
    playground_company: Path | None = None
    background_orders_per_day: Annotated[int, Field(strict=True, ge=0, le=5000)] = 0

    @model_validator(mode="after")
    def check_operations_cidrs(self) -> Self:
        parse_local_cidrs(self.operations_client_cidrs)
        return self


class RuntimeSettings(Record):
    mode: Literal["simulator", "real"]
    company_reference: Text
    application_database: Path
    simulator_database: Path
    accounts_file: Path
    scenarios_file: Path
    geography_file: Path
    defaults: AccountOrderDefaults
    host: Literal["127.0.0.1", "::1"] = "127.0.0.1"
    port: Annotated[int, Field(strict=True, ge=0, le=65535)] = 8765
    timeout_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 5.0
    read_retry_limit: Annotated[int, Field(strict=True, ge=0, le=10)] = 0
    real_data_enabled: StrictBool = False
    retention: RetentionSettings = RetentionSettings()
    operations_recipients: tuple[MessageRecipient, ...] = ()
    status_mappings: tuple[StatusMapping, ...] = ()
    pickup_recipients: tuple[BranchRecipient, ...] = ()
    pickup_fallback_recipient: MessageRecipient | None = None
    coordination_limits: tuple[BranchCoordinationLimits, ...] = ()
    branch_managers: tuple[BranchRecipient, ...] = ()
    branch_staff: tuple[BranchRecipient, ...] = ()
    coordination_timings: CoordinationTimings = CoordinationTimings()
    # M156: the coordination agent's memory design; "points" is off until it scores better.
    coordination_memory: Literal["notes", "points"] = "notes"
    service: ServiceSettings = ServiceSettings()

    @model_validator(mode="after")
    def check_safety(self) -> Self:
        if self.real_data_enabled:
            raise ValueError(
                "real customer-data saving is unavailable in Stage 0; T001/retention open"
            )
        if self.application_database.resolve() == self.simulator_database.resolve():
            raise ValueError("application and simulator databases must be separate")
        statuses = [item.original_status for item in self.status_mappings]
        if len(statuses) != len(set(statuses)):
            raise ValueError("duplicate original status mappings")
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

    @property
    def usage_directory(self) -> Path:
        """The folder for the order model's usage records and the turn timings."""
        return self.service.usage_directory or (self.application_database.parent / "usage")

    @property
    def order_reservations(self) -> Path:
        return self.usage_directory / "reservations.sqlite3"

    @property
    def order_calls(self) -> Path:
        return self.usage_directory / "calls.sqlite3"

    @property
    def turn_timings(self) -> Path:
        return self.usage_directory / "turns.sqlite3"

    @property
    def span_store(self) -> Path:
        return self.usage_directory / "spans.sqlite3"

    def agent_model_files(self) -> tuple[tuple[str, Path], ...]:
        """`(role, model settings file)` for the pickup and coordination agents."""
        return tuple(
            (role, path)
            for role, path in (
                ("pickup", self.service.pickup_model_settings),
                ("coordination", self.service.coordination_model_settings),
            )
            if path is not None
        )

    def model_settings_files(self) -> tuple[tuple[str, Path], ...]:
        """`(role, model settings file)` for each configured model with its own usage ledger."""
        files = list(self.agent_model_files())
        if self.service.geography_settings is not None:
            from wasel_runtime.intake_geography import IntakeGeographySettings

            intake = IntakeGeographySettings.load(self.service.geography_settings)
            files.append(("geography", intake.geography_settings))
        return tuple(files)

    def require_simulator(self) -> None:
        if self.mode != "simulator":
            raise ValueError("no verified real-company adapter exists; no simulator fallback")


class FilePolicy:
    def __init__(self, settings: RuntimeSettings) -> None:
        geography = CompanyGeoSnapshot.model_validate_json(
            settings.geography_file.read_text(encoding="utf-8")
        )
        self._policy = CompanyPolicy(
            company_reference=settings.company_reference,
            source_reference=str(settings.geography_file),
            simulated=settings.mode == "simulator",
            defaults=settings.defaults,
            geography=geography,
            operations_recipients=settings.operations_recipients,
            status_mappings=settings.status_mappings,
            pickup_recipients=settings.pickup_recipients,
            pickup_fallback_recipient=settings.pickup_fallback_recipient,
            coordination_limits=settings.coordination_limits,
            branch_managers=settings.branch_managers,
            branch_staff=settings.branch_staff,
            coordination_timings=settings.coordination_timings,
            coordination_memory=settings.coordination_memory,
        )

    def get_policy(self) -> CompanyPolicy:
        return self._policy


def load_settings(path: Path) -> RuntimeSettings:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    # Resolve once against the settings file, never against a later process working directory.
    for field in (
        "application_database",
        "simulator_database",
        "accounts_file",
        "scenarios_file",
        "geography_file",
    ):
        if field in data:
            data[field] = (path.resolve().parent / data[field]).resolve()
    service = data.get("service")
    if isinstance(service, dict):
        for field in (
            "usage_directory",
            "pickup_model_settings",
            "coordination_model_settings",
            "geography_settings",
            "playground_company",
        ):
            if field in service:
                service[field] = (path.resolve().parent / service[field]).resolve()
    settings = RuntimeSettings.model_validate(data)
    FilePolicy(settings)
    from wasel_runtime.simulator.fixtures import load_catalogs

    load_catalogs(settings)
    return settings
