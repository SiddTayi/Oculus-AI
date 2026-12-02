"""Pure rule engine: (event, now) -> candidate Decisions. No I/O; the clock is a parameter."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from . import dsl
from .rules import Rule, RuleSet
from .util import fmt_num, in_window

STATE_EVENTS = {"state"}
EVENT_TYPES = {"presence", "stress_level", "person_entered"}
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][\w.]*)\}")
_STRESSED = {"elevated", "high"}


def render(template: str, scope: dict[str, Any], extra: dict[str, str] | None = None) -> str:
    """Whitelisted placeholder substitution. Unknown/missing keys render empty. Whitespace collapsed."""
    extra = extra or {}

    def sub(m: re.Match[str]) -> str:
        key = m.group(1)
        if key in extra:
            return extra[key]
        if not dsl.valid_field(key):
            return ""
        return fmt_num(dsl.resolve(key, scope))

    return " ".join(_PLACEHOLDER.sub(sub, template).split())


@dataclass
class Decision:
    rule_id: str
    priority: str
    text_fallback: str
    ctx: dict[str, Any]
    ts: datetime
    rule: Rule = field(repr=False)
    template: str = ""
    cooldown_blocked: bool = False


@dataclass
class _RuleState:
    true_since: datetime | None = None
    last_true: datetime | None = None
    last_emit: datetime | None = None
    armed: bool = True
    cd_reported: bool = False


class RuleEngine:
    def __init__(self, ruleset: RuleSet, tz: str | None = None, gap_tolerance_s: float = 60.0):
        self.gap = gap_tolerance_s
        self.tz_override = tz
        self.state: dict[str, Any] | None = None
        self.last_event: dict[str, dict[str, Any]] = {}
        self.present: bool | None = None
        self.left_at: datetime | None = None
        self.away_minutes: int | None = None
        self.stress_since: datetime | None = None
        self.absent_since: datetime | None = None
        self._rs: dict[str, _RuleState] = {}
        self.set_rules(ruleset)

    # ---- configuration -------------------------------------------------
    def set_rules(self, ruleset: RuleSet) -> None:
        self.ruleset = ruleset
        self.tz = ZoneInfo(self.tz_override or ruleset.global_.timezone)
        self._nodes = {r.id: r.node for r in ruleset.rules}
        self._rs = {rid: self._rs.get(rid, _RuleState()) for rid in self._nodes}

    def seed_last_emit(self, last: dict[str, datetime]) -> None:
        """Restore cooldowns after a restart."""
        for rid, t in last.items():
            if rid in self._rs:
                self._rs[rid].last_emit = t

    # ---- derived values ------------------------------------------------
    def local(self, now: datetime) -> datetime:
        return now.astimezone(self.tz)

    def _scope(self, now: datetime, event: dict[str, Any] | None = None) -> dict[str, Any]:
        stress_min = None
        if self.stress_since is not None:
            stress_min = int((now - self.stress_since).total_seconds() // 60)
        elif self.state:
            stress_min = (self.state.get("stress") or {}).get("minutes_elevated")
        loc = self.local(now)
        return {
            "state": self.state or {},
            "event": event or {},
            "derived": {
                "away_minutes": self.away_minutes,
                "stress_minutes": stress_min,
                "local_hour": loc.hour,
            },
        }

    def _set_present(self, present: bool | None, now: datetime) -> None:
        if present is None or present == self.present:
            return
        if present:
            if self.left_at is not None:
                self.away_minutes = int((now - self.left_at).total_seconds() // 60)
            self.absent_since = None
        else:
            if self.present is True:
                self.left_at = now  # only transitions we observed count (NDG-4)
            else:
                self.left_at = None
            self.away_minutes = None
            self.absent_since = now
        self.present = present

    def _track_stress(self, now: datetime) -> None:
        stress = (self.state or {}).get("stress") or {}
        level = stress.get("level")
        if level in _STRESSED and (self.state or {}).get("present"):
            if self.stress_since is None:
                self.stress_since = now
        elif level is not None or (self.state or {}).get("present") is False:
            self.stress_since = None

    # ---- feeding -------------------------------------------------------
    def feed(self, event: str, data: dict[str, Any], now: datetime) -> list[Decision]:
        out: list[Decision] = []
        if event == "state":
            self.state = data
            self._set_present(data.get("present"), now)
            self._track_stress(now)
            for r in self.ruleset.enabled_rules():
                if r.on is None:
                    d = self._eval_state_rule(r, now)
                    if d:
                        out.append(d)
        elif event in EVENT_TYPES:
            self.last_event[event] = data
            if event == "presence":
                self._set_present(data.get("present"), now)
            for r in self.ruleset.enabled_rules():
                if r.on == event:
                    d = self._eval_event_rule(r, data, now)
                    if d:
                        out.append(d)
        return out

    def _holds(self, r: Rule, now: datetime, event: dict[str, Any] | None = None) -> bool:
        if r.between and not in_window(self.local(now).time(), *r.between):
            return False
        if r.on is None and self.state is None:
            return False
        return dsl.evaluate(self._nodes[r.id], self._scope(now, event))

    def condition_holds(self, rule_id: str, now: datetime) -> bool:
        """Re-check a rule's condition against the latest data (used for deferred retries)."""
        r = self.ruleset.get(rule_id)
        if r is None or not r.enabled:
            return False
        return self._holds(r, now, self.last_event.get(r.on) if r.on else None)

    def _eval_state_rule(self, r: Rule, now: datetime) -> Decision | None:
        rs = self._rs[r.id]
        holds = self._holds(r, now)
        if rs.true_since is not None and rs.last_true is not None:
            stale = (now - rs.last_true).total_seconds()
            if (holds and r.for_ > 0 and stale > self.gap) or (not holds and (r.for_ == 0 or stale > self.gap)):
                rs.true_since, rs.last_true, rs.armed, rs.cd_reported = None, None, True, False
        if not holds:
            return None
        if rs.true_since is None:
            rs.true_since = now
        rs.last_true = now
        if (now - rs.true_since).total_seconds() < r.for_:
            return None
        if r.rearm == "on_clear" and not rs.armed:
            return None
        return self._fire(r, rs, now, None, report_once=True)

    def _eval_event_rule(self, r: Rule, event: dict[str, Any], now: datetime) -> Decision | None:
        if not self._holds(r, now, event):
            return None
        return self._fire(r, self._rs[r.id], now, event, report_once=False)

    def _fire(self, r: Rule, rs: _RuleState, now: datetime, event: dict[str, Any] | None, report_once: bool) -> Decision | None:
        if rs.last_emit is not None and (now - rs.last_emit).total_seconds() < r.cooldown:
            # State rules: report one silent "cooldown" marker per new run of the condition,
            # never for the run that already fired (that would be noise right after a real nudge).
            if report_once and (rs.cd_reported or rs.true_since is None or rs.true_since <= rs.last_emit):
                return None
            rs.cd_reported = True
            return self.make_decision(r, now, event, cooldown_blocked=True)
        rs.last_emit, rs.armed, rs.cd_reported = now, False, False
        return self.make_decision(r, now, event)

    def make_decision(self, r: Rule, now: datetime, event: dict[str, Any] | None = None, cooldown_blocked: bool = False) -> Decision:
        if event is None and r.on:
            event = self.last_event.get(r.on)
        scope = self._scope(now, event)
        if self.left_at is not None:
            scope["derived"]["left_at"] = self.left_at.isoformat()
        return Decision(
            rule_id=r.id, priority=r.priority, text_fallback=render(r.template, scope), ctx=scope,
            ts=now, rule=r, template=r.template, cooldown_blocked=cooldown_blocked,
        )

    def last_emit(self, rule_id: str) -> datetime | None:
        return self._rs[rule_id].last_emit

    def absent_for(self, now: datetime) -> float:
        return (now - self.absent_since).total_seconds() if self.absent_since else 0.0
