from oculus_vision.models import UserState, stress_level
from oculus_vision.servo import NullServo, RecordingServo, Servo


def test_default_state_serializes():
    j = UserState().model_dump(mode="json")
    assert j["present"] is False and j["mode"] == "normal" and j["stress"]["score"] is None


def test_levels():
    assert [stress_level(x) for x in (10, 35, 60, 80)] == ["low", "moderate", "elevated", "high"]


def test_servo_doubles_match_protocol():
    assert isinstance(NullServo(), Servo) and isinstance(RecordingServo(), Servo)
