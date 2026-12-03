from oculus_vision.presence import PresenceTracker


def run(p, clock, n, seconds, step=0.25):
    ev = []
    for _ in range(int(seconds / step)):
        clock.advance(step)
        ev += p.update(n)
    return ev


def test_presence_events_once_per_transition(clock):
    p = PresenceTracker(clock, absent_grace_s=2)
    ev = run(p, clock, 1, 3)
    assert [e for e in ev if e[0] == "presence"] == [("presence", {"present": True})]
    assert ("person_entered", {"faces": 1}) in ev
    ev = run(p, clock, 0, 5)
    assert [e for e in ev if e[0] == "presence"] == [("presence", {"present": False})]
    assert not p.present and p.faces == 0


def test_person_entered_on_count_increase_and_flicker_ignored(clock):
    p = PresenceTracker(clock)
    run(p, clock, 1, 2)
    clock.advance(0.1)
    assert p.update(2) == []  # not held yet
    clock.advance(0.1)
    assert p.update(1) == []
    ev = run(p, clock, 2, 1)
    assert ev == [("person_entered", {"faces": 2})] and p.faces == 2


def test_short_dropout_stays_present(clock):
    p = PresenceTracker(clock, absent_grace_s=2)
    run(p, clock, 1, 2)
    ev = run(p, clock, 0, 1)
    assert p.present and not [e for e in ev if e[0] == "presence"]


def test_present_minutes_and_break(clock):
    p = PresenceTracker(clock, break_s=300, session_gap_s=1800)
    assert p.minutes_since_break == 0
    run(p, clock, 1, 600)
    assert round(p.present_minutes) == 10 and round(p.minutes_since_break) == 10
    run(p, clock, 0, 120)  # short absence: no break
    run(p, clock, 1, 60)
    assert round(p.minutes_since_break) == 13  # 10 + 2 + 1
    run(p, clock, 0, 360, step=1)  # >= 5 min break
    assert p.minutes_since_break == 0
    run(p, clock, 1, 60)
    assert round(p.minutes_since_break) == 1
    assert p.present_minutes > 10  # same session (gap < 30 min)


def test_session_resets_after_long_gap(clock):
    p = PresenceTracker(clock, session_gap_s=1800)
    run(p, clock, 1, 600)
    run(p, clock, 0, 1900, step=1)
    run(p, clock, 1, 60)
    assert round(p.present_minutes) == 1


def test_faces_consistent_with_present(clock):
    """I-1: present=true never reports faces=0 (debounce window on entry, and the absence grace)."""
    p = PresenceTracker(clock, absent_grace_s=2, count_hold_s=0.5)
    t0 = clock()
    clock.advance(0.1)
    p.update(1)  # first frame with a face: present now, count not yet held
    assert p.present and p.faces == 1
    for _ in range(40):  # face appears, holds, then leaves through the grace period
        clock.advance(0.1)
        p.update(1 if clock() - t0 < 2.0 else 0)
        assert (p.faces >= 1) == p.present
    assert not p.present and p.faces == 0
