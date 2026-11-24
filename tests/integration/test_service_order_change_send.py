# ruff: noqa: F811  (the shared `world` fixture is imported, then used as a parameter)
"""Order changes step 4: sending the confirmed change in the background (AM1, AM7; assumed
against the simulator, T003). Scripted model answers, the local simulator and real SQLite;
no model calls."""

from types import SimpleNamespace

from test_service_order_change_chat import (  # noqa: F401  (pytest fixture)
    picked,
    staff_requests,
    world,
)

from wasel_core.conversation.topics import TopicKind
from wasel_core.domain.logistics import ParcelHolder
from wasel_core.domain.order_change import OpenOrdersRequest, OrderChange
from wasel_runtime.change_jobs import CHANGED_MEANWHILE, DONE, NOT_SENT, UNCONFIRMED

DRIVER = ParcelHolder(kind="person", reference="synthetic:driver", display_name="Driver")
MOVE = "Ahmad moved, deliver to Achrafieh, Sassine street"


def first_line(text):
    return text.splitlines()[0]


def company_address(world, account):
    listed = world.company.list_open_orders(OpenOrdersRequest(account_context=account))
    import asyncio

    return [o.details.address for o in asyncio.run(listed).orders]


def account(world):
    import asyncio

    from test_service import MERCHANT

    return asyncio.run(world.service._account_context(MERCHANT))


def confirmed(world, *, parcels=1):
    """Pick Ahmad's order, move it and say yes; nothing is sent until the worker runs."""
    picked(world, parcels=parcels)
    world.send(MOVE)
    world.send("Yes")
    return world.texts()[-1]


def jobs(world):
    return world.service.change_jobs.jobs()


def test_yes_queues_the_change_and_the_worker_sends_it_once(world):
    said = confirmed(world)
    assert "Done" not in said and world.active() is None
    assert company_address(world, account(world)) == ["Hamra"]  # nothing sent during the chat
    world.service.work_once()
    done = world.texts()[-1]
    assert first_line(DONE).format(name="Ahmad") in done
    assert "Address: Achrafieh, Sassine street (was: Hamra)" in done
    assert company_address(world, account(world)) == ["Achrafieh, Sassine street"]
    world.service.work_once()
    assert world.texts()[-1] == done  # no second send, no second message
    assert [job["phase"] for job in jobs(world)] == ["done"]


def test_an_order_picked_up_after_the_yes_is_not_sent(world):
    confirmed(world)
    number = jobs(world)[0]["order_number"]
    world.company.coordination.add_step(number, "New Order", holder=DRIVER)
    world.company.coordination.add_step(number, "Picked Up", holder=DRIVER)
    world.service.work_once()
    said = world.texts()[-1]
    assert first_line(NOT_SENT).format(name="Ahmad", status="Picked Up") in said
    assert "passed your request to our team" in said
    assert company_address(world, account(world)) == ["Hamra"]  # nothing was sent
    assert staff_requests(world) == [("Picked Up", MOVE + "\nYes")]


def test_a_pick_past_new_order_passes_her_typed_words_to_staff(world):
    number = world.order()
    world.company.coordination.add_step(number, "New Order", holder=DRIVER)
    world.company.coordination.add_step(number, "Picked Up", holder=DRIVER)
    world.send(menu=TopicKind.CHANGE)
    world.send(MOVE)
    world.send("1")
    assert "passed your request to our team" in world.texts()[-1]
    assert staff_requests(world) == [("Picked Up", MOVE)]


def test_not_sent_goes_to_staff_with_her_words_when_a_staff_hook_is_set(world):
    staff = []
    confirmed(world)
    world.service.change_jobs.staff = lambda **request: staff.append(request)
    number = jobs(world)[0]["order_number"]
    world.company.coordination.add_step(number, "New Order", holder=DRIVER)
    world.company.coordination.add_step(number, "Picked Up", holder=DRIVER)
    world.service.work_once()
    assert staff[0]["order_number"] == number and staff[0]["status"] == "Picked Up"
    assert MOVE in staff[0]["merchant_words"]
    assert "passed your request to our team" in world.texts()[-1]


def test_a_detail_changed_meanwhile_stops_the_send(world):
    confirmed(world)
    job = jobs(world)[0]
    import asyncio
    from datetime import UTC, datetime
    from uuid import uuid4

    from wasel_core.domain.order_change import CompanyOrderChangeRequest

    context = account(world)
    asyncio.run(
        world.company.change_order(
            CompanyOrderChangeRequest(
                company_order_number=job["order_number"],
                account_context=context,
                change=OrderChange(customer_phone="+96171999999"),
                change_reference=uuid4(),
                confirmed_by=context.actor_id,
                confirmed_at=datetime.now(UTC),
            )
        )
    )
    world.service.work_once()
    assert first_line(CHANGED_MEANWHILE).format(name="Ahmad") in world.texts()[-1]
    assert company_address(world, context) == ["Hamra"]


