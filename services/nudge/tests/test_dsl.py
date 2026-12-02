import pytest

from oculus_nudge.dsl import ConditionError, evaluate, parse_condition

S = {"state": {"stress": {"level": "high", "score": 90}, "present": True, "vitals": {"perclos": None}}, "event": {"faces": 2}, "derived": {"away_minutes": 5}}


def ev(raw):
    return evaluate(parse_condition(raw), S)


@pytest.mark.parametrize("raw,expected", [
    ({"field": "stress.level", "eq": "high"}, True),
    ({"field": "state.stress.level", "ne": "high"}, False),
    ({"field": "stress.score", "lt": 91}, True),
    ({"field": "stress.score", "lte": 90}, True),
    ({"field": "stress.score", "gt": 90}, False),
    ({"field": "stress.score", "gte": 90}, True),
    ({"field": "stress.level", "in": ["elevated", "high"]}, True),
    ({"field": "stress.level", "not_in": ["elevated", "high"]}, False),
    ({"field": "vitals.perclos", "is_null": True}, True),
    ({"field": "vitals.perclos", "is_null": False}, False),
    ({"field": "vitals.perclos", "gte": 0.1}, False),  # null leaf is false...
    ({"field": "vitals.perclos", "ne": 0.1}, False),  # ...even for ne
    ({"field": "vitals.heart_rate_bpm", "gte": 1}, False),  # missing path
    ({"field": "event.faces", "gte": 2}, True),
    ({"field": "away_minutes", "gte": 5}, True),
    ({"all": [{"field": "present", "eq": True}, {"field": "stress.score", "gt": 80}]}, True),
    ({"any": [{"field": "present", "eq": False}, {"field": "stress.score", "gt": 95}]}, False),
    ({"not": {"field": "present", "eq": False}}, True),
])
def test_eval(raw, expected):
    assert ev(raw) is expected


def test_type_mismatch_is_false_not_crash():
    assert ev({"field": "stress.level", "gt": 5}) is False


@pytest.mark.parametrize("raw", [
    {"field": "stress.level", "in": "high"}, {"field": "stress.score", "gt": "x"}, {"all": []},
    {"field": "x"}, {"eq": 1}, "stress", {"field": "stress.level", "is_null": "yes"},
])
def test_invalid(raw):
    with pytest.raises(ConditionError):
        parse_condition(raw)
