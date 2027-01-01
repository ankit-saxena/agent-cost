"""Threads and processes writing to one file must not lose or repeat a charge."""

import multiprocessing
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

import pytest

from agent_cost import Ledger

WRITERS = 4
EACH = 25


def write_charges(path, writer):
    """Open the ledger, then report 25 shared charges and 25 of this writer's own."""
    ledger = Ledger(path)
    for i in range(EACH):
        ledger.charge(f"shared-{i}", "tool", None, outcome_id="T01")
        ledger.charge(f"shared-{i}", "tool", 1, outcome_id="T01")
        ledger.charge(f"own-{writer}-{i}", "model", 1_000, outcome_id=f"T-{writer}")


def settle(path, amount):
    try:
        Ledger(path).charge("e1", "tool", amount, outcome_id="T01")
        return amount
    except ValueError:
        return None


def record_one_side(path, side):
    """Record originals for T01, or corrections of them that wrongly name T02."""
    ledger = Ledger(path)
    accepted = set()
    for i in range(EACH):
        try:
            if side == "original":
                ledger.charge(f"e{i}", "tool", 5, outcome_id="T01")
            else:
                ledger.charge(f"fix-{i}", "tool", -1, outcome_id="T02", adjusts_event_id=f"e{i}")
            accepted.add(i)
        except ValueError:
            pass
    return accepted


@pytest.fixture(params=["threads", "processes"])
def pool(request):
    if request.param == "threads":
        executor = ThreadPoolExecutor(WRITERS)
    else:
        executor = ProcessPoolExecutor(WRITERS, multiprocessing.get_context("spawn"))
    with executor:
        yield executor


def test_parallel_writers_lose_and_repeat_nothing(pool, tmp_path):
    path = tmp_path / "costs.db"
    list(pool.map(write_charges, [path] * WRITERS, range(WRITERS)))
    report = Ledger(path).report()[None]
    assert report.by_kind == {"tool": EACH, "model": WRITERS * EACH * 1_000}
    assert report.by_outcome == {"T01": EACH} | {f"T-{w}": EACH * 1_000 for w in range(WRITERS)}


def test_only_one_of_several_different_prices_is_accepted(pool, tmp_path):
    path = tmp_path / "costs.db"
    Ledger(path).charge("e1", "tool", None, outcome_id="T01")
    accepted = [amount for amount in pool.map(settle, [path] * 8, range(1, 9)) if amount]
    assert len(accepted) == 1
    assert Ledger(path).report()[None].total == accepted[0]


def test_a_correction_and_its_original_never_end_up_on_different_jobs(pool, tmp_path):
    path = tmp_path / "costs.db"
    originals, corrections = pool.map(record_one_side, [path] * 2, ["original", "correction"])
    assert originals | corrections == set(range(EACH))
    assert not originals & corrections
    assert Ledger(path).report()[None].total == 5 * len(originals) - len(corrections)
