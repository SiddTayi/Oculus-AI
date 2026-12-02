import pytest

from oculus_vision.expression import LABELS, ExpressionTracker, expression_scores

PROTOS = {
    "happy": {"mouthSmileLeft": 0.8, "mouthSmileRight": 0.8, "cheekSquintLeft": 0.4, "cheekSquintRight": 0.4},
    "frown": {"browDownLeft": 0.7, "browDownRight": 0.7, "mouthFrownLeft": 0.5, "mouthFrownRight": 0.5},
    "surprised": {"browInnerUp": 0.9, "browOuterUpLeft": 0.8, "browOuterUpRight": 0.8, "eyeWideLeft": 0.7,
                  "eyeWideRight": 0.7, "jawOpen": 0.5},
    "tired": {"eyeSquintLeft": 0.8, "eyeSquintRight": 0.8, "eyeBlinkLeft": 0.6, "eyeBlinkRight": 0.6, "jawOpen": 0.8},
}


@pytest.mark.parametrize("label", PROTOS)
def test_prototype_wins(label):
    s = expression_scores(PROTOS[label])
    assert max(s, key=s.get) == label


def test_empty_is_neutral_and_sums_to_one():
    s = expression_scores({})
    assert s["neutral"] == 1.0 and set(s) == set(LABELS)


@pytest.mark.parametrize("label", PROTOS)
def test_sum_is_one(label):
    assert abs(sum(expression_scores(PROTOS[label]).values()) - 1.0) < 0.005


def test_rest_baseline_cancels_resting_smile():
    b = {"mouthSmileLeft": 0.3, "mouthSmileRight": 0.3}
    assert expression_scores(b)["happy"] > 0.2
    assert expression_scores(b, rest=b)["neutral"] == 1.0


def test_tracker_hysteresis():
    tr = ExpressionTracker()
    for i in range(10):
        e = tr.update(i * 0.1, {})
    assert e.dominant == "neutral"
    # a brief frown does not flip the label...
    e = tr.update(1.0, PROTOS["frown"])
    assert e.dominant == "neutral"
    # ...a sustained one does
    for i in range(1, 30):
        e = tr.update(1.0 + i * 0.1, PROTOS["frown"])
    assert e.dominant == "frown"
    assert abs(sum(e.scores.values()) - 1.0) < 0.011
