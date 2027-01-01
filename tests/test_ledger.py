import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from agent_cost import Ledger

NOON = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)

FULL = {
    "event_id": "e1",
    "kind": "model",
    "amount": 5,
    "outcome_id": "T01",
    "purpose": "execution",
    "purpose_source": "inferred",
    "confidence": 0.8,
    "usage": {"input_tokens": 10, "output_tokens": 2},
    "price_version": "v1",
    "adjusts_event_id": None,
    "incurred_at": NOON,
}


def rows(tmp_path, table="charges"):
    with closing(sqlite3.connect(tmp_path / "costs.db")) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]


def total(ledger):
    return ledger.report()[None].total


def test_the_same_charge_twice_is_stored_once(ledger, tmp_path):
    ledger.charge(**FULL)
    reordered = {"output_tokens": 2, "input_tokens": 10}
    india = NOON.astimezone(timezone(timedelta(hours=5, minutes=30)))
    ledger.charge(**{**FULL, "usage": reordered, "incurred_at": india})
    assert len(rows(tmp_path)) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "tool"},
        {"amount": 6},
        {"amount": 0},
        {"outcome_id": "T02"},
        {"purpose": "recovery"},
        {"purpose": None, "purpose_source": None, "confidence": None},
        {"purpose_source": "declared", "confidence": None},
        {"confidence": 0.9},
        {"confidence": None},
        {"usage": {"input_tokens": 11, "output_tokens": 2}},
        {"price_version": "v2"},
        {"adjusts_event_id": "e0"},
        {"incurred_at": NOON + timedelta(microseconds=1)},
        {"incurred_at": None},
    ],
    ids=str,
)
def test_the_same_id_with_different_data_is_refused(ledger, tmp_path, change):
    ledger.charge(**FULL)
    before = rows(tmp_path)
    with pytest.raises(ValueError, match="already has"):
        ledger.charge(**{**FULL, **change})
    assert rows(tmp_path) == before


def test_two_real_requests_are_two_charges(ledger):
    ledger.charge("request-1", "model", 5, outcome_id="T01")
    ledger.charge("request-2", "model", 5, outcome_id="T01")
    assert total(ledger) == 10


def test_settling_fills_amount_usage_and_price_version(ledger, tmp_path):
    empty = {**FULL, "amount": None, "usage": None, "price_version": None}
    ledger.charge(**empty)
    assert total(ledger) is None
    ledger.charge(**FULL)
    assert total(ledger) == 5
    first, second = rows(tmp_path)
    assert first["amount"] is None and first["usage"] is None
    assert (second["amount"], second["price_version"]) == (5, "v1")


def test_resending_the_empty_version_after_settling_is_ignored(ledger, tmp_path):
    empty = {**FULL, "amount": None, "usage": None, "price_version": None}
    ledger.charge(**empty)
    ledger.charge(**FULL)
    settled = rows(tmp_path)
    ledger.charge(**empty)
    assert rows(tmp_path) == settled
    assert total(ledger) == 5
    assert ledger.report()[None].by_outcome == {"T01": 5}


def test_an_empty_version_that_arrives_after_the_price_is_ignored(ledger):
    ledger.charge("e1", "tool", 5, outcome_id="T01")
    ledger.charge("e1", "tool", None, outcome_id="T01")
    assert total(ledger) == 5


def test_a_filled_value_never_changes(ledger):
    ledger.charge("e1", "model", None, outcome_id="T01", usage={"input_tokens": 1})
    with pytest.raises(ValueError, match="usage"):
        ledger.charge("e1", "model", 5, outcome_id="T01", usage={"input_tokens": 2})
    assert total(ledger) is None  # the refused charge left no price behind
    ledger.charge("e1", "model", 5, outcome_id="T01")
    ledger.charge("e1", "model", None, outcome_id="T01", price_version="v1")
    with pytest.raises(ValueError, match="amount"):
        ledger.charge("e1", "model", 6, outcome_id="T01")
    with pytest.raises(ValueError, match="price_version"):
        ledger.charge("e1", "model", 5, outcome_id="T01", price_version="v2")
    assert total(ledger) == 5


def test_zero_is_a_price(ledger):
    ledger.outcome("T01", "A")
    ledger.charge("e1", "tool", 0, outcome_id="T01")
    with pytest.raises(ValueError, match="amount"):
        ledger.charge("e1", "tool", 5, outcome_id="T01")
    report = ledger.report()["A"]
    assert (report.total, report.incomplete) == (0, 0)


