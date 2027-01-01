"""The main tests: the rules must hold on many random ledgers.

Each ledger starts from a made-up truth, which is turned into messy records:
repeated, unpriced at first, and in any order. The report must match a separate,
simple calculation made straight from the truth. The seeds are fixed.
"""

import random
from datetime import datetime, timedelta, timezone

import pytest

from agent_cost import Ledger
from agent_cost.ledger import KINDS, PURPOSES

START = datetime(2027, 1, 1, tzinfo=timezone.utc)


def random_truth(rng):
    """Return the policies, the charges as they finally stand, and the verdicts."""
    jobs = [f"job-{i}" for i in range(rng.randint(1, 6))]
    policies = {job: rng.choice("AB") for job in jobs if rng.random() < 0.85}
    charges = {}
    for i in range(rng.randint(0, 14)):
        event_id = f"event-{i}"
        charge = {
            "outcome_id": rng.choice(jobs),
            "kind": rng.choice(KINDS),
            "amount": rng.choice([None, 0, 1, rng.randint(1, 10**4), rng.randint(1, 10**12)]),
        }
        if rng.random() < 0.7:
            charge["purpose"] = rng.choice(PURPOSES)
            if rng.random() < 0.3:
                charge.update(purpose_source="inferred", confidence=rng.random())
        if rng.random() < 0.5:
            charge.update(usage={"units": rng.randint(0, 9)}, price_version=rng.choice(["v1", "v2"]))
        if rng.random() < 0.3:
            charge["incurred_at"] = START - timedelta(days=rng.randint(1, 900))
        if i and rng.random() < 0.25:
            original = f"event-{rng.randint(0, i - 1)}"
            charge.update(adjusts_event_id=original, outcome_id=charges[original]["outcome_id"])
            if charge["amount"]:
                charge["amount"] *= rng.choice([1, -1])
        charges[event_id] = charge
    if charges and rng.random() < 0.3:  # an original that never arrives
        first = charges["event-0"]
        first["adjusts_event_id"] = "never-recorded"
    # Only three possible times, so that verdicts often clash.
    verdicts = [
        (rng.choice(jobs), rng.random() < 0.6, f"check-{i}", START + timedelta(days=rng.randint(0, 2)))
        for i in range(rng.randint(0, 10))
    ]
    return policies, charges, verdicts


