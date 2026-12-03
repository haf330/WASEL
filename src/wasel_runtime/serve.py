"""`python -m wasel_runtime --settings FILE serve`: start the single service (SV1).

Simulator mode only. The order chat calls the real model through OpenRouter, so the key
must be in the environment or the credentials file; every call is recorded in the usage
directory (no spending limit, owner decision CR12).

By default the command serves the web entry (SV2) on `service.host` (default localhost) and
`service.port`. It needs `WASEL_CHANNEL_SECRET` (16 characters or more); outgoing messages
are saved by the local channel and read back at `/channel/sent`. `--test-chat` also serves
the simulator test chat at `/test-chat` (SV6), starting as `--sender`. `--whatsapp` also
runs the WhatsApp test bridge (SV60, simulator only; see `wasel_runtime.whatsapp`).
`--console` instead talks to the service from this terminal as one sender, with no web
entry. `--auto-init` creates missing application/simulator databases before starting;
configured usage ledgers are initialized when missing.
"""

import json
import logging
import os
import sys
from uuid import uuid4

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.conversation.front_door import Incoming
from wasel_core.conversation.topics import TopicKind
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.memory.database import SQLiteDatabase
from wasel_core.memory.errors import InvalidMemory
from wasel_runtime.backup import acquire_serve_lock
from wasel_runtime.geography.settings import load_credentials_file, load_geo_settings
from wasel_runtime.geography.usage import UsageLedger
from wasel_runtime.intake_turn import LAST_RESORT, ROUTES, Endpoint, IntakeUsage
from wasel_runtime.service import Service
from wasel_runtime.simulator.state import SimulatorState

log = logging.getLogger("wasel.serve")

HELP = (
    "Type a message and press Enter. /order, /pickup and /change = choose from the menu, "
    "/tap ID = press a button, /now = handle waiting messages and background work now, "
    "/health, /quit."
)


class ConsoleMessaging(RecordingMessagingAdapter):
    """Shows what WASEL sends; nothing leaves this machine."""

    def __init__(self, out):
        super().__init__()
        self.out = out

    async def send_text(self, request):
        result = await super().send_text(request)
        print("\nWASEL: " + request.text, file=self.out, flush=True)
        for choice in request.choices:
            print(f"   [{choice.title}]  /tap {choice.choice_id}", file=self.out, flush=True)
        return result


def _configure_logging(level_name: str) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logger = logging.getLogger("wasel")
    logger.setLevel(level)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logger.addHandler(handler)


def ensure_service_storage(
    settings, *, initialize_databases: bool = False, initialize_ledgers: bool = True
) -> None:
    """Create missing databases (when requested) and missing usage ledgers without overwriting."""
    if initialize_databases:
        if not settings.application_database.exists():
            SQLiteDatabase.initialize(settings.application_database, dataset="synthetic")
            log.info("Initialized application database at %s", settings.application_database)
        if not settings.simulator_database.exists():
            SimulatorState.initialize(settings.simulator_database)
            log.info("Initialized simulator database at %s", settings.simulator_database)
    if settings.application_database.exists():
        try:
            SQLiteDatabase(settings.application_database, dataset="synthetic")
        except InvalidMemory as error:
            log.error(
                "Application database %s failed schema check "
                "(back up with db-backup, then run db-upgrade): %s",
                settings.application_database,
                error,
            )
            raise
    if not initialize_ledgers:
        return
    UsageLedger.open_or_initialize(settings.order_reservations, None)
    for role, path in settings.model_settings_files():
        geo = load_geo_settings(path)
        # The geography resolver checks its own pricing when it is built.
        if role != "geography" and (
            geo.pricing_checked_at is None or not geo.provider_terms_checked
        ):
            raise ValueError(f"{role} model pricing and provider terms must be verified")
        UsageLedger.open_or_initialize(geo.usage_ledger, geo.total_usage_usd)


LANGFUSE_NAMES = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST")
GRAFANA_NAMES = ("GRAFANA_OTLP_ENDPOINT", "GRAFANA_INSTANCE_ID", "GRAFANA_OTLP_TOKEN")


def _load_names(credentials_file, names) -> None:
    """Fill only these names from the ignored credentials file; never execute it."""
    for line in credentials_file.read_text(encoding="utf-8").splitlines():
        name, separator, value = line.strip().partition("=")
        if separator and name.strip() in names and value.strip():
            os.environ.setdefault(name.strip(), value.strip().strip("\"'"))


