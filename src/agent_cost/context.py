"""Carry the outcome ID from the start of a job to every charge made for it."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_outcome_id: ContextVar[str | None] = ContextVar("agent_cost_outcome_id", default=None)


@contextmanager
def track(outcome_id: str) -> Iterator[None]:
    """Charges made inside this block belong to outcome_id."""
    if not isinstance(outcome_id, str) or not outcome_id:
        raise ValueError("outcome_id must be a non-empty string")
    token = _outcome_id.set(outcome_id)
    try:
        yield
    finally:
        _outcome_id.reset(token)


def current() -> dict[str, str]:
    """Return the current ID as a plain dictionary, to send to another thread,
    process or queue. The receiver continues the job with track(**ids).
    """
    outcome_id = _outcome_id.get()
    if outcome_id is None:
        raise LookupError("no outcome: use track(outcome_id) or pass outcome_id")
    return {"outcome_id": outcome_id}
