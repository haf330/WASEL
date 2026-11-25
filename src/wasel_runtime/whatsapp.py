"""WhatsApp test bridge (SV60, owner decisions W1–W4, 2026-11-18).

Test only: it runs with the simulator, beside the test chat, so the owner can talk to WASEL
from real phones through Meta's WhatsApp Cloud API. It does not replace the planned Frinzo
connection, and nothing here describes how Talabetak's own WhatsApp tool behaves.

- Incoming: Meta posts to `/whatsapp/webhook`. The body must carry a valid
  `X-Hub-Signature-256` made with the app secret. Text, button taps, list choices and
  replies to a message become the service's own channel events. Static pins become Maps
  coordinate links on that same path. Typing `menu` sends the
  company menu as three buttons (standing in for the company's WhatsApp menu); `/order`,
  `/pickup` and `/change` choose from it directly. Other message kinds (photos, voice) get a
  short note.
- People: a private list (`WHATSAPP_TEST_PHONES`) maps simulator people to real phones, for
  example `fixture-merchant-sender=9613000000`. A phone not on the list writes as
  `wa-unmapped:<digits>`, which the simulator does not know, so it gets the service's usual
  reply for unknown senders.
- Outgoing: messages for a mapped person (or an unmapped phone that wrote) go to that phone;
  up to three short options become reply buttons, more or longer ones a list. Everything is
  also saved like the local channel, so the test chat and `/channel/sent` still show it.
  Messages for simulator people with no phone are only saved.

WhatsApp lets a business write freely only within 24 hours of the person's last message; a
send outside that window fails and is reported as failed, not retried here.
"""

import logging
import os
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlencode

import httpx

from wasel_core.bidi import numbers_in_order
from wasel_core.domain.messaging import MessageSendResult, MessageStatus, TextMessage
from wasel_core.domain.records import utc_now
from wasel_runtime.channel import MENU_CHOICES, LocalChannel, accepted

log = logging.getLogger("wasel.whatsapp")

GRAPH = "https://graph.facebook.com"
UNMAPPED = "wa-unmapped:"
NAMES = (
    "WHATSAPP_ACCESS_TOKEN",
    "WHATSAPP_PHONE_NUMBER_ID",
    "WHATSAPP_APP_SECRET",
    "WHATSAPP_VERIFY_TOKEN",
    "WHATSAPP_TEST_PHONES",
    "WHATSAPP_GRAPH_VERSION",
    "WASEL_CHANNEL_SECRET",
)
# Meta's limits for interactive messages.
BODY_LIMIT = 1024
BUTTON_TITLE_LIMIT = 20
# Keep the complete URL within the coordination message limit and Google's 2,048 limit.
PIN_LINK_LIMIT = 2000
DECIMAL_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _digits(phone: str) -> str:
    digits = re.sub(r"\D", "", phone)
    if not 8 <= len(digits) <= 15:
        raise ValueError(f"not a full international phone number: {phone!r}")
    return digits


@dataclass(frozen=True)
class WhatsAppSettings:
    access_token: str
    phone_number_id: str
    app_secret: str
    verify_token: str
    phones: dict[str, str] = field(default_factory=dict)  # simulator person -> digits
    graph_version: str = "v23.0"

    @classmethod
    def load(cls, credentials_file: Path | None = None) -> "WhatsAppSettings":
        """From the environment, filled from the ignored credentials file when given."""
        if credentials_file is not None and credentials_file.is_file():
            for line in credentials_file.read_text(encoding="utf-8").splitlines():
                name, separator, value = line.strip().partition("=")
                if separator and name.strip() in NAMES:
                    os.environ.setdefault(name.strip(), value.strip().strip("\"'"))
        missing = [name for name in NAMES[:4] if not os.environ.get(name)]
        if missing:
            raise ValueError("missing_credentials: " + ", ".join(missing))
        if len(os.environ["WHATSAPP_VERIFY_TOKEN"]) < 16:
            raise ValueError("WHATSAPP_VERIFY_TOKEN must be 16 characters or more")
        return cls(
            access_token=os.environ["WHATSAPP_ACCESS_TOKEN"],
            phone_number_id=os.environ["WHATSAPP_PHONE_NUMBER_ID"],
            app_secret=os.environ["WHATSAPP_APP_SECRET"],
            verify_token=os.environ["WHATSAPP_VERIFY_TOKEN"],
            phones=parse_phones(os.environ.get("WHATSAPP_TEST_PHONES", "")),
            graph_version=os.environ.get("WHATSAPP_GRAPH_VERSION") or "v23.0",
        )


