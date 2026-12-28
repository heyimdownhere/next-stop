"""CTA 'L' trains: the tracker behind /api/cta (start/stop, schedule updates, and
the queries). Nothing here reads or writes the Metra tracker's state.

Train Tracker is only called when someone is looking, plus one positions check
every 30 s for history. With no key, or when it fails, boards fall back to the
published schedule.
"""

from __future__ import annotations

import asyncio
import logging
import time
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2 as httpx

from .cta_history import MAX_GAP, CtaHistory
from .cta_live import DAILY_BUDGET, TrainTracker, TrainTrackerError, as_list, iter_positions
from .cta_recorder import Recorder
from .cta_schedule import (
    CREDIT, DIRECTIONAL, LINE_ORDER, SHORT_NAMES, TZ, CtaCache, CtaSchedule, _platform, group_key, local_hour,
    midnight, parse_cta_time, parse_cta_zip, route_id, service_date,
)
from .history import day_type
from .static_gtfs import dist_m
from .tracker_helpers import LOOP
from .util import USER_AGENT, SingleFlight, safe_url, save_download

log = logging.getLogger(__name__)

RECORD_INTERVAL = 30   # seconds between position checks for history (about 2,900 requests a day)
STATS_TTL = 600        # seconds board history stats are reused
MAX_DOWNLOAD = 400 * 1024 * 1024  # CTA's schedule zip is about 100 MB; refuse anything absurd
# A gap longer than this between trains means no service (e.g. no midday
# Purple Express), not a very long wait, in the timetable's periods.
NO_SERVICE_GAP = 60

# Stations this close to the Loop are "downtown", where "toward/away from downtown"
# means nothing, so their timetable is one list.
DOWNTOWN_M = 800
# How long after its last live train a scheduled one is still shown in the
# timetable (live times replace the schedule for the next few trains).
LIVE_OVERLAP = 60


# Timetable periods (minutes after midnight of the service day).
PERIODS = [
    ("am_rush", "AM rush", 6 * 60, 9 * 60),
    ("midday", "Midday", 9 * 60, 15 * 60),
    ("pm_rush", "PM rush", 15 * 60, 18 * 60 + 30),
    ("evening", "Evening", 18 * 60 + 30, 22 * 60),
    ("late", "Late night", 22 * 60, 26 * 60),
]


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _position(t: dict) -> dict | None:
    """Where Train Tracker says a train is, or None."""
    try:
        return {"lat": float(t["lat"]), "lon": float(t["lon"]),
                "bearing": int(t["heading"]) if str(t.get("heading", "")).isdigit() else None}
    except (KeyError, TypeError, ValueError):
        return None


def _service_day(now: float) -> tuple[date, float]:
    """The service day running now and its midnight. Until 3 AM it's still yesterday's."""
    today = datetime.fromtimestamp(now, TZ).date()
    if now - midnight(today) < 3 * 3600:
        today -= timedelta(days=1)
    return today, midnight(today)


def _timetable_row(group: dict, destination: str | None, t: float, travel: int | None, end: int | None,
                   scheduled: float | None = None, run: str | None = None, live: bool = False,
                   delayed: bool = False, due: bool = False) -> dict:
    """A train in the timetable. `travel` and `end`: minutes to the station asked for
    and to the end of the line."""
    return {**group, "destination": destination, "time": t, "scheduled": scheduled, "run": run, "live": live,
            "delayed": delayed, "due": due, "arrival": None if travel is None else t + travel * 60,
            "final_arrival": None if end is None else t + end * 60}


