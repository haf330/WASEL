"""`python -m wasel_runtime --settings FILE serve`: start the single service (SV1).

Simulator mode only. The order chat calls the real model through OpenRouter, so the key
must be in the environment or the credentials file; every call is recorded in the usage
directory (no spending limit, owner decision CR12). There is no HTTP entry yet: `--console`
is a local way to talk to the running service as one sender. Without it the command runs
the background worker and timers until interrupted.
"""

import json
import os
import sys
import threading
from uuid import uuid4

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.conversation.front_door import Incoming
from wasel_core.conversation.topics import TopicKind
from wasel_core.domain.messaging import MessageRecipient
from wasel_runtime.geography.settings import load_credentials_file
from wasel_runtime.geography.usage import UsageLedger
from wasel_runtime.intake_turn import Endpoint, IntakeUsage
from wasel_runtime.service import Service

HELP = (
    "Type a message and press Enter. /order = choose New order from the menu, "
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
        key, IntakeUsage(directory / "calls.sqlite3", UsageLedger(ledger, None)), True
    )
    endpoint.verify()
    return endpoint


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
    endpoint = live_endpoint(settings, args.credentials_file)
    service = Service(settings, endpoint=endpoint, messaging=ConsoleMessaging(sys.stdout))
    service.start()
    print("WASEL service running on the simulator. Ctrl-C to stop.", flush=True)
    try:
        if args.console:
            console(service, sys.stdin, sys.stdout, args.sender)
        else:
            threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        service.stop()
    return 0
