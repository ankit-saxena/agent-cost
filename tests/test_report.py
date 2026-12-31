import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from fractions import Fraction

import pytest

from agent_cost import dollars
from agent_cost.cli import main
from agent_cost.ledger import read_report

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
    for outcome_id in ("complete", "no charges", "unpriced", "orphan correction"):
        ledger.outcome(outcome_id, "A")
    ledger.charge("a", "tool", 5, outcome_id="complete")
    ledger.charge("b", "tool", -1, outcome_id="complete", adjusts_event_id="a")
    ledger.charge("c", "tool", 5, outcome_id="unpriced")
    ledger.charge("d", "tool", None, outcome_id="unpriced")
    ledger.charge("e", "tool", -1, outcome_id="orphan correction", adjusts_event_id="missing")
    ledger.charge("g", "tool", 5, outcome_id="no policy")
    report = ledger.report()
    assert (report["A"].jobs, report["A"].incomplete) == (4, 3)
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
    # The inferred part really is zero here: nothing was inferred.
    assert [x for x in str(report).splitlines() if "$0.00" in x and "inferred" not in x] == []


def test_unknown_and_untagged_are_different(ledger):
    ledger.outcome("T01", "A")
    ledger.charge("e1", "tool", 5, outcome_id="T01", purpose="unknown", purpose_source="inferred")
    ledger.charge("e2", "tool", 7, outcome_id="T01")
    assert ledger.report()["A"].by_purpose == {"unknown": 5, "untagged": 7}


def test_inferred_spend_is_part_of_the_total(ledger):
    for policy in "AB":
        ledger.outcome(policy, policy)
        ledger.charge(f"{policy}-1", "tool", 5, outcome_id=policy, purpose="recovery")
        ledger.charge(f"{policy}-2", "tool", 1, outcome_id=policy)
    ledger.charge("A-3", "tool", 7, outcome_id="A", purpose="recovery", purpose_source="inferred")
    a, b = ledger.report()["A"], ledger.report()["B"]
    assert (a.inferred_purpose, a.total, a.by_purpose) == (7, 13, {"recovery": 12, "untagged": 1})
    assert (b.inferred_purpose, b.total) == (0, 6)


def test_unpriced_inferred_spend_is_not_shown_as_zero(ledger):
    ledger.outcome("T01", "A")
    ledger.charge("e1", "tool", 5, outcome_id="T01", purpose="recovery")
    ledger.charge("e2", "tool", None, outcome_id="T01", purpose="setup", purpose_source="inferred")
    assert ledger.report()["A"].inferred_purpose is None


def test_only_policies_with_incomplete_jobs_are_marked_not_final(ledger):
    for policy, amount in (("A", 5), ("B", None)):
        ledger.outcome(policy, policy)
        ledger.charge(policy, "tool", amount, outcome_id=policy)
    notes = [line for line in str(ledger.report()).splitlines() if "may change" in line]
    assert notes == [
        "Not final: policy B has incomplete jobs (1). "
        "Its totals and cost per verified outcome may change."
    ]
    ledger.charge("B", "tool", 5, outcome_id="B")
    assert "may change" not in str(ledger.report())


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
  part that was inferred       $0.00         $0.00      $0.00
spend by kind
  model                    $1,234.57             -          -
  tool                             -  $0.000000075  not known
Not final: policy (none) has incomplete jobs (1). Its totals and cost per verified outcome may change.
"""


def test_an_empty_ledger_says_so(ledger):
    assert str(ledger.report()) == "No jobs recorded."


def test_the_command_survives_a_name_the_terminal_cannot_show(ledger, tmp_path):
    ledger.outcome("T01", "\u5ba1\u67e5")
    result = subprocess.run(
        [sys.executable, "-c", "from agent_cost.cli import main; main()", tmp_path / "costs.db"],
        env={**os.environ, "PYTHONIOENCODING": "cp1252"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "\\u5ba1\\u67e5" in result.stdout


def make_empty(path):
    path.touch()


def make_text(path):
    path.write_text("not a database, but long enough to look at" * 50)


def make_other_database(path):
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE customers (name TEXT)")


def make_similar_database(path):
    with closing(sqlite3.connect(path)) as db:
        for table in ("outcomes", "verdicts", "charges"):
            db.execute(f"CREATE TABLE {table} (something_else TEXT)")


@pytest.mark.parametrize(
    "make", [make_empty, make_text, make_other_database, make_similar_database]
)
def test_the_command_refuses_other_files_and_leaves_them_alone(make, tmp_path, monkeypatch, capsys):
    path = tmp_path / "other file #1.db"
    make(path)
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["agent-cost", str(path)])
    with pytest.raises(SystemExit) as stopped:
        main()
    assert stopped.value.code == 2
    assert "as an agent-cost ledger" in capsys.readouterr().err
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_the_command_does_not_change_a_ledger(ledger, tmp_path, monkeypatch, capsys):
    ledger.charge("e1", "tool", 5, outcome_id="T01")
    path = tmp_path / "costs.db"
    path.chmod(0o444)  # even a file nobody may write to can be read
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["agent-cost", str(path)])
    main()
    assert "total spend" in capsys.readouterr().out
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]
    path.chmod(0o644)


def test_the_command_reads_through_a_connection_that_cannot_write(ledger, tmp_path, monkeypatch):
    def try_to_write(db):
        db.execute("INSERT INTO outcomes VALUES ('T01', 'A', 'now')")

    monkeypatch.setattr("agent_cost.ledger._add_up", try_to_write)
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        read_report(tmp_path / "costs.db")


def test_the_command_does_not_create_a_missing_file(tmp_path, monkeypatch, capsys):
    path = tmp_path / "typo.db"
    monkeypatch.setattr(sys, "argv", ["agent-cost", str(path)])
    with pytest.raises(SystemExit):
        main()
    assert "no such file" in capsys.readouterr().err
    assert not path.exists()
