"""Find my train: matching a phone's location to a running train."""

from __future__ import annotations

import logging

from app.find_train import distance_m, locate
from app.util import RedactSecrets
from tests.test_tracker import _app_with_fixture, tracker  # noqa: F401  (fixture)

NOW = 1_800_000_000.0
# Out on the BNSF near Lisle, and two tracks at Union Station.
LISLE = (41.7959, -88.0752)
UNION = (41.8786, -87.6400)


def train(trip, lat, lon, course=90.0, age=15, live=True, stopped=False, **kw):
    return {"trip_id": trip, "train": trip.split("_")[-1], "route_short": "BNSF", "color": "#2E8B57",
            "text_color": "#FFFFFF", "destination": "Aurora", "next_stop": "Naperville",
            "lat": lat, "lon": lon, "bearing": kw.pop("bearing", course), "course": course, "timestamp": NOW - age if live else None,
            "live": live, "stopped": stopped, **kw}


class FakeTracker:
    def __init__(self, live=(), estimated=(), source="realtime"):
        self.live, self.estimated, self.source = list(live), list(estimated), source

    def _all_trains(self, now):
        return {"source": self.source, "trains": self.live if self.source == "realtime" else self.estimated}

    def _estimated_trains(self, now):
        return self.estimated


def east_of(point, metres):
    return point[0], point[1] + metres / (111320 * 0.746)


def test_one_train_close_by_is_a_sure_match():
    t = FakeTracker([train("BNSF_1234", *east_of(LISLE, 300)), train("BNSF_1250", *east_of(LISLE, 9000))])
    r = locate(t, *LISLE, accuracy=20, now=NOW)
    assert r["confidence"] == "high"
    assert [c["trip_id"] for c in r["candidates"]] == ["BNSF_1234"]
    assert 280 < r["candidates"][0]["distance_m"] < 320 and r["candidates"][0]["position_age_s"] == 15


def test_allowance_grows_with_the_age_of_the_trains_fix():
    far = east_of(LISLE, 1500)
    assert locate(FakeTracker([train("A", *far, age=10)]), *LISLE, now=NOW)["confidence"] == "none"
    assert locate(FakeTracker([train("A", *far, age=60)]), *LISLE, now=NOW)["confidence"] == "high"


def test_trains_side_by_side_in_a_terminal_ask_the_rider_to_pick():
    t = FakeTracker([train("BNSF_1201", *UNION, stopped=True), train("BNSF_1203", *east_of(UNION, 60), stopped=True)])
    r = locate(t, *east_of(UNION, 30), accuracy=40, now=NOW)
    assert r["confidence"] == "low" and len(r["candidates"]) == 2
    assert "moving" in r["message"]


def test_a_train_going_the_other_way_is_ruled_out_when_moving():
    mine = train("BNSF_1234", *east_of(LISLE, 200), course=270)
    passing = train("BNSF_1235", *east_of(LISLE, 50), course=90)
    t = FakeTracker([mine, passing])
    still = locate(t, *LISLE, accuracy=20, now=NOW)
    assert still["confidence"] == "low"                       # standing still: can't tell
    moving = locate(t, *LISLE, accuracy=20, heading=265, speed=25, now=NOW)
    assert moving["confidence"] == "high" and moving["candidates"][0]["trip_id"] == "BNSF_1234"


def test_direction_comes_from_how_the_train_moved_not_which_way_it_faces():
    # Push-pull: leaving a terminal, the cab (Metra's "bearing") faces back the way it came.
    mine = train("UP-N_821", *east_of(UNION, 300), course=None, bearing=180)
    r = locate(FakeTracker([mine]), *UNION, accuracy=20, heading=0, speed=10, now=NOW)
    assert r["confidence"] == "high"                         # not ruled out: not seen moving yet
    moved_away = train("UP-N_821", *east_of(UNION, 300), course=180, bearing=180)
    assert locate(FakeTracker([moved_away]), *UNION, heading=0, speed=10, now=NOW)["confidence"] == "none"


def test_nothing_near():
    r = locate(FakeTracker([train("A", *east_of(LISLE, 30000))]), *LISLE, now=NOW)
    assert r["confidence"] == "none" and r["candidates"] == []
    assert r["message"].startswith("Not on a train.") and "18.6 miles away" in r["message"]
    assert locate(FakeTracker([]), *LISLE, now=NOW)["message"] == "Not on a train. No Metra trains are running right now."


def test_timetable_positions_count_but_are_never_sure():
    est = train("BNSF_1234", *east_of(LISLE, 800), live=False)
    r = locate(FakeTracker([], [est], source="schedule"), *LISLE, now=NOW)
    assert r["confidence"] == "low" and r["candidates"][0]["live"] is False
    # With live data, trains Metra has no position for are filled in from the timetable.
    r = locate(FakeTracker([train("BNSF_9", *east_of(LISLE, 40000))], [est]), *LISLE, now=NOW)
    assert [c["trip_id"] for c in r["candidates"]] == ["BNSF_1234"]
    # ...but not a second time for a train that has a live position.
    r = locate(FakeTracker([train("BNSF_1234", *east_of(LISLE, 100))], [est]), *LISLE, now=NOW)
    assert r["confidence"] == "high" and len(r["candidates"]) == 1


def test_distance():
    assert 290 < distance_m(*LISLE, *east_of(LISLE, 300)) < 310


def test_api_and_location_kept_out_of_the_log(tracker, tmp_path, monkeypatch):  # noqa: F811
    main, c = _app_with_fixture(tracker, tmp_path, monkeypatch)
    r = c.get("/api/locate?lat=41.90&lon=-88.05&accuracy=30")
    assert r.status_code == 200 and r.json()["confidence"] in ("high", "low", "none")
    assert c.get("/api/metra/locate?lat=41.9&lon=-88.05").status_code == 200
    assert c.get("/api/locate?lat=95&lon=0").status_code == 422
    assert c.get("/api/locate?lat=41.9").status_code == 422
    rec = logging.LogRecord("uvicorn.access", 20, "", 0, '%s - "%s %s HTTP/%s" %d',
                            ("1.2.3.4", "GET", "/api/locate?lat=41.90&lon=-88.05&accuracy=30&heading=90&speed=20",
                             "1.1", 200), None)
    RedactSecrets().filter(rec)
    assert rec.args[2] == "/api/locate?lat=***&lon=***&accuracy=***&heading=***&speed=***"


def test_tracker_works_out_which_way_each_train_moves(tracker):  # noqa: F811
    from app.realtime import VehicleInfo

    def fix(lat, lon, ts, bearing=180.0):
        return VehicleInfo(key="v1", trip=None, label=None, lat=lat, lon=lon, bearing=bearing, speed=None,
                           stop_id=None, status=None, timestamp=ts)

    tracker._update_courses([fix(41.8850, -87.6410, 1000)])
    assert "v1" not in tracker._courses                            # one fix: no direction yet
    tracker._update_courses([fix(41.8851, -87.6410, 1030)])         # ~11 m: too little to count
    assert "v1" not in tracker._courses
    tracker._update_courses([fix(41.8880, -87.6410, 1060)])         # ~330 m north, cab facing south
    assert round(tracker._courses["v1"]) in (0, 360)
    tracker._update_courses([fix(41.8880, -87.6410, 1400)])         # sat still for minutes: forget it
    assert "v1" not in tracker._courses
    tracker._update_courses([])                                     # gone from the feed
    assert "v1" not in tracker._move_anchor
