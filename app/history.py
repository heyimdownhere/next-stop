"""Long-term history of realtime observations, stored in SQLite under /config.

Records, per service day, the latest realtime prediction for every
trip/stop pair (so the final value before a train leaves approximates what
actually happened), cancellations, and every service alert seen.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from datetime import date
from pathlib import Path
from typing import Iterator

from .sqlite_store import SqliteStore
from .util import TTLCache

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS stop_observations (
    service_date  TEXT    NOT NULL,   -- YYYY-MM-DD
    trip_id       TEXT    NOT NULL,
    stop_id       TEXT    NOT NULL,
    route_id      TEXT,
    headsign      TEXT,
    stop_sequence INTEGER,
    scheduled     INTEGER,            -- epoch seconds
    predicted     INTEGER,            -- latest realtime prediction, epoch seconds
    delay         INTEGER,            -- latest delay, seconds
    max_delay     INTEGER,
    cancelled     INTEGER NOT NULL DEFAULT 0,
    delay_reason  TEXT,
    first_seen    INTEGER NOT NULL,
    last_seen     INTEGER NOT NULL,
    PRIMARY KEY (service_date, trip_id, stop_id)
);
CREATE INDEX IF NOT EXISTS idx_obs_stop_sched ON stop_observations (stop_id, scheduled);
CREATE INDEX IF NOT EXISTS idx_obs_sched ON stop_observations (scheduled);

CREATE TABLE IF NOT EXISTS alerts_log (
    alert_id    TEXT NOT NULL,
    header      TEXT NOT NULL,
    description TEXT,
    url         TEXT,
    cause       TEXT,
    effect      TEXT,
    routes      TEXT,                 -- JSON array of route_ids
    first_seen  INTEGER NOT NULL,
    last_seen   INTEGER NOT NULL,
    PRIMARY KEY (alert_id, header)
);
CREATE INDEX IF NOT EXISTS idx_alerts_seen ON alerts_log (last_seen);
"""

UPSERT_OBS = """
INSERT INTO stop_observations
    (service_date, trip_id, stop_id, route_id, headsign, stop_sequence, scheduled,
     predicted, delay, max_delay, cancelled, delay_reason, first_seen, last_seen)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (service_date, trip_id, stop_id) DO UPDATE SET
    predicted    = excluded.predicted,
    delay        = excluded.delay,
    max_delay    = MAX(COALESCE(stop_observations.max_delay, excluded.max_delay), COALESCE(excluded.max_delay, stop_observations.max_delay)),
    cancelled    = excluded.cancelled,
    delay_reason = COALESCE(excluded.delay_reason, stop_observations.delay_reason),
    last_seen    = excluded.last_seen
"""

UPSERT_ALERT = """
INSERT INTO alerts_log (alert_id, header, description, url, cause, effect, routes, first_seen, last_seen)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (alert_id, header) DO UPDATE SET
    description = excluded.description,
    url         = excluded.url,
    cause       = excluded.cause,
    effect      = excluded.effect,
    routes      = excluded.routes,
    last_seen   = excluded.last_seen
"""

# An alert still in the feed has its last_seen moved forward at most this often
# (seconds), unless its text changes. alerts() works in whole days, so a
# last_seen up to this old changes nothing it returns.
ALERT_REFRESH = 600

# Metra counts a train as on time if it is less than 6 minutes late.
ON_TIME_SECONDS = 6 * 60


def day_type(service_date: str | None) -> str:
    """'weekday', 'saturday' or 'sunday' for a YYYY-MM-DD service date."""
    try:
        wd = date.fromisoformat(service_date or "").weekday()
    except ValueError:
        return "weekday"
    return "saturday" if wd == 5 else "sunday" if wd == 6 else "weekday"


def _summarize(g: dict) -> dict:
    ran = g["n"] - g["cancelled"]
    return {
        "observations": g["n"],
        "on_time_pct": round(100 * g["on_time"] / ran, 1) if ran else None,
        "avg_delay_min": round(g["delay_sum"] / ran / 60, 1) if ran else None,
        "worst_delay_min": round(g["worst"] / 60, 1),
        "cancelled": g["cancelled"],
    }