def test_a_refused_change_says_why_and_nothing_changed(world):
    confirmed(world)
    world.company = world.company.for_scenario("change_rejected")
    world.build()
    world.service.work_once()
    said = world.texts()[-1]
    assert "The company refused the change" in said and "Nothing was changed" in said
    assert "Change an order" in said


def test_a_failed_send_says_nothing_changed(world):
    confirmed(world)
    world.company = world.company.for_scenario("change_failed")
    world.build()
    world.service.work_once()
    assert "Sending the change failed" in world.texts()[-1]


def test_an_unclear_send_is_looked_up_on_the_next_pass_never_resent(world):
    confirmed(world)
    real = world.company
    world.company = real.for_scenario("change_lost_reply")
    world.build()
    world.service.work_once()
    assert first_line(UNCONFIRMED) in world.texts()[-1]
    world.company = real
    world.build()
    world.service.change_jobs.lookup_wait_seconds = 0  # the check runs on this pass
    world.service.work_once()
    assert "Address: Achrafieh, Sassine street (was: Hamra)" in world.texts()[-1]
    assert [job["phase"] for job in jobs(world)] == ["done"]


def test_still_unclear_after_the_lookup_stops_for_a_manual_check(world):
    confirmed(world)
    real = world.company
    unavailable = real.for_scenario("unavailable")

    class LostSend:  # the order can be read, but the send's outcome is unknown
        def __getattr__(self, name):
            return getattr(real, name)

        async def change_order(self, request):
            return await unavailable.change_order(request)

    world.company = LostSend()
    world.build()
    world.service.work_once()  # unknown: nothing applied
    assert first_line(UNCONFIRMED) in world.texts()[-1]
    world.company = real
    world.build()
    world.service.change_jobs.lookup_wait_seconds = 0  # the check runs on this pass
    world.service.work_once()  # lookup: no record, inconclusive
    assert "manual check" in world.texts()[-1]
    assert jobs(world)[0]["phase"] == "blocked"
    assert company_address(world, account(world)) == ["Hamra"]


def test_a_crash_while_sending_is_looked_up_not_resent(world):
    confirmed(world)
    real = world.company
    calls = SimpleNamespace(n=0)

    class CrashAfterSending:
        def __getattr__(self, name):
            return getattr(real, name)

        async def change_order(self, request):
            calls.n += 1
            await real.change_order(request)
            raise RuntimeError("process died after the company applied the change")

    world.company = CrashAfterSending()
    world.build()
    world.service.work_once()
    assert jobs(world)[0]["phase"] == "sending"
    world.company = real
    world.build()
    world.service.change_jobs.lookup_wait_seconds = 0  # the check runs on this pass
    world.service.work_once()
    assert calls.n == 1
    assert "Address: Achrafieh, Sassine street (was: Hamra)" in world.texts()[-1]


def test_an_arabic_change_gets_an_arabic_result(world):
    picked(world)
    world.send("غيّر العنوان: الحمرا، شارع بلس")
    world.send("نعم")
    world.service.work_once()
    said = world.texts()[-1]
    assert "تم تعديل طلب Ahmad:" in said and "(كان: Hamra)" in said
    assert "تم. تم" not in said  # the live check showed it twice


def stopped_changes(world):
    from wasel_runtime.operations import Operations

    return Operations(world.service).view()["stopped_changes"]


def test_a_manual_check_is_listed_on_the_operations_page(world):
    from wasel_runtime.operations import Operations
    from wasel_runtime.operations_page import render, render_home

    test_still_unclear_after_the_lookup_stops_for_a_manual_check(world)
    [row] = stopped_changes(world)
    assert row["reason"] == "unverified" and "manual check" in row["explanation"]
    assert row["customer"] == "Ahmad" and MOVE in row["words"]
    assert row["changes"] == ["Address: Achrafieh, Sassine street (was: Hamra)"]
    assert row["message"] is None
    page = render(Operations(world.service).view(), token="t")
    assert "<h2 id='stopped-changes'>Stopped order changes</h2>" in page
    assert "Achrafieh, Sassine street (was: Hamra)" in page
    home = render_home(Operations(world.service).view())
    assert "#stopped-changes'>Stopped order changes (1)" in home


def test_an_unconfirmed_result_message_is_listed_with_its_text_and_never_resent(world):
    confirmed(world)

    class Unconfirmed:
        def report_result(self, *args, **kwargs):
            raise ConnectionError("channel did not answer")

    world.service.change_jobs.results = Unconfirmed()
    world.service.work_once()
    assert jobs(world)[0]["phase"] == "blocked"
    [row] = stopped_changes(world)
    assert row["reason"] == "message_unconfirmed" and row["error"] is None
    assert first_line(DONE).format(name="Ahmad") in row["message"]
    world.service.work_once()  # a blocked job stays put: no resend
    assert len(stopped_changes(world)) == 1


def test_a_finished_change_is_not_listed(world):
    confirmed(world)
    world.service.work_once()
    assert stopped_changes(world) == []
