"""The service's web entry (SV2, part P4): one place channel events come in.

`POST /channel/events` takes one event in our own neutral format and hands it to the front
door. A real channel adapter will translate its provider's format into this one; no provider
behaviour is assumed here. `GET /channel/sent` returns what the local channel saved.
`GET /health` reports the service's own state and no business data.

Protection for now (D1): the server listens on localhost only and every channel request
must carry the shared secret in `X-Wasel-Secret`. This is not provider signature
verification and not authentication of people. The same secret also covers the staff
events (SN2), so whoever holds it can pause the agent for a person.

SV5 (P7, owner decision G2): `GET /operations` is the operations page, `GET
/operations/state` its data as JSON and `POST /operations/actions` one recorded action. They
answer only requests from this machine (loopback client and a localhost Host header, against
DNS rebinding). The page's forms carry a per-process token and a foreign Origin is refused,
so another web page open in the same browser cannot submit actions.

GA1-GA4 (owner, 2026-11-25): with `service.sign_in` (the hosted playground) the same pages
need a signed session instead (`wasel_runtime.access`): staff may do everything, the grader
account only looks and uses the playground (`/operations/playground`) in its own shop.

SV6 (P8, owner decision H2): with `test_chat=True` (simulator only) the service also serves
the test chat at `GET /test-chat`, its data at `GET /test-chat/state`, events at `POST
/test-chat/event` (the same path as channel events) and simulator controls at `POST
/test-chat/control`. Same local-only rule; posts need the page's token in `X-Wasel-Token`.

FZ1–FZ8: with a `frinzo` channel the service also takes Frinzo's events at `POST
/integrations/frinzo/events`, checked by their signature; see `wasel_runtime.frinzo`.

SV60 (owner decisions W1–W4): with a `whatsapp` channel (simulator only) the service also
answers Meta's webhook at `GET/POST /whatsapp/webhook`, checked by Meta's signature instead
of the channel secret. See `wasel_runtime.whatsapp`.
"""

import asyncio
import hmac
import ipaddress
import json
import logging
import secrets
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit
from uuid import UUID

from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from wasel_core.conversation.front_door import Incoming
from wasel_core.conversation.topics import TopicKind
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.memory.errors import MemoryNotFound
from wasel_core.memory.evaluation import SQLiteEvaluationResults
from wasel_core.memory.insights import SQLiteWeeklyReports
from wasel_runtime import (
    access,
    case_actions,
    case_pages,
    grader_keys,
    insights_page,
    operations_pulse,
    page_style,
    ratings,
    space_pages,
    spaces,
    test_results_page,
    viewer_scope,
)
from wasel_runtime.case_pages import case_page
from wasel_runtime.case_views import case_views
from wasel_runtime.operations import Operations
from wasel_runtime.operations_page import LABELS, render, render_home
from wasel_runtime.service import Service
from wasel_runtime.settings import parse_local_cidrs

MAX_TEXT_BYTES = 6000
# The form fields a staff case action may carry (staff actions steps 1 and 2).
CASE_FIELDS = ("decision", "how", "message", "words", "to", "text")
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
RETURN_PAGES = ("/operations/quality",)  # pages an action may return to (EV19)


LIVELY_SCRIPT = Path(__file__).with_name("static") / "lively.js"
# Design refresh (owner, 2026-11-22): the shared look, and the files it ships with. Only these
# names are served; nothing loads from outside.
BASE_STYLE = page_style.STYLE
ASSETS = {
    "fonts/nunito-sans-latin-wght.woff2": "font/woff2",
    "buttons.js": "text/javascript",
    "tour.js": "text/javascript",
}


def _allowed_client(client: str | None, networks) -> bool:
    if client in LOOPBACK:
        return True
    if not client or not networks:
        return False
    try:
        address = ipaddress.ip_address(client)
    except ValueError:
        return False
    return any(address in network for network in networks)


def _local_guard(operations_client_cidrs: tuple[str, ...]):
    networks = parse_local_cidrs(operations_client_cidrs)

    def _local(request: Request) -> None:
        """G2: this machine only (loopback, plus explicitly configured private/bridge CIDRs)."""
        client = request.client.host if request.client else None
        host = urlsplit("//" + request.headers.get("host", "")).hostname
        if not _allowed_client(client, networks) or host not in LOOPBACK:
            raise HTTPException(
                status_code=403, detail="The operations view is for this machine only."
            )

    return _local


class ChannelEvent(BaseModel):
    """One thing a person did. `message_id` is the channel's own id for it; a repeated id
    is ignored, so a channel may safely deliver the same event twice."""

    model_config = ConfigDict(extra="forbid")

    sender: str = Field(min_length=1, max_length=200)
    message_id: str = Field(min_length=1, max_length=200)
    # SN2: "staff_message" (staff wrote to `sender` from the shared number; needs `text`),
    # "pause" and "hand_back" (controls for `sender`'s conversation; `message_id` is unused
    # for these two but still required).
    kind: Literal["text", "tap", "menu", "staff_message", "pause", "hand_back"]
    text: str = Field(default="", max_length=MAX_TEXT_BYTES)
    reply_to: str | None = Field(default=None, max_length=200)
    choice: str | None = Field(default=None, max_length=200)
    menu: TopicKind | None = None

    @model_validator(mode="after")
    def check_kind(self):
        if len(self.text.encode()) > MAX_TEXT_BYTES:
            raise ValueError("text is too long")
        wanted = {
            "text": bool(self.text.strip()),
            "tap": bool(self.choice),
            "menu": bool(self.menu),
            "staff_message": bool(self.text.strip()),
        }
        if not wanted.get(self.kind, True):
            raise ValueError(f"a {self.kind} event needs its value")
        if (self.kind != "tap" and self.choice) or (self.kind != "menu" and self.menu):
            raise ValueError("an event carries one kind of action")
        return self

    @property
    def person(self) -> MessageRecipient:
        return MessageRecipient(channel="whatsapp", recipient_reference=self.sender)

    def incoming(self) -> Incoming:
        return Incoming(
            person=self.person,
            text=self.text if self.kind != "menu" else "",
            dedupe_key=self.message_id,
            reply_to=self.reply_to,
            choice=self.choice,
            menu=self.menu,
        )


