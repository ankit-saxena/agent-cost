import random
from datetime import datetime, timedelta, timezone

import pytest

from agent_cost import dollars, model_cost, review_cost, split

NOON = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)


def session(start_minute, end_minute):
    return NOON + timedelta(minutes=start_minute), NOON + timedelta(minutes=end_minute)


def tokens(input_tokens, cached_input_tokens, output_tokens):
    return {
        "input_tokens": input_tokens,
        "cached_input_tokens": cached_input_tokens,
        "output_tokens": output_tokens,
    }


def test_dollars_is_exact():
    assert dollars("0.75") == 750_000_000
    assert dollars("0.000000001") == 1
    assert dollars("-2") == -2_000_000_000
    assert dollars(60) == 60_000_000_000


@pytest.mark.parametrize("value", [0.75, True, None])
def test_dollars_refuses_floats_and_other_types(value):
    with pytest.raises(TypeError):
        dollars(value)


@pytest.mark.parametrize("value", ["0.0000000001", "1/3", "nan", "", "five"])
def test_dollars_refuses_what_it_cannot_hold_exactly(value):
    with pytest.raises(ValueError):
        dollars(value)


def test_split_gives_leftovers_to_the_largest_remainders():
    assert split(100, [1, 1, 1]) == [34, 33, 33]
    assert split(10, [1, 2, 4]) == [1, 3, 6]
    assert split(-100, [1, 1, 1]) == [-33, -33, -34]


def test_split_always_adds_back_to_the_total():
    rng = random.Random(20270103)
    for _ in range(5_000):
        total = rng.randint(-(10**12), 10**12)
        weights = [rng.choice([0, rng.randint(1, 10**6)]) for _ in range(rng.randint(1, 20))] + [1]
        shares = split(total, weights)
        assert sum(shares) == total
        for share, weight in zip(shares, weights):
            assert abs(share * sum(weights) - total * weight) < sum(weights)
            assert weight or share == 0


@pytest.mark.parametrize("weights", [[], [0, 0], [2, -1]])
def test_split_refuses_weights_it_cannot_share_by(weights):
    with pytest.raises(ValueError):
        split(100, weights)


def test_split_refuses_floats():
    with pytest.raises(TypeError):
        split(100, [0.5, 0.5])
    with pytest.raises(TypeError):
        split(1.0, [1])


def test_model_cost_charges_cached_tokens_once():
    rates = tokens(dollars("5"), dollars("0.50"), dollars("10"))
    assert model_cost(tokens(100_000, 0, 25_000), rates) == dollars("0.75")
    # 60,000 uncached at $5, 40,000 cached at $0.50, 25,000 output at $10.
    assert model_cost(tokens(100_000, 40_000, 25_000), rates) == dollars("0.57")


def test_model_cost_keeps_the_price_of_a_single_token():
    assert model_cost(tokens(1, 0, 0), tokens(dollars("0.075"), 0, 0)) == 75


def test_model_cost_refuses_bad_usage():
    rates = tokens(1, 1, 1)
    with pytest.raises(ValueError, match="cannot be more than"):
        model_cost(tokens(10, 11, 0), rates)
    with pytest.raises(ValueError):
        model_cost(tokens(-1, 0, 0), rates)
    with pytest.raises(TypeError):
        model_cost(tokens(1.5, 0, 0), rates)
    with pytest.raises(ValueError, match="exactly these keys"):
        model_cost({"input_tokens": 1, "output_tokens": 1}, rates)
    with pytest.raises(ValueError, match="exactly these keys"):
        model_cost({**tokens(1, 0, 0), "cache_write_tokens": 5}, rates)


def test_review_cost_counts_active_time_only():
    # Three minutes, a wait of three hours, then one minute.
    assert review_cost([session(0, 3), session(183, 184)], dollars(60)) == dollars(4)


def test_review_cost_merges_one_reviewers_overlaps():
    assert review_cost([session(0, 10), session(5, 15)], dollars(60)) == dollars(15)
    assert review_cost([session(0, 10), session(2, 3)], dollars(60)) == dollars(10)
    assert review_cost([session(5, 15), session(0, 10), session(0, 10)], dollars(60)) == dollars(15)


def test_two_reviewers_both_count():
    both = review_cost([session(0, 10)], dollars(60)) + review_cost([session(0, 10)], dollars(60))
    assert both == dollars(20)


def test_review_cost_compares_real_moments_across_time_zones():
    india = timezone(timedelta(hours=5, minutes=30))
    start, end = session(0, 10)
    same = (start.astimezone(india), end.astimezone(india))
    assert review_cost([(start, end), same], dollars(60)) == dollars(10)


def test_review_cost_refuses_bad_sessions():
    with pytest.raises(ValueError, match="ends before"):
        review_cost([session(5, 1)], dollars(60))
    with pytest.raises(ValueError, match="time zone"):
        review_cost([(datetime(2027, 1, 1), datetime(2027, 1, 2))], dollars(60))
    with pytest.raises(ValueError, match="no sessions"):
        review_cost([], dollars(60))
    with pytest.raises(TypeError):
        review_cost([session(0, 1)], 60.0)
