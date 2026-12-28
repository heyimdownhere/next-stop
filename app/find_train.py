"""Find my train: which Metra train is the phone on, from its location.

Every running train is compared with one reading from the phone:

  - Distance to where Metra last reported the train, allowing for how far it could
    have gone since (a fix is usually 10-20 s old) and the phone's own accuracy.
  - Direction: when the phone is moving, a train seen moving the other way is ruled
    out (that's the train passing yours).
  - Trains with no live position are placed by the timetable, with a much wider
    allowance, and never count as a sure match.

The answer is "high" when one train clearly fits, "low" when several could (often
trains side by side in a downtown terminal), and "none" when no running train is
near. The location isn't stored or logged.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException, Query

from .util import haversine_m as distance_m, json_response as _json

if TYPE_CHECKING:
    from .tracker import Tracker

MAX_SPEED = 35.0         # m/s (~78 mph): the most a Metra train covers per second
GPS_SLACK = 150.0        # m: GPS error on the train's side, and snapping to the track
MAX_AGE = 180.0          # s: older fixes don't widen the allowance further
SCHEDULE_SLACK = 2000.0  # m: a train placed by the timetable can be minutes off
MOVING = 4.0             # m/s (~9 mph): above this the phone is on something moving
WRONG_WAY = 100.0        # degrees: a train heading further off than this is going the other way
CLEAR_LEAD = 0.5         # how much better the best score must be for a sure match


def angle_between(a: float, b: float) -> float:
    d = abs(a - b) % 360
    return 360 - d if d > 180 else d


def locate(tracker: Tracker, lat: float, lon: float, accuracy: float = 50.0,
           heading: float | None = None, speed: float | None = None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    accuracy = max(accuracy, 15.0)
    snapshot = tracker._all_trains(now)
    trains = list(snapshot["trains"])
    if snapshot["source"] == "realtime":
        # Trains Metra isn't reporting a position for: place them by the timetable.
        seen = {t["trip_id"] for t in trains}
        trains += [t for t in tracker._estimated_trains(now) if t["trip_id"] not in seen]
    moving = speed is not None and speed >= MOVING and heading is not None

    candidates, nearest, wrong_way = [], None, 0
    for t in trains:
        if t.get("lat") is None or not t.get("trip_id"):
            continue
        d = distance_m(lat, lon, t["lat"], t["lon"])
        nearest = d if nearest is None else min(nearest, d)
        live = bool(t.get("live"))
        age = max(0.0, now - t["timestamp"]) if live and t.get("timestamp") else None
        slack = GPS_SLACK + MAX_SPEED * min(MAX_AGE if age is None else age, MAX_AGE) if live else SCHEDULE_SLACK
        allowance = slack + accuracy
        if d > allowance:
            continue
        turn = None
        if moving and t.get("course") is not None and not t.get("stopped"):
            turn = angle_between(heading, t["course"])  # type: ignore[arg-type]
            if turn > WRONG_WAY:
                wrong_way += 1
                continue
        score = d / allowance + (turn or 0.0) / 180 + (0.0 if live else 0.6)
        candidates.append((score, d, age, t))

    candidates.sort(key=lambda c: c[0])
    if not candidates:
        confidence = "none"
        if nearest is None:
            message = "Not on a train. No Metra trains are running right now."
        else:
            message = f"Not on a train. The nearest running Metra train is {_far(nearest)} away."
            if wrong_way:
                message += " A train heading the other way passed close by."
    elif candidates[0][3].get("live") and (len(candidates) == 1 or candidates[1][0] - candidates[0][0] >= CLEAR_LEAD):
        confidence, message = "high", "Found your train."
    else:
        confidence = "low"
        message = ("More than one train could be yours. Pick yours." if moving else
                   "More than one train could be yours. It's clearer once the train is moving, or pick yours.")

    return {
        "confidence": confidence,
        "message": message,
        "moving": moving,
        "source": snapshot["source"],
        "candidates": [_view(t, d, age) for _, d, age, t in candidates[:4]],
        "generated_at": now,
    }


def _far(m: float) -> str:
    return f"{round(m)} m" if m < 1000 else f"{m / 1609.34:.1f} miles"


def _view(t: dict, d: float, age: float | None) -> dict:
    return {
        **{k: t.get(k) for k in ("trip_id", "train", "route_short", "color", "text_color", "destination", "next_stop")},
        "stopped": bool(t.get("stopped")),
        "distance_m": round(d), "live": bool(t.get("live")),
        "position_age_s": round(age) if age is not None else None,
    }


def make_router(tracker: Tracker) -> APIRouter:
    r = APIRouter(tags=["Metra"])

    @r.get("/locate")
    def locate_train(
        lat: float = Query(..., ge=-90, le=90),
        lon: float = Query(..., ge=-180, le=180),
        accuracy: float = Query(50, ge=0, le=5000, description="The phone's accuracy, in metres"),
        heading: float | None = Query(None, ge=0, le=360, description="Direction the phone is moving, degrees from north"),
        speed: float | None = Query(None, ge=0, le=120, description="Phone speed, metres a second"),
    ):
        """Which running Metra train is at this location: up to 4 candidates, best
        first, and `confidence` high (one clear match), low (pick one) or none.
        The location isn't stored, and is blanked out of the server's log."""
        if tracker.static is None:
            raise HTTPException(503, "Schedule not loaded yet")
        return _json(locate(tracker, lat, lon, accuracy, heading, speed))

    return r
