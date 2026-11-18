"""Unit tests for per-key reentrant locking and strict lock-order enforcement."""

import threading

import pytest

from wasel_core.concurrency import LEVEL_CASE, LEVEL_PERSON, LEVEL_POLL, KeyedLocks


def test_keyed_locks_reentrant_same_key_and_cleanup():
    locks = KeyedLocks(level=LEVEL_PERSON, name="person")
    assert locks.active_count() == 0
    with locks.hold("merchant-1"):
        assert locks.active_count() == 1
        with locks.hold("merchant-1"):
            with locks.try_hold("merchant-1") as acquired:
                assert acquired is True
                assert locks.active_count() == 1
        assert locks.active_count() == 1
    assert locks.active_count() == 0


def test_keyed_locks_enforces_strict_global_order_and_single_key_per_level():
    poll = KeyedLocks(level=LEVEL_POLL, name="poll")
    case = KeyedLocks(level=LEVEL_CASE, name="case")
    person = KeyedLocks(level=LEVEL_PERSON, name="person")

    with poll.hold("m1"):
        with case.hold("c1"):
            with person.hold("p1"):
                with pytest.raises(RuntimeError, match="lock order violation"):
                    with case.hold("c1"):
                        pass
                with pytest.raises(RuntimeError, match="lock order violation"):
                    with poll.hold("m1"):
                        pass
                with pytest.raises(RuntimeError, match="lock order violation"):
                    with person.hold("p2"):
                        pass
            with pytest.raises(RuntimeError, match="lock order violation"):
                with case.hold("c2"):
                    pass
            with pytest.raises(RuntimeError, match="lock order violation"):
                with poll.hold("m1"):
                    pass

    with person.hold("p1"):
        with pytest.raises(RuntimeError, match="lock order violation"):
            with case.hold("c1"):
                pass

    unranked = KeyedLocks()
    with unranked.hold("a"):
        with unranked.hold("b"):
            assert unranked.active_count() == 2
    assert poll.active_count() == case.active_count() == person.active_count() == 0
    assert unranked.active_count() == 0


def test_keyed_locks_try_hold_non_blocking_and_concurrent_cleanup():
    locks = KeyedLocks(level=LEVEL_CASE, name="case")
    held = threading.Event()
    release = threading.Event()

    def holder():
        with locks.hold("case-1"):
            held.set()
            assert release.wait(5)

    worker = threading.Thread(target=holder)
    worker.start()
    try:
        assert held.wait(5)
        with locks.try_hold("case-1") as acquired:
            assert acquired is False
        with locks.try_hold("case-2") as acquired:
            assert acquired is True
    finally:
        release.set()
        worker.join(timeout=5)

    with locks.try_hold("case-1") as acquired:
        assert acquired is True

    errors = []

    def stress(tid: int):
        try:
            for i in range(100):
                key = f"k-{i % 4}"
                if tid % 2 == 0:
                    with locks.hold(key):
                        pass
                else:
                    with locks.try_hold(key):
                        pass
        except BaseException as exc:  # pragma: no cover - failure reporting
            errors.append(exc)

    threads = [threading.Thread(target=stress, args=(tid,)) for tid in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not errors
    assert locks.active_count() == 0
