"""Metra's API: boards, timetable, trains, alerts, history and settings.

Served twice: at /api/metra/... (the same layout as every other system), and
at /api/... where it has always been, so Home Assistant sensors and bookmarks
keep working.
"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict

from .commute import SettingsChange, clean_changes, commute_leg
from .config import Settings
from .history import train_number
from .tracker import AmbiguousStation, SameStation, Tracker, WrongDirection, normalize_direction
from .identity import current_user
from .user_settings import UserSettings
from .util import NO_STORE, csv_response, hhmm_in, json_response as _json

log = logging.getLogger("metra")

EXPORT_COLUMNS = ["service_date", "trip_id", "stop_id", "route_id", "headsign", "stop_sequence",
                  "scheduled", "predicted", "delay", "max_delay", "cancelled", "delay_reason"]
POSITION_COLUMNS = ["service_date", "trip_id", "train", "time", "lat", "lon", "vehicle"]


# ---- shapes of the answers Home Assistant reads -------------------------------------------
class History(BaseModel):
    model_config = ConfigDict(extra="allow")

    observations: int
    on_time_pct: float | None
    avg_delay_min: float | None
    worst_delay_min: float
    cancelled: int
    days: int


class Train(BaseModel):
    departure: str | None
    departure_scheduled: str | None
    minutes_until: int
    status: str
    delay_min: int | None
    live: bool
    source: str
    cancelled: bool
    direction: str | None
    line: str | None
    line_name: str | None
    train: str | None
    destination: str | None
    final_stop: str | None
    final_arrival: str | None
    final_arrival_scheduled: str | None
    tracking: bool
    delay_reason: str | None
    history: History | None
    # Only when a destination was asked for (/commute):
    arrival: str | None = None
    arrival_scheduled: str | None = None
    duration_min: int | None = None


class Place(BaseModel):
    id: str
    name: str


class NextTrains(BaseModel):
    """GET /next: the next trains at a station."""

    station: Place
    to: Place | None = None  # only when `to` was asked for
    direction: str
    trains: list[Train]
    next_departure: str | None
    next_minutes: int | None
    message: str
    realtime: bool
    generated_at: str | None


class Commute(BaseModel):
    """GET /commute: the next trains from one station to another."""

    model_config = ConfigDict(populate_by_name=True)

    from_: Place
    to: Place
    next_departure: str | None
    next_minutes: int | None
    next_status: str | None
    trips: list[Train]
    message: str
    realtime: bool
    generated_at: str | None


Commute.model_fields["from_"].alias = "from"
Commute.model_fields["from_"].serialization_alias = "from"
Commute.model_fields["from_"].validation_alias = "from"
Commute.model_rebuild(force=True)


# ---- home/work ---------------------------------------------------------------------------
class MetraCommute:
    """The commute profile: home, work, switch time and workdays.

    Values saved in the app win; anything not set there falls back to the
    environment (HOME_STATION, HOME_DESTINATION, WORK_STATION,
    COMMUTE_SWITCH_TIME, WORK_DAYS).
    """

    def __init__(self, tracker: Tracker, store: UserSettings, settings: Settings):
        self.tracker, self.store, self.settings = tracker, store, settings
        self._warned: set[tuple[str, str]] = set()

    def _env_station(self, name: str, value: str | None) -> str | None:
        """Env station values may be an id ("EVANSTON") or a name ("Evanston (Davis St.)")."""
        if not value:
            return None
        try:
            return self.tracker.find_station(value)
        except KeyError:
            if (name, value) not in self._warned:  # warn once, not on every request
                self._warned.add((name, value))
                log.warning("%s=%r doesn't match a station (or matches several); see /api/stations", name, value)
            return None

    def profile(self, now: float | None = None, cfg: dict | None = None) -> dict:
        """`cfg`: saved settings to use instead of the stored ones (to check a
        change before saving it). `leg` says which board to open now."""
        cfg = self.store.load() if cfg is None else cfg
        settings, tracker = self.settings, self.tracker
        loaded = tracker.static is not None
        # HOME_STATION etc. are the owner's; another account starts empty.
        env = loaded and current_user.get() is None
        out: dict = {}
        if cfg["home_station"]:
            out.update(home_station=cfg["home_station"], home_dest=cfg["home_dest"], source="app")
        elif env and settings.home_station:
            home_id = self._env_station("HOME_STATION", settings.home_station)
            out.update(home_station=home_id,
                       home_dest=self._env_station("HOME_DESTINATION", settings.home_destination) if home_id else None,
                       source="env" if home_id else None)
        else:
            out.update(home_station=None, home_dest=None, source=None)
        if cfg["work_station"]:
            out.update(work_station=cfg["work_station"], work_source="app")
        else:
            work_id = self._env_station("WORK_STATION", settings.work_station) if env else None
            out.update(work_station=work_id, work_source="env" if work_id else None)
        out["switch_time"] = cfg["switch_time"] or settings.commute_switch_time
        out["work_days"] = list(cfg["work_days"] if cfg["work_days"] is not None else settings.work_days)
        out["leg"] = commute_leg(out, now, tracker.static.tz) if loaded else None
        return out


def export_window(days: int, end: date | None, tz) -> tuple[float, float]:
    """(since, until) in epoch seconds: the `days` up to now, or up to the end of `end`."""
    if end is None:
        until = time.time() + 86400  # include what is scheduled for the rest of today
        return until - (days + 1) * 86400, until
    nxt = end + timedelta(days=1)
    until = datetime(nxt.year, nxt.month, nxt.day, tzinfo=tz).timestamp()
    return until - days * 86400, until


def export_headers(info: dict) -> dict:
    """Tell the client what it got: how many rows matched, how many were sent."""
    return {"X-Export-Total-Rows": str(info["total"]), "X-Export-Rows": str(info["rows"]),
            "X-Export-Limit": str(info["limit"]), "X-Export-Truncated": "true" if info["truncated"] else "false"}


def make_router(tracker: Tracker, commute: MetraCommute, settings: Settings) -> APIRouter:
    r = APIRouter(tags=["Metra"])

    def need_schedule():
        if tracker.static is None:
            raise HTTPException(503, "Schedule not loaded yet")

    def direction_or_400(value: str | None) -> str | None:
        try:
            return normalize_direction(value)
        except ValueError:
            raise HTTPException(400, "direction must be inbound/to or outbound/from (or omitted for both)")

    def need_history():
        if not tracker.history.available:
            raise HTTPException(404, "History is disabled (needs METRA_API_TOKEN and HISTORY_DAYS > 0)")

    @r.get("/stations")
    def stations(request: Request):
        """Every station with its lines. Only changes when the schedule does."""
        return tracker.stations_json().response(request) if tracker.static else _json([])

    @r.get("/departures")
    def departures(
        station: str = Query(..., min_length=1),
        limit: int = Query(5, ge=1, le=50),
        to: str | None = Query(None, description="Only trains that later stop at this station"),
        direction: str | None = Query(None, description="inbound/to or outbound/from downtown"),
        route: str | None = Query(None, description="Only trains on this line (route id, e.g. UP-N)"),
        skipped: bool = Query(False, description="Also list trains that now skip this station "
                                                 "(`skipped`: true), not counted in `limit`"),
    ):
        need_schedule()
        d = direction_or_400(direction)
        try:
            return _json(tracker.departures(station, limit, to=to or None, direction=d, route=route or None,
                                            include_skipped=skipped))
        except KeyError as exc:
            raise HTTPException(404, f"Unknown station {exc.args[0]!r}")

    @r.get("/destinations")
    def destinations(station: str = Query(..., min_length=1)):
        """Stations reachable on a direct train from `station`, nearest first (for the Going-to picker)."""
        need_schedule()
        try:
            return _json(tracker.destinations(station), headers={"Cache-Control": "public, max-age=3600"})
        except KeyError as exc:
            raise HTTPException(404, f"Unknown station {exc.args[0]!r}")

    @r.get("/line")
    def line(
        route: str = Query(..., min_length=1, description="Route id, e.g. UP-N"),
        direction: str | None = Query(None, description="inbound/to or outbound/from downtown; omit for both"),
    ):
        """Every train on a line still to run today, running ones first."""
        need_schedule()
        d = direction_or_400(direction)
        try:
            return _json(tracker.line_trains(route, d))
        except KeyError as exc:
            raise HTTPException(404, f"Unknown line {exc.args[0]!r}")

    @r.get("/schedule")
    def schedule(
        request: Request,
        route: str = Query(..., min_length=1),
        direction: str = Query(..., description="inbound (to Chicago) or outbound"),
        day: str = Query("weekday", description="weekday, saturday or sunday"),
    ):
        """A line's whole timetable for one direction and kind of day, like the printed one."""
        need_schedule()
        d = direction_or_400(direction)
        if d is None:
            raise HTTPException(400, "direction is required")
        try:
            return tracker.line_schedule_json(route, d, day).response(request)
        except KeyError as exc:
            raise HTTPException(404, f"Unknown line {exc.args[0]!r}")
        except ValueError:
            raise HTTPException(400, "day must be weekday, saturday or sunday")

    @r.get("/trip")
    def trip(trip_id: str = Query(..., min_length=1)):
        """One train's every stop with scheduled and expected times, and where it is if running."""
        need_schedule()
        try:
            return _json(tracker.trip_detail(trip_id))
        except KeyError:
            raise HTTPException(404, f"Unknown train {trip_id!r}")

    @r.get("/timetable")
    def timetable(
        station: str = Query(..., min_length=1),
        to: str | None = Query(None, description="Only trains that later stop at this station"),
    ):
        """Every train still to come today (until 3 AM) from a station, with live times where available."""
        need_schedule()
        try:
            return _json(tracker.timetable(station, to=to or None))
        except KeyError as exc:
            raise HTTPException(404, f"Unknown station {exc.args[0]!r}")

    @r.get("/trains")
    def trains(
        to: str | None = Query(None, description="Only trains that will still stop at this station"),
        frm: str | None = Query(None, alias="from", description="With `to`: only trains running from this station toward `to`"),
    ):
        try:
            return _json(tracker.trains(to=to or None, frm=frm or None))
        except KeyError as exc:
            raise HTTPException(404, f"Unknown station {exc.args[0]!r}")

    @r.get("/alerts")
    def alerts():
        return _json(tracker.alerts())

    @r.get("/lines")
    def lines(request: Request):
        """The lines as GeoJSON. Only changes when the schedule does."""
        if tracker.static is None:
            return _json({"type": "FeatureCollection", "features": []})
        return tracker.lines_json().response(request)

    # ---- plain JSON for Home Assistant / scripts ---------------------------------------
    def ambiguous(exc: AmbiguousStation):
        opts = ", ".join(f"{o['id']} ({'/'.join(o['lines'])})" for o in exc.options)
        return _json({
            "detail": f"{exc.query!r} matches more than one station; use an id: {opts}",
            "options": exc.options,
        }, 400)

    @r.get("/next", response_model=NextTrains, response_model_exclude_unset=True)
    def next_trains(
        response: Response,
        station: str = Query(..., min_length=1, description="Station id (e.g. PETERSON) or name (e.g. peterson)"),
        to: str | None = Query(None, description="Only trains that go on to stop here: station id or name (e.g. otc)"),
        direction: str | None = Query(
            None, description="inbound/to (toward downtown), outbound/from (away from downtown); omit for both"
        ),
        limit: int = Query(5, ge=1, le=20, description="How many trains"),
    ):
        """The next `limit` trains at a station: only those going on to `to`, or only
        toward or away from downtown. Times are Metra's live predictions where it has
        them; each train's `live` and `source` say which."""
        need_schedule()
        d = direction_or_400(direction)
        response.headers.update(NO_STORE)
        try:
            return tracker.next_trains(station, d, limit, to=to or None)
        except AmbiguousStation as exc:
            return ambiguous(exc)
        except KeyError as exc:
            raise HTTPException(404, f"Unknown station {exc.args[0]!r}. See /api/stations for ids.")
        except SameStation:
            raise HTTPException(400, "station and to are the same station")
        except WrongDirection as exc:
            way = "toward" if exc.trip_direction == "inbound" else "away from"
            raise HTTPException(400, f"{to!r} is {way} downtown from {station!r}; leave out direction, or use "
                                     f"direction={exc.trip_direction}")

    @r.get("/commute", response_model=Commute, response_model_exclude_unset=True, response_model_by_alias=True)
    def commute_trains(
        response: Response,
        from_: str | None = Query(None, alias="from", min_length=1, description="Origin station id or name"),
        to: str | None = Query(None, min_length=1, description="Destination station id or name"),
        limit: int = Query(3, ge=1, le=20),
    ):
        """Next trains from one station to another. Designed for Home Assistant's REST sensor.

        Without `from` and `to`: your commute leg of the moment (home -> work
        before the switch time on workdays, work -> home after), as /now picks
        it, so nothing is hard-coded in Home Assistant. 404 when there's no
        commute trip right now (no work station set, or not a workday)."""
        need_schedule()
        response.headers.update(NO_STORE)
        if from_ is None and to is None:
            leg = commute.profile()["leg"] or {}
            if not leg.get("from") or not leg.get("to"):
                raise HTTPException(404, "No commute trip right now: set home and work (and workdays) in the app, "
                                         "or pass from and to")
            from_, to = leg["from"], leg["to"]
        elif from_ is None or to is None:
            raise HTTPException(422, "Give both from and to, or neither (your commute)")
        try:
            from_id, to_id = tracker.find_station(from_, partial=True), tracker.find_destination(to, partial=True)
            if from_id == to_id:
                raise HTTPException(400, "from and to are the same station")
            return tracker.commute(from_id, to_id, limit)
        except AmbiguousStation as exc:
            return ambiguous(exc)
        except KeyError as exc:
            raise HTTPException(404, f"Unknown station {exc.args[0]!r}. See /api/stations for ids.")

    # ---- settings and the boards built on them -----------------------------------------
    @r.get("/settings")
    def get_settings():
        """Your settings (your account's, shared by your devices), e.g. the home station.

        `source` says where the home station came from: "app" (saved with
        "Set as home"), "env" (HOME_STATION), or null (none).
        """
        return _json(commute.profile())

    @r.put("/settings")
    def put_settings(body: SettingsChange):
        s = tracker.static
        if s is None:
            # Can't validate station ids until the schedule is loaded.
            raise HTTPException(503, "Schedule not loaded yet")
        changes = clean_changes(body, lambda sid: sid in s.stops)

        def check(saved: dict) -> None:
            # Home and work (from the app or the environment) can't be the same
            # station. Checked on what would be saved, before anything is written.
            p = commute.profile(cfg=saved)
            if p["home_station"] and p["home_station"] == p["work_station"]:
                name = tracker.station_label(p["home_station"])
                raise HTTPException(400, f"Home and work can't both be {name}. Pick a different station for one of them.")

        try:
            commute.store.update(changes, check)
        except OSError as exc:
            log.warning("Could not save settings: %s", exc)
            raise HTTPException(500, f"Could not save settings ({exc.__class__.__name__}). Check that /config is writable.")
        return _json(commute.profile())

    def board(from_id: str, to_id: str | None, limit: int, extra: dict | None = None):
        try:
            data = tracker.departures(from_id, limit, to=to_id or None)
        except KeyError as exc:
            raise HTTPException(404, f"Unknown station {exc.args[0]!r}")
        return _json({**data, **(extra or {})})

    @r.get("/home")
    def home(limit: int = Query(5, ge=1, le=50)):
        """Departure board for the home station (to its home destination, if set)."""
        need_schedule()
        p = commute.profile()
        if not p["home_station"]:
            raise HTTPException(404, "No home station set (use 'Set as home' in the app, or HOME_STATION)")
        return board(p["home_station"], p["home_dest"], limit)

    @r.get("/work")
    def work(limit: int = Query(5, ge=1, le=50)):
        """Departure board for the trip home from work (work station -> home station)."""
        need_schedule()
        p = commute.profile()
        if not p["work_station"]:
            raise HTTPException(404, "No work station set (use 'Set as work' in the app, or WORK_STATION)")
        return board(p["work_station"], p["home_station"], limit)

    @r.get("/now")
    def now_board(limit: int = Query(5, ge=1, le=50)):
        """The board for right now: home -> work before the switch time on workdays,
        work -> home after it, otherwise the home board. `leg` says which."""
        need_schedule()
        leg = commute.profile()["leg"]
        if not leg:
            raise HTTPException(404, "No home station set (use 'Set as home' in the app, or HOME_STATION)")
        return board(leg["from"], leg["to"], limit, {"leg": leg["leg"]})

    # ---- history -----------------------------------------------------------------------
    @r.get("/history/station")
    def history_station(station: str = Query(..., min_length=1), days: int = Query(30, ge=1, le=3650)):
        """On-time performance at a station, per scheduled departure."""
        need_history()
        need_schedule()
        days = min(days, tracker.history.retention_days)  # nothing older is kept
        try:
            stop_ids = tracker.station_stops(station)
        except KeyError:
            raise HTTPException(404, f"Unknown station {station!r}")
        tz = tracker.static.tz
        return _json({
            "station": station,
            "days": days,
            "departures": tracker.history.station_reliability(
                stop_ids, days, hhmm_in(tz)
            ),
        })

    @r.get("/history/alerts")
    def history_alerts(days: int = Query(30, ge=1, le=3650)):
        need_history()
        days = min(days, tracker.history.retention_days)
        return _json(tracker.history.alerts(days))

    def _line(route_id: str) -> dict:
        rt = (tracker.static.routes.get(route_id) if tracker.static else None) or {}
        return {"route_id": route_id, "route_short": rt.get("short_name") or route_id,
                "route_name": rt.get("long_name") or route_id,
                "color": rt.get("color") or "#888888", "text_color": rt.get("text_color") or "#ffffff"}

    def _totals(by_day: list[dict]) -> dict:
        trains = sum(d["trains"] for d in by_day)
        cancelled = sum(d["cancelled"] for d in by_day)
        on_time = sum(d["on_time"] for d in by_day)
        ran = trains - cancelled
        return {"trains": trains, "on_time": on_time, "cancelled": cancelled, "late": ran - on_time,
                "on_time_pct": round(100 * on_time / ran, 1) if ran else None}

    @r.get("/history/days")
    def history_days(
        days: int = Query(90, ge=7, le=3650, description="How many days back, counting today"),
        routes: str | None = Query(None, max_length=200, description="Lines to include, comma-separated route ids; default all"),
    ):
        """On-time performance day by day (for charts), with the worst days.

        A train counts as on time if it reached the last stop Metra reported
        under 6 minutes late; cancelled trains are counted apart. From the
        daily summaries, so this covers the whole retention period. Today is
        so far."""
        need_history()
        days = min(days, tracker.history.retention_days)
        known = tracker.static.routes if tracker.static else {}
        wanted = [x for x in (routes or "").split(",") if x in known][:20]
        by_day = tracker.history.days(days, wanted or None)
        # Worst: lowest share on time, then most cancelled; only days with enough trains to say.
        full = [d for d in by_day if d["trains"] >= 5]
        worst = sorted(full, key=lambda d: (d["on_time_pct"] if d["on_time_pct"] is not None else -1,
                                            -d["cancelled"]))[:5]
        return _json({"days": days, "routes": [_line(x) for x in wanted], "by_day": by_day,
                      "worst": [d for d in worst if (d["on_time_pct"] or 0) < 100 or d["cancelled"]],
                      "total": _totals(by_day), "generated_at": time.time()})

    @r.get("/history/train")
    def history_train(
        route: str = Query(..., min_length=1, max_length=40),
        train: str = Query(..., min_length=1, max_length=12, pattern=r"^[0-9A-Za-z]+$"),
        days: int = Query(90, ge=7, le=3650),
    ):
        """One train (line + train number) day by day: how late it reached its
        last stop, the most it was late, and whether it was cancelled."""
        need_history()
        days = min(days, tracker.history.retention_days)
        runs = tracker.history.train(route, train, days)
        ran = [x for x in runs if not x["cancelled"]]
        late = [max(x["end_delay"] or 0, 0) for x in ran]
        summary = {**_totals([{"trains": len(runs), "cancelled": len(runs) - len(ran),
                               "on_time": sum(1 for x in ran if x["on_time"])}]),
                   "avg_delay_min": round(sum(late) / len(late) / 60, 1) if late else None,
                   "worst_delay_min": round(max(late, default=0) / 60, 1)}
        return _json({"days": days, "train": train, **_line(route),
                      "headsign": runs[-1]["headsign"] if runs else None,
                      "runs": runs, "summary": summary, "generated_at": time.time()})

    @r.get("/history/export.csv")
    def history_export(
        days: int = Query(30, ge=1, le=3650, description="How many days, counting back from `end`"),
        end: date | None = Query(None, description="Last day to include (YYYY-MM-DD); default today"),
    ):
        """Raw observations as CSV, oldest first.

        One download holds at most EXPORT_MAX_ROWS rows (250,000 unless
        changed). If more match, you get the newest ones and the header
        X-Export-Truncated: true; ask again with an earlier `end` for the rest.
        """
        need_history()
        tz = tracker.static.tz if tracker.static else None
        since, until = export_window(days, end, tz)
        info, rows = tracker.history.export_observations(since, until, settings.export_max_rows)

        def readable():
            for row in rows:
                for k in ("scheduled", "predicted"):
                    if row[k] is not None:
                        row[k] = datetime.fromtimestamp(row[k], tz).isoformat(timespec="seconds")
                yield row

        return csv_response(f"metra-history-{days}d.csv", EXPORT_COLUMNS, readable(), export_headers(info))

    @r.get("/history/positions.csv")
    def history_positions(
        days: int = Query(1, ge=1, le=3650, description="How many days, counting back from `end`"),
        end: date | None = Query(None, description="Last day to include (YYYY-MM-DD); default today"),
    ):
        """Recorded train positions (Metra's GPS) as CSV, oldest first: about
        one per train every HISTORY_POSITION_SECONDS while it moves. Kept for
        HISTORY_DETAIL_DAYS. Capped like /history/export.csv."""
        need_history()
        tz = tracker.static.tz if tracker.static else None
        since, until = export_window(days, end, tz)
        info, rows = tracker.history.export_positions(since, until, settings.export_max_rows)

        def readable():
            for row in rows:
                row["time"] = datetime.fromtimestamp(row["ts"], tz).isoformat(timespec="seconds")
                row["train"] = train_number(row["trip_id"])
                row["lat"], row["lon"] = round(row["lat"], 5), round(row["lon"], 5)
                yield row

        return csv_response(f"metra-positions-{days}d.csv", POSITION_COLUMNS, readable(), export_headers(info))

    return r
