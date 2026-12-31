import sys
from datetime import datetime, timedelta, timezone
from fractions import Fraction

import pytest

from agent_cost import dollars
from agent_cost.cli import main

NOON = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
LATER = NOON + timedelta(days=1)


def test_ten_charges_are_one_success(ledger):
    ledger.outcome("T01", "A")
    for i in range(10):
        ledger.charge(f"e{i}", "tool", 5, outcome_id="T01")
    ledger.verdict("T01", True, "settlement-1", NOON)
    ledger.verdict("T01", True, "audit-1", LATER)
    report = ledger.report()["A"]
    assert (report.jobs, report.verified, report.total) == (1, 1, 50)


def test_failed_and_unfinished_jobs_stay_in_the_spend(ledger):
    for outcome_id in ("done", "failed", "unfinished"):
        ledger.outcome(outcome_id, "A")
        ledger.charge(outcome_id, "model", 10, outcome_id=outcome_id)
    ledger.verdict("done", True, "settlement-1", NOON)
    ledger.verdict("failed", False, "settlement-2", NOON)
    report = ledger.report()["A"]
    assert (report.jobs, report.verified, report.undecided) == (3, 1, 1)
    assert (report.total, report.cost_per_verified) == (30, 30)


def test_no_verified_jobs_gives_an_empty_cost_not_zero(ledger):
    ledger.outcome("T01", "A")
    ledger.charge("e1", "model", 10, outcome_id="T01")
    assert ledger.report()["A"].cost_per_verified is None
    line = next(x for x in str(ledger.report()).splitlines() if x.startswith("cost per verified"))
    assert line.split()[-1] == "-"


def test_cost_per_verified_is_not_rounded(ledger):
    for i in range(3):
        ledger.outcome(f"T{i}", "A")
        ledger.charge(f"e{i}", "tool", 1 if i else 8, outcome_id=f"T{i}")
        ledger.verdict(f"T{i}", True, "check", NOON)
    assert ledger.report()["A"].cost_per_verified == Fraction(10, 3)


@pytest.mark.parametrize("order", [1, -1])
def test_a_reversal_wins_by_decision_time_not_arrival(ledger, order):
    ledger.outcome("T01", "A")
    verdicts = [(True, "settlement-1", NOON), (False, "reopened-1", LATER)]
    for verified, evidence, decided_at in verdicts[::order]:
        ledger.verdict("T01", verified, evidence, decided_at)
    report = ledger.report()["A"]
    assert (report.verified, report.undecided) == (0, 0)


@pytest.mark.parametrize("order", [1, -1])
def test_verdicts_that_disagree_at_one_moment_are_undecided(ledger, order):
    ledger.outcome("T01", "A")
    for verified in [True, False][::order]:
        ledger.verdict("T01", verified, "check", NOON)
    report = ledger.report()["A"]
    assert (report.verified, report.undecided) == (0, 1)
    ledger.verdict("T01", True, "second check", LATER)
    report = ledger.report()["A"]
    assert (report.verified, report.undecided) == (1, 0)


def test_incomplete_jobs(ledger):
    for outcome_id in ("complete", "no charges", "unpriced", "orphan correction", "corrects unpriced"):
        ledger.outcome(outcome_id, "A")
    ledger.charge("a", "tool", 5, outcome_id="complete")
    ledger.charge("b", "tool", -1, outcome_id="complete", adjusts_event_id="a")
    ledger.charge("c", "tool", 5, outcome_id="unpriced")
    ledger.charge("d", "tool", None, outcome_id="unpriced")
    ledger.charge("e", "tool", -1, outcome_id="orphan correction", adjusts_event_id="missing")
    ledger.charge("f", "tool", -1, outcome_id="corrects unpriced", adjusts_event_id="d")
    ledger.charge("g", "tool", 5, outcome_id="no policy")
    report = ledger.report()
    assert (report["A"].jobs, report["A"].incomplete) == (5, 4)
    assert (report[None].jobs, report[None].incomplete) == (1, 1)


def test_missing_amounts_are_not_shown_as_zero(ledger):
    ledger.outcome("T01", "A")
    ledger.charge("e1", "tool", None, outcome_id="T01", purpose="verification")
    ledger.verdict("T01", True, "settlement-1", NOON)
    report = ledger.report()
    assert report["A"].total is None and report["A"].cost_per_verified is None
    assert report["A"].by_outcome == {"T01": None}
    assert report["A"].by_purpose == {"verification": None}
    assert report["A"].by_kind == {"tool": None}
    assert "$0.00" not in str(report)


def test_unknown_and_untagged_are_different(ledger):
    ledger.outcome("T01", "A")
    ledger.charge("e1", "tool", 5, outcome_id="T01", purpose="unknown", purpose_source="inferred")
    ledger.charge("e2", "tool", 7, outcome_id="T01")
    assert ledger.report()["A"].by_purpose == {"unknown": 5, "untagged": 7}


def test_the_command_prints_the_report(ledger, tmp_path, monkeypatch, capsys):
    ledger.outcome("T01", "A")
    ledger.outcome("T02", "B")
    ledger.charge("e1", "model", dollars("1234.565"), outcome_id="T01", purpose="execution")
    ledger.charge("e2", "tool", 75, outcome_id="T02")
    ledger.charge("e3", "tool", None, outcome_id="T03")
    ledger.verdict("T01", True, "settlement-1", NOON)
    monkeypatch.setattr(sys, "argv", ["agent-cost", str(tmp_path / "costs.db")])
    main()
    assert capsys.readouterr().out == """\
policy                             A             B     (none)
jobs                               1             1          1
verified jobs                      1             0          0
undecided jobs                     0             1          1
incomplete jobs                    0             0          1
total spend                $1,234.57  $0.000000075  not known
cost per verified outcome  $1,234.57             -          -
spend by purpose
  execution                $1,234.57             -          -
  untagged                         -  $0.000000075  not known
spend by kind
  model                    $1,234.57             -          -
  tool                             -  $0.000000075  not known
"""


def test_the_command_does_not_create_a_missing_file(tmp_path, monkeypatch):
    path = tmp_path / "typo.db"
    monkeypatch.setattr(sys, "argv", ["agent-cost", str(path)])
    with pytest.raises(SystemExit):
        main()
    assert not path.exists()
