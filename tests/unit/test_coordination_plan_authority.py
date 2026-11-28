from datetime import datetime
from types import SimpleNamespace

import pytest

from wasel_core.coordination.investigation.plan_authority import (
    agreed_delivery_time,
    delivery_window,
)
from wasel_core.coordination.timing import BEIRUT

THURSDAY = datetime(2026, 11, 26, 10, tzinfo=BEIRUT)
PLAN = "Have Hassan deliver on Saturday between 17:00 and 19:00."


@pytest.mark.parametrize(
    ("manager_words", "same_holder", "authorized"),
    [
        (PLAN, True, True),
        ("Yes.", True, True),
        ("Hassan may deliver Saturday from 5 p.m. to 7 p.m.", True, True),
        ("حسن يوصل السبت بين ١٧:٠٠ و ١٩:٠٠.", True, True),
        ("The current driver may deliver Saturday 17:00–19:00.", False, False),
        ("Hassan has the parcel, but Ali may deliver Saturday 17:00–19:00.", True, False),
        ("Hassan may deliver Saturday at 17:00 or 19:00.", True, False),
        ("Hassan may deliver Saturday at 17:00.", True, False),
    ],
)
def test_delivery_window_requires_an_explicit_range_for_the_assigned_driver(
    manager_words, same_holder, authorized
):
    proposal = SimpleNamespace(
        created_at=THURSDAY, decided_at=THURSDAY, state="approved", proposed_solution=PLAN
    )
    name = "حسن" if "حسن" in manager_words else "Hassan Nour"
    window = delivery_window(proposal, manager_words, name, same_holder=same_holder)
    if authorized:
        assert window == (
            datetime(2026, 11, 28, 17, tzinfo=BEIRUT),
            datetime(2026, 11, 28, 19, tzinfo=BEIRUT),
        )
        assert agreed_delivery_time("We agreed Saturday at 18:00.", THURSDAY, window) is not None
        assert agreed_delivery_time("We agreed Saturday at 20:00.", THURSDAY, window) is None
        assert agreed_delivery_time("We agreed Sunday at 18:00.", THURSDAY, window) is None
    else:
        assert window is None