def deliver(service: Service, event: ChannelEvent):
    """One channel event into the service; shared by the channel and the test chat."""
    if event.kind == "staff_message":
        return service.runtime.staff_wrote(event.person, event.text, event.message_id)
    if event.kind == "pause":
        return service.runtime.pause(event.person)
    if event.kind == "hand_back":
        return service.runtime.hand_back(event.person)
    return service.receive(event.incoming())


def _public_host(request: Request, sessions) -> None:
    host = urlsplit("//" + request.headers.get("host", "")).hostname
    if host not in sessions.hosts:
        raise HTTPException(status_code=403, detail="Unknown address for this service.")


def _secure(request: Request) -> bool:
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    return request.url.scheme == "https" or forwarded == "https"


def _next_page(value: str | None, viewer) -> str:
    """Only a path on this service; a grader starts on the playground."""
    if value and value.startswith("/") and not value.startswith("//") and "\\" not in value:
        return value
    return "/operations" if viewer.staff else "/operations/playground"


def _add_sign_in(app, service, sessions, token) -> None:
    """GA1-GA4: the sign-in and sign-out pages of the hosted service."""
    from wasel_runtime import playground, sign_in_page

    @app.get("/sign-in", response_class=HTMLResponse)
    def sign_in_form(request: Request, next: str | None = None, error: str | None = None) -> str:
        _public_host(request, sessions)
        return sign_in_page.render(next=next or "", error=error, base_style=BASE_STYLE)

    @app.post("/sign-in")
    async def sign_in_submit(request: Request):
        _public_host(request, sessions)
        _same_origin(request)
        body = await request.body()
        if len(body) > 2000:
            raise HTTPException(status_code=413, detail="Too large.")
        form = {key: values[0] for key, values in parse_qs(body.decode()).items()}
        name = form.get("name", "").strip()[:80]
        client = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (
            request.client.host if request.client else ""
        )
        try:
            role = await run_in_threadpool(sessions.check, name, form.get("password", ""), client)
        except PermissionError as error:
            role, wrong = None, str(error)
        else:
            wrong = "Wrong name or password."
        if role is None:
            query = urlencode({"next": form.get("next", ""), "error": wrong})
            return RedirectResponse("/sign-in?" + query, status_code=303)
        viewer = access.Viewer(name=name, role=role)
        if role == access.GRADER:
            keys = service.grader_keys
            if keys is None:
                leased = await run_in_threadpool(playground.lease, service, name)
                identifier = None
            else:
                prior = sessions.read(request.cookies.get(access.COOKIE))
                if prior is not None and prior.role == access.GRADER:
                    keys.end(prior.model_lease)
                assigned = await run_in_threadpool(
                    keys.allocate, lambda used: playground.lease(service, name, exclude=used)
                )
                if assigned is None:
                    query = urlencode({"error": "All practice shops are in use. Try again later."})
                    return RedirectResponse("/sign-in?" + query, status_code=303)
                identifier, leased = assigned
            if leased is not None:
                shop, since, sim_since = leased
                viewer = access.Viewer(name, role, shop, since, sim_since, identifier)
        response = RedirectResponse(_next_page(form.get("next"), viewer), status_code=303)
        response.set_cookie(
            access.COOKIE,
            sessions.issue(viewer),
            max_age=3600 * sessions.settings.session_hours,
            httponly=True,
            secure=_secure(request),
            samesite="lax",
        )
        return response

    @app.post("/sign-out")
    async def sign_out(request: Request):
        _same_origin(request)
        viewer = sessions.read(request.cookies.get(access.COOKIE))
        if viewer is not None and service.grader_keys is not None:
            service.grader_keys.end(viewer.model_lease)
        if viewer is not None and not viewer.staff and viewer.shop:
            # The session ends: its open cases stop and its dashboards reset (2026-12-04).
            def end_session():
                with service.shop_clock(viewer.shop):
                    playground.set_aside(service, viewer.shop, playground.SESSION_ENDED)

            await run_in_threadpool(end_session)
        response = RedirectResponse("/sign-in", status_code=303)
        response.delete_cookie(access.COOKIE)
        return response


def _same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin is not None and urlsplit(origin).netloc != request.headers.get("host"):
        raise HTTPException(status_code=403, detail="Actions come from this page only.")


