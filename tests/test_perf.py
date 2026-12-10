"""Less work per poll and per request: alerts fetched and logged less often,
history answers cached, feed failures logged once."""

from __future__ import annotations

import asyncio

from app import tracker_core
from app.history import ALERT_REFRESH, History
from tests.test_tracker import _alert, _feed, tracker  # noqa: F401  (fixture)


def _polls(tracker, monkeypatch, alerts_ok=lambda n: True):  # noqa: F811
    """A fake Metra: returns which feeds each poll asked for. Alerts carry one alert."""
    calls: list[str] = []
    clock = [1000.0]

    async def fake_fetch(name):
        calls.append(name)
        if name == "alerts":
            return _feed(_alert("a1", header="Track work")) if alerts_ok(calls.count("alerts")) else None
        return None

    monkeypatch.setattr(tracker, "_fetch_feed", fake_fetch)
    monkeypatch.setattr("app.tracker.time.monotonic", lambda: clock[0])
    return calls, clock


def test_alerts_are_fetched_every_few_minutes_and_kept_between(tracker, monkeypatch):  # noqa: F811
    calls, clock = _polls(tracker, monkeypatch)

    async def run():
        for _ in range(12):   # six minutes of 30 s polls
            assert await tracker.refresh_realtime() is True
            assert [a["header"] for a in tracker.alerts()] == ["Track work"]  # always served
            clock[0] += 30

    asyncio.run(run())
    assert calls.count("positions") == calls.count("tripupdates") == 12
    assert calls.count("alerts") == 12 * 30 // tracker_core.ALERTS_INTERVAL   # 2, not 12


def test_a_failed_alerts_fetch_is_retried_on_the_next_poll(tracker, monkeypatch):  # noqa: F811
    calls, clock = _polls(tracker, monkeypatch, alerts_ok=lambda n: n != 1)

    async def run():
        for _ in range(3):
            await tracker.refresh_realtime()
            clock[0] += 30

    asyncio.run(run())
    # First fetch failed, second (next poll) worked, third poll waits its turn.
    assert calls.count("alerts") == 2 and tracker.alerts()


def test_unchanged_alerts_are_not_rewritten_every_fetch(tracker, tmp_path):  # noqa: F811
    from app import realtime as rtp

    h = History(tmp_path / "h.db", 30)
    h.open()
    alerts = rtp.parse_alerts(_feed(_alert("a1", header="Track work"), _alert("a2", header="Delays")))
    t0 = 1_800_000_000
    assert h.record_alerts(alerts, t0) == 2
    assert h.record_alerts(alerts, t0 + 180) == 0           # same text: nothing written
    changed = rtp.parse_alerts(_feed(_alert("a1", header="Track work"), _alert("a2", header="Delays")))
    changed[1].description = "Now 20 minutes"
    assert h.record_alerts(changed, t0 + 360) == 1          # only the changed one
    assert h.record_alerts(changed, t0 + ALERT_REFRESH) == 1   # a1's last_seen is due again
    rows = {r["alert_id"]: r for r in h._query("SELECT * FROM alerts_log")}
    assert rows["a1"]["first_seen"] == t0 and rows["a1"]["last_seen"] == t0 + ALERT_REFRESH
    assert rows["a2"]["description"] == "Now 20 minutes" and rows["a2"]["last_seen"] == t0 + 360


def test_a_failing_feed_is_logged_when_it_fails_and_when_it_recovers(tracker, monkeypatch, caplog):  # noqa: F811
    class Client:
        def __init__(self):
            self.status = [500, 500, 500, 200]

        async def get(self, *a, **k):
            import httpx2 as httpx
            code = self.status.pop(0)
            request = httpx.Request("GET", "https://example.invalid/positions")
            return httpx.Response(code, content=_feed().SerializeToString(), request=request)

    tracker._client = Client()
    with caplog.at_level("WARNING", logger="app.tracker_core"):
        for _ in range(4):
            asyncio.run(tracker._fetch_feed("positions"))
    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 2, lines
    assert lines[0].startswith("Realtime feed positions failing")
    assert lines[1] == "Realtime feed positions recovered after 3 failed fetches"
    assert tracker.rt.status["positions"].error is None


def test_hhmm_in_matches_datetime_across_clock_changes():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.util import hhmm_in

    tz = ZoneInfo("America/Chicago")
    hhmm = hhmm_in(tz)
    assert hhmm_in(tz) is hhmm   # one per time zone
    for start in (datetime(2026, 3, 7, 12, tzinfo=tz), datetime(2026, 10, 31, 12, tzinfo=tz)):
        t0 = int(start.timestamp())
        for ts in range(t0, t0 + 2 * 86400, 7 * 60 + 13):   # through each clock change
            assert hhmm(ts) == datetime.fromtimestamp(ts, tz).strftime("%H:%M"), ts


