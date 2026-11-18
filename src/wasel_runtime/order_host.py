"""The order chat's host inside the application (SV1, moved from the workspace test chat).

One host per trusted account. It gives `OrderTask` and `run_turn` what they need: a fresh
order session, the order conversation with its checks and stores, and the turn itself.
Owner decision A1: the order is collected and confirmed in the chat; geography and company
creation happen after confirmation, in the background worker. Decision A2: the second-model
review stays on unless the settings turn it off. The combination of the collection
instructions with that review has not yet been checked with a real model.
"""

from uuid import UUID

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.checking import OrderChecker, OrderReviewer
from wasel_core.domain.geo import GeoResolution
from wasel_core.domain.records import utc_now
from wasel_core.intake.review import SingleOrderConversation
from wasel_core.intake.state import Intake
from wasel_core.memory.order_history import SQLiteOrderHistory
from wasel_core.memory.order_reviews import SQLiteOrderReviews
from wasel_runtime.intake_turn import run_turn

SAVED = (
    "Your order is saved. We will notify you when processing is complete.",
    "تم حفظ الطلب. سنبلغك بنتيجة المعالجة.",
)


class UnresolvedGeography:
    """No address work during the chat (A1). The worker resolves geography afterwards."""

    async def resolve_geography(self, request):
        return GeoResolution(
            draft_id=request.order.draft_id,
            input_fingerprint=GeoResolution.fingerprint_for(
                request.order, country_code=request.country_context
            ),
            evaluated_at=utc_now(),
            status="unresolved",
            reasons=("missing_mapping",),
        )


class OrderHost:
    intake_only = True  # collection instructions, no address tools in the chat
    routing_runtime = None

    def __init__(self, account, person, *, endpoint, database, company, enqueue, review=True):
        self.account, self.person = account, person
        self.endpoint, self.database, self.company = endpoint, database, company
        self.enqueue, self.semantic_review = enqueue, review
        self.sessions = {}

    def new_session(self):
        # TM1 (owner, 2026-11-18; supersedes SV24): the parcel's size is not asked; company
        # staff decide it on receipt. Required: name, phone, address and amount.
        session = Intake(self.account, defer_geography=True, require_parcel_service=False)
        self.sessions[session.id] = session
        return session

    def conversation(self, session):
        if not hasattr(session, "flow"):
            session.flow = SingleOrderConversation(
                session,
                OrderChecker(UnresolvedGeography(), self.company, defer_geography=True),
                # The front door delivers the summary from the transcript; this adapter only
                # records the reviewer's own copy.
                OrderReviewer(SQLiteOrderReviews(self.database), RecordingMessagingAdapter()),
                self.person,
                UUID(session.id),
                history_store=SQLiteOrderHistory(self.database),
                confirmed_handler=self.enqueue,
            )
        return session.flow

    def turn(self, session, text, earlier=()):
        return run_turn(self, session, text, earlier)

    def view(self, session):
        flow = self.conversation(session)
        state = flow.snapshot()
        if flow.confirmed_saved:
            # Code-owned acknowledgment: WASEL saved the order; it is not company acceptance.
            saved = SAVED[getattr(session, "submission_language", "en") == "ar"]
            state["transcript"] = [
                *state["transcript"],
                {"id": "wasel-saved", "role": "agent", "text": saved},
            ]
        return state
