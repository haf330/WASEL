"""M117 reply attribution before any model: taps, reply-to, the one waiting case. Scripted."""

import asyncio
import re

import investigation_support as tool
import pytest
from test_investigation_agent import Models, ask, step

from wasel_core.domain.coordination import OutboundMessage, OutboundState
from wasel_core.domain.messaging import MessageSendResult, MessageStatus
from wasel_core.domain.order_references import order_label
from wasel_core.domain.records import utc_now

MERCHANT = tool.MERCHANT
HELD = "they will be home"


@pytest.fixture
def play(tmp_path):
    models = Models()
    models.m["decide"].default = step("wait")
    play = tool.CasePlay(tool.find_case("no-answer-bad-hour"), tmp_path / "state", models.factory)
    play.add_second(tool.find_case("refused-really-postponed"))
    models.queue(
        "decide",
        step("ask", ask=[ask("merchant", "What did the customer say?")]),
        step("wait"),
        step("ask", ask=[ask("merchant", "What did the customer say?")]),
        step("wait"),
    )
    asyncio.run(play.open_case())
    assert len(play.case_ids) == 2
    play.models = models
    return play


def receive(play, text, **signals):
    return asyncio.run(
        play._coordinator().receive(
            tool.person("merchant"), text, dedupe_key=f"r:{text}:{signals}", **signals
        )
    )


def merchant_thread(play):
    return play.store.find_thread(tool.person("merchant"))


def last_outbound(play):
    sent = [
        m
        for m in play.store.thread_messages(merchant_thread(play).thread_id)
        if isinstance(m, OutboundMessage)
    ]
    return sent[-1]


def case_texts(play, case_id):
    return [getattr(m, "text", None) for m in play.store.case_messages(MERCHANT, case_id)]


def test_a_hold_offers_one_tap_per_order_with_neutral_labels(play):
    assert receive(play, HELD).status == "which_order"
    request = last_outbound(play).request
    numbers = [
        order_label(play.store.load_case(MERCHANT, i).company_order_number) for i in play.case_ids
    ]
    # Each tap shows its order's number, not its place in the list (owner, 2026-12-04).
    assert [c.title for c in request.choices] == [*numbers, "Something else"]
    assert [c.choice_id for c in request.choices[:2]] == [str(i) for i in play.case_ids]
    for choice, case_id in zip(request.choices, play.case_ids, strict=False):
        number = play.store.load_case(MERCHANT, case_id).company_order_number
        assert choice.description == f"{number} · Cancellation"
    assert "which order did you mean" in request.text.lower()


def test_a_tap_attaches_the_held_reply_to_the_chosen_case(play):
    receive(play, HELD)
    second = play.case_ids[1]
    result = receive(play, "Order 2", choice=str(second))
    assert result.status == "attached" and result.case_ids == (second,)
    assert HELD in case_texts(play, second)
    assert HELD not in case_texts(play, play.case_ids[0])


@pytest.mark.parametrize("answer", ["order {pad}", "{pad}", "#{digits}", "Order #{digits}."])
def test_an_answer_naming_the_order_by_its_digits_settles_the_held_reply(play, answer):
    # Owner, 2026-12-04: "order 000011" was asked about again; the digits name the order.
    receive(play, HELD)
    second = play.case_ids[1]
    number = play.store.load_case(MERCHANT, second).company_order_number
    digits = str(int(re.search(r"[0-9]+$", number)[0]))
    result = receive(play, answer.format(digits=digits, pad="00" + digits))
    assert result.status == "attached" and result.case_ids == (second,)
    assert HELD in case_texts(play, second)
    assert HELD not in case_texts(play, play.case_ids[0])


def test_a_short_answer_settles_the_newest_question_it_names(play):
    # Owner, 2026-12-04: with older unanswered questions, "13" was checked against the oldest.
    receive(play, HELD)
    receive(play, "they will be home after 6")
    second = play.case_ids[1]
    number = play.store.load_case(MERCHANT, second).company_order_number
    digits = str(int(re.search(r"[0-9]+$", number)[0]))
    result = receive(play, digits)
    assert result.status == "attached" and result.case_ids == (second,)
    assert "they will be home after 6" in case_texts(play, second)
    (older, _), *_ = play.store.pending_holds(merchant_thread(play).thread_id)
    assert older.text == HELD


def test_a_number_that_is_neither_order_is_asked_about_again(play):
    receive(play, HELD)
    numbers = [play.store.load_case(MERCHANT, i).company_order_number for i in play.case_ids]
    tails = {int(re.search(r"[0-9]+$", n)[0]) for n in numbers}
    other = next(n for n in range(1, 99) if n not in tails)
    assert receive(play, f"order {other}").status == "which_order"