def parse_phones(raw: str) -> dict[str, str]:
    """`person=phone,person=phone`. One phone plays one person."""
    phones: dict[str, str] = {}
    for item in filter(None, (part.strip() for part in raw.split(","))):
        person, separator, phone = item.rpartition("=")
        if not separator or not person.strip():
            raise ValueError(f"WHATSAPP_TEST_PHONES entry needs person=phone: {item!r}")
        phones[person.strip()] = _digits(phone)
    if len(set(phones.values())) != len(phones):
        raise ValueError("WHATSAPP_TEST_PHONES gives one phone to two people")
    return phones


class People:
    """Simulator person <-> real phone, both ways."""

    def __init__(self, phones: dict[str, str]) -> None:
        self.by_person = dict(phones)
        self.by_phone = {phone: person for person, phone in phones.items()}

    def person(self, phone: str) -> str:
        return self.by_phone.get(phone, UNMAPPED + phone)

    def phone(self, person: str) -> str | None:
        if person.startswith(UNMAPPED):
            return person.removeprefix(UNMAPPED)
        return self.by_person.get(person)


def payloads(phone: str, text: str, choices) -> list[dict]:
    """Meta message bodies for one WASEL message: plain text, buttons or a list."""
    text = numbers_in_order(text)  # owner, 2026-11-25: "03 000111" not "000111 03" in Arabic
    base = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": phone}
    if not choices:
        return [{**base, "type": "text", "text": {"body": text, "preview_url": False}}]
    first: list[dict] = []
    body = text
    if len(text) > BODY_LIMIT:
        first = [{**base, "type": "text", "text": {"body": text, "preview_url": False}}]
        body = "Choose one:"
    if len(choices) <= 3 and all(len(c.title) <= BUTTON_TITLE_LIMIT for c in choices):
        action = {
            "buttons": [
                {"type": "reply", "reply": {"id": c.choice_id, "title": c.title}} for c in choices
            ]
        }
        kind = "button"
    else:
        rows = []
        for c in choices:
            row = {"id": c.choice_id, "title": c.title}
            if c.description:
                row["description"] = c.description
            rows.append(row)
        action = {"button": "Choose", "sections": [{"title": "Options", "rows": rows}]}
        kind = "list"
    interactive = {"type": kind, "body": {"text": body}, "action": action}
    return [*first, {**base, "type": "interactive", "interactive": interactive}]


class WhatsAppTestChannel(LocalChannel):
    """Sends to real phones through the Cloud API and saves every message locally."""

    def __init__(self, database, settings: WhatsAppSettings, clock=None, transport=None):
        super().__init__(database, clock)
        self.settings = settings
        self.people = People(settings.phones)
        self.transport = transport  # tests pass an httpx mock transport

    @property
    def _url(self) -> str:
        return f"{GRAPH}/{self.settings.graph_version}/{self.settings.phone_number_id}/messages"

    async def post(self, payload: dict) -> str:
        """One Cloud API send; returns Meta's message id or raises with a safe reason."""
        headers = {"Authorization": f"Bearer {self.settings.access_token}"}
        async with httpx.AsyncClient(timeout=15, transport=self.transport) as client:
            response = await client.post(self._url, json=payload, headers=headers)
        if response.status_code != 200:
            try:
                error = response.json().get("error", {})
                reason = f"{error.get('code')}: {error.get('message')}"
            except ValueError:
                reason = f"HTTP {response.status_code}"
            raise RuntimeError(reason[:300])
        return response.json()["messages"][0]["id"]

    async def send_text(self, request: TextMessage) -> MessageSendResult:
        person = request.recipient.recipient_reference
        phone = self.people.phone(person)
        if phone is None:
            return await super().send_text(request)  # a simulator person with no phone
        reference = None
        try:
            for payload in payloads(phone, request.text, request.choices):
                reference = await self.post(payload)
        except (httpx.HTTPError, RuntimeError, KeyError, ValueError) as error:
            log.warning("WhatsApp send to %s failed: %s", person, error)
            return MessageSendResult(
                message_reference=request.message_reference,
                input_fingerprint=request.fingerprint(),
                status=MessageStatus.FAILED,
                recorded_at=utc_now(),
                reason=f"whatsapp_send_failed: {error}"[:300],
            )
        self.save_sent(reference, request)
        return accepted(request, reference)

    async def send_note(self, phone: str, text: str, choices=()) -> None:
        """A bridge-only message (the menu, or a note); not part of any conversation."""
        try:
            for payload in payloads(phone, text, choices):
                await self.post(payload)
        except (httpx.HTTPError, RuntimeError, KeyError) as error:
            log.warning("WhatsApp note failed: %s", error)


