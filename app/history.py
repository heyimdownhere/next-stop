"""Long-term history of realtime observations, stored in SQLite under /config.

Records, per service day, the latest realtime prediction for every
trip/stop pair (so the final value before a train leaves approximates what
actually happened), cancellations, and every service alert seen.

Each service day is also summed up as one row per train (train_days: how late
it was at its last stop, the most it was late, whether it was cancelled). The
per-stop detail is kept for `detail_days` (90 by default), the summaries and
alerts for the whole retention period: a year of detail is about 1 GB, a year
of summaries a few tens of MB.

Train positions (train_positions: where each train was, about once a minute
or two while it moves) are detail too, kept for `detail_days`.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from datetime import date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Iterator
from zoneinfo import ZoneInfo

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

-- One row per train per service day, kept after the per-stop detail is gone.
CREATE TABLE IF NOT EXISTS train_days (
    service_date    TEXT    NOT NULL,
    trip_id         TEXT    NOT NULL,
    route_id        TEXT,
    train           TEXT,             -- train number, e.g. "1200"
    headsign        TEXT,
    first_scheduled INTEGER,          -- epoch seconds: its first stop seen
    stops           INTEGER NOT NULL, -- stops seen
    late_stops      INTEGER NOT NULL, -- of those, left 6+ min late
    max_delay       INTEGER,          -- seconds
    end_delay       INTEGER,          -- seconds, at its last stop seen (usually the end of the line)
    cancelled       INTEGER NOT NULL DEFAULT 0,  -- 1: every stop cancelled
    PRIMARY KEY (service_date, trip_id)
);
CREATE INDEX IF NOT EXISTS idx_train_days_train ON train_days (route_id, train);
-- Service days whose summary is final (the day and its after-midnight trains are over).
CREATE TABLE IF NOT EXISTS summarized_days (service_date TEXT PRIMARY KEY);

-- Where each train was (Metra's GPS), sampled: see Tracker._position_rows. Kept as
-- long as the per-stop detail. Coordinates in 1/100,000 degree (about 1 m) as
-- whole numbers, and no rowid: a row is about 60 bytes.
CREATE TABLE IF NOT EXISTS train_positions (
    service_date TEXT    NOT NULL,
    trip_id      TEXT    NOT NULL,
    ts           INTEGER NOT NULL,    -- the GPS fix's time, epoch seconds
    lat          INTEGER NOT NULL,    -- degrees * 100000
    lon          INTEGER NOT NULL,
    vehicle      TEXT,                -- Metra's vehicle label
    PRIMARY KEY (service_date, trip_id, ts)
) WITHOUT ROWID;
"""

INSERT_POSITION = "INSERT OR IGNORE INTO train_positions VALUES (?, ?, ?, ?, ?, ?)"
POSITION_SCALE = 100_000
YEAR_3000 = 32_503_680_000  # epoch seconds: "until forever" in an export

UPSERT_TRAIN_DAY = """
INSERT OR REPLACE INTO train_days
    (service_date, trip_id, route_id, train, headsign, first_scheduled, stops, late_stops,
     max_delay, end_delay, cancelled)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

CHICAGO = ZoneInfo("America/Chicago")
# Metra trip ids carry the train number: "BNSF_BN1200_V1_A" -> "1200".
TRAIN_NUMBER = re.compile(r"[^_]+_[A-Z]+(\d+)_")
DETAIL_DAYS = 90


def train_number(trip_id: str) -> str | None:
    m = TRAIN_NUMBER.match(trip_id or "")
    return m.group(1) if m else None


def summarize_trains(service_date: str, rows: list[dict]) -> list[tuple]:
    """A service day's stop rows (trip_id, route_id, headsign, stop_sequence,
    scheduled, delay, max_delay, cancelled) -> one train_days row per train."""
    trips: dict[str, list[dict]] = {}
    for r in rows:
        trips.setdefault(r["trip_id"], []).append(r)
    out = []
    for trip_id, stops in trips.items():
        stops.sort(key=lambda r: (r["stop_sequence"] or 0, r["scheduled"] or 0))
        ran = [r for r in stops if not r["cancelled"]]
        last = ran[-1] if ran else stops[-1]
        delays = [max(r["max_delay"] if r["max_delay"] is not None else (r["delay"] or 0), 0) for r in ran]
        out.append((
            service_date, trip_id, stops[0]["route_id"], train_number(trip_id), stops[-1]["headsign"],
            min((r["scheduled"] for r in stops if r["scheduled"] is not None), default=None),
            len(stops), sum(1 for r in ran if (r["delay"] or 0) >= ON_TIME_SECONDS),
            max(delays, default=None), last["delay"] if ran else None, 0 if ran else 1,
        ))
    return out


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


# On-time numbers per service day, summed up by SQLite (a year of train_days is
# ~200,000 rows: no need to bring them all into Python). A train is on time if it
# reached its last stop under 6 minutes late (Metra's own measure); delays under
# zero (early) count as 0.
DAY_STATS = f"""
SELECT service_date,
       COUNT(*) AS trains,
       SUM(cancelled != 0) AS cancelled,
       SUM(cancelled = 0 AND MAX(COALESCE(end_delay, 0), 0) < {ON_TIME_SECONDS}) AS on_time,
       SUM(CASE WHEN cancelled = 0 THEN MAX(COALESCE(end_delay, 0), 0) ELSE 0 END) AS delay_sum,
       MAX(CASE WHEN cancelled = 0 THEN MAX(COALESCE(max_delay, 0), 0) END) AS worst
