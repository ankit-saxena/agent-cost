"""The demo must record exactly what its made-up providers bill, resumes included."""

import importlib.util
import socket
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import pytest

from agent_cost import current, dollars, track

pytest.importorskip("langgraph")
from langgraph.types import Command  # noqa: E402

DEMO = Path(__file__).parent.parent / "examples" / "refund_langgraph.py"
ANSWER = {
    "decision": "approve",
    "session": ["2027-01-01T12:00:00+00:00", "2027-01-01T12:03:00+00:00"],
}


@pytest.fixture
def demo(monkeypatch):
    def no_network(*args):
        raise AssertionError("the demo tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    spec = importlib.util.spec_from_file_location("refund_langgraph", DEMO)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stored_charges(tmp_path):
    with closing(sqlite3.connect(tmp_path / "costs.db")) as db:
        return db.execute("SELECT * FROM charges ORDER BY rowid").fetchall()


def start(demo, ledger, providers):
    """Run the graph until it waits for the first review."""
    graph = demo.build_graph(ledger, providers)
    config = {"configurable": {"thread_id": demo.TICKET}}
    with track(demo.TICKET):
        assert graph.invoke({}, config, version="v2").interrupts
    return graph, config


def test_resuming_runs_the_review_again_but_charges_once(demo, ledger, tmp_path):
    providers = demo.FakeProviders()
    graph, config = start(demo, ledger, providers)
    before = stored_charges(tmp_path)
    assert providers.tool_calls.count("review-1") == 1

    with track(demo.TICKET):
        graph.invoke(Command(resume=ANSWER), config, version="v2")

    # LangGraph really did run the code before the interrupt a second time.
    assert providers.tool_calls.count("review-1") == 2
    # Everything stored before the wait is untouched. Only the review and the payment are new.
    after = stored_charges(tmp_path)
    assert after[: len(before)] == before
    assert [row[0] for row in after[len(before) :]] == ["R-1042-review-1", "R-1042-payment"]
    assert ledger.report()[None].total == sum(providers.bills.values()) + dollars("3")


def test_unstable_event_ids_would_double_the_charge(demo, ledger, monkeypatch):
    """Shows that the test above can fail: new IDs on each run count the task twice."""
    monkeypatch.setattr(demo, "event_id", lambda step: f"{step}-{uuid.uuid4()}")
    providers = demo.FakeProviders()
    graph, config = start(demo, ledger, providers)
    with track(demo.TICKET):
        graph.invoke(Command(resume=ANSWER), config, version="v2")
    billed = sum(providers.bills.values()) + dollars("3")
    assert ledger.report()[None].total == billed + demo.TOOL_PRICES["review task"]


def test_the_whole_ticket(demo, ledger):
    providers = demo.FakeProviders()
    demo.run(ledger, providers, say=lambda line: None)
    report = ledger.report()["demo"]
    assert (report.jobs, report.verified, report.incomplete) == (1, 1, 0)
    # Four reviewed minutes at $60 an hour are $4.00. The rest is what was billed.
    assert report.total == sum(providers.bills.values()) + dollars("4") == dollars("4.60")
    assert report.by_purpose == {
        "discovery": dollars("0.02"),
        "execution": dollars("0.43"),  # specialist 0.05, draft 0.13, payment 0.25
        "recovery": dollars("0.12"),  # second specialist request 0.05, rework 0.07
        "verification": dollars("4.03"),  # reviews 4.00, two tasks 0.02, settlement check 0.01
    }
    assert report.by_kind == {
        "model": dollars("0.30"),
        "tool": dollars("0.30"),
        "human_review": dollars("4.00"),
    }


def test_an_unpaid_refund_is_not_verified(demo, ledger):
    """An approval is not a settled refund: the separate check decides."""
    providers = demo.FakeProviders()
    start(demo, ledger, providers)
    with track(demo.TICKET):
        assert not demo.check_settlement(ledger, providers, datetime.now(timezone.utc))
    assert ledger.report()[None].verified == 0


def test_the_job_is_not_left_tracked_after_the_demo(demo, ledger):
    demo.run(ledger, demo.FakeProviders(), say=lambda line: None)
    with pytest.raises(LookupError):
        current()


def test_the_readme_shows_the_real_demo_output(demo, capsys):
    demo.main()
    readme = (DEMO.parent.parent / "README.md").read_text(encoding="utf-8")
    assert f"```text\n{capsys.readouterr().out}```" in readme
