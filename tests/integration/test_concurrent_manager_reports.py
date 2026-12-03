"""Offline checks for the approved Three reports, one manager card."""

import asyncio
from datetime import timedelta
from uuid import uuid4

import investigation_support as support
import pytest
from test_investigation_agent import Models, Script, step

from wasel_core.adapters.recording_messaging import RecordingMessagingAdapter
from wasel_core.coordination.routing import ReplyRouter
from wasel_core.domain.coordination import CaseProposal, InboundMessage, OutboundMessage
from wasel_core.domain.logistics import ParcelHolder
from wasel_core.domain.messaging import MessageRecipient
from wasel_core.domain.policy import BranchRecipient
from wasel_core.memory.coordination import SQLiteCoordinationStore
from wasel_runtime.settings import FilePolicy

MERCHANT = support.MERCHANT
TRIPOLI = "branch-tripoli"
MANAGER = MessageRecipient(channel="whatsapp", recipient_reference="synthetic:manager-tripoli")
STAFF = MessageRecipient(channel="whatsapp", recipient_reference="synthetic:staff-tripoli")
WAREHOUSE = ParcelHolder(kind="branch", reference=TRIPOLI, display_name="Tripoli warehouse")
OFFICE = ParcelHolder(kind="virtual", reference="tripoli-office", display_name="Virtual Driver")
CUSTOMERS = ("Nada", "Sami", "Rima")
PLANS = (
    "Send Hassan on Saturday at 17:00.",
    "Send Omar on Saturday at 18:00.",
    "Send Fadi on Monday at 11:00.",
)
REVISION = "Send Ali on Saturday at 18:00."
CLARIFY_REVISION = "The 17:00 plan is gone. Approve Ali for Saturday at 18:00?"


def driver(name):
    return ParcelHolder(kind="person", reference=f"tripoli-{name.lower()}", display_name=name)