def live_endpoint(settings, credentials_file=None):
    """The order model with its usage records in their own files (decision B1)."""
    if credentials_file is not None and credentials_file.is_file():
        load_credentials_file(credentials_file)
        _load_names(credentials_file, LANGFUSE_NAMES)  # tracing 2h: optional Langfuse keys
        _load_names(credentials_file, GRAFANA_NAMES)  # monitoring: optional Grafana keys
    key = os.environ.get("OPENROUTER_API_KEY", "")
    if not key and settings.service.sign_in is None:
        raise ValueError("missing_credentials: OPENROUTER_API_KEY required")
    ledger = UsageLedger.open_or_initialize(settings.order_reservations, None)
    endpoint = Endpoint(
        key,
        IntakeUsage(settings.order_calls, ledger),
        True,
        routes=ROUTES,  # K1: OpenAI, then Azure and its EU and US regions
        zero_retention_only=False,  # owner direction 2026-11-17
        last_resort=LAST_RESORT if settings.service.order_model_last_resort else None,
    )
    endpoint.readiness_route = endpoint.verify_any()  # first usable configured route
    return endpoint


def frinzo_channel(settings, database, credentials_file=None):
    """FZ1: the Frinzo channel; its token and webhook secret come from the environment,
    filled from the ignored credentials file when given."""
    from wasel_runtime.frinzo.channel import FrinzoChannel

    options = settings.service.frinzo
    names = (options.token_variable, options.webhook_secret_variable)
    if credentials_file is not None and credentials_file.is_file():
        for line in credentials_file.read_text(encoding="utf-8").splitlines():
            name, separator, value = line.strip().partition("=")
            if separator and name.strip() in names:
                os.environ.setdefault(name.strip(), value.strip().strip("\"'"))
    return FrinzoChannel(
        database,
        options,
        token=os.environ.get(options.token_variable, ""),
        secret=os.environ.get(options.webhook_secret_variable, ""),
    )


def pickup_factory(settings):
    """Pickup conversations on the live pickup model, when its settings file is named."""
    path = settings.service.pickup_model_settings
    if path is None:
        return None
    from wasel_runtime.pickup_conversation import live_conversation

    return lambda coordinator: live_conversation(
        coordinator, path, allow_missing_key=settings.service.sign_in is not None
    )


def live_geography(settings, credentials_file=None):
    """SV8 (J1): the real geographic resolver for the background worker, when its routing
    settings file is named. It reads the private routing reference and calls the model and
    Google Places with its own keys and usage ledger. Off by default."""
    path = settings.service.geography_settings
    if path is None:
        return None
    if credentials_file is not None and credentials_file.is_file():
        load_credentials_file(credentials_file)
    from wasel_runtime.intake_geography import IntakeGeography, IntakeGeographySettings

    return IntakeGeography(IntakeGeographySettings.load(path))


def coordinator_factory(settings):
    """The case coordinator on its live models, when its settings file is named."""
    options = settings.service
    if options.coordination_model_settings is None:
        return None
    if not options.coordination_actor:
        raise ValueError("service.coordination_actor is required with coordination settings")
    if options.coordination_design == "case-agent":
        from wasel_runtime.case_agent_model import live_case_coordinator as build_coordinator
    else:
        from wasel_runtime.coordination_agent import live_coordinator as build_coordinator

    return lambda store, messaging, company, policy, clock: build_coordinator(
        store,
        messaging,
        company,
        policy,
        options.coordination_model_settings,
        actor_reference=options.coordination_actor,
        clock=clock,
        allow_missing_key=options.sign_in is not None,
    )


def console(service: Service, lines, out, sender: str) -> None:
    person = MessageRecipient(channel="whatsapp", recipient_reference=sender)
    print(HELP, file=out, flush=True)
    for line in lines:
        line = line.strip()
        if line in ("/quit", "/exit"):
            break
        if line == "/health":
            print(json.dumps(service.health()), file=out, flush=True)
        elif line == "/now":
            service.runtime.run_bursts(force=True)
            service.work_once()
        elif line == "/pickup":
            service.receive(
                Incoming(person=person, text="", dedupe_key=str(uuid4()), menu=TopicKind.PICKUP)
            )
        elif line == "/change":
            service.receive(
                Incoming(person=person, text="", dedupe_key=str(uuid4()), menu=TopicKind.CHANGE)
            )
        elif line == "/order":
            service.receive(
                Incoming(person=person, text="", dedupe_key=str(uuid4()), menu=TopicKind.ORDER)
            )
        elif line.startswith("/tap "):
            choice = line.removeprefix("/tap ").strip()
            service.receive(
                Incoming(person=person, text="", dedupe_key=str(uuid4()), choice=choice)
            )
        elif line:
            service.receive(Incoming(person=person, text=line, dedupe_key=str(uuid4())))