def _counting_queries(store, monkeypatch):
    queries = []
    real = store._query
    monkeypatch.setattr(store, "_query", lambda *a, **k: queries.append(a[0]) or real(*a, **k))
    return queries


def test_metra_station_history_is_cached(tmp_path, monkeypatch):
    h = History(tmp_path / "h.db", 30)
    h.open()
    import time
    sched = int(time.time()) - 3600
    h.record_observations([("2026-12-10", "t1", "A", "L1", "Central", 1, sched, sched + 120, 120, False, None)])
    queries = _counting_queries(h, monkeypatch)
    hhmm = lambda ts: "08:00"  # noqa: E731
    first = h.station_reliability(["A"], 30, hhmm)
    assert h.station_reliability(["A"], 30, hhmm) == first and first[0]["observations"] == 1
    h.departure_stats(["A"], 30, hhmm)        # the board's stats share the cache
    assert len(queries) == 1
    h.station_reliability(["A"], 7, hhmm)     # other days: asked again
    assert len(queries) == 2


def test_cta_station_history_is_cached(tmp_path, monkeypatch):
    from app.cta_history import CtaHistory

    h = CtaHistory(tmp_path / "c.db", 30)
    h.open()
    queries = _counting_queries(h, monkeypatch)
    assert h.station_stats("40380", 30) == h.station_stats("40380", 30)
    assert len(queries) == 1
    h.station_stats("40380", 14)
    h.station_stats("41320", 30)
    assert len(queries) == 3


def test_static_files_are_compressed_off_the_event_loop_once(tmp_path, monkeypatch):
    import gzip

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app import web

    (tmp_path / "big.js").write_text("let x = 1;\n" * 5000)
    files = web.WebFiles(directory=tmp_path)
    app = FastAPI()
    app.mount("/", files)
    threads = []
    real = asyncio.to_thread

    async def spy(fn, *a, **k):
        threads.append(getattr(fn, "__name__", fn))
        return await real(fn, *a, **k)

    monkeypatch.setattr(web.asyncio, "to_thread", spy)
    c = TestClient(app)
    for _ in range(3):
        r = c.get("/big.js", headers={"Accept-Encoding": "gzip"})
        assert r.headers["content-encoding"] == "gzip" and r.text == "let x = 1;\n" * 5000
    assert threads == ["_compress"]   # compressed once, in a worker thread
    assert gzip.decompress(files._gz[str(tmp_path / "big.js")][1]) == r.content


def _row(sched, pred, cancelled=False, stop="A"):
    return ("2026-12-10", "t1", stop, "L1", "Central", 1, sched, pred,
            None if pred is None else pred - sched, cancelled, None)


def _poll(tracker, rows, now):  # noqa: F811
    changed = tracker._changed_rows(rows, now)
    tracker._note_recorded(rows, changed, now)
    return changed


def test_small_moves_far_from_departure_are_not_rewritten(tracker):  # noqa: F811
    now = 1_800_000_000
    far = now + 3600
    assert _poll(tracker, [_row(far, far + 120)], now)                  # new: written
    assert not _poll(tracker, [_row(far, far + 140)], now + 30)         # 20 s: not yet
    assert not _poll(tracker, [_row(far, far + 170)], now + 60)         # 50 s from what's stored
    assert _poll(tracker, [_row(far, far + 185)], now + 90)             # 65 s: written
    assert _poll(tracker, [_row(far, far + 185, cancelled=True)], now + 120)   # status: always
    assert not _poll(tracker, [_row(far, far + 190, cancelled=True)], now + 150)
    assert _poll(tracker, [_row(far, far + 195, cancelled=True)], now + 120 + tracker.OBS_REFRESH)
    assert _poll(tracker, [_row(far, None, cancelled=True)], now + 900)          # no time any more


def test_the_last_prediction_before_departure_is_always_written(tracker, tmp_path):  # noqa: F811
    h = History(tmp_path / "h.db", 30)
    h.open()
    now = 1_800_000_000
    sched = now + 3600
    pred, polls, writes = sched, 0, 0
    while pred >= now - 120:            # rows stop once the train has left
        rows = [_row(sched, pred), _row(sched + 900, pred + 900, stop="B")]
        changed = _poll(tracker, rows, now)
        h.record_observations(changed)
        polls, writes, last = polls + 1, writes + len(changed), pred
        pred += 7                       # Metra nudges the prediction every poll
        now += 30
    stored = {r["stop_id"]: r for r in h.export_observations(0, 2**40, 100)[1]}
    assert stored["A"]["predicted"] == last and stored["A"]["delay"] == last - sched
    assert writes < polls * 2 * 0.7, (writes, polls)   # far fewer rows written than polled
