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
