"""Servo interface shared by the tracking controller (WI-1) and the serial driver (WI-2).

OWNED BY: main (architect). WI-2 provides `ServoLink` in servo_link.py implementing this Protocol.
WI-1 must only depend on this Protocol (and NullServo / RecordingServo for tests).
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class Servo(Protocol):
    @property
    def connected(self) -> bool: ...
    def set_target(self, angle: float) -> None: ...  # pan degrees, firmware clamps + eases
    def center(self) -> None: ...
    # nod/shake may return the gesture duration in seconds (ServoLink does, from the firmware's OK N/H reply),
    # or None when unknown (no hardware / test doubles). Callers must not rely on a value (I-6).
    def nod(self) -> float | None: ...
    def shake(self) -> float | None: ...
    def look_away(self, angle: float | None = None) -> None: ...
    def heartbeat(self) -> None: ...  # keeps the firmware watchdog happy (~1 Hz)
    def current_angle(self) -> float | None: ...  # last known angle
    def close(self) -> None: ...


class NullServo:
    """No hardware attached. Remembers the target so the API can report it."""

    def __init__(self, start: float = 90.0):
        self._angle = start

    @property
    def connected(self) -> bool:
        return False

    def set_target(self, angle: float) -> None:
        self._angle = angle

    def center(self) -> None:
        self._angle = 90.0

    def nod(self) -> None: ...
    def shake(self) -> None: ...

    def look_away(self, angle: float | None = None) -> None:
        self._angle = 170.0 if angle is None else angle

    def heartbeat(self) -> None: ...

    def current_angle(self) -> float | None:
        return self._angle

    def close(self) -> None: ...


class RecordingServo(NullServo):
    """Test double: records every call as (method, arg)."""

    def __init__(self, start: float = 90.0):
        super().__init__(start)
        self.calls: list[tuple[str, float | None]] = []

    @property
    def connected(self) -> bool:
        return True

    def set_target(self, angle: float) -> None:
        self.calls.append(("set_target", angle))
        super().set_target(angle)

    def center(self) -> None:
        self.calls.append(("center", None))
        super().center()

    def nod(self) -> None:
        self.calls.append(("nod", None))

    def shake(self) -> None:
        self.calls.append(("shake", None))

    def look_away(self, angle: float | None = None) -> None:
        self.calls.append(("look_away", angle))
        super().look_away(angle)

    def heartbeat(self) -> None:
        self.calls.append(("heartbeat", None))