class History(SqliteStore):
    SCHEMA_VERSION = 1
    LABEL = "History"

    def __init__(self, path: Path, retention_days: int):
        super().__init__(path, retention_days)
        self._stats_cache = TTLCache(300)   # COUNT(*) scans the table, which grows all year
        self._dep_cache = TTLCache(900)     # board stats per station
        # (alert_id, header) -> (what was written, when), for record_alerts.
        self._alerts_written: dict[tuple, tuple] = {}

    def _migrate(self, db: sqlite3.Connection, version: int) -> None:
        db.executescript(SCHEMA)

    # ---- writes ---------------------------------------------------------
    def record_observations(self, rows: list[tuple]) -> None:
        """rows: (service_date, trip_id, stop_id, route_id, headsign, seq,
        scheduled, predicted, delay, cancelled, delay_reason)."""
        if not self._db or not rows:
            return
        now = int(time.time())
        params = [
            (d, t, st, r, h, seq, sched, pred, delay, delay, int(c), reason, now, now)
            for (d, t, st, r, h, seq, sched, pred, delay, c, reason) in rows
        ]
        self._write_many(UPSERT_OBS, params)

    def record_alerts(self, alerts, now: float | None = None) -> int:
        """Log the alerts in a fetch. A row is only written again when its text
        changed or its last_seen is ALERT_REFRESH old: the same alerts come back
        on every fetch, and rewriting them all each time only wears the disk.
        Returns how many rows were written."""
        if not self._db or not alerts:
            return 0
        now = int(time.time() if now is None else now)
        params, written = [], {}
        for a in alerts:
            row = (a.id, a.header or a.description[:200], a.description, a.url, a.cause, a.effect,
                   json.dumps(a.route_ids))
            key, content = row[:2], row[2:]
            last = self._alerts_written.get(key)
            if last and last[0] == content and now - last[1] < ALERT_REFRESH:
                continue
            params.append((*row, now, now))
            written[key] = (content, now)
        if params:
            self._write_many(UPSERT_ALERT, params)  # one commit for the whole fetch
            self._alerts_written.update(written)   # only once it's really stored
        if len(self._alerts_written) > 2000:  # forget alerts that ended long ago
            self._alerts_written = {k: v for k, v in self._alerts_written.items()
                                    if now - v[1] < 2 * ALERT_REFRESH}
        return len(params)

    def prune(self) -> int:
        if not self._db:
            return 0
        cutoff = int(time.time()) - self.retention_days * 86400
        with self._lock:
            n = self._db.execute("DELETE FROM stop_observations WHERE scheduled < ?", (cutoff,)).rowcount
            n += self._db.execute("DELETE FROM alerts_log WHERE last_seen < ?", (cutoff,)).rowcount
        if n:
            log.info("Pruned %d history rows older than %d days", n, self.retention_days)
        self.maintain()
        return n

    # ---- reads ----------------------------------------------------------
    def _grouped_stats(self, stop_ids: list[str], days: int, hhmm_fn) -> dict[tuple, dict]:
        """On-time stats per (route, scheduled HH:MM, destination, day type).

        Day type ("weekday", "saturday", "sunday") comes from the service date,
        because the same clock time is often a different train on weekends.
        """
        since = int(time.time()) - days * 86400
        marks = ",".join("?" * len(stop_ids))
        rows = self._query(
            f"""SELECT service_date, route_id, headsign, scheduled, delay, cancelled
                FROM stop_observations WHERE stop_id IN ({marks}) AND scheduled >= ?""",
            (*stop_ids, since),
        )
        groups: dict[tuple, dict] = {}
        for r in rows:
            key = (r["route_id"], hhmm_fn(r["scheduled"]), r["headsign"], day_type(r["service_date"]))
            g = groups.setdefault(key, {"n": 0, "on_time": 0, "cancelled": 0, "delay_sum": 0, "worst": 0})
            g["n"] += 1
            if r["cancelled"]:
                g["cancelled"] += 1
                continue
            d = max(r["delay"] or 0, 0)
            g["delay_sum"] += d
            g["worst"] = max(g["worst"], d)
            if d < ON_TIME_SECONDS:
                g["on_time"] += 1
        return {key: _summarize(g) for key, g in groups.items()}

    def station_reliability(self, stop_ids: list[str], days: int, hhmm_fn) -> list[dict]:
        """On-time stats for every scheduled departure seen at a station. Shares
        departure_stats' cache: the answer is worked out from every row of
        `days` days, and a few minutes old changes nothing."""
        out = [
            {"route_id": route, "scheduled_time": hhmm, "destination": headsign, "day_type": dt, **stats}
            for (route, hhmm, headsign, dt), stats in self.departure_stats(stop_ids, days, hhmm_fn).items()
        ]
        out.sort(key=lambda x: (x["day_type"], x["scheduled_time"], x["route_id"] or ""))
        return out

    def departure_stats(self, stop_ids: list[str], days: int, hhmm_fn) -> dict[tuple, dict]:
        """Like station_reliability, keyed for lookup from the departure board. Cached."""
        key = (tuple(sorted(stop_ids)), days)
        cached = self._dep_cache.get(key)
        if cached is None:
            cached = self._dep_cache.put(key, self._grouped_stats(stop_ids, days, hhmm_fn))
        return cached

    def alerts(self, days: int) -> list[dict]:
        since = int(time.time()) - days * 86400
        rows = self._query(
            "SELECT * FROM alerts_log WHERE last_seen >= ? ORDER BY first_seen DESC", (since,)
        )
        for r in rows:
            r["routes"] = json.loads(r["routes"] or "[]")
        return rows

    def export_observations(self, since: float, until: float, limit: int) -> tuple[dict, Iterator[dict]]:
        """Observations scheduled in [since, until), oldest first, at most about
        `limit` rows (the newest ones if there are more). See SqliteStore._export."""
        return self._export("stop_observations", "scheduled", "scheduled >= ? AND scheduled < ?",
                            (int(since), int(until)), limit)

    def stats(self) -> dict:
        """Row counts and size, for /api/status (asked every minute). Cached for a
        few minutes, and cheap anyway: `observations` is worked out from the row
        ids (an index lookup, not a count of a year of rows), so it's approximate."""
        if not self._db:
            return {"enabled": False}
        cached = self._stats_cache.get("stats")
        if cached is not None:
            return cached
        # Two queries on purpose: SQLite answers MIN or MAX of the row id from the
        # end of the table, but not both in one query (that reads every row).
        top = self._query_one("SELECT MAX(rowid) FROM stop_observations")
        bottom = self._query_one("SELECT MIN(rowid) FROM stop_observations")
        span = (top[0] - bottom[0] + 1,) if top and bottom and top[0] is not None else ()
        oldest = self._query_one("SELECT MIN(scheduled) FROM stop_observations")
        alerts = self._query_one("SELECT COUNT(*) FROM alerts_log")
        return self._stats_cache.put("stats", {
            "enabled": True,
            "retention_days": self.retention_days,
            "observations": (span[0] if span else None) or 0,
            "oldest": oldest[0] if oldest else None,
            "alerts": alerts[0] if alerts else 0,
            "size_bytes": self.size_bytes(),
        })