def test_something_else_asks_in_text_without_taps(play):
    receive(play, HELD)
    assert receive(play, "Something else", choice="other").status == "which_order"
    assert last_outbound(play).request.choices == ()


def test_a_reply_to_one_of_our_messages_attaches_to_that_case(play):
    first = play.case_ids[0]
    ours = [
        m
        for m in play.store.case_messages(MERCHANT, first)
        if isinstance(m, OutboundMessage)
        and m.thread_id == merchant_thread(play).thread_id
        and m.send_result is not None
        and play.store.message_case_ids(m.message_id) == {first}
    ][-1]
    result = receive(play, HELD, reply_to=ours.send_result.provider_reference)
    assert result.status == "attached" and result.case_ids == (first,)


def test_a_reply_to_a_message_serving_both_cases_does_not_choose(play):
    receive(play, HELD)
    both = last_outbound(play)
    assert play.store.message_case_ids(both.message_id) == set(play.case_ids)
    assert receive(play, "yes", reply_to=both.send_result.provider_reference).status != "attached"


def test_an_unknown_reply_to_falls_back_to_holding(play):
    assert receive(play, HELD, reply_to="recording:not-ours").status == "which_order"


def test_the_one_case_waiting_for_this_person_takes_the_reply(play):
    first, second = play.case_ids
    now = play.company.state.now()
    play.store.cancel_deadlines(MERCHANT, second, at=now, thread_id=merchant_thread(play).thread_id)
    result = receive(play, HELD)
    assert result.status == "attached" and result.case_ids == (first,)


def test_the_waiting_shortcut_ends_after_24_hours(play):
    second = play.case_ids[1]
    now = play.company.state.now()
    play.store.cancel_deadlines(MERCHANT, second, at=now, thread_id=merchant_thread(play).thread_id)
    play.company.state.advance(25 * 3600)
    assert receive(play, HELD).status == "which_order"


def test_the_waiting_shortcut_refuses_a_reply_naming_another_order(play):
    first, second = play.case_ids
    now = play.company.state.now()
    play.store.cancel_deadlines(MERCHANT, second, at=now, thread_id=merchant_thread(play).thread_id)
    other = play.store.load_case(MERCHANT, second).company_order_number
    result = receive(play, f"{other} is fine now")
    assert first not in result.case_ids


def test_customer_anchors_reach_router_and_resolve_a_held_reply(play):
    import json

    from wasel_core.coordination.routing import ReplyRouter

    cases = tuple(play.store.load_case(MERCHANT, i) for i in play.case_ids)
    for case, name in zip(cases, ("Ahmad", "Sara"), strict=True):
        play.company.coordination.set_order_details(
            case.company_order_number,
            tool.BASE_DETAILS | {"customer_name": name},
            tool.BASE_DETAILS | {"customer_name": name},
        )
    coordinator = play._coordinator()
    seen = []

    class Model:
        async def complete(self, messages, context):
            task = json.loads(messages[1]["content"])
            seen.append(task)
            if task["held_reply"]:
                spans = [(cases[0], task["held_reply"], "held")]
            else:
                spans = [
                    (cases[0], "Ahmad is tomorrow", "current"),
                    (cases[1], "Sara still wants it", "current"),
                ]
            return json.dumps(
                {
                    "unclear": False,
                    "spans": [
                        {
                            "case_id": str(c.case_id),
                            "order_number": c.company_order_number,
                            "exact_words": words,
                            "source": source,
                        }
                        for c, words, source in spans
                    ],
                }
            )

    coordinator.router = ReplyRouter(Model())
    result = asyncio.run(
        coordinator.receive(
            tool.person("merchant"), "Ahmad is tomorrow, Sara still wants it", dedupe_key="names"
        )
    )
    assert result.case_ids == tuple(c.case_id for c in cases)
    assert {c["customer_name"] for c in seen[0]["eligible_cases"]} == {"Ahmad", "Sara"}
    assert receive(play, HELD).status == "which_order"
    result = asyncio.run(
        coordinator.receive(
            tool.person("merchant"), "Ahmad's order", dedupe_key="name-clarification"
        )
    )
    assert result.case_ids == (cases[0].case_id,)
    assert HELD in case_texts(play, cases[0].case_id)
    assert HELD not in case_texts(play, cases[1].case_id)


