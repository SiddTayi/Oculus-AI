"""NudgeService: wires engine -> governor -> phraser -> dispatcher, records decisions, fans out SSE."""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Iterator

import httpx

from .clock import Clock
from .dispatcher import Dispatcher
from .engine import Decision, RuleEngine, render
from .governor import DEFER_EXPIRY, Governor, Verdict
from .phraser import Phraser
from .rules import RuleSet
from .store import NudgeStore
from .util import new_ulid

log = logging.getLogger("oculus_nudge.service")
COMPLIANCE_RULES = {"stress_break", "stand_up"}
RESPONSES = {"accepted", "dismissed", "snoozed", "helpful", "not_helpful", "complied"}


class Hub:
    """Fan-out of nudge decisions to SSE subscribers."""

    def __init__(self) -> None:
        self._subs: set[asyncio.Queue[dict[str, Any]]] = set()

    @contextmanager
    def subscribe(self) -> Iterator[asyncio.Queue[dict[str, Any]]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subs.add(q)
        try:
            yield q
        finally:
            self._subs.discard(q)

    def publish(self, item: dict[str, Any]) -> None:
        for q in list(self._subs):
            if q.full():
                q.get_nowait()
            q.put_nowait(item)


class NudgeService:
    def __init__(
        self, ruleset: RuleSet, engine: RuleEngine, governor: Governor, dispatcher: Dispatcher,
        phraser: Phraser, store: NudgeStore, clock: Clock, http: httpx.AsyncClient, dashboard_url: str,
    ):
        self.ruleset, self.engine, self.governor = ruleset, engine, governor
        self.dispatcher, self.phraser, self.store, self.clock = dispatcher, phraser, store, clock
        self.http, self.dashboard_url = http, dashboard_url.rstrip("/")
        self.hub = Hub()
        self.deferred: list[tuple[Decision, dict[str, Any], datetime, datetime | None]] = []
        self._lock = asyncio.Lock()
        engine.seed_last_emit(store.last_sent_by_rule())

    # ---- events --------------------------------------------------------
    async def handle_event(self, event: str, data: dict[str, Any]) -> None:
        now = self.clock.now()
        decisions = self.engine.feed(event, data, now)
        if event == "state":
            self._check_compliance(now)
        for d in decisions:
            await self.process(d)
        await self.retry_deferred()

    def _check_compliance(self, now: datetime) -> None:
        """NDG-18: absent >= 2 min within 10 min of a stress_break/stand_up nudge => complied."""
        if self.engine.present is not False or self.engine.absent_for(now) < 120:
            return
        for n in self.store.recent_nudges(10):
            ts = datetime.fromisoformat(n["ts"])
            if (n["rule_id"] in COMPLIANCE_RULES and n["status"] == "sent" and n["response"] is None
                    and now - ts <= timedelta(minutes=10) and self.engine.absent_since and self.engine.absent_since >= ts):
                self._set_response(n, "complied", now)

    # ---- pipeline ------------------------------------------------------
    async def process(self, d: Decision, nudge: dict[str, Any] | None = None) -> dict[str, Any]:
        async with self._lock:
            now = self.clock.now()
            v = self.governor.evaluate(d, now)
            n = nudge or {
                "id": new_ulid(int(now.timestamp() * 1000)), "ts": now.isoformat(), "rule_id": d.rule_id,
                "priority": d.priority, "text": d.text_fallback, "phrased_by": "template",
                "status": "suppressed", "reason": None, "response": None, "response_ts": None,
            }
            if v.status == "allow":
                await self._deliver(d, n, now)
            elif v.status == "deferred":
                n.update(status="deferred", reason=v.reason)
                if not any(x[1]["id"] == n["id"] for x in self.deferred):
                    self.deferred.append((d, n, now, v.retry_at))
                else:
                    self.deferred = [(a, b, c, v.retry_at if b["id"] == n["id"] else e) for a, b, c, e in self.deferred]
            else:
                n.update(status="suppressed", reason=v.reason)
            self._save(n)
            return n

    async def _deliver(self, d: Decision, n: dict[str, Any], now: datetime) -> None:
        text = d.text_fallback
        if "{summary}" in d.template:  # NDG-5: only fetched once the nudge is approved
            text = render(d.template, d.ctx, {"summary": await self._summary(d)})
        text, by = await self.phraser.phrase(d, text)
        n.update(text=text, phrased_by=by)
        res = await self.dispatcher.send(d.rule_id, text, d.priority)
        if res.outcome == "sent":
            self.governor.record_sent(d, text, now)  # only accepted announcements spend budget
            n.update(status="sent", reason=None)
        elif res.outcome == "dry_run":
            n.update(status="dry_run", reason=None)
        elif res.outcome == "blocked":
            n.update(status="silent", reason="bridge_rejected", detail=res.reason)
        else:
            n.update(status="silent", reason="bridge_down", detail=res.reason)

    async def _summary(self, d: Decision) -> str:
        since = d.ctx.get("derived", {}).get("left_at")
        if not since:
            return ""
        try:
            r = await self.http.get(f"{self.dashboard_url}/api/memory/summary", params={"since": since}, timeout=1.5)
            r.raise_for_status()
            body = r.json()
        except (httpx.HTTPError, ValueError):
            return ""
        s = body.get("summary") if isinstance(body, dict) else body
        return " ".join(s.split()) if isinstance(s, str) else ""

    def _save(self, n: dict[str, Any]) -> None:
        self.store.save_nudge(n)
        self.hub.publish(dict(n))

    async def retry_deferred(self) -> None:
        """NDG-8: retry once when the blocking window ends, if the condition still holds."""
        if not self.deferred:
            return
        now = self.clock.now()
        keep = []
        due = []
        for item in self.deferred:
            d, n, created, retry_at = item
            if (retry_at is None and now - created > DEFER_EXPIRY) or (retry_at is not None and now - retry_at > DEFER_EXPIRY):
                n.update(status="suppressed", reason="dropped")
                self._save(n)
            elif (retry_at is not None and now >= retry_at) or (retry_at is None and self.governor.mode != "focus"):
                due.append(item)
            else:
                keep.append(item)
        self.deferred = keep
        for d, n, _c, _r in due:
            if self.engine.condition_holds(d.rule_id, now):
                await self.process(d, n)
            else:
                n.update(status="suppressed", reason="dropped")
                self._save(n)

    # ---- control -------------------------------------------------------
    async def set_mode(self, mode: str) -> None:
        self.governor.set_mode(mode)
        await self.retry_deferred()

    def status(self) -> dict[str, Any]:
        now = self.clock.now()
        until = self.governor.snooze_until(now)
        b = self.governor.budget(now)
        return {
            "mode": self.governor.mode,
            "snooze_until": until.isoformat() if until else None,
            "budget": {k: b[k] for k in ("allowance_today", "sent_today", "month_sent", "month_remaining")},
            "last": self.store.recent_nudges(20),
        }

    def ack(self, nudge_id: str | None, response: str) -> dict[str, Any] | None:
        now = self.clock.now()
        n = None
        if nudge_id:
            n = self.store.get_nudge(nudge_id)
        else:
            for c in self.store.recent_nudges(20):
                if now - datetime.fromisoformat(c["ts"]) <= timedelta(minutes=15):
                    n = c
                    break
        if n is None:
            return None
        self._set_response(n, response, now)
        return n

    def _set_response(self, n: dict[str, Any], response: str, now: datetime) -> None:
        n.update(response=response, response_ts=now.isoformat())
        self._save(n)

    async def test_rule(self, rule_id: str, dry_run: bool = True) -> dict[str, Any] | None:
        r = self.ruleset.get(rule_id)
        if r is None:
            return None
        now = self.clock.now()
        d = self.engine.make_decision(r, now)
        if not dry_run:
            return {"dry_run": False, "nudge": await self.process(d)}
        v: Verdict = self.governor.evaluate(d, now)
        return {
            "dry_run": True,
            "decision": {"rule_id": d.rule_id, "priority": d.priority, "text": d.text_fallback, "ctx": json.loads(json.dumps(d.ctx, default=str))},
            "verdict": {"status": v.status, "reason": v.reason, "retry_at": v.retry_at.isoformat() if v.retry_at else None},
        }

    def reload(self, ruleset: RuleSet) -> None:
        self.ruleset = ruleset
        self.engine.set_rules(ruleset)
        self.governor.set_config(ruleset.global_, self.engine.tz_override)
