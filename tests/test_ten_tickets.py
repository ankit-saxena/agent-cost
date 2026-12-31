"""The worked example from Ankit Saxena's post, used as one example and nothing more.

https://ankitsaxena.substack.com/p/engineering-the-economics-of-ai-agents

The post gives the totals, the cost per verified outcome, and T01 and T10. Three
things are our own assumptions, chosen to match those totals:
- how the $3.60 shared cost is split: 60 cents on T01 and T10, 30 on the others
- the purpose given to each charge
- which tickets policy A reviews besides T01: here T02 to T05
"""

from datetime import datetime, timedelta, timezone

import pytest

from agent_cost import dollars, review_cost

NOON = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
CENT = dollars("0.01")
TICKETS = [f"T{n:02}" for n in range(1, 11)]


@pytest.fixture
def tickets(ledger):
    add_policy(ledger, "A", model=75, sub_agent=15, retry=50, rework=10, reviewed=TICKETS[:5])
    add_policy(ledger, "B", model=150, sub_agent=30, retry=100, rework=20, reviewed=TICKETS[:1])
    return ledger


def add_policy(ledger, policy, model, sub_agent, retry, rework, reviewed):
    for ticket in TICKETS:
        job = f"{policy}-{ticket}"  # a job has one policy, so each policy gets its own IDs
        hard = ticket in ("T01", "T10")

        def charge(name, kind, amount, purpose=None):
            ledger.charge(f"{job}-{name}", kind, amount, outcome_id=job, purpose=purpose)

        ledger.outcome(job, policy)
        charge("model", "model", model * CENT, "execution")
        charge("sub-agent", "model", sub_agent * CENT, "execution")
        charge("lookup", "tool", 10 * CENT, "discovery")
        charge("shared", "shared", (60 if hard else 30) * CENT)
        if hard:
            charge("retry", "model", retry * CENT, "recovery")
        if ticket in reviewed:
            session = (NOON, NOON + timedelta(seconds=240))
            charge("review", "human_review", review_cost([session], dollars(60)), "verification")
            charge("rework", "model", rework * CENT, "recovery")
        ledger.verdict(job, ticket != "T10", "made-up check", NOON)


def test_policy_a(tickets):
    a = tickets.report()["A"]
    assert (a.jobs, a.verified, a.incomplete) == (10, 9, 0)
    assert a.total == dollars("35.10")
    assert a.cost_per_verified == dollars("3.90")
    assert a.by_outcome["A-T01"] == dollars("6.20")
    assert a.by_outcome["A-T10"] == dollars("2.10")
    assert a.by_purpose == {
        "execution": dollars("9.00"),
        "discovery": dollars("1.00"),
        "recovery": dollars("1.50"),
        "verification": dollars("20.00"),
        "untagged": dollars("3.60"),
    }


def test_policy_b(tickets):
    b = tickets.report()["B"]
    assert (b.jobs, b.verified, b.incomplete) == (10, 9, 0)
    assert b.total == dollars("28.80")
    assert b.cost_per_verified == dollars("3.20")
    assert b.by_outcome["B-T01"] == dollars("7.70")
    assert b.by_outcome["B-T10"] == dollars("3.50")
    assert b.by_purpose == {
        "execution": dollars("18.00"),
        "discovery": dollars("1.00"),
        "recovery": dollars("2.20"),
        "verification": dollars("4.00"),
        "untagged": dollars("3.60"),
    }


def test_a_late_verifier_fee(tickets):
    fee = {"event_id": "fee", "kind": "tool", "outcome_id": "B-T01", "purpose": "verification"}
    tickets.charge(amount=None, **fee)
    b = tickets.report()["B"]
    assert (b.incomplete, b.total) == (1, dollars("28.80"))
    tickets.charge(amount=dollars("0.90"), **fee)
    b = tickets.report()["B"]
    assert (b.incomplete, b.total) == (0, dollars("29.70"))
    assert b.cost_per_verified == dollars("3.30")


def test_a_reopened_ticket(tickets):
    tickets.verdict("B-T02", False, "reopened", NOON + timedelta(days=1))
    b = tickets.report()["B"]
    assert (b.verified, b.total) == (8, dollars("28.80"))
    assert b.cost_per_verified == dollars("3.60")
