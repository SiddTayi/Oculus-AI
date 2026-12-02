from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from oculus_nudge.clock import FakeClock
from oculus_nudge.engine import Decision, RuleEngine
from oculus_nudge.governor import BudgetCfg, Governor
from oculus_nudge.rules import RuleSet, load_rules
from oculus_nudge.store import NudgeStore

RULES_PATH = Path(__file__).parent.parent / "rules.yaml"
CHI = ZoneInfo("America/Chicago")


def local(y: int, mo: int, d: int, h: int = 12, mi: int = 0) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=CHI).astimezone(timezone.utc)


def user_state(*, present: bool | None = True, level: str | None = "low", score: float | None = 20,
               msb: float | None = 10, perclos: float | None = 0.05, faces: int = 1) -> dict[str, Any]:
    return {
        "ts": "2026-12-01T20:00:00Z", "present": present, "faces": faces, "mode": "normal",
        "stress": {"score": score, "level": level, "calibrated": True, "drivers": [], "minutes_elevated": 0},
        "vitals": {"heart_rate_bpm": 70, "hr_confidence": 0.8, "blink_rate_per_min": 12, "perclos": perclos},
        "session": {"present_minutes": 30, "minutes_since_break": msb},
    }


@pytest.fixture
def ruleset() -> RuleSet:
    return load_rules(RULES_PATH)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(local(2026, 12, 1, 12, 0))  # noon local, outside quiet hours


@pytest.fixture
def engine(ruleset: RuleSet) -> RuleEngine:
    return RuleEngine(ruleset)


class Feeder:
    """Feeds a 1 Hz synthetic state stream into an engine with a fake clock."""

    def __init__(self, engine: RuleEngine, clock: FakeClock):
        self.engine, self.clock = engine, clock
        self.fired: list[tuple[float, Decision]] = []
        self.t0 = clock.now()

    def run(self, seconds: int, **state: Any) -> list[Decision]:
        out: list[Decision] = []
        for _ in range(seconds):
            out += self.step(**state)
            self.clock.advance(1)
        return out

    def step(self, **state: Any) -> list[Decision]:
        ds = self.engine.feed("state", user_state(**state), self.clock.now())
        off = (self.clock.now() - self.t0).total_seconds()
        self.fired += [(off, d) for d in ds]
        return ds

    def event(self, name: str, data: dict[str, Any]) -> list[Decision]:
        return self.engine.feed(name, data, self.clock.now())


@pytest.fixture
def feeder(engine: RuleEngine, clock: FakeClock) -> Feeder:
    return Feeder(engine, clock)


@pytest.fixture
def store() -> NudgeStore:
    return NudgeStore(":memory:")


@pytest.fixture
def governor(ruleset: RuleSet, store: NudgeStore) -> Governor:
    # big monthly budget so the daily limit (4) is what tests exercise; monthly math has its own tests
    return Governor(ruleset.global_, BudgetCfg(monthly_budget=1000), store)


def decision(engine: RuleEngine, ruleset: RuleSet, rule_id: str, now: datetime, text: str | None = None) -> Decision:
    d = engine.make_decision(ruleset.get(rule_id), now)  # type: ignore[arg-type]
    if text:
        d.text_fallback = text
    return d


__all__ = ["timedelta"]
