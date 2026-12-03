"""Presence + session tracking (pure, clock-injected).

present: faces seen now, or seen within `absent_grace_s`. Face count is debounced (must hold `count_hold_s`), and
`faces` is never 0 while `present` is true (it reports at least 1, so /state can't say present=true, faces=0 right
after a face appears or during the absence grace). `person_entered` still fires only on a debounced count increase.
Session: present_minutes accumulates present time; an absence >= session_gap_s starts a new session.
minutes_since_break: time since the last break ended; a break is an absence >= break_s. Returns 0 while
the current absence already is a break, and 0 before anybody has been seen.
"""
from __future__ import annotations

from collections.abc import Callable

Event = tuple[str, dict]


class PresenceTracker:
    def __init__(
        self,
        clock: Callable[[], float],
        absent_grace_s: float = 2.0,
        break_s: float = 300.0,
        session_gap_s: float = 1800.0,
        count_hold_s: float = 0.5,
    ):
        self.clock = clock
        self.grace, self.break_s, self.gap_s, self.hold_s = absent_grace_s, break_s, session_gap_s, count_hold_s
        self.present = False
        self._faces = 0  # debounced count
        self._cand = 0
        self._cand_since = clock()
        self._last_seen: float | None = None
        self._last_t: float | None = None
        self._present_s = 0.0
        self._streak_start: float | None = None

    def update(self, n_faces: int) -> list[Event]:
        now = self.clock()
        events: list[Event] = []
        dt = 0.0 if self._last_t is None else max(0.0, now - self._last_t)
        self._last_t = now

        if n_faces != self._cand:
            self._cand, self._cand_since = n_faces, now
        if self._cand != self._faces and now - self._cand_since >= self.hold_s:
            if self._cand > self._faces:
                events.append(("person_entered", {"faces": self._cand}))
            self._faces = self._cand

        if n_faces > 0:
            absent_for = None if self._last_seen is None else now - self._last_seen
            if absent_for is not None and absent_for >= self.gap_s:
                self._present_s = 0.0
            if self._streak_start is None or (absent_for is not None and absent_for >= self.break_s):
                self._streak_start = now
            self._last_seen = now
            self._present_s += min(dt, 1.0)
            if not self.present:
                self.present = True
                events.append(("presence", {"present": True}))
        elif self.present and self._last_seen is not None and now - self._last_seen >= self.grace:
            self.present = False
            events.append(("presence", {"present": False}))
        return events

    @property
    def faces(self) -> int:
        """Debounced face count, but at least 1 while present (consistent with `present`)."""
        return max(self._faces, 1) if self.present else self._faces

    @property
    def present_minutes(self) -> float:
        return self._present_s / 60

    @property
    def minutes_since_break(self) -> float:
        if self._streak_start is None or self._last_seen is None:
            return 0.0
        now = self.clock()
        if now - self._last_seen >= self.break_s:
            return 0.0
        return (now - self._streak_start) / 60
