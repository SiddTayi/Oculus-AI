"""Deterministic spoken summary of UserState. No LLM: instant and always under the 8 s limit."""
from __future__ import annotations


_EXPRESSION_WORDS = {"happy": "happy", "frown": "tense", "surprised": "surprised", "tired": "tired"}


def describe_status(s: dict | None) -> str:
    if s is None:
        return "My eyes are offline right now, so I can't tell how you're doing."
    if not s.get("present"):
        return "I can't see you at the moment. Come back in front of the camera."

    parts: list[str] = []
    stress = s.get("stress") or {}
    level = stress.get("level")
    if level:
        line = f"Your tension level looks {level}"
        drivers = stress.get("drivers") or []
        if drivers and level in ("elevated", "high"):
            line += ", mostly from " + " and ".join(drivers[:2])
        mins = stress.get("minutes_elevated") or 0
        if mins >= 5 and level in ("elevated", "high"):
            line += f", for about {int(mins)} minutes"
        parts.append(line + ".")

    vitals = s.get("vitals") or {}
    hr, conf = vitals.get("heart_rate_bpm"), vitals.get("hr_confidence") or 0
    if hr and conf >= 0.5:
        parts.append(f"Your heart rate is around {round(hr)}.")

    expr = (s.get("expression") or {}).get("dominant")
    if expr in _EXPRESSION_WORDS:
        parts.append(f"You look {_EXPRESSION_WORDS[expr]}.")

    since_break = (s.get("session") or {}).get("minutes_since_break") or 0
    if since_break >= 60:
        parts.append(f"You've been at it for {int(since_break)} minutes without a break.")

    return " ".join(parts) or "You look fine to me."
