"""M212: write in the language of a person's latest words; before they wrote, in both."""

from types import SimpleNamespace
from uuid import uuid4

from wasel_core.coordination.investigation.base import Written, _language_problem
from wasel_core.coordination.tools import person_language
from wasel_core.domain.coordination import CoordinationRole, InboundMessage

THREAD = SimpleNamespace(thread_id=uuid4())
CASE = SimpleNamespace(merchant_id="m", case_id=uuid4())


def inbound(text):
    return InboundMessage(
        thread_id=THREAD.thread_id,
        text=text,
        dedupe_key=str(uuid4()),
        received_at="2026-12-03T11:02:00+00:00",
    )


def store(messages=(), claims=()):
    return SimpleNamespace(
        thread_messages=lambda _thread_id: list(messages),
        case_claims=lambda _merchant, _case: list(claims),
    )


def claim(text):
    return SimpleNamespace(role=CoordinationRole.MERCHANT, statement=SimpleNamespace(text=text))


def test_latest_words_decide_the_language():
    messages = [inbound("The details are right."), inbound("إيه وصلني الـ 60 دولار")]
    assert person_language(store(messages), CASE, CoordinationRole.MERCHANT, THREAD) == "Arabic"
    messages.append(inbound("ok thanks"))
    assert person_language(store(messages), CASE, CoordinationRole.MERCHANT, THREAD) == "English"


def test_a_merchant_who_never_wrote_is_not_known():
    # Story 10: a delay case's merchant got an English-only first message.
    assert person_language(store(), CASE, CoordinationRole.MERCHANT, THREAD) is None
    assert person_language(store(), CASE, CoordinationRole.MERCHANT, None) is None


def test_a_cancellation_rejection_counts_as_the_merchant_words():
    rejected = store(claims=[claim("لا تلغوا، رجعوا جربوا بعد الخمسة")])
    assert person_language(rejected, CASE, CoordinationRole.MERCHANT, None) == "Arabic"
    # Only the merchant's: a driver with no reply stays unknown.
    assert person_language(rejected, CASE, CoordinationRole.PARCEL_HOLDER, THREAD) is None


def test_the_writer_is_sent_back_for_the_wrong_language():
    english = Written(text="The driver will collect nothing.", arabic_text=None)
    assert "Arabic" in _language_problem("Arabic", english)
    assert _language_problem("English", english) is None
    assert "unknown" in _language_problem(None, english)
    both = Written(text="The driver will collect nothing.", arabic_text="السائق لن يقبض شيئاً.")
    assert _language_problem(None, both) is None
    assert _language_problem("Arabic", Written(text="السائق لن يقبض شيئاً.")) is None