def messy_records(rng, truth):
    """Return the method calls that report the truth, repeated and shuffled."""
    policies, charges, verdicts = truth
    records = [("outcome", (job, policy), {}) for job, policy in policies.items()]
    records += [("verdict", verdict, {}) for verdict in verdicts]
    for event_id, charge in charges.items():
        records.append(("charge", (event_id,), charge))
        for _ in range(rng.randint(0, 2)):  # earlier versions, with less filled in
            partial = dict(charge)
            for name in ("amount", "usage", "price_version"):
                if name in partial and rng.random() < 0.6:
                    partial[name] = None
            records.append(("charge", (event_id,), partial))
    records += rng.choices(records, k=len(records) // 3) if records else []
    rng.shuffle(records)
    return records


def expected_report(truth):
    """Work out the report a second way, directly from the truth."""
    policies, charges, verdicts = truth
    jobs = set(policies) | {c["outcome_id"] for c in charges.values()} | {v[0] for v in verdicts}
    expected = {}
    for policy in {policies.get(job) for job in jobs}:
        members = {job for job in jobs if policies.get(job) == policy}
        own = [c for c in charges.values() if c["outcome_id"] in members]

        def add_up(chosen):
            amounts = [c["amount"] for c in chosen if c["amount"] is not None]
            return sum(amounts) if amounts else None

        def view(label):
            return {key: add_up(c for c in own if label(c) == key) for key in map(label, own)}

        def inferred(chosen):
            chosen = [c for c in chosen if c.get("purpose_source") == "inferred"]
            return add_up(chosen) if chosen else 0

        def result(job):
            decided = [v for v in verdicts if v[0] == job]
            last = max((v[3] for v in decided), default=None)
            answers = {v[1] for v in decided if v[3] == last}
            return answers.pop() if len(answers) == 1 else None

        def complete(job):
            mine = [c for c in own if c["outcome_id"] == job]
            originals = [c["adjusts_event_id"] for c in mine if "adjusts_event_id" in c]
            return (
                policy is not None
                and len(mine) > 0
                and all(c["amount"] is not None for c in mine)
                and all(o in charges and charges[o]["amount"] is not None for o in originals)
            )

        expected[policy] = {
            "jobs": len(members),
            "verified": sum(result(job) is True for job in members),
            "undecided": sum(result(job) is None for job in members),
            "incomplete": sum(not complete(job) for job in members),
            "total": add_up(own),
            "inferred_purpose": inferred(own),
            "by_purpose": view(lambda c: c.get("purpose") or "untagged"),
            "by_kind": view(lambda c: c["kind"]),
            "by_outcome": {j: add_up(c for c in own if c["outcome_id"] == j) for j in members},
        }
    return expected


def write(ledger, records):
    for method, args, kwargs in records:
        getattr(ledger, method)(*args, **kwargs)


def as_dicts(report):
    return {policy: vars(numbers) for policy, numbers in report.items()}


@pytest.mark.parametrize("seed", range(80))
def test_random_ledger(seed, tmp_path):
    rng = random.Random(seed)
    truth = random_truth(rng)
    expected = expected_report(truth)

    # Counted once, missing shown as missing, and the same in any order.
    texts = set()
    for attempt in range(2):
        ledger = Ledger(tmp_path / f"{attempt}.db")
        write(ledger, messy_records(rng, truth))
        report = ledger.report()
        assert as_dicts(report) == expected
        texts.add(str(report))
    assert len(texts) == 1

    # Money is conserved: every view adds up to the same total.
    for numbers in report.values():
        for view in (numbers.by_purpose, numbers.by_kind, numbers.by_outcome):
            assert sum(amount or 0 for amount in view.values()) == (numbers.total or 0)
        assert str(report).count("Not final") == sum(n.incomplete > 0 for n in report.values())

    # History never changes: conflicting records are refused and leave no trace.
    for event_id, charge in truth[1].items():
        with pytest.raises(ValueError, match="already has"):
            ledger.charge(event_id, **{**charge, "outcome_id": "another job"})
        if charge["amount"] is not None:
            with pytest.raises(ValueError, match="already has"):
                ledger.charge(event_id, **{**charge, "amount": abs(charge["amount"]) + 1})
        # A correction, or a late original, that names another job.
        with pytest.raises(ValueError, match="same outcome"):
            ledger.charge("late", "tool", 1, outcome_id="another job", adjusts_event_id=event_id)
        if charge.get("adjusts_event_id") == "never-recorded":
            with pytest.raises(ValueError, match="same outcome"):
                ledger.charge("never-recorded", "tool", 1, outcome_id="another job")
    assert as_dicts(ledger.report()) == expected


def test_the_random_ledgers_reach_the_hard_cases():
    truths = [random_truth(random.Random(seed)) for seed in range(80)]
    reports = [numbers for truth in truths for numbers in expected_report(truth).values()]
    assert sum(r["verified"] for r in reports) > 20
    assert sum(r["undecided"] for r in reports) > 20
    assert sum(r["incomplete"] for r in reports) > 20
    assert sum(r["total"] is None for r in reports) > 5
    assert sum(r["total"] is not None for r in reports) > 50
    assert sum(bool(r["inferred_purpose"]) for r in reports) > 20
    charges = [c for truth in truths for c in truth[1].values()]
    assert any((c["amount"] or 0) < 0 for c in charges)
    assert sum(c.get("adjusts_event_id") == "never-recorded" for c in charges) > 5