def create_app(
    service: Service,
    *,
    secret: str,
    channel=None,
    manage=True,
    test_chat=False,
    test_sender="fixture-merchant-sender",
    operations_client_cidrs: tuple[str, ...] = (),
    whatsapp=None,
    frinzo=None,
    environ=None,
) -> FastAPI:
    """`manage`: start the service's worker and timers with the server and stop them with it.
    `test_chat`: also serve the simulator test chat (needs the local `channel`).
    `environ`: where sign-in reads its secret and staff accounts (default: the process's)."""
    if len(secret) < 16:
        raise ValueError("The channel secret must be at least 16 characters.")
    this_machine = _local_guard(operations_client_cidrs)
    sign_in = service.settings.service.sign_in
    sessions = access.Sessions(sign_in, environ) if sign_in is not None else None

    def local_only(request: Request) -> access.Viewer:
        """Who may see the operations pages, the playground and the test chat. Without sign-in
        (GA4) this machine only; with it, a signed session on one of the service's names."""
        if sessions is None:
            this_machine(request)
            viewer = access.LOCAL
        else:
            _public_host(request, sessions)
            viewer = sessions.read(request.cookies.get(access.COOKIE))
            if viewer is not None and not viewer.staff and service.grader_keys is not None:
                lease = service.grader_keys.lease(viewer.model_lease)
                if lease is None or lease.shop != viewer.shop:
                    viewer = None
            if viewer is None:
                wants_page = "text/html" in request.headers.get("accept", "")
                if request.method == "GET" and wants_page:
                    target = request.url.path + (
                        f"?{request.url.query}" if request.url.query else ""
                    )
                    raise HTTPException(
                        status_code=303,
                        headers={"Location": "/sign-in?" + urlencode({"next": target})},
                    )
                raise HTTPException(status_code=401, detail="Sign in first.")
        request.state.viewer = viewer
        return viewer

    def staff_only(viewer: Annotated[access.Viewer, Depends(local_only)]) -> None:
        if not viewer.staff:
            raise HTTPException(status_code=403, detail="The grader account can only look.")

    def allowed(x_wasel_secret: str | None = Header(default=None)) -> None:
        if x_wasel_secret is None or not hmac.compare_digest(x_wasel_secret, secret):
            raise HTTPException(status_code=401, detail="Missing or wrong channel secret.")

    @asynccontextmanager
    async def lifespan(app):
        async def refresh_model():
            from wasel_runtime.model_readiness import INTERVAL_SECONDS

            while True:
                await run_in_threadpool(service.model_readiness.refresh)
                await asyncio.sleep(INTERVAL_SECONDS)

        async def expire_grader_keys():
            while True:
                service.grader_keys.sweep()
                await asyncio.sleep(5)

        if manage:
            service.start()
        tasks = []
        try:
            if service.model_readiness is not None:
                tasks.append(asyncio.create_task(refresh_model()))
            if service.grader_keys is not None:
                tasks.append(asyncio.create_task(expire_grader_keys()))
            if frinzo is not None:
                await run_in_threadpool(frinzo.handle_saved, service)  # finish what was received
            yield
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                with suppress(asyncio.CancelledError):
                    await task
            if manage:
                service.stop()

    app = FastAPI(title="WASEL service", lifespan=lifespan, docs_url=None, redoc_url=None)

    # Plain (non-async) handlers run in the server's thread pool; the front door runtime
    # serializes turns itself (D2).
    @app.post("/channel/events", dependencies=[Depends(allowed)])
    def receive(event: ChannelEvent) -> dict:
        if event.message_id.startswith(grader_keys.PREFIX):
            raise HTTPException(status_code=422, detail="Invalid message ID.")
        return {"route": deliver(service, event).route}

    @app.get("/channel/sent", dependencies=[Depends(allowed)])
    def sent(after: int = 0, sender: str | None = None, limit: int = 200) -> dict:
        if channel is None:
            raise HTTPException(status_code=404, detail="This service has no local channel.")
        recipient = f"whatsapp:{sender}" if sender else None
        limit = max(1, min(limit, 500))
        return {"messages": channel.sent(after=max(after, 0), recipient=recipient, limit=limit)}

    @app.get("/health")
    def health(response: Response) -> dict:
        status = service.health()
        unhealthy = any(
            status[key] is not None for key in ("worker_error", "timer_error", "coordination_error")
        )
        if service.model_readiness is not None and status["openrouter"] != "ready":
            unhealthy = True
        if manage and (
            not status["worker_running"]
            or not status["draft_timer_running"]
            or (service.door.bursts is not None and not status["burst_timer_running"])
            or (service.coordinator is not None and not status["coordination_running"])
        ):
            unhealthy = True
        if unhealthy:
            response.status_code = 503
        return status

    operations = Operations(service)
    token = secrets.token_urlsafe(24)

    @app.middleware("http")
    async def show_only_what_the_viewer_may_see(request: Request, call_next):
        """Owner, 2026-12-04: on the hosted playground the operations pages show staff only real
        data, and a grader only the recorded history and their own played cases
        (`viewer_scope`). The playground and test chat keep their own shop filter."""
        path = request.url.path
        if (
            request.method not in ("GET", "HEAD")
            or not path.startswith("/operations")
            or path.startswith(("/operations/playground", "/operations/assets"))
        ):
            return await call_next(request)
        viewer = (
            access.LOCAL if sessions is None else sessions.read(request.cookies.get(access.COOKIE))
        )
        if viewer is None:  # the page's own check answers
            return await call_next(request)
        with viewer_scope.viewing(viewer_scope.for_viewer(service, viewer)):
            return await call_next(request)

    @app.middleware("http")
    async def dress_for_viewer(request: Request, call_next):
        """GA1: a grader's pages keep no control it may not use; with sign-in, every page says
        who is signed in."""
        response = await call_next(request)
        viewer = request.scope.get("state", {}).get("viewer")
        if viewer is None or not response.headers.get("content-type", "").startswith("text/html"):
            return response
        body = b"".join([chunk async for chunk in response.body_iterator]).decode()
        body = access.for_viewer(body, viewer)
        if sessions is not None:
            scope = viewer_scope.for_viewer(service, viewer)
            data = None if scope is None else "grader" if scope.grader else "staff"
            body = access.signed_in_bar(body, viewer, token, data)
        dressed = HTMLResponse(body, status_code=response.status_code)
        kept = [(k, v) for k, v in response.raw_headers if k not in (b"content-length",)]
        dressed.raw_headers = kept + [
            (k, v) for k, v in dressed.raw_headers if k == b"content-length"
        ]
        return dressed

    if sessions is not None:
        _add_sign_in(app, service, sessions, token)

    @app.get("/", include_in_schema=False)
    def front() -> RedirectResponse:
        return RedirectResponse(
            "/operations/playground" if sessions is not None else "/operations", status_code=303
        )

    @app.get("/operations", dependencies=[Depends(local_only)], response_class=HTMLResponse)
    def operations_page(
        response: Response,
        result: str | None = None,
        needs_you: bool = False,
        view: str | None = None,
        wasel_cases_as: str | None = Cookie(default=None),
    ) -> str:
        # Lively plan L4: rows or cards, kept in the address and remembered on this browser.
        if view in case_pages.VIEWS:
            response.set_cookie("wasel_cases_as", view, samesite="strict", httponly=True)
        cases_as = view if view in case_pages.VIEWS else wasel_cases_as
        state = operations.view()
        pulse = operations_pulse.today(
            service,
            state["open_cases"],
            include_trend=True,
            change_request_count=len(state["change_requests"]),
        )
        pulse["events"] = operations_pulse.events(service, runs=False)
        return render_home(
            state,
            flash=result,
            needs_you=needs_you,
            cases_as=cases_as,
            pulse=pulse,
            now=service.clock(),
        )

    @app.get("/operations/system", dependencies=[Depends(local_only)], response_class=HTMLResponse)
    def system_page(result: str | None = None) -> str:
        return render(operations.view(), token=token, flash=result)

    @app.get(
        "/operations/cases/{case_id}",
        dependencies=[Depends(local_only)],
        response_class=HTMLResponse,
    )
    def coordination_case(case_id: UUID, result: str | None = None) -> str:
        row = case_views(service, case_id=case_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Case not found.")
        return case_page(row, BASE_STYLE, token=token, flash=result)

    @app.post("/operations/cases/{case_id}/act", dependencies=[Depends(staff_only)])
    async def case_action(case_id: UUID, request: Request):
        """Staff actions plan step 1: one recorded staff action on this case."""
        _same_origin(request)
        body = await request.body()
        if len(body) > 8000:
            raise HTTPException(status_code=413, detail="Too large.")
        form = {key: values[0] for key, values in parse_qs(body.decode()).items()}
        if not hmac.compare_digest(form.get("token", ""), token):
            raise HTTPException(status_code=403, detail="Reload the page.")
        action = form.get("action", "")
        if action not in case_actions.ACTIONS:
            raise HTTPException(status_code=422, detail="Unknown case action.")
        try:
            outcome = await run_in_threadpool(
                operations.act,
                action_id=form.get("action_id", ""),
                actor=form.get("actor", ""),
                action=action,
                target=str(case_id),
                detail=form.get("detail"),
                fields={k: form.get(k, "") for k in CASE_FIELDS},
            )
            message = f"{case_actions.LABELS[action]}: {outcome['result']}"
            message += " (already recorded)" if outcome["repeated"] else ""
        except ValueError as error:
            message = f"{case_actions.LABELS[action]}: not done: {error}"
        return RedirectResponse(
            f"/operations/cases/{case_id}?" + urlencode({"result": message}) + "#actions",
            status_code=303,
        )

    @app.post("/operations/rate", dependencies=[Depends(staff_only)])
    async def operations_rate(request: Request):
        """Rating plan T1–T2: one person's marks on an agent message, or ticks on a case."""
        _same_origin(request)
        body = await request.body()
        if len(body) > 8000:
            raise HTTPException(status_code=413, detail="Too large.")
        fields = parse_qs(body.decode())
        form = {key: values[0] for key, values in fields.items()}
        if not hmac.compare_digest(form.get("token", ""), token):
            raise HTTPException(status_code=403, detail="Reload the page.")
        try:
            case_id = str(UUID(form.get("case", "")))
        except ValueError:
            raise HTTPException(status_code=422, detail="Missing case.") from None
        try:
            if form.get("kind") == "message":
                marks = {}
                for mark in ratings.MARKS:
                    given = form.get(f"mark_{mark}")
                    if given not in ("pass", "fail"):
                        raise ValueError("give all four marks, pass or fail")
                    marks[mark] = given == "pass"
                done = await run_in_threadpool(
                    ratings.rate_message,
                    service,
                    message_id=form.get("subject", ""),
                    rater=form.get("actor", ""),
                    marks=marks,
                    faults={m: form.get(f"fault_{m}", "") for m in ratings.MARKS},
                    note=form.get("note", ""),
                )
                message = f"Rating saved; Langfuse: {done['langfuse']}"
            elif form.get("kind") == "case":
                await run_in_threadpool(
                    ratings.mark_case,
                    service,
                    case_id=case_id,
                    rater=form.get("actor", ""),
                    problems=fields.get("problem", []),
                    note=form.get("note", ""),
                )
                message = "Saved what went wrong"
            else:
                raise ValueError("unknown rating")
        except ValueError as error:
            message = f"Not saved: {error}"
        return RedirectResponse(
            f"/operations/cases/{case_id}?" + urlencode({"result": message}) + "#rating",
            status_code=303,
        )

    @app.get(
        "/operations/test-runs/{run_id}",
        dependencies=[Depends(local_only)],
        response_class=HTMLResponse,
    )
    def test_run(run_id: UUID) -> str:
        try:
            run = SQLiteEvaluationResults(service.database).run(str(run_id))
        except MemoryNotFound:
            raise HTTPException(status_code=404, detail="Test run not found.") from None
        from wasel_runtime import releases

        compared = releases.comparison(
            service.database, run["stories"], (run.get("stamp") or {}).get("fingerprint")
        )
        releases.mark_released(service.database, [run])
        return test_results_page.run_page(run, BASE_STYLE, comparison=compared)

    # Recorded runs (Moustafa, 2026-12-03): two saved tuning plays opened from the playground.
    # Read from a packaged file: no model call, no case, no database; graders may look.
    @app.get(
        "/operations/playground/recorded/{key}",
        dependencies=[Depends(local_only)],
        response_class=HTMLResponse,
    )
    def recorded_run(key: str) -> str:
        from wasel_runtime import recorded_runs

        found = recorded_runs.find(key)
        if found is None:
            raise HTTPException(status_code=404, detail="No such recorded run.")
        return recorded_runs.page(found, BASE_STYLE)

    # EV19 (owner, 2026-11-25): one page per evaluation space. Statistics and Insights were
    # split into them; their old addresses lead to the page that holds their charts now.
    @app.get("/operations/testing", dependencies=[Depends(local_only)], response_class=HTMLResponse)
    def testing_view() -> str:
        return space_pages.testing(
            spaces.testing(service.database), operations.test_results(), BASE_STYLE
        )

    @app.get(
        "/operations/outcomes", dependencies=[Depends(local_only)], response_class=HTMLResponse
    )
    def outcomes_view(
        days: int = 7, version: str | None = None, show: str = "all", result: str | None = None
    ) -> str:
        if days not in (7, 30):
            raise HTTPException(status_code=422, detail="The period is 7 or 30 days.")
        found = spaces.production(service, days=days, version=version or None, show=show)
        return space_pages.production(found, BASE_STYLE, token=token, flash=result)

    @app.get("/operations/quality", dependencies=[Depends(local_only)], response_class=HTMLResponse)
    def quality_view(days: int = 7, result: str | None = None) -> str:
        if days not in (7, 30):
            raise HTTPException(status_code=422, detail="The period is 7 or 30 days.")
        found = spaces.quality(service, days=days)
        return space_pages.quality(found, BASE_STYLE, token=token, flash=result)

    # Operations monitoring plan (owner, 2026-12-03): pages renamed by the question they answer;
    # the old addresses still lead there.
    @app.get("/operations/production", dependencies=[Depends(local_only)])
    def production_moved(request: Request) -> RedirectResponse:
        query = request.url.query
        return RedirectResponse(
            "/operations/outcomes" + (f"?{query}" if query else ""), status_code=308
        )

    @app.get("/operations/ratings", dependencies=[Depends(local_only)])
    def ratings_moved() -> RedirectResponse:
        return RedirectResponse("/operations/quality#ratings", status_code=308)

    @app.get("/operations/health", dependencies=[Depends(local_only)], response_class=HTMLResponse)
    def health_view() -> str:
        return space_pages.health(spaces.health(service), BASE_STYLE)

    @app.get("/operations/statistics", dependencies=[Depends(local_only)])
    def statistics_moved() -> RedirectResponse:
        return RedirectResponse("/operations/testing", status_code=308)

    @app.get("/operations/insights", dependencies=[Depends(local_only)])
    def insights_moved() -> RedirectResponse:
        return RedirectResponse("/operations/outcomes", status_code=308)

    @app.get(
        "/operations/insights/weekly",
        dependencies=[Depends(local_only)],
        response_class=HTMLResponse,
    )
    def weekly_report(week: str | None = None) -> str:
        reports = SQLiteWeeklyReports(service.database)
        kept = reports.weeks()
        if week is None:
            report = kept[0] if kept else None
        else:
            report = reports.week(week)
            if report is None:
                raise HTTPException(status_code=404, detail="No report kept for that week.")
        from datetime import date as _date

        from wasel_runtime import insights, monitoring, weekly_review

        monday = (
            _date.fromisoformat(report["week"])
            if report is not None
            else insights.week_start(service.clock())
        )
        live = weekly_review.review(service, monday)
        try:
            alerts = monitoring.local_alerts(monitoring.service_numbers(service))
        except Exception:  # noqa: BLE001  the page still shows the review without the rules
            alerts = None
        return insights_page.weekly(report, kept, BASE_STYLE, live, alerts)

    @app.get("/operations/pulse", dependencies=[Depends(local_only)])
    def operations_pulse_view(response: Response) -> dict:
        # Lively plan L3: the page asks every 10 seconds while visible. Read-only.
        response.headers["Cache-Control"] = "no-store"
        return operations_pulse.pulse(service)

    def page_parts(request: Request) -> None:
        """Fonts and button script: also needed by the sign-in page, before anyone signs in."""
        if sessions is None:
            this_machine(request)
        else:
            _public_host(request, sessions)

    @app.get("/operations/assets/{name:path}", dependencies=[Depends(page_parts)])
    def operations_asset(name: str) -> Response:
        if name not in ASSETS:
            raise HTTPException(status_code=404, detail="Not found.")
        path = Path(__file__).with_name("static") / name
        return Response(
            path.read_bytes(),
            media_type=ASSETS[name],
            # Scripts change with a release; fonts and icons may stay a day.
            headers={"Cache-Control": "no-cache" if name.endswith(".js") else "max-age=86400"},
        )

    @app.get("/operations/lively.js", dependencies=[Depends(local_only)])
    def lively_script() -> Response:
        return Response(
            LIVELY_SCRIPT.read_text(encoding="utf-8"),
            media_type="text/javascript",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/operations/state", dependencies=[Depends(local_only)])
    def operations_state() -> dict:
        return operations.view()

    @app.post("/operations/actions", dependencies=[Depends(staff_only)])
    async def operations_action(request: Request):
        _same_origin(request)
        body = await request.body()
        if len(body) > 4000:
            raise HTTPException(status_code=413, detail="Too large.")
        form = {key: values[0] for key, values in parse_qs(body.decode()).items()}
        if not hmac.compare_digest(form.get("token", ""), token):
            raise HTTPException(status_code=403, detail="Reload the operations page.")
        try:
            outcome = await run_in_threadpool(
                operations.act,
                action_id=form.get("action_id", ""),
                actor=form.get("actor", ""),
                action=form.get("action", ""),
                target=form.get("target", "").strip(),
                detail=form.get("detail"),
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from None
        action = form.get("action", "")
        label = LABELS.get(action, "Action")
        message = f"{label}: {outcome['result']}"
        if action == "close_change_request" and outcome["result"] == "done":
            message = "Change request closed."
        message += " (already recorded)" if outcome["repeated"] else ""
        back = form.get("back")
        page = back if back in RETURN_PAGES else "/operations/system"
        return RedirectResponse(page + "?" + urlencode({"result": message}), status_code=303)

    if test_chat:
        _add_test_chat(app, service, channel, token, test_sender, local_only, sessions)
    else:
        _add_playground_off(app, local_only)
    if whatsapp is not None:
        _add_whatsapp(app, service, whatsapp)
    if frinzo is not None:
        _add_frinzo(app, service, frinzo)
    return app


def _add_frinzo(app, service, channel) -> None:
    """FZ3: Frinzo's events, checked by their signature instead of the channel secret."""
    from fastapi import BackgroundTasks

    header = channel.settings.signature_header

    @app.post("/integrations/frinzo/events")
    async def frinzo_event(request: Request, background: BackgroundTasks) -> dict:
        body = await request.body()
        if len(body) > 200_000:
            raise HTTPException(status_code=413, detail="Too large.")
        try:
            receipt = channel.receive(body, request.headers.get(header))
        except PermissionError:
            raise HTTPException(status_code=401, detail="Bad signature.") from None
        except ValueError:
            raise HTTPException(status_code=400, detail="Unreadable event.") from None
        # Saved before answering; handled after the answer, from the saved copy.
        background.add_task(channel.handle_saved, service)
        return receipt


MENU_TEXT = "What would you like to do?"


def _add_whatsapp(app, service, channel) -> None:
    """SV60: Meta's webhook for the WhatsApp test bridge."""
    import asyncio
    import json
    from decimal import Decimal, InvalidOperation

    from fastapi import BackgroundTasks
    from fastapi.responses import PlainTextResponse

    from wasel_core.domain.messaging import MessageChoice
    from wasel_runtime.channel import valid_signature
    from wasel_runtime.whatsapp import read_webhook

    settings = channel.settings
    menu = (
        MessageChoice(choice_id="wasel-menu:order", title="New order"),
        MessageChoice(choice_id="wasel-menu:pickup", title="Pickup"),
        MessageChoice(choice_id="wasel-menu:change", title="Change order"),
    )

    @app.get("/whatsapp/webhook", response_class=PlainTextResponse)
    def whatsapp_verify(request: Request) -> str:
        query = request.query_params
        if query.get("hub.mode") == "subscribe" and hmac.compare_digest(
            query.get("hub.verify_token", ""), settings.verify_token
        ):
            return query.get("hub.challenge", "")
        raise HTTPException(status_code=403, detail="Wrong verify token.")

    def handle(messages) -> None:
        for message in messages:
            try:
                if message.kind == "ask_menu":
                    asyncio.run(channel.send_note(message.phone, MENU_TEXT, menu))
                    continue
                if message.kind == "unsupported":
                    asyncio.run(
                        channel.send_note(
                            message.phone, "This test reads text, buttons and static location pins."
                        )
                    )
                    continue
                event = ChannelEvent(
                    sender=message.sender,
                    message_id=message.message_id,
                    kind=message.kind,
                    text=message.text if message.kind == "text" else "",
                    choice=message.choice,
                    menu=message.menu,
                    reply_to=message.reply_to,
                )
                deliver(service, event)
            except Exception:  # one bad message must not stop the others
                logging.getLogger("wasel.whatsapp").exception("WhatsApp message not handled")

    @app.post("/whatsapp/webhook")
    async def whatsapp_receive(request: Request, background: BackgroundTasks) -> dict:
        body = await request.body()
        if len(body) > 200_000:
            raise HTTPException(status_code=413, detail="Too large.")
        if not valid_signature(
            settings.app_secret, body, request.headers.get("x-hub-signature-256")
        ):
            raise HTTPException(status_code=401, detail="Bad signature.")
        try:
            messages = read_webhook(json.loads(body, parse_float=Decimal), channel.people)
        except (ValueError, InvalidOperation, AttributeError, TypeError):
            raise HTTPException(status_code=400, detail="Unreadable body.") from None
        # Answer Meta at once; the turn runs after the response (repeats are ignored by id).
        background.add_task(handle, messages)
        return {"received": len(messages)}


def _add_playground_off(app, local_only) -> None:
    from wasel_runtime import playground_page

    @app.get("/operations/playground", response_class=HTMLResponse)
    def playground_off(viewer: Annotated[access.Viewer, Depends(local_only)]) -> str:
        return playground_page.off(BASE_STYLE)


def _add_test_chat(app, service, channel, token, sender, local_only, sessions=None) -> None:
    from wasel_runtime import playground, playground_page, playground_stories
    from wasel_runtime.test_chat import TestChat
    from wasel_runtime.test_chat_page import render as render_chat

    if channel is None:
        raise ValueError("The test chat needs the local channel.")
    chat = TestChat(service, channel)
    keys = service.grader_keys
    Seen = Annotated[access.Viewer, Depends(local_only)]
    grader_controls = {"run_now", "advance"}  # plus "scenario", the page's one-click stories
    fresh: dict[str, tuple[str, str]] = {}  # staff and local runs: shop -> where "Start fresh" was

    def posted(
        request: Request, viewer: Seen, x_wasel_token: str | None = Header(default=None)
    ) -> None:
        _same_origin(request)
        if x_wasel_token is None or not hmac.compare_digest(x_wasel_token, token):
            # A page left open across a restart can retry this rejected action once.
            headers = (
                {"X-Wasel-Token": token, "Cache-Control": "no-store"} if x_wasel_token else None
            )
            raise HTTPException(
                status_code=403, detail="Reload the test chat page.", headers=headers
            )

    def _senders(found, sim_since) -> set[str]:
        return {s for _, s in playground.people(chat, found, sim_since) if s}

    def scope(viewer: access.Viewer, requested: str | None):
        """GA3: a grader works in the shop its session was given; staff may pick any shop, or
        none for the whole simulator. Returns the shop and where its view starts (wall clock,
        simulator clock)."""
        if not viewer.staff:
            found = playground.shop(service, viewer.shop)
            if found is None:
                raise HTTPException(status_code=403, detail="No shop for this session.")
            return found, viewer.since, viewer.sim_since
        if requested:
            found = playground.shop(service, requested)
            if found is None:
                raise HTTPException(status_code=404, detail="No such playground shop.")
            return (found, *fresh.get(found.merchant_id, (None, None)))
        return None, None, None

    @app.get("/test-chat", response_class=HTMLResponse)
    def test_chat_page(viewer: Seen):
        if not viewer.staff:
            return RedirectResponse("/operations/playground", status_code=303)
        return render_chat(token=token, sender=sender)

    @app.get("/operations/playground", response_class=HTMLResponse)
    def playground_view(
        request: Request, response: Response, viewer: Seen, shop: str | None = None
    ) -> str:
        shops = playground.shops(service)
        first = shops[0].merchant_id if shops and viewer.staff else None
        preference = "wasel-playground-shop"
        previous = unquote(request.cookies.get(preference, "")) if viewer.staff else None
        if any(s.merchant_id == previous for s in shops):
            first = previous
        chosen, since, _ = scope(viewer, shop or first)
        if viewer.staff and shop and shop != previous:
            response.set_cookie(
                preference,
                quote(shop, safe=""),
                path="/operations/playground",
                httponly=True,
                secure=_secure(request),
                samesite="lax",
            )
        return playground_page.render(
            chosen,
            shops if viewer.staff else [],
            token=token,
            base_style=BASE_STYLE,
            coordination=service.coordinator is not None,
            since=since,
            model_key=(keys.status(viewer.model_lease) if keys and not viewer.staff else None),
        )

    @app.post("/operations/playground/model-key", dependencies=[Depends(posted)])
    async def playground_model_key(request: Request, viewer: Seen):
        if keys is None or viewer.staff or not viewer.model_lease:
            raise HTTPException(status_code=403, detail="Open the grader Playground to use a key.")
        raw = await request.body()
        if len(raw) > 512:
            raise HTTPException(status_code=422, detail="Paste an OpenRouter API key.")
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeError):
            body = None
        key = body.get("key") if isinstance(body, dict) else None
        if (
            not isinstance(body, dict)
            or "key" not in body
            or (key is not None and not isinstance(key, str))
        ):
            raise HTTPException(status_code=422, detail="Paste an OpenRouter API key.")
        if key is not None:
            key = key.strip()
            if not grader_keys.KEY_FORMAT.fullmatch(key):
                raise HTTPException(status_code=422, detail="Paste an OpenRouter API key.")
            status = await run_in_threadpool(service.model_readiness.probe, key)
            if status != "ready":
                message = {
                    "key_rejected": "OpenRouter rejected this key. Check it or create a new one.",
                    "credits_needed": "This key has run out of credit. "
                    "Check your OpenRouter balance and key limit.",
                }.get(status, "The model could not answer right now. Please try again.")
                raise HTTPException(status_code=422, detail=message)
        if not keys.set_key(viewer.model_lease, key):
            raise HTTPException(status_code=401, detail="Your session ended. Sign in again.")
        return JSONResponse({"personal": key is not None}, headers={"Cache-Control": "no-store"})

    @app.get("/test-chat/state")
    def test_chat_state(viewer: Seen, sender: str, shop: str | None = None) -> dict:
        if not 0 < len(sender) <= 200:
            raise HTTPException(status_code=422, detail="Choose who is writing.")
        found, since, sim_since = scope(viewer, shop)
        with service.shop_clock(found.merchant_id if found else None):
            if found is not None and sender not in _senders(found, sim_since):
                raise HTTPException(status_code=403, detail="That person is not in your shop.")
            return chat.state(sender, found, since, sim_since)

    @app.post("/test-chat/event", dependencies=[Depends(posted)])
    def test_chat_event(viewer: Seen, event: ChannelEvent, shop: str | None = None) -> dict:
        found, _, sim_since = scope(viewer, shop)
        with service.shop_clock(found.merchant_id if found else None):
            if found is not None and (
                event.sender not in _senders(found, sim_since)
                or event.kind not in ("text", "tap", "menu")
            ):
                raise HTTPException(status_code=403, detail="That person is not in your shop.")
            if event.message_id.startswith(grader_keys.PREFIX):
                raise HTTPException(status_code=422, detail="Invalid message ID.")
            visible_shop = found.merchant_id if found and service.playground_clocks else None
            if event.kind in ("text", "tap"):
                chat.typed(
                    event.sender,
                    event.text or f"[{event.choice}]",
                    event.message_id,
                    shop=visible_shop,
                )
            elif event.kind == "menu":
                chat.typed(
                    event.sender, f"[menu: {event.menu}]", event.message_id, shop=visible_shop
                )
            if keys is not None and viewer.model_lease and not viewer.staff:
                incoming = replace(
                    event.incoming(),
                    dedupe_key=f"{grader_keys.PREFIX}{viewer.model_lease}:{event.message_id}",
                )
                return {"route": service.receive(incoming).route}
            return {"route": deliver(service, event).route}

    @app.post("/test-chat/control", dependencies=[Depends(posted)])
    def test_chat_control(viewer: Seen, body: dict, shop: str | None = None) -> dict:
        found, _, sim_since = scope(viewer, shop)
        action = str(body.get("action", ""))

        def start_story(name, story=None):
            if not viewer.staff:  # a grader handles one order at a time (owner, 2026-12-04)
                playground.set_aside(chat.service, found.merchant_id)
            if keys is not None and viewer.model_lease and not viewer.staff:
                with keys.scope(viewer.model_lease) as active:
                    if not active:
                        raise HTTPException(
                            status_code=401, detail="Your session ended. Sign in again."
                        )
                    return playground.scenario(chat, found, name, story=story)
            return playground.scenario(chat, found, name, story=story)

        with service.shop_clock(found.merchant_id if found else None):
            try:
                if found is None:
                    return {"result": chat.control(action, body)}
                if action == "own_check" or (action == "scenario" and body.get("name") == "own"):
                    own, problems = playground_stories.check(body.get("story"))
                    if own is None:
                        raise ValueError("\n".join(problems))
                    if action == "own_check":
                        return {"own": own}
                    return start_story("own", own["start"]) | {"own": own}
                if action == "scenario":
                    return start_story(str(body.get("name", "")))
                if action == "delivered":
                    return playground.mark_delivered(
                        chat,
                        found,
                        str(body.get("number", ""))[:200],
                        since=sim_since if not viewer.staff else None,
                    )
                if action not in grader_controls:
                    raise ValueError("That control is not part of the playground.")
                return {"result": chat.control(action, body, partition=viewer.model_lease)}
            except ValueError as error:
                raise HTTPException(status_code=422, detail=str(error)) from None

    @app.post("/operations/playground/fresh", dependencies=[Depends(posted)])
    def playground_fresh(request: Request, viewer: Seen, shop: str | None = None):
        """Start fresh: a grader gets the next free shop and a clean view; staff and local runs
        keep the shop and hide what happened in it before now."""
        if viewer.staff or sessions is None:
            found, *_ = scope(viewer, shop)
            if found is None:
                raise HTTPException(status_code=422, detail="Choose a shop.")
            with service.shop_clock(found.merchant_id):
                fresh[found.merchant_id] = (
                    datetime.now(UTC).isoformat(),
                    service.clock().isoformat(),
                )
            return {"shop": found.merchant_id}
        if viewer.shop:  # the grader leaves this shop: its open cases stop (2026-12-04)
            with service.shop_clock(viewer.shop):
                playground.set_aside(service, viewer.shop, playground.SESSION_ENDED)
        if keys is None:
            leased = playground.lease(service, viewer.name)
            identifier = None
        else:
            assigned = keys.allocate(
                lambda used: playground.lease(service, viewer.name, exclude=used),
                viewer.model_lease,
            )
            if assigned is None:
                raise HTTPException(
                    status_code=409, detail="No other practice shop is free right now."
                )
            identifier, leased = assigned
        if leased is None:
            raise HTTPException(status_code=422, detail="No playground shop is set up.")
        new_shop, since, sim_since = leased
        renewed = access.Viewer(viewer.name, viewer.role, new_shop, since, sim_since, identifier)
        response = JSONResponse({"shop": new_shop})
        response.set_cookie(
            access.COOKIE,
            sessions.issue(renewed),
            max_age=3600 * sessions.settings.session_hours,
            httponly=True,
            secure=_secure(request),
            samesite="lax",
        )
        return response