class CtaTracker:
    def __init__(self, config_dir: Path, api_key: str | None, static_url: str,
                 check_hours: int = 24, enabled: bool = True, history_days: int = 0):
        self.static_url = static_url
        self.check_hours = check_hours
        self.enabled = enabled
        self.cache = CtaCache(config_dir)
        self.schedule = None
        self.static_error: str | None = None
        self._client: httpx.AsyncClient | None = None
        self._tasks: list[asyncio.Task] = []
        self._meta: dict | None = None
        self.live = TrainTracker(api_key, lambda: self._client, self.cache.dir / "budget.json")
        # History (its own database), filled by the recorder.
        self.history = CtaHistory(config_dir / "cta-history.db", history_days)
        self.recorder = Recorder(lambda: self.schedule)
        self._stats = SingleFlight(fail_ttl=60)
        self.recorded_at: float | None = None

    @property
    def schedule(self) -> CtaSchedule | None:
        return self._schedule

    @schedule.setter
    def schedule(self, data: CtaSchedule | None) -> None:
        """Swap the schedule, and drop everything worked out from the old one."""
        self._schedule = data
        self._ends: dict[tuple[str, str], dict[str, int]] = {}
        self._dirs: dict[str, list[dict]] = {}
        self._timetables: dict[tuple, dict] = {}

    @property
    def loaded(self) -> bool:
        return self.schedule is not None

    # ---- lifecycle -------------------------------------------------------------------
    async def start(self, client: httpx.AsyncClient | None = None) -> None:
        if not self.enabled:
            log.info("CTA is turned off (CTA_ENABLED=false)")
            return
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=10.0), headers={"User-Agent": USER_AGENT}, follow_redirects=True)
        self.schedule = await asyncio.to_thread(self.cache.load)
        self._meta = await asyncio.to_thread(self.cache.meta)
        await asyncio.to_thread(self.live.load_budget)
        if not self.live.enabled:
            log.warning("CTA_TRAIN_TRACKER_KEY not set: CTA boards use the schedule only")
        self._tasks.append(asyncio.create_task(self._static_loop(), name="cta-static"))
        if self.live.enabled and self.history.enabled:
            try:
                await asyncio.to_thread(self.history.open)
                self.recorder.restore(await asyncio.to_thread(self.history.last_arrivals, time.time() - MAX_GAP))
                self._tasks.append(asyncio.create_task(self._record_loop(), name="cta-history"))
            except Exception:
                log.exception("Could not open the CTA history database; continuing without CTA history")

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._client:
            await self._client.aclose()
        self.live.save_budget()
        self.history.close()

    async def _record_loop(self) -> None:
        last_prune = 0.0
        while True:
            try:
                if self.schedule is not None:
                    await self.record_once()
                if time.time() - last_prune > 6 * 3600:
                    last_prune = time.time()
                    await asyncio.to_thread(self.history.prune)
            except TrainTrackerError as exc:
                log.debug("CTA history: positions unavailable (%s)", exc)
            except Exception:
                log.exception("CTA history recording failed")
            await asyncio.sleep(RECORD_INTERVAL)

    async def record_once(self, now: float | None = None) -> tuple[int, int]:
        """Check positions once and store departures and delays. Returns (departures, delays)."""
        body = await self.live.positions(recorder=True)
        now = time.time() if now is None else now
        arrivals, delays = self.recorder.observe(body, now)
        await asyncio.to_thread(self.history.record_arrivals, arrivals)
        await asyncio.to_thread(self.history.record_delays, delays)
        self.recorded_at = now
        return len(arrivals), len(delays)

    # ---- schedule updates ------------------------------------------------------------
    async def _static_loop(self) -> None:
        await asyncio.sleep(2)  # let Metra's schedule go first on a fresh start
        while True:
            try:
                await self.refresh_static()
            except Exception as exc:
                log.exception("CTA schedule refresh failed")
                self.static_error = str(exc) or exc.__class__.__name__
            await asyncio.sleep(self.check_hours * 3600 if self.schedule else 600)

    def _save_meta(self, meta: dict) -> None:
        self._meta = meta
        self.cache.write_meta(meta)

    async def refresh_static(self, force: bool = False) -> bool:
        """Download CTA's schedule if it changed (asks with ETag/Last-Modified, so an
        unchanged file costs one small request). Returns True if a new one is in use."""
        assert self._client
        meta = await asyncio.to_thread(self.cache.meta)
        headers = {}
        if self.schedule and not force:
            if meta.get("etag"):
                headers["If-None-Match"] = meta["etag"]
            if meta.get("last_modified"):
                headers["If-Modified-Since"] = meta["last_modified"]
        self.cache.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.cache.dir / "download.zip"
        try:
            async with self._client.stream("GET", self.static_url, headers=headers) as r:
                meta["checked_at"] = time.time()
                if r.status_code == 304:
                    await asyncio.to_thread(self._save_meta, meta)
                    self.static_error = None
                    return False
                r.raise_for_status()
                etag, modified = r.headers.get("etag"), r.headers.get("last-modified")
                await save_download(r, tmp, MAX_DOWNLOAD, "download")
            version = modified or etag or f"downloaded {datetime.now(TZ):%Y-%m-%d}"
            try:
                data = await asyncio.to_thread(parse_cta_zip, tmp, version)
                problem = (None if data.stations and data.has_service(datetime.now(TZ).date())
                           else "no L trains in the coming week")
            except Exception as exc:
                problem = f"it couldn't be read ({exc})"
        finally:
            tmp.unlink(missing_ok=True)
        if problem:
            msg = f"Downloaded CTA schedule not used: {problem}"
            if self.schedule:
                msg += f"; keeping {self.schedule.version}"
            log.warning(msg)
            self.static_error = msg
            return False
        await asyncio.to_thread(self.cache.save, data)
        meta.update(etag=etag, last_modified=modified, version=version, downloaded_at=time.time())
        await asyncio.to_thread(self._save_meta, meta)
        log.info("Now using CTA schedule %s (%d stations)", version, len(data.stations))
        self.schedule = data
        self.static_error = None
        return True

    # ---- queries -------------------------------------------------------------------------
    def _need_schedule(self) -> CtaSchedule:
        if self.schedule is None:
            raise LookupError("CTA schedule not loaded yet")
        return self.schedule

    def station(self, station_id: str) -> dict:
        s = self._need_schedule().stations.get(station_id)
        if s is None:
            raise KeyError(station_id)
        return s

    def stations(self) -> list[dict]:
        return sorted(self._need_schedule().stations.values(), key=lambda s: s["name"])

    def lines(self) -> list[dict]:
        sch = self._need_schedule()
        return [sch.lines[r] for r in LINE_ORDER if r in sch.lines]

    def lines_geojson(self) -> dict:
        sch = self._need_schedule()
        feats = []
        for rid in LINE_ORDER:
            line = sch.lines.get(rid)
            if line is None:
                continue
            for coords in sch.shapes.get(rid, []):
                feats.append({"type": "Feature",
                              "properties": {"route_id": rid, "short_name": line["short_name"], "color": line["color"]},
                              "geometry": {"type": "LineString", "coordinates": coords}})
        return {"type": "FeatureCollection", "features": feats}

    def _line_info(self, rid: str) -> dict:
        line = self._need_schedule().lines.get(rid) or {}
        return {"route_id": rid, "route_short": SHORT_NAMES.get(rid, rid), "route_name": line.get("name", rid),
                "color": line.get("color", "#565a5c"), "text_color": line.get("text_color", "#ffffff")}

    def _scheduled(self, station: str, now: float, until: float) -> dict[str, list[tuple[float, str]]]:
        """Scheduled departures per group between now and until."""
        sch = self._need_schedule()
        out: dict[str, list] = defaultdict(list)
        today = datetime.fromtimestamp(now, TZ).date()
        for d in (today - timedelta(days=1), today):  # trips after midnight are on yesterday's service day
            base, services = midnight(d), sch.active_services(d)
            for gk, by_service in sch.deps.get(station, {}).items():
                for sid in services & by_service.keys():
                    out[gk] += [(base + secs, sign) for secs, sign in by_service[sid] if now <= base + secs <= until]
        return {gk: sorted(v) for gk, v in out.items()}

    def _reaches(self, station: str, gk: str, to: str | None) -> int | None | bool:
        """Typical minutes from station to `to` on this group's trains; False if they don't go there."""
        if not to:
            return None
        mins = self._need_schedule().reach.get((station, gk), {}).get(to)
        return False if mins is None else mins

    async def arrivals(self, station: str, to: str | None = None, per_group: int = 4,
                       now: float | None = None) -> dict:
        """Next trains at a station, one group per line and direction: live, or from the
        schedule without a key or if CTA fails. `to`: only trains that go on to that
        station, with an estimated arrival there."""
        now = time.time() if now is None else now
        info = self.station(station)
        if to is not None:
            self.station(to)
        groups: dict[str, dict] = {}
        source, error, as_of = "schedule", None, None

        def group(gk: str, rid: str) -> dict | None:
            if gk not in groups:
                mins = self._reaches(station, gk, to)
                if mins is False:
                    return None
                groups[gk] = {"key": gk, **self._line_info(rid), "platform": None, "destinations": [],
                              "direction": self._direction(station, gk), "travel_minutes": mins, "trains": []}
            return groups[gk]

        if self.live.enabled:
            try:
                body = await self.live.arrivals(station)
                source, as_of = "live", parse_cta_time(body.get("tmst"))
                for e in as_list(body.get("eta")):
                    rid = route_id(e.get("rt"))
                    t = parse_cta_time(e.get("arrT"))
                    if not rid or t is None:
                        continue
                    g = group(group_key(rid, e.get("trDr"), e.get("destNm")), rid)
                    if g is None:
                        continue
                    g["platform"] = g["platform"] or _platform(e.get("stpDe"))
                    g["trains"].append({
                        "run": e.get("rn"), "destination": e.get("destNm"), "time": t,
                        "live": e.get("isSch") != "1", "scheduled": e.get("isSch") == "1",
                        "due": e.get("isApp") == "1", "delayed": e.get("isDly") == "1",
                        "fault": e.get("isFlt") == "1",
                    })
            except TrainTrackerError as exc:
                error = self.live.error = str(exc)
                log.warning("CTA arrivals for %s failed: %s", station, error)
                groups.clear()
        if source == "schedule":
            for gk, deps in self._scheduled(station, now, now + 3 * 3600).items():
                if g := group(gk, gk.split(":", 1)[0]):
                    g["trains"] = [{"run": None, "destination": headsign, "time": t, "live": False, "scheduled": True,
                                    "due": False, "delayed": False, "fault": False} for t, headsign in deps]

        out = []
        history = await self._station_history(station, now)
        for g in groups.values():
            g["trains"].sort(key=lambda x: x["time"])
            del g["trains"][per_group:]
            if not g["trains"]:
                continue
            for x in g["trains"]:
                x["minutes"] = max(0, round((x["time"] - now) / 60))
                if g["travel_minutes"] is not None:
                    x["arrives"] = x["time"] + g["travel_minutes"] * 60
            # A-Z, so the label doesn't flip as trains come and go.
            g["destinations"] = sorted({x["destination"] for x in g["trains"] if x["destination"]})
            g["label"] = " · ".join(g["destinations"])
            g["history"] = history.get(g["key"])
            out.append(g)
        out.sort(key=lambda g: g["trains"][0]["time"])
        return {
            "system": "cta", "station": info, "to": self.station(to) if to else None,
            "source": source, "error": error, "as_of": as_of or now, "server_time": now,
            "groups": out, "credit": CREDIT,
        }

    async def _station_history(self, station: str, now: float) -> dict[str, dict]:
        """For each line/direction at a station: how regular it has been at this time of
        day, and its delays in the last 7 days. Groups without enough history are left out."""
        if not self.history.available:
            return {}
        hour, kind = local_hour(now), day_type(service_date(now))

        async def fetch() -> dict[str, dict]:
            stats = await asyncio.to_thread(self.history.board_stats, station, hour, kind, 30, now)
            delays = await self._stats.get("delays-7d", STATS_TTL, lambda: asyncio.to_thread(
                self.history.delay_counts, now - 7 * 86400))
            return {gk: {**s, "delays_7d": delays.get(gk, 0), "day_type": kind, "hour": hour}
                    for gk, s in stats.items()}

        try:
            return await self._stats.get(f"board:{station}:{hour}:{kind}", STATS_TTL, fetch)
        except Exception as exc:
            log.warning("Reading CTA history for %s failed: %s", station, exc)
            return {}

    def _loop_dist(self, station: str) -> float | None:
        info = self._need_schedule().stations.get(station)
        return dist_m(info["lat"], info["lon"], *LOOP) if info else None

    def _downtown(self, station: str) -> bool:
        d = self._loop_dist(station)
        return d is not None and d <= DOWNTOWN_M

    def _direction(self, station: str, gk: str) -> str | None:
        """'inbound' if this group's trains head toward the Loop from here (their next
        stop is closer to it), 'outbound' if away, None at a downtown station (or if
        unknown)."""
        here = self._loop_dist(station)
        if here is None or here <= DOWNTOWN_M:
            return None
        seqs = self._need_schedule().sequences.get(gk, [])
        for seq in seqs:
            if station in seq[:-1]:
                nxt = self._loop_dist(seq[seq.index(station) + 1])
                if nxt is not None:
                    return "inbound" if nxt < here else "outbound"
        # The last stop under this sign (e.g. Orange "Loop" trains at Roosevelt, just
        # before the sign changes): judge by the stop it came from.
        for seq in seqs:
            if station in seq[1:]:
                prev = self._loop_dist(seq[seq.index(station) - 1])
                if prev is not None:
                    return "inbound" if here < prev else "outbound"
        return None

    def _end_minutes(self, station: str, gk: str) -> dict[str, int]:
        """Minutes from this station to the end of the line, per destination sign
        (e.g. {"Kimball": 19}): the sign is matched to the station of that name the
        trains reach. Signs that aren't a station ("Loop") are left out."""
        key = (station, gk)
        if key in self._ends:
            return self._ends[key]
        sch = self._need_schedule()

        def norm(name: str) -> str:
            return "".join(ch for ch in name.lower() if ch.isalnum())

        out: dict[str, int] = {}
        reach = sch.reach.get(key, {})
        by_name = {norm(sch.stations[sid]["name"].split(" (")[0]): mins
                   for sid, mins in reach.items() if sid in sch.stations}
        for sign in {sign for deps in sch.deps.get(station, {}).get(gk, {}).values() for _, sign in deps}:
            n = norm(sign)
            mins = by_name.get(n)
            if mins is None and n:
                # Signs can be short for the station: "Jefferson Park" (Transit
                # Center), "Skokie" (Dempster-Skokie). Take the farthest match:
                # the end of the line, not Oakton-Skokie on the way.
                mins = max((m for name, m in by_name.items() if name.startswith(n) or name.endswith(n)), default=None)
            if mins is None and n == "loop":
                # "Loop" isn't a station: when it gets to the first stop in the Loop.
                mins = min((m for sid, m in reach.items() if self._downtown(sid)), default=None)
            if mins is not None:
                out[sign] = mins
        self._ends[key] = out
        return out

    def timetable(self, station: str, now: float | None = None, to: str | None = None) -> dict:
        """Today at a station: every train still to come (`departures`, from the
        schedule; see timetable_live for live times), and per line and direction
        how often trains come, with the first and last train (`groups`).
        `to`: only trains that go on to that station, with their arrival there."""
        now = time.time() if now is None else now
        info = self.station(station)
        if to is not None:
            self.station(to)
        today, base = _service_day(now)
        day = self._timetable_day(station, to, today, base)
        now_min = (now - base) / 60
        rows = day["rows"][bisect_left(day["times"], now - 60):]
        out = [{**g["info"], "trains_left": len(g["mins"]) - bisect_left(g["mins"], now_min),
                "periods": [{**p, "now": start <= now_min < end}
                            for p, (_, _, start, end) in zip(g["periods"], PERIODS)]} for g in day["groups"]]
        return {"system": "cta", "station": info, "to": self.station(to) if to else None,
                "service_date": today.isoformat(), "downtown": self._downtown(station),
                "groups": out, "departures": rows, "source": "schedule", "error": None, "as_of": None,
                "server_time": now, "credit": CREDIT}

    def _timetable_day(self, station: str, to: str | None, today: date, base: float) -> dict:
        """The schedule side of timetable() for one service day: every departure (sorted,
        with `times` alongside) and each group's summary. Cached; treat as read-only."""
        key = (station, to, today)
        if key in self._timetables:
            return self._timetables[key]
        sch = self._need_schedule()
        services = sch.active_services(today)
        groups: list[dict[str, Any]] = []
        rows: list[dict[str, Any]] = []
        for gk, by_service in sch.deps.get(station, {}).items():
            travel = self._reaches(station, gk, to)
            if travel is False:
                continue  # doesn't go to `to`
            deps = sorted(d for sid in services & by_service.keys() for d in by_service[sid])
            if not deps:
                continue
            group = {"key": gk, **self._line_info(gk.split(":", 1)[0]), "direction": self._direction(station, gk)}
            ends = self._end_minutes(station, gk)
            rows += [_timetable_row(group, sign, base + secs, travel, ends.get(sign), scheduled=base + secs)
                     for secs, sign in deps]
            if len(deps) < 2:
                continue
            mins = [secs / 60 for secs, _ in deps]
            gaps = [(a, b - a) for a, b in zip(mins, mins[1:])]
            periods = []
            for pkey, label, start, end in PERIODS:
                g = [round(gap) for at, gap in gaps if start <= at < end and gap <= NO_SERVICE_GAP]
                periods.append({"key": pkey, "label": label, "min": min(g, default=None), "max": max(g, default=None)})
            # Most frequent destination first; short trips that run a few times
            # a day (under 10% of trains) are left out of the label.
            counts = Counter(sign for _, sign in deps)
            headsigns = [h for h in sorted(counts, key=lambda h: (-counts[h], h)) if counts[h] * 10 >= len(deps)]
            all_night = mins[0] < 60 and mins[-1] >= 24 * 60 and max(gap for _, gap in gaps) <= 60
            groups.append({"mins": mins, "periods": periods, "info": {
                **group, "label": " · ".join(headsigns), "travel_minutes": travel,
                "first": base + deps[0][0], "last": base + deps[-1][0],
                "all_night": all_night, "count": len(deps),
            }})
        order = {r: i for i, r in enumerate(LINE_ORDER)}
        groups.sort(key=lambda g: (order.get(g["info"]["route_id"], 99), g["info"]["label"]))
        rows.sort(key=lambda r: r["time"])
        if len(self._timetables) > 512:
            self._timetables.clear()
        hit = self._timetables[key] = {"groups": groups, "rows": rows, "times": [r["time"] for r in rows]}
        return hit

    async def timetable_live(self, station: str, now: float | None = None, to: str | None = None) -> dict:
        """timetable(), with Train Tracker's times for the next few trains of each
        line and direction in place of the schedule's. Uses the same cached
        arrivals as the board, so it costs no extra requests."""
        now = time.time() if now is None else now
        d = self.timetable(station, now, to)
        if not self.live.enabled:
            return d
        board = await self.arrivals(station, to=to, per_group=10, now=now)
        if board["source"] != "live":
            d["error"] = board["error"]
            return d
        live_rows: list[dict] = []
        last_live: dict[str, float] = {}
        for g in board["groups"]:
            group = {k: g[k] for k in ("key", "route_id", "route_short", "route_name", "color", "text_color", "direction")}
            ends = self._end_minutes(station, g["key"])
            live_rows += [_timetable_row(group, t["destination"], t["time"], g["travel_minutes"], ends.get(t["destination"]),
                                         run=t["run"], live=t["live"], delayed=t["delayed"], due=t["due"])
                          for t in g["trains"]]
            last_live[g["key"]] = g["trains"][-1]["time"]
        # Live trains stand in for the scheduled ones up to the last live one.
        rows = [r for r in d["departures"] if r["time"] > last_live.get(r["key"], 0) + LIVE_OVERLAP] + live_rows
        rows.sort(key=lambda r: r["time"])
        d.update(departures=rows, source="live", as_of=board["as_of"])
        return d

    # ---- one line's trains (the Timetable tab's line chips) ---------------------------
    def _line_directions(self, route: str) -> list[dict]:
        """The two ways a line runs, each with its groups (line + direction/destination)
        and a label. Lines that end downtown (Brown, Orange, Pink, Purple, Yellow) go
        "toward" or "away from downtown"; lines that run through it (Red, Blue,
        Green) are labelled by where they go ("To Howard", "To 95th/Dan Ryan")."""
        if route in self._dirs:
            return self._dirs[route]
        groups: list[dict[str, Any]] = []
        for gk, seqs in self._need_schedule().sequences.items():
            if gk.split(":", 1)[0] != route or not seqs:
                continue
            seq = max(seqs, key=len)
            start, end = self._loop_dist(seq[0]) or 0, self._loop_dist(seq[-1]) or 0
            groups.append({"key": gk, "start": start, "end": end, "lasts": {q[-1] for q in seqs},  # each branch's last stop
                           "through": min(start, end) > DOWNTOWN_M and any(map(self._downtown, seq))})
        out: list[dict] = []
        if any(g["through"] for g in groups):
            # Each direction code (1, 5) is one way; label it by its usual last stop.
            for code in ("1", "5"):
                gs = [g for g in groups if g["key"].endswith(":" + code)]
                if gs:
                    ends = sorted({self.station(x)["name"].split(" (")[0] for g in gs for x in g["lasts"]})
                    out.append({"id": "inbound" if code == "1" else "outbound",
                                "label": "To " + " · ".join(ends), "groups": [g["key"] for g in gs]})
        else:
            inbound = [g["key"] for g in groups if g["end"] < g["start"]]
            outbound = [g["key"] for g in groups if g["end"] >= g["start"]]
            out = [{"id": "inbound", "label": "Toward downtown", "groups": inbound},
                   {"id": "outbound", "label": "Away from downtown", "groups": outbound}]
        self._dirs[route] = out
        return out

    def _origin_label(self, route: str, station: str) -> str:
        """Where a trip starts, as riders say it: a loop line's trains starting in
        the Loop start from "Loop", not from whichever Loop station it is."""
        return "Loop" if route not in DIRECTIONAL and self._downtown(station) else self.station(station)["name"]

    async def line(self, route: str, direction: str | None = None, now: float | None = None) -> dict:
        """One line in one direction, like Metra's line timetable: the trains on the
        way now (from Train Tracker's positions: where each started, its next stop,
        when it reaches the end of the line) and the trains still to start today."""
        now = time.time() if now is None else now
        sch = self._need_schedule()
        if route not in sch.lines:
            raise KeyError(route)
        dirs = self._line_directions(route)
        chosen = next((d for d in dirs if d["id"] == direction), dirs[0] if dirs else None)
        keys = set(chosen["groups"]) if chosen else set()
        way = chosen["id"] if chosen else None
        # Fields the L has no answer for, or that are the same for every train here.
        shared = {"delay": None, "cancelled": False, "tracking": False, "direction": way}
        running: list[dict[str, Any]] = []
        later: list[dict[str, Any]] = []
        source, error, as_of = "schedule", None, None
        if self.live.enabled:
            try:
                body = await self.live.positions()
                source, as_of = "live", parse_cta_time(body.get("tmst"))
                for rid, t in iter_positions(body):
                    if rid != route:
                        continue
                    nxt, gk = str(t.get("nextStaId") or ""), group_key(rid, t.get("trDr"), t.get("destNm"))
                    seqs = [q for q in sch.sequences.get(gk, []) if nxt in q]
                    if gk not in keys or not seqs:
                        continue
                    seq = max(seqs, key=len)
                    origin, end = seq[0], seq[-1]
                    arr = parse_cta_time(t.get("arrT")) or now
                    to_next = sch.reach.get((origin, gk), {}).get(nxt, 0) if origin != nxt else 0
                    to_end = sch.reach.get((nxt, gk), {}).get(end, 0) if nxt != end else 0
                    running.append({
                        "trip_id": f"cta:{t.get('rn')}", "train": t.get("rn"), "running": True,
                        "origin": self._origin_label(route, origin), "origin_id": origin,
                        "origin_time": min(now, arr - to_next * 60),
                        "destination": t.get("destNm"), "dest_id": end,
                        "dest_time": arr + to_end * 60, "dest_time_scheduled": arr + to_end * 60,
                        "next_stop": t.get("nextStaNm"), "next_id": nxt,
                        "live": True, "delayed": t.get("isDly") == "1", **shared,
                    })
            except TrainTrackerError as exc:
                error = self.live.error = str(exc)
        # Still to start today: scheduled departures from where each group's trips begin.
        today, base = _service_day(now)
        services = sch.active_services(today)
        for gk in sorted(keys):
            for origin in {seq[0] for seq in sch.sequences.get(gk, [])}:
                by_service = sch.deps.get(origin, {}).get(gk, {})
                ends = self._end_minutes(origin, gk)
                for sid in services & by_service.keys():
                    for secs, sign in by_service[sid]:
                        t0 = base + secs
                        if t0 <= now + 60:
                            continue
                        done = t0 + ends[sign] * 60 if sign in ends else None
                        later.append({
                            "trip_id": None, "train": None, "running": False, "key": gk,
                            "origin": self._origin_label(route, origin), "origin_id": origin, "origin_time": t0,
                            "destination": sign, "dest_time": done, "dest_time_scheduled": done,
                            "next_stop": None, "live": False, "delayed": False, **shared,
                        })
        running.sort(key=lambda r: r["dest_time"])
        later.sort(key=lambda r: r["origin_time"])
        return {"system": "cta", "route": route, **self._line_info(route), "direction": way,
                "directions": [{"id": d["id"], "label": d["label"]} for d in dirs],
                "trains": running + later, "source": source, "error": error, "as_of": as_of,
                "server_time": now, "credit": CREDIT}

    async def trains(self) -> dict:
        """Every L train's position (for the map)."""
        body, error = None, "no key"
        if self.live.enabled:
            try:
                body = await self.live.positions()
            except TrainTrackerError as exc:
                error = self.live.error = str(exc)
        if body is None:
            return {"system": "cta", "source": "none", "trains": [], "error": error, "credit": CREDIT}
        out = []
        for rid, t in iter_positions(body):
            where = _position(t)
            if not where or not where["lat"] or not where["lon"]:
                continue
            out.append({
                **self._line_info(rid), "run": t.get("rn"), "destination": t.get("destNm"),
                "next_station": t.get("nextStaNm"), "next_station_id": t.get("nextStaId"),
                "next_arrival": parse_cta_time(t.get("arrT")), "due": t.get("isApp") == "1",
                "delayed": t.get("isDly") == "1", **where,
            })
        return {"system": "cta", "source": "live", "as_of": parse_cta_time(body.get("tmst")),
                "trains": out, "credit": CREDIT}

    async def follow(self, run: str) -> dict:
        """One train's remaining stops (for the double-tap sheet)."""
        run = run.strip()
        if not (run.isascii() and run.isdigit() and len(run) <= 4):
            raise KeyError(run)
        await self._check_running(run)
        try:
            body = await self.live.follow(run)
        except TrainTrackerError as exc:
            if exc.code is not None and 500 <= exc.code < 600:  # 5xx: no such train right now
                raise KeyError(run)
            raise
        etas = as_list(body.get("eta"))
        rid = route_id(etas[0].get("rt")) if etas else None
        gk = group_key(rid, etas[0].get("trDr"), etas[0].get("destNm")) if rid else None
        stops = [{"station_id": e.get("staId"), "name": e.get("staNm"), "time": parse_cta_time(e.get("arrT")),
                  "due": e.get("isApp") == "1", "delayed": e.get("isDly") == "1", "scheduled": e.get("isSch") == "1"}
                 for e in etas]
        now = time.time()
        passed = await self._passed_stops(run, gk, stops, now) if gk and stops else []
        delays_today = []
        if self.history.available and rid:
            delays_today = await asyncio.to_thread(self.history.run_delays, service_date(now), run)
        return {"system": "cta", "run": run, **(self._line_info(rid) if rid else {}), "key": gk,
                "destination": etas[0].get("destNm") if etas else None,
                "delayed": any(s["delayed"] for s in stops[:1]),
                "position": _position(body.get("position") or {}), "passed": passed, "stops": stops,
                "delays_today": [{"station_id": d["station"], "name": d["station_name"], "started": d["started"],
                                  "minutes": round((d["ended"] - d["started"]) / 60)} for d in delays_today],
                "as_of": parse_cta_time(body.get("tmst")), "credit": CREDIT}

    def planned(self, key: str, station: str, at: float, sign: str | None = None) -> dict:
        """A scheduled train that isn't running yet (or isn't tracked): its stops and
        times from the schedule's typical run times, given the group, one station it
        calls at and when. Train Tracker only knows trains that are running now."""
        sch = self._need_schedule()
        seqs = [q for q in sch.sequences.get(key, []) if station in q]
        if not seqs:
            raise KeyError(key)
        seq = max(seqs, key=len)
        origin = seq[0]
        offs = {origin: 0, **sch.reach.get((origin, key), {})}
        if station not in offs:
            raise KeyError(station)
        start = at - offs[station] * 60
        end = self._end_minutes(origin, key).get(sign) if sign else None
        stops = []
        for sid in seq:
            m = offs.get(sid)
            if m is None or sid not in sch.stations:
                continue
            if end is not None and m > end:
                break
            stops.append({"station_id": sid, "name": sch.stations[sid]["name"], "time": start + m * 60})
        rid = key.split(":", 1)[0]
        return {"system": "cta", **self._line_info(rid), "key": key, "planned": True,
                "destination": sign or (stops[-1]["name"] if stops else None), "stops": stops, "credit": CREDIT}

    async def _check_running(self, run: str) -> None:
        """Raise KeyError if the latest positions list trains and this run isn't
        one of them: CTA is then not asked about it at all. The positions are
        the ones the map and the recorder already fetch, so this costs nothing."""
        try:
            body = await self.live.positions()
        except TrainTrackerError:
            return  # can't check right now: let the follow request decide
        running = {str(t.get("rn") or "").lstrip("0") for _, t in iter_positions(body)}
        if running and run.lstrip("0") not in running:
            raise KeyError(run)

    async def _passed_stops(self, run: str, gk: str, stops: list[dict], now: float) -> list[dict]:
        """Stations this train already left, in order. Times are the ones tracked
        for this run today where the server saw it; otherwise estimated from
        the schedule's running times ("estimated")."""
        sch = self.schedule
        upcoming = [s["station_id"] for s in stops]
        seqs = [q for q in sch.sequences.get(gk, []) if upcoming[0] in q]
        if not seqs:
            return []
        seq = max(seqs, key=lambda q: sum(1 for st in upcoming if st in q))
        before = seq[:seq.index(upcoming[0])]
        tracked = {}
        if self.history.available:
            for r in await asyncio.to_thread(self.history.run_today, service_date(now), run, now - 3 * 3600):
                if r["gkey"] == gk:
                    tracked[str(r["station"])] = r["t"]
        first_time = stops[0]["time"]
        out = []
        for st in before:
            t, source = tracked.get(st), "tracked"
            if t is None:
                mins = sch.reach.get((st, gk), {}).get(upcoming[0])
                t, source = (first_time - mins * 60 if first_time and mins is not None else None), "estimated"
            if t is not None and t > now:
                t = now
            info = sch.stations.get(st, {})
            out.append({"station_id": st, "name": info.get("name", st), "time": t, "source": source})
        return out

    async def alerts(self) -> list[dict]:
        """CTA's current alerts for L lines and stations (no key needed)."""
        try:
            raw = await self.live.alerts()
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("CTA alerts failed: %s", exc.__class__.__name__)
            return []
        out = []
        for a in raw:
            services = as_list((a.get("ImpactedService") or {}).get("Service"))
            routes = [route_id(s.get("ServiceId")) for s in services if s.get("ServiceType") == "R"]
            stations = [s.get("ServiceId") for s in services if s.get("ServiceType") == "T"]
            routes = [r for r in routes if r]
            if not routes and not stations:
                continue  # bus-only alert
            url = a.get("AlertURL")
            out.append({
                "id": a.get("AlertId"), "headline": a.get("Headline"), "description": a.get("ShortDescription"),
                "impact": a.get("Impact"), "severity": _int(a.get("SeverityScore")),
                "major": a.get("MajorAlert") == "1", "routes": routes, "stations": stations,
                "start": parse_cta_time(a.get("EventStart")), "end": parse_cta_time(a.get("EventEnd")),
                "url": safe_url(url.get("#cdata-section") if isinstance(url, dict) else url),
            })
        out.sort(key=lambda a: -a["severity"])
        return out

    def status(self) -> dict:
        meta = self._meta if self._meta is not None else self.cache.meta()
        return {
            "enabled": self.enabled, "live": self.live.enabled,
            "schedule_loaded": self.schedule is not None,
            "schedule_version": self.schedule.version if self.schedule else None,
            "schedule_checked_at": meta.get("checked_at"), "schedule_error": self.static_error,
            "last_live": self.live.last_live, "live_error": self.live.error,
            "requests_today": self.live.requests_today, "daily_budget": DAILY_BUDGET,
            "history": self.history.available, "history_recorded_at": self.recorded_at,
            "credit": CREDIT,
        }
