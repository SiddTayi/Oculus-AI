"""Read/write API over the memory DB. Day windows are local (tz + day_start)."""
from __future__ import annotations

import json
import uuid
from collections import Counter
from datetime import date, datetime, time, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .db import MemoryDB
from .timeutil import UTC, day_bounds, fmt_clock, iso, local_day, parse_iso

LEVELS = ("low", "moderate", "elevated", "high")
FOLLOWED = {"accepted", "helpful", "complied"}
PEAK_MERGE_GAP_MIN = 3


def _now() -> datetime:
    return datetime.now(UTC)


class Memory:
    def __init__(
        self,
        db: MemoryDB,
        tz: ZoneInfo,
        day_start: time = time(4, 0),
        break_min: int = 5,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self.db, self.tz, self.day_start, self.break_min, self.clock = db, tz, day_start, break_min, clock

    # ---- helpers -------------------------------------------------------------------------
    def today(self) -> date:
        return local_day(self.clock(), self.tz, self.day_start)

    def bounds(self, day: date | None) -> tuple[datetime, datetime]:
        return day_bounds(day or self.today(), self.tz, self.day_start)

    def clock_str(self, dt: datetime) -> str:
        return fmt_clock(dt, self.tz)

    def _rows(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        """Minute rows in [start, end), plus hour rows (rolled-up history) for hours with no minute rows."""
        out = [dict(r, span=1) for r in self.db.query(
            "SELECT * FROM minute_agg WHERE minute_ts >= ? AND minute_ts < ? ORDER BY minute_ts", (iso(start), iso(end)))]
        have = {r["minute_ts"][:13] for r in out}
        for r in self.db.query(
            "SELECT * FROM hour_agg WHERE hour_ts >= ? AND hour_ts < ? ORDER BY hour_ts", (iso(start), iso(end))):
            if r["hour_ts"][:13] not in have:
                out.append(dict(r, minute_ts=r["hour_ts"], span=r["minutes"]))
        out.sort(key=lambda r: r["minute_ts"])
        return out

    # ---- stress --------------------------------------------------------------------------
    def stress_summary(self, day: date | None = None) -> dict[str, Any]:
        start, end = self.bounds(day)
        rows = [r for r in self._rows(start, end)]
        by_level = {k: 0 for k in LEVELS}
        num = den = 0.0
        peak = None
        for r in rows:
            if r["stress_avg"] is not None:
                w = r["samples"]
                num += r["stress_avg"] * w
                den += w
                peak = max(peak or 0, r["stress_max"] or r["stress_avg"])
            if r["stress_level_mode"] in by_level:
                by_level[r["stress_level_mode"]] += r["span"]
        observed = sum(r["span"] for r in rows)
        expected = max(0, int((min(self.clock(), end) - start).total_seconds() // 60))
        return {
            "day": (day or self.today()).isoformat(),
            "avg": round(num / den, 1) if den else None,
            "max": peak,
            "minutes_by_level": by_level,
            "coverage_min": observed,
            "expected_min": expected,
        }

    def stress_peaks(self, day: date | None = None, n: int = 3, min_score: float = 60) -> list[dict[str, Any]]:
        start, end = self.bounds(day)
        hot = [r for r in self._rows(start, end) if (r["stress_avg"] or 0) >= min_score]
        runs: list[list[dict[str, Any]]] = []
        for r in hot:
            t = parse_iso(r["minute_ts"])
            if runs and (t - parse_iso(runs[-1][-1]["minute_ts"])) <= timedelta(minutes=PEAK_MERGE_GAP_MIN + 1):
                runs[-1].append(r)
            else:
                runs.append([r])
        peaks = []
        for run in runs:
            last = parse_iso(run[-1]["minute_ts"]) + timedelta(minutes=run[-1]["span"])
            top = max(run, key=lambda r: r["stress_max"] or r["stress_avg"])
            drivers = Counter(r["drivers_mode"] for r in run if r["drivers_mode"]).most_common(1)
            peaks.append({
                "start": run[0]["minute_ts"], "end": iso(last),
                "peak": round(top["stress_max"] or top["stress_avg"], 1),
                "peak_at": top["minute_ts"],
                "drivers_mode": drivers[0][0] if drivers else None,
            })
        peaks.sort(key=lambda p: p["peak"], reverse=True)
        return peaks[:n]

    # ---- presence ------------------------------------------------------------------------
    def presence_timeline(self, day: date | None = None) -> list[dict[str, Any]]:
        start, end = self.bounds(day)
        segs: list[dict[str, Any]] = []
        for r in self.db.query(
            "SELECT minute_ts, present_s, samples FROM minute_agg WHERE minute_ts >= ? AND minute_ts < ? ORDER BY minute_ts",
            (iso(start), iso(end))):
            t = parse_iso(r["minute_ts"])
            present = r["present_s"] * 2 >= r["samples"]
            if segs and segs[-1]["present"] == present and parse_iso(segs[-1]["end"]) == t:
                segs[-1]["end"] = iso(t + timedelta(minutes=1))
            else:
                segs.append({"start": r["minute_ts"], "end": iso(t + timedelta(minutes=1)), "present": present})
        return segs

    def breaks(self, day: date | None = None) -> list[dict[str, Any]]:
        """Absences of >= break_min minutes that are bracketed by presence (observed minutes only)."""
        segs = self.presence_timeline(day)
        out = []
        for i, s in enumerate(segs):
            if s["present"] or i == 0 or i == len(segs) - 1:
                continue
            if parse_iso(segs[i - 1]["end"]) != parse_iso(s["start"]) or parse_iso(s["end"]) != parse_iso(segs[i + 1]["start"]):
                continue
            minutes = int((parse_iso(s["end"]) - parse_iso(s["start"])).total_seconds() // 60)
            if minutes >= self.break_min:
                out.append({"start": s["start"], "minutes": minutes})
        return out

    def longest_sitting(self, day: date | None = None) -> dict[str, Any] | None:
        """Longest presence stretch, where absences shorter than break_min don't split it."""
        segs = [s for s in self.presence_timeline(day)]
        stretches: list[list[str]] = []
        for s in segs:
            if not s["present"]:
                continue
            if stretches and (parse_iso(s["start"]) - parse_iso(stretches[-1][1])) < timedelta(minutes=self.break_min):
                stretches[-1][1] = s["end"]
            else:
                stretches.append([s["start"], s["end"]])
        if not stretches:
            return None
        a, b = max(stretches, key=lambda x: parse_iso(x[1]) - parse_iso(x[0]))
        return {"start": a, "minutes": int((parse_iso(b) - parse_iso(a)).total_seconds() // 60)}

    # ---- timeline for the chart ----------------------------------------------------------
    def timeline(self, day: date | None = None, res: str = "minute") -> dict[str, Any]:
        """Columnar data for uPlot. Missing minutes are null so outages show as gaps."""
        start, end = self.bounds(day)
        rows = self._rows(start, end)
        step = 3600 if res == "hour" else 60
        buckets: dict[int, list[dict[str, Any]]] = {}
        for r in rows:
            t = int(parse_iso(r["minute_ts"]).timestamp())
            buckets.setdefault(t - t % step, []).append(r)
        last = min(self.clock(), end)
        t0 = int(start.timestamp())
        t0 -= t0 % step
        ts, stress, hr, present = [], [], [], []
        t = t0
        while t < int(last.timestamp()) + 1:
            rs = buckets.get(t)
            ts.append(t)
            if rs:
                w = [(r["stress_avg"], r["samples"]) for r in rs if r["stress_avg"] is not None]
                stress.append(round(sum(a * b for a, b in w) / sum(b for _, b in w), 1) if w else None)
                h = [(r["hr_avg"], r["hr_n"]) for r in rs if r["hr_avg"] is not None and r["hr_n"]]
                hr.append(round(sum(a * b for a, b in h) / sum(b for _, b in h), 1) if h else None)
                present.append(1 if sum(r["present_s"] for r in rs) * 2 >= sum(r["samples"] for r in rs) else 0)
            else:
                stress.append(None); hr.append(None); present.append(None)
            t += step
        return {
            "day": (day or self.today()).isoformat(), "res": res, "ts": ts, "stress": stress, "hr": hr,
            "present": present,
            "nudges": [{"ts": int(parse_iso(n["ts"]).timestamp()), "rule_id": n["rule_id"], "status": n["status"]}
                       for n in self.nudges_between(start, end)],
        }

    # ---- nudges / conversations ----------------------------------------------------------
    def nudges_between(self, start: datetime, end: datetime, limit: int = 500) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.query(
            "SELECT * FROM nudges WHERE ts >= ? AND ts < ? ORDER BY ts LIMIT ?", (iso(start), iso(end), limit))]

    def nudge_log(self, since: datetime | None = None, limit: int = 50) -> list[dict[str, Any]]:
        since = since or datetime.fromtimestamp(0, UTC)
        return [dict(r) for r in self.db.query(
            "SELECT * FROM nudges WHERE ts >= ? ORDER BY ts DESC LIMIT ?", (iso(since), limit))]

    def upsert_nudge(self, n: dict[str, Any]) -> None:
        cols = ["id", "ts", "rule_id", "priority", "text", "phrased_by", "status", "reason", "response", "response_ts", "delivered"]
        vals = [n.get(c) for c in cols]
        vals[-1] = int(bool(n.get("delivered")))
        sets = ",".join(f"{c}=excluded.{c}" for c in cols[1:])
        self.db.execute(
            f"INSERT INTO nudges ({','.join(cols)}) VALUES ({','.join('?' * len(cols))}) ON CONFLICT(id) DO UPDATE SET {sets}", vals)

    def nudge_stats(self, day: date | None = None) -> dict[str, Any]:
        ns = self.nudges_between(*self.bounds(day))
        supp = Counter(n["reason"] or "unknown" for n in ns if n["status"] in ("suppressed", "deferred"))
        return {
            "sent": sum(1 for n in ns if n["status"] == "sent"),
            "suppressed_by_reason": dict(supp),
            "responses": dict(Counter(n["response"] for n in ns if n["response"])),
        }

    def add_conversation(self, c: dict[str, Any]) -> str:
        cid = c.get("id") or uuid.uuid4().hex
        self.db.execute(
            """INSERT INTO conversations (id, started_ts, ended_ts, source, summary, topics, mood) VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET started_ts=excluded.started_ts, ended_ts=excluded.ended_ts, source=excluded.source,
               summary=excluded.summary, topics=excluded.topics, mood=excluded.mood""",
            (cid, c["started_ts"], c.get("ended_ts"), c["source"], c.get("summary", ""),
             json.dumps(c.get("topics") or []), c.get("mood")))
        return cid

    def conversation_summaries(self, day: date | None = None) -> list[dict[str, Any]]:
        s, e = self.bounds(day)
        out = []
        for r in self.db.query(
            "SELECT * FROM conversations WHERE started_ts >= ? AND started_ts < ? ORDER BY started_ts", (iso(s), iso(e))):
            d = dict(r)
            d["topics"] = json.loads(d["topics"])
            out.append(d)
        return out

    # ---- summaries -----------------------------------------------------------------------
    def summary(self, since: datetime) -> str:
        """Short deterministic sentence (used by nudge's welcome_back)."""
        now = self.clock()
        rows = self._rows(since, now + timedelta(minutes=1))
        if not rows:
            return ""
        scored = [r for r in rows if r["stress_avg"] is not None]
        parts = []
        if scored:
            avg = sum(r["stress_avg"] * r["samples"] for r in scored) / sum(r["samples"] for r in scored)
            top = max(scored, key=lambda r: r["stress_max"] or r["stress_avg"])
            parts.append(f"stress averaged {avg:.0f}")
            if (top["stress_max"] or 0) >= 60:
                parts.append(f"peaking at {top['stress_max']:.0f} around {self.clock_str(parse_iso(top['minute_ts']))}")
        return f"Since {self.clock_str(since)}, " + (", ".join(parts) if parts else "no stress data was recorded") + "."

    def daily_debrief(self, day: date | None = None) -> dict[str, Any]:
        day = day or self.today()
        st = self.stress_summary(day)
        peaks = self.stress_peaks(day)
        brks = self.breaks(day)
        sit = self.longest_sitting(day)
        stats = self.nudge_stats(day)
        convs = self.conversation_summaries(day)
        start, end = self.bounds(day)
        present_min = sum(
            int((parse_iso(s["end"]) - parse_iso(s["start"])).total_seconds() // 60)
            for s in self.presence_timeline(day) if s["present"])
        followed = sum(v for k, v in stats["responses"].items() if k in FOLLOWED)
        topics = sorted({t for c in convs for t in c["topics"]})
        facts = {
            "day": day.isoformat(), "present_minutes": present_min, "stress": st, "peaks": peaks,
            "breaks": brks, "longest_sitting": sit, "nudges": stats, "nudges_followed": followed,
            "conversations": len(convs), "topics": topics,
        }
        return {"facts": facts, "text": self._debrief_text(facts)}

    def _debrief_text(self, f: dict[str, Any]) -> str:
        if not f["present_minutes"] and f["stress"]["avg"] is None:
            return "I don't have any data for that day."
        h, m = divmod(f["present_minutes"], 60)
        s = [f"You were at your desk for {h} hour{'s' if h != 1 else ''} and {m} minutes."]
        st = f["stress"]
        if st["avg"] is not None:
            s.append(f"Stress averaged {st['avg']:.0f} out of 100.")
        if f["peaks"]:
            p = f["peaks"][0]
            s.append(f"Your biggest spike was {p['peak']:.0f} at {self.clock_str(parse_iso(p['peak_at']))}.")
        else:
            s.append("There were no stress spikes.")
        n = len(f["breaks"])
        s.append(f"You took {n} break{'s' if n != 1 else ''}." if n else "You didn't take any real breaks.")
        if f["longest_sitting"]:
            s.append(f"Your longest stretch without a break was {f['longest_sitting']['minutes']} minutes.")
        sent = f["nudges"]["sent"]
        if sent:
            s.append(f"I sent {sent} nudge{'s' if sent != 1 else ''} and you followed {f['nudges_followed']}.")
        if f["topics"]:
            s.append("We talked about " + ", ".join(f["topics"][:4]) + ".")
        return " ".join(s)
