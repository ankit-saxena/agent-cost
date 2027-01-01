import asyncio
import json
import threading

import pytest

from agent_cost import current, track


def run_in_thread(work):
    """Run work in a new thread and return its result or its exception."""
    results = []

    def target():
        try:
            results.append(work())
        except Exception as error:
            results.append(error)

    thread = threading.Thread(target=target)
    thread.start()
    thread.join()
    return results[0]


def test_nested_jobs_restore_the_outer_one():
    with track("T01"):
        with track("T02"):
            assert current() == {"outcome_id": "T02"}
        assert current() == {"outcome_id": "T01"}
    with pytest.raises(LookupError):
        current()


def test_the_outer_job_is_restored_after_an_error():
    with track("T01"):
        with pytest.raises(RuntimeError):
            with track("T02"):
                raise RuntimeError
        assert current() == {"outcome_id": "T01"}


def test_async_sub_agents_inherit_the_job_and_do_not_mix():
    async def sub_agent():
        await asyncio.sleep(0)
        return current()["outcome_id"]

    async def job(outcome_id):
        with track(outcome_id):
            return await asyncio.gather(sub_agent(), sub_agent())

    async def main():
        return await asyncio.gather(job("T01"), job("T02"))

    assert asyncio.run(main()) == [["T01", "T01"], ["T02", "T02"]]


def test_a_new_thread_needs_the_dictionary(ledger):
    def charge():
        ledger.charge("lookup-1", "tool", 5)

    def charge_with(ids):
        with track(**ids):
            charge()

    with track("T01"):
        assert isinstance(run_in_thread(charge), LookupError)
        ids = json.loads(json.dumps(current()))  # as it would travel through a queue
        assert run_in_thread(lambda: charge_with(ids)) is None
    assert ledger.report()[None].by_outcome == {"T01": 5}


def test_a_charge_with_no_job_is_refused(ledger):
    with pytest.raises(LookupError, match="no outcome"):
        ledger.charge("lookup-1", "tool", 5)
    assert ledger.report() == {}


def test_an_explicit_outcome_beats_the_tracked_one(ledger):
    with track("T01"):
        ledger.charge("a", "tool", 5, outcome_id="T02")
    assert ledger.report()[None].by_outcome == {"T02": 5}


@pytest.mark.parametrize("outcome_id", ["", None, 7])
def test_track_refuses_a_bad_id(outcome_id):
    with pytest.raises(ValueError):
        with track(outcome_id):
            pass
