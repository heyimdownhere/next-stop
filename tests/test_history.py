"""History upkeep: one summary row per train and day, per-stop detail only for
the last HISTORY_DETAIL_DAYS, and the history page's day-by-day numbers."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from app.history import History, summarize_trains, train_number
from tests.test_tracker import TZ, _app_with_fixture, tracker  # noqa: F401  (fixture)

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=TZ).timestamp()  # a Thursday, noon
TODAY = date(2026, 12, 10)


def _stops(day: date, trip: str, delays: list[int | None], cancelled: bool = False, route: str = "BNSF",
           hour: int = 7) -> list[tuple]:
    """A train's stop rows: (service_date, trip, stop, route, headsign, seq, scheduled, predicted, delay, cancelled, reason)."""
    start = datetime(day.year, day.month, day.day, hour, 0, tzinfo=TZ).timestamp()
    return [(day.isoformat(), trip, f"S{i}", route, "Chicago Union Station", i + 1, int(start + 600 * i),
             int(start + 600 * i + (d or 0)), d, cancelled, None) for i, d in enumerate(delays)]


def _history(tmp_path, retention=365, detail=31) -> History:
    h = History(tmp_path / "h.db", retention, detail_days=detail, tz=TZ)
    h.open()
    return h


def test_train_numbers_come_from_metras_trip_ids():
    assert train_number("BNSF_BN1200_V1_A") == "1200" and train_number("UP-N_UN314_V2_B") == "314"
    assert train_number("t-0800") is None


def test_a_day_sums_up_to_one_row_per_train():
    rows = [dict(zip(("service_date", "trip_id", "stop_id", "route_id", "headsign", "stop_sequence", "scheduled",
                      "predicted", "delay", "cancelled", "delay_reason"), r))
            for r in _stops(TODAY, "BNSF_BN1200_V1_A", [0, 120, 480, 300])
            + _stops(TODAY, "BNSF_BN1202_V1_A", [60, 60], cancelled=True)]
    for r in rows:
        r["max_delay"] = r["delay"]
    by_trip = {t[1]: t for t in summarize_trains(TODAY.isoformat(), rows)}
    late = by_trip["BNSF_BN1200_V1_A"]
    # (date, trip, route, train, headsign, first_scheduled, stops, late_stops, max_delay, end_delay, cancelled)
    assert late[2:5] == ("BNSF", "1200", "Chicago Union Station")
    assert late[6:] == (4, 1, 480, 300, 0)      # 8 min late on the way, 5 min at the end: on time
    assert by_trip["BNSF_BN1202_V1_A"][6:] == (2, 0, None, None, 1)


def test_old_detail_goes_but_the_daily_summaries_stay(tmp_path):
    h = _history(tmp_path, retention=365, detail=31)
    old, recent = TODAY - timedelta(days=60), TODAY - timedelta(days=3)
    h.record_observations(_stops(old, "BNSF_BN1200_V1_A", [0, 600, 900])
                          + _stops(recent, "BNSF_BN1200_V1_A", [0, 60, 120])
                          + _stops(TODAY - timedelta(days=400), "BNSF_BN1200_V1_A", [0]))
    h.prune(now=NOW)
    left = {r["service_date"] for r in h.export_observations(0, 2**40, 10**6)[1]}
    assert left == {recent.isoformat()}          # 60 days old: detail gone; 400: gone altogether
    runs = h.train("BNSF", "1200", 365, now=NOW)
    assert [(r["service_date"], r["end_delay"], r["on_time"]) for r in runs] == [
        (old.isoformat(), 900, False), (recent.isoformat(), 120, True)]
    # Summing up again changes nothing, and finished days aren't read again.
    assert h.summarize(now=NOW) == 2              # only yesterday and today are looked at again
    assert len(h.train("BNSF", "1200", 365, now=NOW)) == 2


def test_a_big_prune_goes_in_slices_and_gives_the_space_back(tmp_path):
    """The first prune after the update drops months of detail: it's deleted a
    slice at a time (recording never waits for all of it), and the freed pages
    are handed back to the disk."""
    h = _history(tmp_path, retention=365, detail=31)
    h.DELETE_BATCH, h.VACUUM_BATCH, h.BATCH_PAUSE = 7, 5, 0
    h.record_observations([r for k in range(40, 50) for r in _stops(TODAY - timedelta(days=k), "BNSF_BN1200_V1_A",
                                                                       [0, 60, 120, 180, 240, 300])])
    h.record_observations(_stops(TODAY, "BNSF_BN1200_V1_A", [0, 60]))
    h.maintain()                                  # auto-vacuum on, as on a database a few weeks old
    holds = []
    lock = h._lock

    class CountingLock:
        def __enter__(self):
            lock.acquire()
            holds.append(1)

        def __exit__(self, *exc):
            lock.release()

    h._lock = CountingLock()  # type: ignore[assignment]
    before = h._db.execute("PRAGMA page_count").fetchone()[0]
    assert h.prune(now=NOW) == 60
    assert len(holds) > 60 // 7                   # one write-lock hold per slice, not one for everything
    assert h._db.execute("PRAGMA freelist_count").fetchone()[0] == 0
    assert h._db.execute("PRAGMA page_count").fetchone()[0] <= before
    assert {r["service_date"] for r in h.export_observations(0, 2**40, 10**6)[1]} == {TODAY.isoformat()}
    assert len(h.train("BNSF", "1200", 365, now=NOW)) == 11