def test_released_message_numbers_reach_router_in_original_order(play):
    import json

    from wasel_core.coordination.routing import ReplyRouter

    cases = tuple(play.store.load_case(MERCHANT, i) for i in play.case_ids)
    references = []
    for case in reversed(cases):
        messages = [
            m
            for m in play.store.case_messages(MERCHANT, case.case_id)
            if isinstance(m, OutboundMessage)
            and m.send_result is not None
            and m.thread_id == merchant_thread(play).thread_id
        ]
        references.append(messages[-1].send_result.provider_reference)
    seen = []

    class Model:
        async def complete(self, messages, context):
            seen.append(json.loads(messages[1]["content"]))
            return json.dumps(
                {
                    "unclear": False,
                    "spans": [
                        {
                            "case_id": str(c.case_id),
                            "order_number": c.company_order_number,
                            "exact_words": words,
                        }
                        for c, words in zip(
                            reversed(cases), ("(1) tomorrow", "(2) don't cancel"), strict=True
                        )
                    ],
                }
            )

    coordinator = play._coordinator()
    coordinator.router = ReplyRouter(Model())
    result = asyncio.run(
        coordinator.receive(
            tool.person("merchant"),
            "(1) tomorrow, (2) don't cancel",
            dedupe_key="numbered",
            released_references=tuple(references),
        )
    )
    assert set(result.case_ids) == set(play.case_ids)
    by_id = {c["case_id"]: c for c in seen[0]["eligible_cases"]}
    assert by_id[str(cases[1].case_id)]["message_item_numbers"] == [1]
    assert by_id[str(cases[0].case_id)]["message_item_numbers"] == [2]


def ask_later(play, case_id, text, minutes=10, outcome=None):
    """WASEL writes to the merchant about one order, `minutes` after the opening questions.
    `outcome` "failed" or "unknown" makes that one send fail or leave delivery unconfirmed."""
    play.company.state.advance(minutes * 60)
    coordinator = play._coordinator()
    original = play.messaging.send_text

    async def failed(request):
        return MessageSendResult(
            message_reference=request.message_reference,
            input_fingerprint=request.fingerprint(),
            status=MessageStatus.FAILED,
            recorded_at=utc_now(),
            reason="Synthetic delivery failure",
        )

    async def unconfirmed(request):
        raise OSError("send interrupted")

    if outcome is not None:
        play.messaging.send_text = {"failed": failed, "unknown": unconfirmed}[outcome]
    try:
        asyncio.run(
            coordinator.messenger.send(
                merchant_thread(play).thread_id,
                ((MERCHANT, case_id),),
                text,
                dedupe_key=f"later:{case_id}:{text}",
            )
        )
    finally:
        play.messaging.send_text = original


def test_a_plain_reply_goes_to_the_order_asked_about_last(play):
    # Owner, 2026-12-04: asking "which order?" at each message makes no sense.
    second = play.case_ids[1]
    ask_later(play, second, "Did the customer say when they are home?")
    result = receive(play, HELD)
    assert result.status == "attached" and result.case_ids == (second,)


def test_a_which_order_question_is_not_the_last_question(play):
    second = play.case_ids[1]
    ask_later(play, second, "Did the customer say when they are home?")
    receive(play, "order 98765")  # names an unknown order: asked which order
    assert last_outbound(play).dedupe_key.startswith("which:")
    result = receive(play, HELD)
    assert result.status == "attached" and result.case_ids == (second,)


def test_two_orders_asked_about_together_still_ask_which(play):
    first, second = play.case_ids
    ask_later(play, first, "Did the customer answer?")
    ask_later(play, second, "Did the customer say when they are home?", minutes=1)
    assert receive(play, HELD).status == "which_order"


def test_the_last_question_rule_respects_a_named_other_order(play):
    first, second = play.case_ids
    ask_later(play, second, "Did the customer say when they are home?")
    named = play.store.load_case(MERCHANT, first).company_order_number
    result = receive(play, f"for {named}: they will be home")
    assert second not in result.case_ids


def test_a_failed_send_is_not_the_order_last_asked_about(play):
    # Moustafa, 2026-12-04: the merchant got A's question; B's send failed ten minutes later.
    # "Tomorrow after six" answers A: the merchant never received B's question.
    first, second = play.case_ids
    ask_later(play, first, "Did the customer say when they are home?")
    ask_later(play, second, "Did the customer pick a day?", outcome="failed")
    assert last_outbound(play).state == OutboundState.FAILED
    result = receive(play, "Tomorrow after six")
    assert result.status == "attached" and result.case_ids == (first,)


def test_an_unconfirmed_send_leaves_the_order_open_to_question(play):
    # Delivery of B's question is unknown, so the reply may answer A or B: ask which order.
    first, second = play.case_ids
    ask_later(play, first, "Did the customer say when they are home?")
    ask_later(play, second, "Did the customer pick a day?", outcome="unknown")
    assert last_outbound(play).state == OutboundState.UNKNOWN
    assert receive(play, "Tomorrow after six").status == "which_order"
