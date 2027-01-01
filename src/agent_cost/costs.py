"""Exact money arithmetic. Every amount is a whole number of billionths of a dollar."""

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta, timezone
from fractions import Fraction

TOKEN_KINDS = {"input_tokens", "cached_input_tokens", "output_tokens"}


def dollars(value: str | int) -> int:
    """Convert dollars, such as "0.75", to billionths of a dollar."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise TypeError('give dollars as a string such as "0.75", not a float')
    amount = Fraction(value) * 10**9
    if amount.denominator != 1:
        raise ValueError(f"{value!r} is finer than a billionth of a dollar")
    return amount.numerator


def split(total: int, weights: Sequence[int]) -> list[int]:
    """Share total in proportion to weights. The shares add back to exactly total.

    Billionths left over after rounding down go to the largest remainders,
    earliest first.
    """
    whole_number(total, "total")
    for weight in weights:
        whole_number(weight, "weight", minimum=0)
    whole = sum(weights)
    if whole == 0:
        raise ValueError("at least one weight must be above zero")
    shares = [total * weight // whole for weight in weights]
    by_remainder = sorted(range(len(weights)), key=lambda i: -(total * weights[i] % whole))
    for i in by_remainder[: total - sum(shares)]:
        shares[i] += 1
    return shares


def model_cost(usage: dict[str, int], rates: dict[str, int]) -> int:
    """Price one model call.

    Both dictionaries have the keys input_tokens, cached_input_tokens and
    output_tokens. input_tokens includes the cached ones. Rates are billionths
    of a dollar per million tokens. Other keys are refused, so tokens that need
    their own price are never dropped silently.
    """
    for name, numbers in (("usage", usage), ("rates", rates)):
        if set(numbers) != TOKEN_KINDS:
            raise ValueError(f"{name} needs exactly these keys: {sorted(TOKEN_KINDS)}")
        for key, number in numbers.items():
            whole_number(number, f"{name} {key}", minimum=0)
    uncached = usage["input_tokens"] - usage["cached_input_tokens"]
    if uncached < 0:
        raise ValueError("cached_input_tokens cannot be more than input_tokens")
    return _divide(
        uncached * rates["input_tokens"]
        + usage["cached_input_tokens"] * rates["cached_input_tokens"]
        + usage["output_tokens"] * rates["output_tokens"],
        1_000_000,
    )


def review_cost(sessions: Iterable[tuple[datetime, datetime]], hourly_rate: int) -> int:
    """Price one reviewer's (start, end) sessions, counting overlapping time once.

    Call it once per reviewer. The rate is billionths of a dollar per hour.
    """
    whole_number(hourly_rate, "hourly_rate", minimum=0)
    sessions = sorted((in_utc(start), in_utc(end)) for start, end in sessions)
    if not sessions:
        raise ValueError("no sessions given")
    active = timedelta()
    counted_until = sessions[0][0]
    for start, end in sessions:
        if end < start:
            raise ValueError("a session ends before it starts")
        if end > counted_until:
            active += end - max(start, counted_until)
            counted_until = end
    return _divide(active // timedelta(microseconds=1) * hourly_rate, 3_600_000_000)


def whole_number(value: int, name: str, minimum: int | None = None) -> None:
    """Refuse anything but an int, including floats and booleans."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be a whole number, not {value!r}")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} cannot be below {minimum}")


def in_utc(moment: datetime) -> datetime:
    if not isinstance(moment, datetime) or moment.utcoffset() is None:
        raise ValueError("times must be datetimes with a time zone")
    return moment.astimezone(timezone.utc)


def _divide(amount: int, by: int) -> int:
    """Divide to the nearest whole number, with halves rounded up."""
    return (2 * amount + by) // (2 * by)