class Reports:
    def __init__(self, company, store, policy):
        self.company, self.store = company, store
        self.models = Models()
        self.models.m["decide"].default = step("wait")
        writer = self.models.m["write_message"]
        writer.default = lambda _: {
            "text": writer.seen[-1]["need"],
            "arabic_text": "يرجى تأكيد الموعد.",
        }
        self.router = Script()
        self.coordinator = self.models.factory(
            store, RecordingMessagingAdapter(), company, policy, company.state.now
        )
        self.coordinator.router = ReplyRouter(self.router, agreeing_tries=3)
        self.day = support.story_day(company.state.now() + timedelta(days=3))
        self.numbers = tuple(company.state.add_portal_order(MERCHANT) for _ in PLANS)

    def move_to(self, spec):
        support._move_to(self.company, support.story_moment(self.day, spec))

    def add_step(self, index, status, holder, *, reason=None):
        return self.company.coordination.add_step(
            self.numbers[index], status, holder=holder, reason=reason, branch_id=TRIPOLI
        )

    async def open(self):
        for index, (number, customer, name) in enumerate(
            zip(self.numbers, CUSTOMERS, ("Hassan", "Omar", "Fadi"), strict=True)
        ):
            self.company.coordination.set_delivery_branch(number, TRIPOLI)
            self.company.coordination.set_order_details(
                number, support.BASE_DETAILS | {"customer_name": customer, "address": "Tripoli"}
            )
            delay, cancel = (
                ("Request Postpone طلب تأجيل", "Numerous Postpone تأجيل أكثر من مرة")
                if index == 2
                else ("No Answer لم يرد", "لم يرد اكثر من مرة")
            )
            for spec in ("-3 16:00", "-1 16:00"):
                self.company.coordination.add_step(
                    number,
                    "Delayed",
                    holder=driver(name),
                    reason=delay,
                    branch_id=TRIPOLI,
                    at=support.story_moment(self.day, spec),
                )
            self.company.coordination.add_step(
                number,
                "In Warehouse",
                holder=WAREHOUSE,
                branch_id=TRIPOLI,
                at=support.story_moment(self.day, "-1 17:00"),
            )
            self.move_to(f"0 09:{index * 10:02}")
            self.add_step(index, "Request Cancel", OFFICE, reason=cancel)
            self.company.coordination.reject_cancellation(
                number, "Keep the order. The customer can receive it.", support.CONTACTS["merchant"]
            )
        opened = await self.coordinator.poll_rejections(MERCHANT)
        by_number = {case.company_order_number: case for case in opened}
        assert set(by_number) == set(self.numbers)
        self.cases = tuple(by_number[number] for number in self.numbers)
        for index, (plan, time) in enumerate(zip(PLANS, ("10:00", "10:12", "10:27"), strict=True)):
            self.move_to(f"0 {time}")
            await self.report(index, plan, "The merchant still wants delivery.")
        self.thread = self.store.find_thread(MANAGER)
        assert {
            case.case_id for case in self.store.open_cases_for_thread(self.thread.thread_id)
        } == {case.case_id for case in self.cases}

    async def report(self, index, plan, facts):
        # Stage report writing as a fixture. A normal wake sends the saved report and starts
        # the manager's wait through the same path that resumes an unsent report.
        case = self.cases[index]
        proposal = self.store.save_proposal(
            MERCHANT,
            CaseProposal(
                case_id=case.case_id,
                text=f"{facts} Approve this dispatch? {plan}",
                what_happened=facts,
                proposed_solution=plan,
                claim_ids=(),
                created_at=self.company.state.now(),
            ),
        )
        assert await self.coordinator.wake_for_order_change(MERCHANT, self.numbers[index])
        thread = self.store.find_thread(MANAGER)
        sent = self.store.outbound_by_key(thread.thread_id, f"proposal:{proposal.proposal_id}")
        assert sent.state == "sent"
        assert self.store.message_case_ids(sent.message_id) == {case.case_id}

    async def reply(self, text, *, target=None, held=None, read=None, reply_to=None):
        routing_reply = {"unclear": target is None, "spans": []}
        if target is not None:
            routing_reply["spans"].append(
                {
                    "case_id": str(self.cases[target].case_id),
                    "order_number": self.numbers[target],
                    "exact_words": held if held is not None else text,
                    "source": "held" if held is not None else "current",
                }
            )
        # The production router may skip the model with one waiting case. A default is
        # scoped to this reply so such a shortcut cannot leave stale scripts queued.
        self.router.default = routing_reply
        if read is not None:
            self.models.queue("read_decision", read)
        dedupe = str(uuid4())
        result = await self.coordinator.receive(MANAGER, text, dedupe_key=dedupe, reply_to=reply_to)
        (message,) = [
            message
            for message in self.store.thread_messages(self.thread.thread_id)
            if isinstance(message, InboundMessage) and message.dedupe_key == dedupe
        ]
        expected = () if target is None else (self.cases[target].case_id,)
        assert result.status == ("which_order" if target is None else "attached")
        assert result.case_ids == expected
        assert self.store.message_case_ids(message.message_id) == set(expected)
        assert message.reply_to == reply_to and message.choice is None
        assert not self.models.m["read_decision"].replies
        return message

    def proposals(self, index):
        return self.store.case_proposals(MERCHANT, self.cases[index].case_id)

    def states(self):
        return tuple(tuple(p.state for p in self.proposals(index)) for index in range(3))

    def notices(self):
        return tuple(
            tuple(
                message
                for message in self.store.case_messages(MERCHANT, case.case_id)
                if isinstance(message, OutboundMessage)
                and message.thread_id != self.thread.thread_id
            )
            for case in self.cases
        )

    def closed(self):
        return tuple(
            not self.store.load_case(MERCHANT, case.case_id).is_open for case in self.cases
        )

    async def approve(self, index, text, plan, *, held=None):
        before = self.notices()
        read = approval_read(text, plan)
        message = await self.reply(text, target=index, held=held, read=read)
        reader = self.models.m["read_decision"].seen[-1]
        # A clarified reply is read with the saved words it settles.
        expected = text if held is None else f"{held}\n{text}"
        assert reader["manager_reply"] == expected and plan in reader["report"]
        decision = self.proposals(index)[-1]
        assert decision.state == "approved" and decision.decision_message_id == message.message_id
        after = self.notices()
        for other in range(3):
            if other == index:
                sent = after[other][len(before[other]) :]
                assert sent and any(read["what_happens"] in item.request.text for item in sent)
            else:
                assert after[other] == before[other]
        assert self.closed() == (False, False, False)
        return decision

    async def approve_first_and_revise(self, *, held=None, revision=REVISION):
        number = self.numbers[0]
        self.move_to("0 10:33")
        old = await self.approve(
            0, f"For {number}, yes, send Hassan on Saturday at 17:00.", PLANS[0], held=held
        )
        assert self.states() == (("approved",), ("pending",), ("pending",))
        self.move_to("0 11:15")
        await self.report(
            0, revision, "Hassan cannot take the parcel. Ali and the customer confirmed a retry."
        )
        assert self.states() == (("approved", "pending"), ("pending",), ("pending",))
        assert self.proposals(0)[0] == old
        return old

    async def company_update(self, index, status, name):
        recorded = self.add_step(index, status, driver(name))
        delivered = status == "Delivered"
        self.models.queue(
            "read_decision_step",
            {
                "done": delivered,
                "step_sequence": recorded.sequence if delivered else None,
                "why": "Delivery is recorded." if delivered else "The parcel is only dispatched.",
            },
        )
        assert await self.coordinator.wake_for_order_change(MERCHANT, self.numbers[index])
        assert not self.models.m["read_decision_step"].replies
        return recorded