def serve(settings, args) -> int:
    credentials_file = getattr(args, "credentials_file", None)
    if credentials_file is not None and credentials_file.is_file():
        load_credentials_file(credentials_file)
        _load_names(credentials_file, ("WASEL_CHANNEL_SECRET",))  # an environment value wins
    log_level = getattr(args, "log_level", None) or settings.service.log_level
    _configure_logging(log_level)
    auto_init = getattr(args, "auto_init", False)
    if getattr(args, "console", False):
        with acquire_serve_lock(settings.application_database):
            ensure_service_storage(
                settings, initialize_databases=auto_init, initialize_ledgers=True
            )
            endpoint = live_endpoint(settings, credentials_file)
            service = Service(
                settings,
                endpoint=endpoint,
                messaging=ConsoleMessaging(sys.stdout),
                geography=live_geography(settings, credentials_file),
                pickup_conversation=pickup_factory(settings),
                coordinator=coordinator_factory(settings),
            )
            service.start()
            print("WASEL service running on the simulator. /quit to stop.", flush=True)
            try:
                console(service, sys.stdin, sys.stdout, args.sender)
            except KeyboardInterrupt:
                pass
            finally:
                service.stop()
        return 0
    # SV60: loaded first so the credentials file can also hold the channel secret.
    use_whatsapp = getattr(args, "whatsapp", False)
    whatsapp_settings = None
    if use_whatsapp:
        from wasel_runtime.whatsapp import WhatsAppSettings

        settings.require_simulator()  # W1: test only
        whatsapp_settings = WhatsAppSettings.load(credentials_file)

    secret = os.environ.get("WASEL_CHANNEL_SECRET", "")
    if len(secret) < 16:
        raise ValueError("missing_credentials: WASEL_CHANNEL_SECRET of 16+ characters required")
    host = getattr(args, "host", None) or settings.service.host
    port = getattr(args, "port", None)
    if port is None:
        port = settings.service.port
    elif not 0 <= port <= 65535:
        raise ValueError("service port must be between 0 and 65535")
    import uvicorn

    from wasel_runtime.channel import LocalChannel
    from wasel_runtime.http import create_app

    with acquire_serve_lock(settings.application_database):
        ensure_service_storage(settings, initialize_databases=auto_init, initialize_ledgers=True)
        endpoint = live_endpoint(settings, credentials_file)
        database = SQLiteDatabase(
            settings.application_database, dataset="synthetic", timeout_seconds=5.0, wal=True
        )
        frinzo = None
        if settings.service.frinzo is not None:
            if whatsapp_settings is not None:
                raise ValueError("one channel at a time: remove --whatsapp or service.frinzo")
            frinzo = frinzo_channel(settings, database, credentials_file)
            channel = frinzo
            log.info("Frinzo connection on (%s)", settings.service.frinzo.base_url)
        elif whatsapp_settings is not None:
            from wasel_runtime.whatsapp import WhatsAppTestChannel

            channel = WhatsAppTestChannel(database, whatsapp_settings)
            people = ", ".join(channel.people.by_person)
            log.info("WhatsApp test bridge on; phones play: %s", people)
        else:
            # Sent messages and their receipts on the service's clock, which in simulator mode
            # is the shop time that +1 hour and +1 day move (owner, 2026-11-30).
            channel = LocalChannel(database, clock=lambda: service.clock())
        service = Service(
            settings,
            endpoint=endpoint,
            messaging=channel,
            geography=live_geography(settings, credentials_file),
            pickup_conversation=pickup_factory(settings),
            coordinator=coordinator_factory(settings),
        )
        from wasel_runtime.model_readiness import ModelReadiness

        readiness = ModelReadiness(endpoint)
        service.model_readiness = readiness
        if settings.service.sign_in is not None and frinzo is None and not use_whatsapp:
            from wasel_runtime.grader_keys import GraderKeys

            service.configure_grader_keys(
                GraderKeys(
                    settings.service.sign_in.session_hours * 3600,
                    service.database,
                    service.company.state.draft_for_order,
                ),
                readiness,
            )
        # GA1: the hosted playground (sign-in on, simulator mode) serves the test chat itself.
        test_chat = getattr(args, "test_chat", False) or settings.service.sign_in is not None
        app = create_app(
            service,
            secret=secret,
            channel=channel,
            test_chat=test_chat,
            test_sender=args.sender,
            operations_client_cidrs=settings.service.operations_client_cidrs,
            whatsapp=channel if whatsapp_settings is not None else None,
            frinzo=frinzo,
        )
        service.frinzo = frinzo  # the operations page lists its problems
        if settings.service.background_orders_per_day and settings.service.playground_company:
            _start_background(service)
        log.info("Starting WASEL service on %s:%s (test_chat=%s)", host, port, test_chat)
        # The server starts and stops the service's worker and timers with itself.
        uvicorn.run(app, host=host, port=port, log_level=log_level, access_log=False)
    return 0


def _start_background(service) -> None:
    """GA6: the rest of the pretend company keeps working, every 30 seconds."""
    import threading
    import time

    from wasel_runtime import playground

    def run() -> None:
        while True:
            try:
                playground.background_tick(service)
            except Exception:
                log.exception("background company activity failed; trying again")
            time.sleep(30)

    threading.Thread(target=run, name="playground-background", daemon=True).start()
    log.info("Background company activity on")