@dataclass(frozen=True)
class Inbound:
    """One incoming WhatsApp message, already turned into the service's event fields."""

    phone: str
    sender: str
    message_id: str
    kind: str  # text, tap, menu, ask_menu, unsupported
    text: str = ""
    choice: str | None = None
    menu: str | None = None
    reply_to: str | None = None


def read_webhook(body: dict, people: People) -> list[Inbound]:
    """Meta's webhook body -> messages. Delivery statuses and other changes are ignored."""
    found: list[Inbound] = []
    for entry in body.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            for message in value.get("messages") or []:
                phone = str(message.get("from", ""))
                message_id = str(message.get("id", ""))
                if not phone or not message_id:
                    continue
                common = {
                    "phone": phone,
                    "sender": people.person(phone),
                    "message_id": message_id,
                    "reply_to": (message.get("context") or {}).get("id"),
                }
                found.append(_one(message, common))
    return found


def _one(message: dict, common: dict) -> Inbound:
    kind = message.get("type")
    if kind == "text":
        text = str((message.get("text") or {}).get("body", "")).strip()
        lowered = text.lower()
        if lowered == "menu":
            return Inbound(**common, kind="ask_menu")
        if lowered in ("/order", "/pickup", "/change"):
            return Inbound(**common, kind="menu", menu=lowered[1:])
        if not text:
            return Inbound(**common, kind="unsupported")
        return Inbound(**common, kind="text", text=text)
    if kind == "location" or (kind is None and "location" in message):
        link = _static_pin_link(message.get("location"))
        if link is not None:
            return Inbound(**common, kind="text", text=link)
    if kind == "interactive":
        interactive = message.get("interactive") or {}
        reply = interactive.get("button_reply") or interactive.get("list_reply") or {}
        choice = str(reply.get("id", ""))
        if choice in MENU_CHOICES:
            return Inbound(**common, kind="menu", menu=MENU_CHOICES[choice])
        if choice:
            return Inbound(**common, kind="tap", choice=choice)
    if kind == "button":  # a quick-reply button on a template message
        text = str((message.get("button") or {}).get("text", "")).strip()
        if text:
            return Inbound(**common, kind="text", text=text)
    return Inbound(**common, kind="unsupported")


def _static_pin_link(location: object) -> str | None:
    if not isinstance(location, dict):
        return None
    coordinates = []
    for name, bound in (("latitude", 90), ("longitude", 180)):
        value = location.get(name)
        if type(value) not in (int, float, Decimal, str):
            return None
        if isinstance(value, str) and not DECIMAL_NUMBER.fullmatch(value):
            return None
        try:
            point = Decimal(str(value))
        except InvalidOperation:
            return None
        if not point.is_finite() or not -bound <= point <= bound:
            return None
        # An extreme exponent can expand far beyond the size of the signed JSON.
        if point.as_tuple().exponent < -PIN_LINK_LIMIT:
            return None
        coordinates.append(format(point, "f"))
    query = urlencode({"api": 1, "query": ",".join(coordinates)})
    link = f"https://www.google.com/maps/search/?{query}"
    return link if len(link) <= PIN_LINK_LIMIT else None
