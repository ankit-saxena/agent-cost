"""The ledger: three SQLite tables that are only ever added to."""

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .context import current
from .costs import in_utc, whole_number
from .report import Report, build_report

KINDS = ("model", "tool", "human_review", "shared")
PURPOSES = (
    "understanding", "discovery", "planning", "setup", "execution",
    "verification", "recovery", "reporting", "mixed", "unknown",
)

# One charge can take several rows. Each later row holds only what it filled in,
# so taking MAX over an event's rows gives the one value that was recorded.
_FIXED = (
    "outcome_id", "kind", "purpose", "purpose_source", "confidence",
    "adjusts_event_id", "incurred_at",
)
_FILLABLE = ("amount", "usage", "price_version")
_CHARGES = f"""
    SELECT event_id, {", ".join(_FIXED)}, {", ".join(f"MAX({c}) AS {c}" for c in _FILLABLE)}
    FROM charges
"""

_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS outcomes (
        outcome_id TEXT PRIMARY KEY,
        policy TEXT NOT NULL,
        recorded_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS verdicts (
        outcome_id TEXT NOT NULL,
        verified INTEGER NOT NULL CHECK (verified IN (0, 1)),
        evidence TEXT NOT NULL,
        decided_at TEXT NOT NULL,
        recorded_at TEXT NOT NULL,
        UNIQUE (outcome_id, decided_at, verified, evidence)
    )""",
    """CREATE TABLE IF NOT EXISTS charges (
        event_id TEXT NOT NULL,
        outcome_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        purpose TEXT,
        purpose_source TEXT,
        confidence REAL,
        amount INTEGER,
        usage TEXT,
        price_version TEXT,
        adjusts_event_id TEXT,
        incurred_at TEXT,
        recorded_at TEXT NOT NULL,
        CHECK (amount >= 0 OR adjusts_event_id IS NOT NULL)
    )""",
    "CREATE INDEX IF NOT EXISTS charges_by_event ON charges (event_id)",
    "CREATE INDEX IF NOT EXISTS charges_by_original ON charges (adjusts_event_id)",
    """CREATE UNIQUE INDEX IF NOT EXISTS one_price_per_event
        ON charges (event_id) WHERE amount IS NOT NULL""",
] + [
    f"""CREATE TRIGGER IF NOT EXISTS {table}_no_{action} BEFORE {action} ON {table}
        BEGIN SELECT RAISE(ABORT, 'the ledger is only added to'); END"""
    for table in ("outcomes", "verdicts", "charges")
    for action in ("UPDATE", "DELETE")
]


class Ledger:
    """A ledger file. Any number of threads and processes can write to it at once."""

    def __init__(self, path: str | os.PathLike):
        self._path = os.path.abspath(path)
        with _transaction(self._path) as db:
            for statement in _SCHEMA:
                db.execute(statement)

    def outcome(self, outcome_id: str, policy: str) -> None:
        """Register a job and the policy it runs under."""
        _text(outcome_id=outcome_id, policy=policy)
        with _transaction(self._path) as db:
            old = db.execute(
                "SELECT policy FROM outcomes WHERE outcome_id = ?", (outcome_id,)
            ).fetchone()
            if old is None:
                _insert(db, "outcomes", {"outcome_id": outcome_id, "policy": policy})
            elif old["policy"] != policy:
                raise ValueError(f"outcome {outcome_id!r} already has policy {old['policy']!r}")

    def charge(
        self,
        event_id: str,
        kind: str,
        amount: int | None,
        *,
        outcome_id: str | None = None,
        purpose: str | None = None,
        purpose_source: str | None = None,
        confidence: float | None = None,
        usage: dict | None = None,
        price_version: str | None = None,
        adjusts_event_id: str | None = None,
        incurred_at: datetime | None = None,
    ) -> None:
        """Record one real cost, in billionths of a dollar. None means not known yet.

        Repeating an event_id is safe. A repeat may fill in an empty amount, usage
        or price_version. Any other difference raises ValueError. To correct a
        charge, record a new one for the same outcome with adjusts_event_id; only
        that can be negative.
        """
        if outcome_id is None:
            outcome_id = current()["outcome_id"]
        _text(event_id=event_id, outcome_id=outcome_id)
        for name, value in (("price_version", price_version), ("adjusts_event_id", adjusts_event_id)):
            if value is not None:
                _text(**{name: value})
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}")
        if adjusts_event_id == event_id:
            raise ValueError("a charge cannot adjust itself")
        if amount is not None:
            whole_number(amount, "amount", minimum=None if adjusts_event_id else 0)
        if usage is not None and not isinstance(usage, dict):
            raise TypeError("usage must be a dictionary")
        if purpose is not None and purpose_source is None:
            purpose_source = "declared"
        _check_label(purpose, purpose_source, confidence)

        new = {
            "event_id": event_id,
            "outcome_id": outcome_id,
            "kind": kind,
            "purpose": purpose,
            "purpose_source": purpose_source,
            "confidence": confidence,
            "amount": amount,
            "usage": None if usage is None else json.dumps(usage, sort_keys=True, allow_nan=False),
            "price_version": price_version,
            "adjusts_event_id": adjusts_event_id,
            "incurred_at": None if incurred_at is None else _timestamp(incurred_at),
        }
        with _transaction(self._path) as db:
            old = db.execute(
                _CHARGES + "WHERE event_id = ? GROUP BY event_id", (event_id,)
            ).fetchone()
            if old is None:
                _check_correction(db, event_id, outcome_id, adjusts_event_id)
            else:
                for name in _FIXED:
                    if new[name] != old[name]:
                        raise _conflict(event_id, name, old[name], new[name])
                for name in _FILLABLE:
                    if old[name] is not None:
                        if new[name] not in (None, old[name]):
                            raise _conflict(event_id, name, old[name], new[name])
                        new[name] = None  # already stored
                if all(new[name] is None for name in _FILLABLE):
                    return
            _insert(db, "charges", new)

    def verdict(self, outcome_id: str, verified: bool, evidence: str, decided_at: datetime) -> None:
        """Record whether a job was found to be done. The latest decided_at wins.

        To reverse a verified job, record a later verdict of False.
        """
        _text(outcome_id=outcome_id, evidence=evidence)
        if not isinstance(verified, bool):
            raise TypeError("verified must be True or False")
        row = {
            "outcome_id": outcome_id,
            "verified": verified,
            "evidence": evidence,
            "decided_at": _timestamp(decided_at),
        }
        with _transaction(self._path) as db:
            _insert(db, "verdicts", row, "ON CONFLICT DO NOTHING")

    def report(self) -> Report:
        """Add up the ledger as it is now, grouped by policy."""
        with _transaction(self._path, "BEGIN") as db:
            return _add_up(db)


def read_report(path: str | os.PathLike) -> Report:
    """Report on a ledger file that is opened read-only.

    Raises sqlite3.DatabaseError if the file is not a ledger.
    """
    address = Path(path).absolute().as_uri() + "?mode=ro"
    with _transaction(address, "BEGIN", uri=True) as db:
        return _add_up(db)


@contextmanager
def _transaction(
    database: str, begin: str = "BEGIN IMMEDIATE", uri: bool = False
) -> Iterator[sqlite3.Connection]:
    """Open the file for one all-or-nothing step.

    BEGIN IMMEDIATE lets one writer in at a time, so checking for an event and
    then adding it cannot be interrupted by another writer.
    """
    with closing(sqlite3.connect(database, timeout=60, isolation_level=None, uri=uri)) as db:
        db.row_factory = sqlite3.Row
        with db:
            db.execute(begin)
            yield db


def _add_up(db: sqlite3.Connection) -> Report:
    return build_report(
        outcomes=db.execute("SELECT outcome_id, policy FROM outcomes").fetchall(),
        charges=db.execute(_CHARGES + "GROUP BY event_id").fetchall(),
        verdicts=db.execute(
            """SELECT outcome_id, verified FROM verdicts AS v WHERE decided_at =
               (SELECT MAX(decided_at) FROM verdicts WHERE outcome_id = v.outcome_id)"""
        ).fetchall(),
    )


def _check_correction(
    db: sqlite3.Connection, event_id: str, outcome_id: str, adjusts_event_id: str | None
) -> None:
    """Refuse a correction and an original that name different outcomes.

    Either one can arrive first, so look for both.
    """
    other = db.execute(
        """SELECT event_id, outcome_id FROM charges
           WHERE (event_id = ? OR adjusts_event_id = ?) AND outcome_id != ? LIMIT 1""",
        (adjusts_event_id, event_id, outcome_id),
    ).fetchone()
    if other is not None:
        raise ValueError(
            f"a correction needs the same outcome as its original: event {event_id!r} has "
            f"{outcome_id!r}, event {other['event_id']!r} has {other['outcome_id']!r}"
        )


def _insert(db: sqlite3.Connection, table: str, row: dict, suffix: str = "") -> None:
    row = {**row, "recorded_at": _timestamp(datetime.now(timezone.utc))}
    places = ", ".join("?" * len(row))
    db.execute(
        f"INSERT INTO {table} ({', '.join(row)}) VALUES ({places}) {suffix}", tuple(row.values())
    )


def _check_label(purpose: str | None, source: str | None, confidence: float | None) -> None:
    if purpose is not None and purpose not in PURPOSES:
        raise ValueError(f"purpose must be one of {PURPOSES}")
    if purpose is None and source is not None:
        raise ValueError("purpose_source needs a purpose")
    if source not in (None, "declared", "inferred"):
        raise ValueError("purpose_source must be 'declared' or 'inferred'")
    if confidence is not None:
        if source != "inferred":
            raise ValueError("only an inferred purpose has a confidence")
        if isinstance(confidence, bool) or not 0 <= confidence <= 1:
            raise ValueError("confidence must be from 0 to 1")


def _text(**values: str) -> None:
    for name, value in values.items():
        if not isinstance(value, str) or not value:
            raise ValueError(f"{name} must be a non-empty string")


def _timestamp(moment: datetime) -> str:
    """One fixed UTC format, so that sorting the text sorts the times."""
    return in_utc(moment).isoformat(timespec="microseconds")


def _conflict(event_id: str, name: str, old: object, new: object) -> ValueError:
    return ValueError(f"event {event_id!r} already has {name} {old!r}, not {new!r}")
