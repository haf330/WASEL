"""SV53 (decision CC5): is the company connection working, and were people told?

After the company's update checks have failed for `alert_after_minutes`, one WhatsApp message
goes to the operations contacts; one more when the connection is back; nothing in between.
The state is saved, so a restart neither repeats an alert nor forgets an outage. A failed
alert send is recorded, never raised: the connection's own work must go on.
"""

from datetime import datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

from wasel_core.domain.company_events import FeedPoll
from wasel_core.domain.logistics import LogisticsReadStatus
from wasel_core.domain.messaging import TextMessage
from wasel_core.memory.database import SQLiteDatabase

DOWN = (
    "WASEL cannot reach the company records since {since}. New delays and cancellations may "
    "be late. We will tell you when it is back.\n\n"
    "لا يستطيع WASEL الوصول إلى سجلات الشركة منذ {since}. قد تتأخر حالات التأخير والإلغاء "
    "الجديدة. سنبلغكم عند عودة الاتصال."
)
BACK = (
    "WASEL can reach the company records again (down from {since} to {until}).\n\n"
    "عاد WASEL إلى الوصول إلى سجلات الشركة (انقطع من {since} إلى {until})."
)


def working(poll: FeedPoll) -> bool:
    """A found page or an expired position (a gap, not an outage) means the company answered."""
    return poll.status == LogisticsReadStatus.FOUND or poll.expired


def _local(moment: datetime) -> str:
    from zoneinfo import ZoneInfo

    return moment.astimezone(ZoneInfo("Asia/Beirut")).strftime("%Y-%m-%d %H:%M")


class ConnectionHealth:
    def __init__(self, database: SQLiteDatabase, messaging, recipients, *, alert_after_minutes):
        self.database, self.messaging = database, messaging
        self.recipients = tuple(recipients)
        self.alert_after = timedelta(minutes=alert_after_minutes)

    def state(self) -> dict:
        with self.database.transaction() as con:
            row = con.execute("SELECT * FROM company_connection_state WHERE id=1").fetchone()
        keys = (
            "last_checked_at",
            "last_ok_at",
            "failing_since",
            "last_reason",
            "alerted_at",
            "alert_error",
        )
        return {key: (row[key] if row else None) for key in keys}

    def _save(self, **values) -> None:
        state = self.state() | values
        with self.database.transaction(write=True) as con:
            con.execute(
                "INSERT INTO company_connection_state (id,last_checked_at,last_ok_at,"
                "failing_since,last_reason,alerted_at,alert_error) VALUES (1,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET last_checked_at=excluded.last_checked_at,"
                "last_ok_at=excluded.last_ok_at,failing_since=excluded.failing_since,"
                "last_reason=excluded.last_reason,alerted_at=excluded.alerted_at,"
                "alert_error=excluded.alert_error",
                tuple(
                    state[key]
                    for key in (
                        "last_checked_at",
                        "last_ok_at",
                        "failing_since",
                        "last_reason",
                        "alerted_at",
                        "alert_error",
                    )
                ),
            )

    async def record(self, poll: FeedPoll, now: datetime) -> str | None:
        """Note one check's outcome. Returns "alerted" or "recovered" when a message went."""
        state, at = self.state(), now.isoformat()
        if working(poll):
            if state["failing_since"] is None:
                self._save(last_checked_at=at, last_ok_at=at)
                return None
            told = state["alerted_at"] is not None
            if told:
                since = datetime.fromisoformat(state["failing_since"])
                await self._tell(BACK.format(since=_local(since), until=_local(now)), "back", since)
            self._save(
                last_checked_at=at,
                last_ok_at=at,
                failing_since=None,
                last_reason=None,
                alerted_at=None,
            )
            return "recovered" if told else None
        since = state["failing_since"] or at
        self._save(last_checked_at=at, failing_since=since, last_reason=poll.reason)
        start = datetime.fromisoformat(since)
        if state["alerted_at"] is None and now - start >= self.alert_after and self.recipients:
            await self._tell(DOWN.format(since=_local(start)), "down", start)
            self._save(alerted_at=at)
            return "alerted"
        return None

    async def _tell(self, text: str, kind: str, since: datetime) -> None:
        errors = []
        for recipient in self.recipients:
            # The same outage gives the same message identity, so a retried send is one send.
            reference = uuid5(
                NAMESPACE_URL,
                f"company-connection:{kind}:{since.isoformat()}:{recipient.recipient_reference}",
            )
            try:
                await self.messaging.send_text(
                    TextMessage(message_reference=reference, recipient=recipient, text=text)
                )
            except Exception as error:  # noqa: BLE001  recorded; the connection's work goes on
                errors.append(f"{recipient.recipient_reference}: {type(error).__name__}")
        self._save(alert_error="; ".join(errors)[:500] or None)