def approval_read(text, plan):
    return {
        "kind": "approve",
        "quote": text,
        "what_happens": plan.replace("Send ", "The branch sends "),
    }


@pytest.fixture
def reports(company, database, simulator_settings):
    policy = (
        FilePolicy(simulator_settings)
        .get_policy()
        .model_copy(
            update={
                "branch_managers": (BranchRecipient(branch_id=TRIPOLI, recipient=MANAGER),),
                "branch_staff": (BranchRecipient(branch_id=TRIPOLI, recipient=STAFF),),
            }
        )
    )
    board = Reports(company, SQLiteCoordinationStore(database), policy)
    try:
        asyncio.run(board.open())
        yield board
    finally:
        board.coordinator.close()


def test_three_reports_follow_plain_text_approvals_with_scripted_model_reads(reports):
    async def exercise():
        reports.move_to("0 10:31")
        assert reports.states() == (("pending",),) * 3
        before = reports.notices()
        held = await reports.reply("Yes.")
        pending, candidates = reports.store.pending_hold(reports.thread.thread_id)
        assert pending.message_id == held.message_id
        assert set(candidates) == {case.case_id for case in reports.cases}
        assert reports.states() == (("pending",),) * 3
        assert reports.notices() == before
        assert not reports.models.m["read_decision"].seen
        question = reports.store.thread_messages(reports.thread.thread_id)[-1].request.text
        assert "which order did you mean" in question
        assert all(number in question for number in reports.numbers)
        routing = reports.router.seen[0]["eligible_cases"]
        assert {item["customer_name"] for item in routing} == set(CUSTOMERS)
        plans_by_order = dict(zip(reports.numbers, PLANS, strict=True))
        for item in routing:
            assert (
                plans_by_order[item["order_number"]]
                in (item["conversation_with_this_person"][-1]["we_said"])
            )

        old = await reports.approve_first_and_revise(held=held.text)
        assert reports.store.pending_hold(reports.thread.thread_id) is None
        assert reports.store.message_case_ids(held.message_id) == {reports.cases[0].case_id}
        first, second, _ = reports.numbers
        before = reports.notices()
        stale = f"Yes to Hassan at 17:00 on {first}."
        await reports.reply(
            stale, target=0, read={"kind": "unclear", "question_to_manager": CLARIFY_REVISION}
        )
        assert reports.states() == (("approved", "pending"), ("pending",), ("pending",))
        assert reports.notices() == before
        clarification = reports.store.thread_messages(reports.thread.thread_id)[-1].request.text
        assert CLARIFY_REVISION in clarification

        await reports.approve(1, f"{second} first. Yes, send Omar at 18:00 Saturday.", PLANS[1])
        assert reports.states() == (("approved", "pending"), ("approved",), ("pending",))
        await reports.approve(0, f"Yes, use Ali at 18:00 Saturday for {first}.", REVISION)
        assert reports.states() == (("approved", "approved"), ("approved",), ("pending",))
        assert reports.proposals(0)[0] == old
        await reports.approve(2, "Yes, send Fadi with Rima's parcel on Monday at 11:00.", PLANS[2])
        assert reports.states() == (("approved", "approved"), ("approved",), ("approved",))

        for index, name, status, when, closed in (
            (1, "Omar", "Picked Up", "2 15:30", (False, False, False)),
            (0, "Ali", "Picked Up", "2 16:00", (False, False, False)),
            (1, "Omar", "Delivered", "2 18:00", (False, True, False)),
            (0, "Ali", "Delivered", "2 18:10", (True, True, False)),
            (2, "Fadi", "Picked Up", "4 09:00", (True, True, False)),
            (2, "Fadi", "Delivered", "4 11:00", (True, True, True)),
        ):
            reports.move_to(when)
            recorded = await reports.company_update(index, status, name)
            assert reports.closed() == closed
            if status == "Delivered":
                case = reports.store.load_case(MERCHANT, reports.cases[index].case_id)
                assert f"company step {recorded.sequence}" in case.closure_reason

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "reference", ["words", "reply-to", "driver"], ids=["words", "whatsapp", "driver"]
)
def test_explicit_old_plan_cannot_approve_a_revision_even_if_the_reader_is_wrong(
    reports, reference
):
    async def exercise():
        revision = REVISION.replace("18:00", "17:00") if reference == "driver" else REVISION
        old = await reports.approve_first_and_revise(revision=revision)
        before = reports.notices()
        reply_to = None
        if reference == "reply-to":
            sent = reports.store.outbound_by_key(
                reports.thread.thread_id, f"proposal:{old.proposal_id}"
            )
            reply_to = sent.send_result.provider_reference
            stale = "Yes."
        elif reference == "driver":
            stale = f"Yes to Hassan on {reports.numbers[0]}."
        else:
            stale = f"Yes to Hassan at 17:00 on {reports.numbers[0]}."
        await reports.reply(stale, target=0, read=approval_read(stale, revision), reply_to=reply_to)
        assert reports.proposals(0)[0] == old
        assert reports.states() == (("approved", "pending"), ("pending",), ("pending",))
        reader = reports.models.m["read_decision"].seen[-1]
        assert reader["manager_reply"] == stale and revision in reader["report"]
        assert reports.notices() == before
        clarification = reports.store.thread_messages(reports.thread.thread_id)[-1].request.text
        assert "earlier plan" in clarification and revision in clarification

    asyncio.run(exercise())