FROM train_days WHERE {{where}} GROUP BY service_date ORDER BY service_date
"""


def _day_stats(r: dict) -> dict:
    """A DAY_STATS row -> the numbers the history page shows for that day."""
    ran = r["trains"] - r["cancelled"]
    return {
        "trains": r["trains"],
        "on_time": r["on_time"],
        "on_time_pct": round(100 * r["on_time"] / ran, 1) if ran else None,
        "late": ran - r["on_time"],
        "cancelled": r["cancelled"],
        "avg_delay_min": round(r["delay_sum"] / ran / 60, 1) if ran else None,
        "worst_delay_min": round((r["worst"] or 0) / 60, 1),
    }


class History(SqliteStore):
    SCHEMA_VERSION = 3   # 2: train_days and summarized_days; 3: train_positions
    LABEL = "History"

    def __init__(self, path: Path, retention_days: int, detail_days: int = DETAIL_DAYS,
                 tz: tzinfo = CHICAGO):
        super().__init__(path, retention_days)
        self.detail_days = max(1, min(detail_days, retention_days or detail_days))
        self.tz = tz
        self._stats_cache = TTLCache(300)   # COUNT(*) scans the table, which grows all year
        self._dep_cache = TTLCache(900)     # board stats per station
        self._days_cache = TTLCache(600)    # the history page's day-by-day numbers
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

    def record_positions(self, rows: list[tuple]) -> None:
        """rows: (service_date, trip_id, ts, lat, lon, vehicle), lat/lon in degrees."""
        if not self._db or not rows:
            return
        self._write_many(INSERT_POSITION, [
            (d, t, int(ts), round(lat * POSITION_SCALE), round(lon * POSITION_SCALE), v)
            for (d, t, ts, lat, lon, v) in rows])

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

    def summarize(self, now: float | None = None) -> int:
        """Sum up each service day not yet summed up, from its stop rows, into
        train_days. Today and yesterday are done again each time (trains still
        running, after-midnight trips); older days once. Returns days done."""
        if not self._db:
            return 0
        today = datetime.fromtimestamp(time.time() if now is None else now, self.tz).date()
        oldest = self._query_one("SELECT MIN(service_date) FROM stop_observations")
        if not oldest or not oldest[0]:
            return 0
        try:
            day = date.fromisoformat(oldest[0])
        except ValueError:
            return 0
        final = {r["service_date"] for r in self._query("SELECT service_date FROM summarized_days")}
        done = 0
        while day <= today:
            d = day.isoformat()
            day += timedelta(days=1)
            if d in final:
                continue
            rows = self._query(
                """SELECT trip_id, route_id, headsign, stop_sequence, scheduled, delay, max_delay, cancelled
                   FROM stop_observations WHERE service_date = ?""", (d,))
            trains = summarize_trains(d, rows)
            is_final = date.fromisoformat(d) < today - timedelta(days=1)
            with self._lock:
                self._db.execute("BEGIN")
                try:
                    self._db.executemany(UPSERT_TRAIN_DAY, trains)
                    if is_final:
                        self._db.execute("INSERT OR IGNORE INTO summarized_days VALUES (?)", (d,))
                    self._db.execute("COMMIT")
                except Exception:
                    self._db.execute("ROLLBACK")
                    raise
            done += 1
        if done:
            self._days_cache.clear()
        return done

    def prune(self, now: float | None = None) -> int:
        """Sum up finished days, then drop per-stop detail older than
        detail_days (only for days already summed up) and everything older
        than the retention period."""
        if not self._db:
            return 0
        now = time.time() if now is None else now
        self.summarize(now)
        cutoff = int(now) - self.retention_days * 86400
        detail_cutoff = int(now) - self.detail_days * 86400
        oldest_day = datetime.fromtimestamp(cutoff, self.tz).date().isoformat()
        # Batched: the first prune after the update drops months of detail
        # (millions of rows), which in one go would hold up recording for seconds.
        n = self._delete_batched("stop_observations", "scheduled < ?", (cutoff,))
        # The "+" keeps SQLite on the `scheduled` index: through the service_date
        # one, each batch would re-read every recent summed-up day.
        n += self._delete_batched(
            "stop_observations",
            "scheduled < ? AND +service_date IN (SELECT service_date FROM summarized_days)", (detail_cutoff,))
        n += self._delete_batched(
            "train_positions", "service_date < ?",
            (datetime.fromtimestamp(detail_cutoff, self.tz).date().isoformat(),), key="service_date, trip_id, ts")
        with self._lock:
            if not self._db:
                return n
            n += self._db.execute("DELETE FROM alerts_log WHERE last_seen < ?", (cutoff,)).rowcount
            n += self._db.execute("DELETE FROM train_days WHERE service_date < ?", (oldest_day,)).rowcount
            self._db.execute("DELETE FROM summarized_days WHERE service_date < ?", (oldest_day,))
        if n:
            log.info("Pruned %d history rows (stop detail after %d days, everything after %d)",
                     n, self.detail_days, self.retention_days)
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

    # ---- the history page: day by day, and one train over time -------------------------
    def days(self, days: int, routes: list[str] | None = None, now: float | None = None) -> list[dict]:
        """On-time numbers per service day for the last `days` days, oldest
        first, for all lines or only `routes`. Cached for a few minutes."""
        key = (days, tuple(sorted(routes or ())))
        cached = self._days_cache.get(key)
        if cached is not None:
            return cached
        since = (datetime.fromtimestamp(time.time() if now is None else now, self.tz).date()
                 - timedelta(days=days - 1)).isoformat()
        where, params = "service_date >= ?", [since]
        if routes:
            where += f" AND route_id IN ({','.join('?' * len(routes))})"
            params += routes
        out = [{"service_date": r["service_date"], "day_type": day_type(r["service_date"]), **_day_stats(r)}
               for r in self._query(DAY_STATS.format(where=where), tuple(params))]
        return self._days_cache.put(key, out)

    def train(self, route_id: str, train: str, days: int, now: float | None = None) -> list[dict]:
        """One train (by line and number) day by day, oldest first."""
        since = (datetime.fromtimestamp(time.time() if now is None else now, self.tz).date()
                 - timedelta(days=days - 1)).isoformat()
        rows = self._query(
            """SELECT service_date, trip_id, headsign, first_scheduled, stops, late_stops, max_delay,
                      end_delay, cancelled
               FROM train_days WHERE route_id = ? AND train = ? AND service_date >= ?
               ORDER BY service_date""", (route_id, train, since))
        for r in rows:
            r["day_type"] = day_type(r["service_date"])
            r["on_time"] = bool(not r["cancelled"] and max(r["end_delay"] or 0, 0) < ON_TIME_SECONDS)
        return rows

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

    def export_positions(self, since: float, until: float, limit: int) -> tuple[dict, Iterator[dict]]:
        """Train positions from [since, until), oldest first, lat/lon in degrees,
        at most about `limit` rows (the newest ones if there are more)."""
        # service_date narrows the search to a few days of the table (its key starts
        # with it); a train after midnight belongs to the day before.
        def day(t: float) -> date:
            return datetime.fromtimestamp(min(max(t, 86400), YEAR_3000), self.tz).date()
        first, last = (day(since) - timedelta(days=1)).isoformat(), day(until).isoformat()
        return self._export(
            "train_positions", "ts", "service_date BETWEEN ? AND ? AND ts >= ? AND ts < ?",
            (first, last, int(since), int(until)), limit,
            select=f"service_date, trip_id, ts, lat * 1.0 / {POSITION_SCALE} AS lat, "
                   f"lon * 1.0 / {POSITION_SCALE} AS lon, vehicle")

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
        positions = self._query_one("SELECT MIN(service_date) FROM train_positions")
        return self._stats_cache.put("stats", {
            "enabled": True,
            "retention_days": self.retention_days,
            "detail_days": self.detail_days,
            "observations": (span[0] if span else None) or 0,
            "oldest": oldest[0] if oldest else None,
            "alerts": alerts[0] if alerts else 0,
            "positions_since": positions[0] if positions else None,
            "size_bytes": self.size_bytes(),
        })