def test_only_a_correction_can_be_negative(ledger):
    ledger.charge("e1", "tool", 5, outcome_id="T01")
    with pytest.raises(ValueError, match="below 0"):
        ledger.charge("e2", "tool", -2, outcome_id="T01")
    ledger.charge("e2", "tool", -2, outcome_id="T01", adjusts_event_id="e1")
    assert total(ledger) == 3


@pytest.mark.parametrize("order", [1, -1])
def test_a_correction_must_have_the_outcome_of_its_original(ledger, tmp_path, order):
    original = {"event_id": "e1", "kind": "tool", "amount": 5, "outcome_id": "T01"}
    correction = {**original, "event_id": "e2", "amount": -2, "adjusts_event_id": "e1"}
    first, second = [original, correction][::order]
    ledger.charge(**first)
    before = rows(tmp_path)
    with pytest.raises(ValueError, match="same outcome as its original"):
        ledger.charge(**{**second, "outcome_id": "T02"})
    assert rows(tmp_path) == before
    ledger.charge(**second)
    assert total(ledger) == 3


@pytest.mark.parametrize(
    "change, error",
    [
        ({"event_id": ""}, ValueError),
        ({"outcome_id": ""}, ValueError),
        ({"price_version": ""}, ValueError),
        ({"kind": "coffee"}, ValueError),
        ({"purpose": "assurance"}, ValueError),
        ({"purpose_source": "guessed"}, ValueError),
        ({"purpose_source": "declared"}, ValueError),  # a declared label with a confidence
        ({"purpose": None}, ValueError),  # a source and confidence for no label
        ({"purpose": None, "purpose_source": None}, ValueError),
        ({"confidence": 1.1}, ValueError),
        ({"confidence": float("nan")}, ValueError),
        ({"amount": 0.75}, TypeError),
        ({"amount": True}, TypeError),
        ({"usage": "10 tokens"}, TypeError),
        ({"adjusts_event_id": "e1"}, ValueError),
        ({"incurred_at": datetime(2027, 1, 1)}, ValueError),
    ],
    ids=str,
)
def test_bad_charges_are_refused_and_not_stored(ledger, tmp_path, change, error):
    with pytest.raises(error):
        ledger.charge(**{**FULL, **change})
    assert rows(tmp_path) == []


def test_a_purpose_in_code_is_declared_and_a_missing_one_is_not_guessed(ledger, tmp_path):
    ledger.charge("e1", "tool", 5, outcome_id="T01", purpose="recovery")
    ledger.charge("e2", "tool", 5, outcome_id="T01")
    first, second = rows(tmp_path)
    assert (first["purpose"], first["purpose_source"]) == ("recovery", "declared")
    assert (second["purpose"], second["purpose_source"]) == (None, None)


def test_an_outcome_keeps_its_policy(ledger):
    ledger.outcome("T01", "A")
    ledger.outcome("T01", "A")
    with pytest.raises(ValueError, match="already has policy"):
        ledger.outcome("T01", "B")
    assert list(ledger.report()) == ["A"]


def test_bad_verdicts_are_refused(ledger):
    with pytest.raises(ValueError, match="evidence"):
        ledger.verdict("T01", True, "", NOON)
    with pytest.raises(TypeError):
        ledger.verdict("T01", 1, "settlement-1", NOON)
    with pytest.raises(ValueError, match="time zone"):
        ledger.verdict("T01", True, "settlement-1", datetime(2027, 1, 1))
    assert ledger.report() == {}


@pytest.mark.parametrize("table", ["outcomes", "verdicts", "charges"])
def test_the_database_refuses_edits_and_deletes(ledger, tmp_path, table):
    ledger.outcome("T01", "A")
    ledger.verdict("T01", True, "settlement-1", NOON)
    ledger.charge(**FULL)
    before = rows(tmp_path, table)
    with closing(sqlite3.connect(tmp_path / "costs.db")) as db:
        for statement in (f"UPDATE {table} SET outcome_id = 'x'", f"DELETE FROM {table}"):
            with pytest.raises(sqlite3.IntegrityError, match="only added to"):
                db.execute(statement)
    assert rows(tmp_path, table) == before


def test_the_ledger_survives_being_reopened(ledger, tmp_path):
    ledger.charge(**FULL)
    assert total(Ledger(tmp_path / "costs.db")) == 5