@pytest.mark.parametrize("number_format", ["full", "playground", "playground_in_approval"])
def test_a_bare_order_number_settles_a_held_reply_without_the_router(reports, number_format):
    async def exercise():
        reports.move_to("0 10:31")
        held = await reports.reply("Yes.")
        asked = len(reports.router.seen)
        second = reports.numbers[1]
        if number_format != "full":
            second = "#" + second.rsplit("-", 1)[-1]
        if number_format == "playground_in_approval":
            second = f"Yes, for order {second}. {PLANS[1]}"
        # The live play: the manager answers "which order?" with just the number, among three.
        reports.models.queue("read_decision", approval_read("Yes.", PLANS[1]))
        result = await reports.coordinator.receive(MANAGER, second, dedupe_key=str(uuid4()))
        assert result.status == "attached" and result.case_ids == (reports.cases[1].case_id,)
        assert len(reports.router.seen) == asked
        assert reports.store.pending_hold(reports.thread.thread_id) is None
        assert reports.store.message_case_ids(held.message_id) == {reports.cases[1].case_id}
        assert reports.models.m["read_decision"].seen[-1]["manager_reply"] == f"Yes.\n{second}"
        assert reports.states() == (("pending",), ("approved",), ("pending",))

    asyncio.run(exercise())


