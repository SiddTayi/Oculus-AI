"""Governor: mode, snooze, quiet hours, hourly cap, daily/monthly budget (NDG-9..15). Clock is injected."""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import datetime, time as dtime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from .engine import Decision
from .rules import GlobalCfg
from .store import NudgeStore
from .util import in_window, next_time_at

Mode = Literal["normal", "focus", "off"]
MODES = ("normal", "focus", "off")
DEDUPE_WINDOW = timedelta(hours=6)
DEFER_EXPIRY = timedelta(hours=6)  # focus: give up after this; timed: give up if the retry window was missed by this much


@dataclass
class Verdict:
    status: Literal["allow", "suppressed", "deferred"]
    reason: str | None = None
    retry_at: datetime | None = None  # deferred only; None = when the mode leaves focus


@dataclass
class BudgetCfg:
    monthly_budget: int = 120
    day_start: dtime = dtime(4, 0)
    low_cutoff: dtime = dtime(18, 0)


class Governor:
    def __init__(self, cfg: GlobalCfg, budget: BudgetCfg, store: NudgeStore, tz: str | None = None):
        self.budget_cfg, self.store = budget, store
        self.set_config(cfg, tz)

    def set_config(self, cfg: GlobalCfg, tz: str | None = None) -> None:
        self.cfg = cfg
        self.tz = ZoneInfo(tz or cfg.timezone)

    # ---- persisted mode / snooze --------------------------------------
    @property
    def mode(self) -> str:
        m = self.store.get("mode")
        return m if m in MODES else "normal"

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        self.store.set("mode", mode)

    def snooze_until(self, now: datetime) -> datetime | None:
        raw = self.store.get("snooze_until")
        if not raw:
            return None
        t = datetime.fromisoformat(raw)
        return t if t > now else None

    def snooze(self, minutes: int, now: datetime) -> datetime:
        until = now + timedelta(minutes=minutes)
        self.store.set("snooze_until", until.isoformat())
        return until

    def clear_snooze(self) -> None:
        self.store.set("snooze_until", None)

    # ---- budget --------------------------------------------------------
    def _day_start(self, now: datetime) -> datetime:
        loc = now.astimezone(self.tz)
        start = loc.replace(hour=self.budget_cfg.day_start.hour, minute=self.budget_cfg.day_start.minute, second=0, microsecond=0)
        return start if loc >= start else start - timedelta(days=1)

    def budget(self, now: datetime) -> dict[str, int]:
        ds = self._day_start(now)
        day = ds.date()
        month_start = ds.replace(day=1)
        rows = self.store.sent_since(month_start)
        month_sent = len(rows)
        sent_today = sum(1 for r in rows if r[0] >= ds.timestamp())
        days_left = calendar.monthrange(day.year, day.month)[1] - day.day + 1
        month_remaining = max(0, self.budget_cfg.monthly_budget - month_sent)
        allowance = min(self.cfg.daily_budget, month_remaining // days_left)
        return {
            "allowance_today": allowance, "sent_today": sent_today,
            "month_sent": month_sent, "month_remaining": month_remaining,
            "remaining_today": max(0, allowance - sent_today),
        }

    def _budget_ok(self, priority: str, now: datetime) -> bool:
        remaining = self.budget(now)["remaining_today"]
        if priority == "high":
            return remaining > 0
        if priority == "normal":
            return remaining > self.cfg.high_reserve
        local_t = now.astimezone(self.tz).time()
        return remaining > self.cfg.high_reserve + 1 and local_t < self.budget_cfg.low_cutoff

    # ---- decision ------------------------------------------------------
    def _quiet_window(self, d: Decision) -> tuple[dtime, dtime] | None:
        r = d.rule
        if r.quiet_hours:
            return r.quiet_hours
        return self.cfg.quiet_hours if r.respect_global_quiet_hours else None

    def evaluate(self, d: Decision, now: datetime) -> Verdict:
        if d.cooldown_blocked:
            return Verdict("suppressed", "cooldown")
        pr = d.priority
        mode = self.mode
        if mode == "off" and pr != "high":
            return Verdict("suppressed", "mode_off")
        if pr != "high" and self.snooze_until(now):
            return Verdict("suppressed", "snoozed")
        win = self._quiet_window(d)
        loc = now.astimezone(self.tz)
        if pr != "high" and win and in_window(loc.time(), *win):
            if pr == "low":
                return Verdict("suppressed", "quiet_hours")
            return Verdict("deferred", "quiet_hours", next_time_at(loc, win[1]).astimezone(now.tzinfo))
        if mode == "focus" and pr != "high":
            if pr in self.cfg.focus_mode_suppresses:
                return Verdict("suppressed", "focus_mode")
            if not d.rule.focus_ok:
                return Verdict("deferred", "focus_mode", None)
        recent = self.store.sent_since(now - DEDUPE_WINDOW)
        if any(r[3] == d.text_fallback for r in recent):
            return Verdict("suppressed", "duplicate")
        if sum(1 for r in recent if r[0] > (now - timedelta(minutes=60)).timestamp()) >= self.cfg.max_per_hour:
            return Verdict("suppressed", "hourly_cap")
        if not self._budget_ok(pr, now):
            return Verdict("suppressed", "budget")
        return Verdict("allow")

    def record_sent(self, d: Decision, text: str, now: datetime) -> None:
        """Only call after the bridge accepted (202)."""
        self.store.add_sent(now, d.rule_id, d.priority, text)
