from alexa_bridge.status import describe_status
from alexa_bridge.vision import MOCK_STATE


def test_offline():
    assert "offline" in describe_status(None)


def test_not_present():
    assert "can't see you" in describe_status({"present": False})


def test_full_state():
    t = describe_status(MOCK_STATE)
    assert "elevated" in t and "brow furrow" in t and "18 minutes" in t
    assert "around 84" in t and "74 minutes" in t and "You look tense" in t


def test_low_confidence_hr_hidden():
    s = {**MOCK_STATE, "vitals": {"heart_rate_bpm": 90, "hr_confidence": 0.2}}
    assert "heart rate is around" not in describe_status(s)