def test_a_conflicting_playground_order_number_does_not_settle_a_held_reply(reports):
    async def exercise():
        reports.move_to("0 10:31")
        first, second, _ = ("#" + number.rsplit("-", 1)[-1] for number in reports.numbers)
        held = await reports.reply(f"Yes, for {first}.")
        await reports.reply(second)
        assert reports.store.message_case_ids(held.message_id) == set()
        assert reports.states() == (("pending",), ("pending",), ("pending",))

    asyncio.run(exercise())


def test_a_tap_answers_the_newest_held_reply(reports):
    async def exercise():
        reports.move_to("0 10:31")
        older = await reports.reply("Yes.")
        newer = await reports.reply("Fine, go ahead.")
        target = reports.cases[2]
        reports.models.queue("read_decision", approval_read("Fine, go ahead.", PLANS[2]))
        result = await reports.coordinator.receive(
            MANAGER, "Order 3", dedupe_key=str(uuid4()), choice=str(target.case_id)
        )
        assert result.status == "attached" and result.case_ids == (target.case_id,)
        assert reports.store.message_case_ids(newer.message_id) == {target.case_id}
        assert reports.store.message_case_ids(older.message_id) == set()
        pending, _ = reports.store.pending_hold(reports.thread.thread_id)
        assert pending.message_id == older.message_id
        reply = reports.models.m["read_decision"].seen[-1]["manager_reply"]
        assert reply == "Fine, go ahead.\nOrder 3"

    asyncio.run(exercise())


def test_the_manager_never_gets_the_order_details_check(reports):
    async def exercise():
        reports.move_to("0 10:31")
        await reports.reply(
            f"Not sure about {reports.numbers[0]}.",
            target=0,
            read={"kind": "unclear", "question_to_manager": "What should happen?"},
        )
        asked = reports.store.thread_messages(reports.thread.thread_id)[-1].request.text
        assert "What should happen?" in asked
        assert "Please check the order details" not in asked

    asyncio.run(exercise())


def test_a_tap_pointing_at_an_earlier_question_answers_that_reply(reports):
    async def exercise():
        reports.move_to("0 10:31")
        older = await reports.reply("Yes.")
        newer = await reports.reply("Fine, go ahead.")
        (question,) = [
            message
            for message in reports.store.thread_messages(reports.thread.thread_id)
            if isinstance(message, OutboundMessage)
            and message.dedupe_key.startswith(f"which:{older.message_id}:")
        ]
        target = reports.cases[0]
        reports.models.queue("read_decision", approval_read("Yes.", PLANS[0]))
        result = await reports.coordinator.receive(
            MANAGER,
            "Order 1",
            dedupe_key=str(uuid4()),
            choice=str(target.case_id),
            reply_to=question.send_result.provider_reference,
        )
        assert result.case_ids == (target.case_id,)
        assert reports.store.message_case_ids(older.message_id) == {target.case_id}
        pending, _ = reports.store.pending_hold(reports.thread.thread_id)
        assert pending.message_id == newer.message_id

    asyncio.run(exercise())