def test_today_is_summed_up_again_as_it_goes(tmp_path):
    h = _history(tmp_path)
    h.record_observations(_stops(TODAY, "BNSF_BN1200_V1_A", [0, 60]))
    h.summarize(now=NOW)
    assert h.train("BNSF", "1200", 30, now=NOW)[0]["end_delay"] == 60
    h.record_observations(_stops(TODAY, "BNSF_BN1200_V1_A", [0, 60, 600]))  # the train got further, and later
    h.summarize(now=NOW)
    assert h.train("BNSF", "1200", 30, now=NOW)[0]["end_delay"] == 600


def test_days_and_worst_days(tmp_path):
    h = _history(tmp_path)
    for back in range(1, 8):
        day = TODAY - timedelta(days=back)
        for n in range(6):
            late = back == 2 and n < 4                # 2 days ago: 4 of 6 trains late
            h.record_observations(_stops(day, f"BNSF_BN{1200 + n}_V1_A", [0, 900 if late else 60], hour=6 + n))
        h.record_observations(_stops(day, "UP-N_UN314_V1_A", [0, 60], route="UP-N"))
    h.summarize(now=NOW)
    days = h.days(30, ["BNSF"], now=NOW)
    assert len(days) == 7 and all(d["trains"] == 6 for d in days)
    bad = next(d for d in days if d["service_date"] == (TODAY - timedelta(days=2)).isoformat())
    assert bad["on_time_pct"] == 33.3 and bad["late"] == 4 and bad["avg_delay_min"] == 10.3
    assert sum(d["trains"] for d in h.days(30, None, now=NOW)) == 7 * 7


def test_day_numbers_from_sql_match_counting_them_one_by_one(tmp_path):
    """days() sums up in SQLite; it must give what counting each train in Python gives,
    with cancelled trains, early trains and missing delays mixed in."""
    import random
    rng = random.Random(7)
    h = _history(tmp_path)
    rows = []
    for back in range(10):
        d = (TODAY - timedelta(days=back)).isoformat()
        for n in range(rng.randint(0, 30)):
            end = rng.choice([None, -120, 0, 200, 359, 360, 361, 900, 3000])
            worst = rng.choice([None, -60, 0, 400, 1200]) if end is not None else None
            rows.append((d, f"BNSF_BN{1000 + n}_V1_A", "BNSF", str(1000 + n), "Aurora", 0, 5, 0, worst, end,
                         1 if rng.random() < 0.15 else 0))
    h._write_many("INSERT INTO train_days VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)

    def by_hand(day_rows):
        ran = [r for r in day_rows if not r[10]]
        late = [max(r[9] or 0, 0) for r in ran]
        on_time = sum(1 for x in late if x < 360)
        return {"trains": len(day_rows), "on_time": on_time,
                "on_time_pct": round(100 * on_time / len(ran), 1) if ran else None,
                "late": len(ran) - on_time, "cancelled": len(day_rows) - len(ran),
                "avg_delay_min": round(sum(late) / len(late) / 60, 1) if late else None,
                "worst_delay_min": round(max((max(r[8] or 0, 0) for r in ran), default=0) / 60, 1)}

    got = h.days(30, ["BNSF"], now=NOW)
    want = sorted({r[0] for r in rows})
    assert [d["service_date"] for d in got] == want
    for d in got:
        assert {k: v for k, v in d.items() if k not in ("service_date", "day_type")} == \
            by_hand([r for r in rows if r[0] == d["service_date"]])


def test_history_page_api(tracker, tmp_path, monkeypatch):  # noqa: F811
    main, c = _app_with_fixture(tracker, tmp_path, monkeypatch)
    assert c.get("/api/history/days").status_code == 404          # no history without a Metra key
    h = History(tmp_path / "h.db", 365, detail_days=90)
    h.open()
    main.tracker.history = h
    today = datetime.now(TZ).date()
    for back in range(0, 10):
        day = today - timedelta(days=back)
        for n in range(5):
            h.record_observations(_stops(day, f"L1_LA{100 + n}_V1_A", [0, 900 if back == 3 else 0], route="L1"))
    h.summarize()
    d = c.get("/api/history/days", params={"days": 30, "routes": "L1,nope"}).json()
    assert [x["route_id"] for x in d["routes"]] == ["L1"] and len(d["by_day"]) == 10
    assert d["worst"][0]["service_date"] == (today - timedelta(days=3)).isoformat() and d["worst"][0]["on_time_pct"] == 0
    assert d["total"]["trains"] == 50 and d["total"]["on_time"] == 45
    t = c.get("/api/history/train", params={"route": "L1", "train": "101", "days": 30}).json()
    assert len(t["runs"]) == 10 and t["summary"]["on_time_pct"] == 90.0 and t["route_short"]
    assert c.get("/api/history/train", params={"route": "L1", "train": "1'1"}).status_code == 422


def test_the_history_page_is_part_of_the_app(tmp_path):
    from fastapi.testclient import TestClient
    from app.main import app
    page = TestClient(app).get("/").text
    assert 'id="history-page"' in page and 'id="settings-history"' in page
    assert 'src="history.js?v=' in page          # versioned, so phones cache it like the rest
