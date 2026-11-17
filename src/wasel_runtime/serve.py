"""`python -m wasel_runtime --settings FILE serve`: start the single service (SV1).

Simulator mode only. The order chat calls the real model through OpenRouter, so the key
must be in the environment or the credentials file; every call is recorded in the usage
directory (no spending limit, owner decision CR12).

By default the command serves the web entry (SV2) on localhost and the service port. It
needs `WASEL_CHANNEL_SECRET` (16 characters or more); outgoing messages are saved by the
local channel and read back at `/channel/sent`. `--test-chat` also serves the simulator test
chat at `/test-chat` (SV6), starting as `--sender`. `--console` instead talks to the service
from this terminal as one sender, with no web entry.
"""

import json
import os
import sys
from uuid import uuid4

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.conversation.front_door import Incoming
from wasel_core.conversation.topics import TopicKind
from wasel_core.domain.messaging import MessageRecipient
from wasel_runtime.geography.settings import load_credentials_file
from wasel_runtime.geography.usage import UsageLedger
from wasel_runtime.intake_turn import LAST_RESORT, ROUTES, Endpoint, IntakeUsage
from wasel_runtime.service import Service

HELP = (
    "Type a message and press Enter. /order and /pickup = choose from the menu, "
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


def live_endpoint(settings, credentials_file=None):
    """The order model with its usage records in their own files (decision B1)."""
    if credentials_file is not None and credentials_file.is_file():
        load_credentials_file(credentials_file)
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        raise ValueError("missing_credentials: OPENROUTER_API_KEY required")
    directory = settings.service.usage_directory or (settings.application_database.parent / "usage")
    ledger = directory / "reservations.sqlite3"
    if not ledger.is_file():
        UsageLedger.initialize(ledger, None)  # exclusive creation; never erases records
    endpoint = Endpoint(
        key,
        IntakeUsage(directory / "calls.sqlite3", UsageLedger(ledger, None)),
        True,
        routes=ROUTES,  # K1: OpenAI, then Azure and its EU and US regions
        zero_retention_only=False,  # owner direction 2026-11-17
        last_resort=LAST_RESORT if settings.service.order_model_last_resort else None,
    )
    endpoint.verify_any()  # SV42: any usable route in the chain, not only the old default
    return endpoint


def pickup_factory(settings):
    """Pickup conversations on the live pickup model, when its settings file is named."""
    path = settings.service.pickup_model_settings
    if path is None:
        return None
    from wasel_runtime.pickup_conversation import live_conversation

    return lambda coordinator: live_conversation(coordinator, path)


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
    from wasel_runtime.coordination_agent import live_coordinator

    return lambda store, messaging, company, policy, clock: live_coordinator(
        store,
        messaging,
        company,
        policy,
        options.coordination_model_settings,
        actor_reference=options.coordination_actor,
        clock=clock,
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
    if args.console:
        endpoint = live_endpoint(settings, args.credentials_file)
        service = Service(
            settings,
            endpoint=endpoint,
            messaging=ConsoleMessaging(sys.stdout),
            geography=live_geography(settings, args.credentials_file),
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
    secret = os.environ.get("WASEL_CHANNEL_SECRET", "")
    if len(secret) < 16:
        raise ValueError("missing_credentials: WASEL_CHANNEL_SECRET of 16+ characters required")
    import uvicorn

    from wasel_core.memory.database import SQLiteDatabase
    from wasel_runtime.channel import LocalChannel
    from wasel_runtime.http import create_app

    endpoint = live_endpoint(settings, args.credentials_file)
    channel = LocalChannel(SQLiteDatabase(settings.application_database, dataset="synthetic"))
    service = Service(
        settings,
        endpoint=endpoint,
        messaging=channel,
        geography=live_geography(settings, args.credentials_file),
        pickup_conversation=pickup_factory(settings),
        coordinator=coordinator_factory(settings),
    )
    app = create_app(
        service,
        secret=secret,
        channel=channel,
        test_chat=getattr(args, "test_chat", False),
        test_sender=args.sender,
    )
    # The server starts and stops the service's worker and timers with itself.
    uvicorn.run(app, host=settings.host, port=settings.service.port, log_level="warning")
    return 0
