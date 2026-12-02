"""Contract 1 (docs/specs/00-overview.md): UserState and friends.

OWNED BY: main (architect). Changing this file is a contract change: propose it in your branch
report, don't change it silently. Every field may be None when unknown.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

Expression = Literal["neutral", "happy", "frown", "surprised", "tired"]
StressLevel = Literal["low", "moderate", "elevated", "high"]
Mode = Literal["normal", "focus", "privacy"]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def stress_level(score: float) -> StressLevel:
    if score >= 80:
        return "high"
    if score >= 60:
        return "elevated"
    if score >= 35:
        return "moderate"
    return "low"


class Tracking(BaseModel):
    locked: bool = False
    servo_angle: float | None = None


class ExpressionState(BaseModel):
    dominant: Expression | None = None
    scores: dict[Expression, float] = Field(default_factory=dict)


class Vitals(BaseModel):
    heart_rate_bpm: float | None = None
    hr_confidence: float | None = None
    blink_rate_per_min: float | None = None
    perclos: float | None = None


class Stress(BaseModel):
    score: float | None = None
    level: StressLevel | None = None
    calibrated: bool = False
    drivers: list[str] = Field(default_factory=list)
    minutes_elevated: float = 0


class Session(BaseModel):
    present_minutes: float = 0
    minutes_since_break: float = 0


class UserState(BaseModel):
    ts: datetime = Field(default_factory=utcnow)
    present: bool = False
    faces: int = 0
    mode: Mode = "normal"
    tracking: Tracking = Field(default_factory=Tracking)
    expression: ExpressionState = Field(default_factory=ExpressionState)
    vitals: Vitals = Field(default_factory=Vitals)
    stress: Stress = Field(default_factory=Stress)
    session: Session = Field(default_factory=Session)


class ServoCommand(BaseModel):
    cmd: Literal["center", "nod", "shake", "look_away", "track", "goto"]
    angle: float | None = None


class ModeIn(BaseModel):
    mode: Mode
