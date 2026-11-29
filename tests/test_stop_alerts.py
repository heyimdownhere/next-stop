"""Stop alerts: when they fire, what they say, and the API."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime

import httpx2 as httpx
import pytest

from app.config import Settings
from app.stop_alerts import NtfyNotifier, StopAlerts, make_notifier
from tests.test_tracker import TZ, _app_with_fixture, tracker  # noqa: F401  (fixture)


def at(h, m, s=0):
    return datetime(2026, 11, 9, h, m, s, tzinfo=TZ).timestamp()  # a Monday


class FakeNotifier:
    channel = "fake"

    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def describe(self):
        return "fake"

    async def send(self, title, message, *, tags=(), urgent=True):
        if self.fail:
            raise RuntimeError("offline")
        self.sent.append((title, message))


def run(coro):
    return asyncio.run(coro)


def _alerts(tracker, tmp_path, when=None, minutes=None, notifier=None):  # noqa: F811
    a = StopAlerts(tracker, tmp_path, notifier or FakeNotifier())
    a.update_settings(when, minutes)
    return a


# t-0800 (schedule only): Alpha 8:00, Bravo 8:10, Central 8:40.
def test_previous_stop_alert_fires_once_when_the_train_leaves_the_stop_before(tracker, tmp_path):  # noqa: F811
    a = _alerts(tracker, tmp_path, when="previous")
    a.add("t-0800", 2, now=at(7, 50))
    run(a.check(at(8, 5)))            # between Alpha and Bravo: not yet
    assert a.notifier.sent == []
    run(a.check(at(8, 11)))           # left Bravo: next stop is Central
    title, msg = a.notifier.sent[0]
    assert title == "Next stop: Central"
    assert "has left Bravo" in msg and "8:40 AM" in msg and "timetable only" in msg
    run(a.check(at(8, 12)))
    assert len(a.notifier.sent) == 1  # once only


def test_minutes_alert_uses_the_setting(tracker, tmp_path):  # noqa: F811
    a = _alerts(tracker, tmp_path, when="minutes", minutes=5)
    a.add("t-0800", 2, now=at(7, 50))
    run(a.check(at(8, 11)))           # left Bravo, but "previous" is off
    run(a.check(at(8, 34)))           # 6 min out
    assert a.notifier.sent == []
    run(a.check(at(8, 35, 30)))       # under 5 min
    assert a.notifier.sent[0][0] == "Central in about 4 min"


def test_both_alerts_fire_and_combine_when_due_together(tracker, tmp_path):  # noqa: F811
    # Bravo is 10 minutes after Alpha: with a 15-minute setting both are due as it leaves Alpha.
    b = _alerts(tracker, tmp_path / "b", when="both", minutes=15)
    b.add("t-0800", 1, now=at(7, 50))
    run(b.check(at(8, 1)))
    assert len(b.notifier.sent) == 1 and b.notifier.sent[0][0] == "Next stop: Bravo"
    assert sorted(b.watches[next(iter(b.watches))].sent) == ["minutes", "previous"]

    # (Time only moves forward in one test: the tracker caches the trains for a moment.)
    a = _alerts(tracker, tmp_path, when="both", minutes=3)
    a.add("t-0800", 2, now=at(7, 50))
    run(a.check(at(8, 11)))
    run(a.check(at(8, 38)))
    assert [t for t, _ in a.notifier.sent] == ["Next stop: Central", "Central in about 2 min"]


def test_watch_ends_after_the_stop_and_is_saved_across_restarts(tracker, tmp_path):  # noqa: F811
    a = _alerts(tracker, tmp_path)
    w = a.add("t-0800", 2, now=at(7, 50))
    again = StopAlerts(tracker, tmp_path, FakeNotifier())
    assert list(again.watches) == [w.id] and again.watches[w.id].stop_name == "Central"
    run(again.check(at(9, 30)))       # long arrived
    assert again.watches == {}
    assert json.loads((tmp_path / "stop-alerts.json").read_text()) == []


def test_failed_sends_are_retried_not_lost(tracker, tmp_path):  # noqa: F811
    a = _alerts(tracker, tmp_path, when="previous", notifier=FakeNotifier(fail=True))
    w = a.add("t-0800", 2, now=at(7, 50))
    run(a.check(at(8, 11)))
    assert w.sent == [] and w.last_error == "offline"
    a.notifier.fail = False
    run(a.check(at(8, 11, 10)))       # too soon to retry
    assert a.notifier.sent == []
    run(a.check(at(8, 11, 45)))
    assert len(a.notifier.sent) == 1 and w.last_error is None


def test_add_refuses_bad_stops_and_replaces_per_train(tracker, tmp_path):  # noqa: F811
    a = _alerts(tracker, tmp_path)
    with pytest.raises(ValueError):
        a.add("t-0800", 0, now=at(7, 50))           # the first stop
    with pytest.raises(ValueError):
        a.add("t-0800", 1, now=at(8, 20))           # already passed Bravo
    with pytest.raises(KeyError):
        a.add("nope", 1, now=at(7, 50))
    a.add("t-0800", 1, now=at(7, 50))
    a.add("t-0800", 2, now=at(7, 50))
    assert [w.stop_name for w in a.watches.values()] == ["Central"]


def test_ntfy_posts_json_to_the_server_root():
    seen = {}

    def handler(request):
        seen.update(url=str(request.url), auth=request.headers.get("authorization"), body=json.loads(request.content))
        return httpx.Response(200, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    n = NtfyNotifier("https://ntfy.example/", "my-topic", "tk", client=client)
    run(n.send("Next stop: Central", "Hi", tags=("train",)))
    assert seen["url"] == "https://ntfy.example"
    assert seen["auth"] == "Bearer tk"
    assert seen["body"] == {"topic": "my-topic", "title": "Next stop: Central", "message": "Hi",
                            "tags": ["train"], "priority": 5}


def test_no_topic_no_notifier(tmp_path):
    base = dict(api_token=None, config_dir=tmp_path, static_url="", published_url="", realtime_base="",
                realtime_interval=30, static_check_interval=300, port=8080)
    assert make_notifier(Settings(**base)) is None
    assert make_notifier(Settings(**base, ntfy_topic="t")).channel == "ntfy"


def test_api(tracker, tmp_path, monkeypatch):  # noqa: F811
    main, c = _app_with_fixture(tracker, tmp_path, monkeypatch, NTFY_TOPIC="")
    r = c.get("/api/stop-alerts").json()
    assert r["configured"] is False and r["settings"] == {"when": "both", "minutes": 3}
    assert c.post("/api/stop-alerts", json={"trip_id": "t-0800", "stop_index": 2}).status_code == 409

    main, c = _app_with_fixture(tracker, tmp_path, monkeypatch, NTFY_TOPIC="secret-topic")
    sa = main.app.state.stop_alerts
    sa.notifier = FakeNotifier()
    monkeypatch.setattr("app.stop_alerts.time.time", lambda: at(7, 50))
    r = c.post("/api/metra/stop-alerts", json={"trip_id": "t-0800", "stop_index": 2})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["added"]["stop_name"] == "Central" and len(body["alerts"]) == 1
    assert "secret-topic" not in r.text                                         # the topic is never shown
    assert c.post("/api/stop-alerts", json={"trip_id": "t-0800", "stop_index": 0}).status_code == 422
    assert c.post("/api/stop-alerts", json={"trip_id": "nope", "stop_index": 1}).status_code == 404
    r = c.put("/api/stop-alerts/settings", json={"when": "minutes", "minutes": 7}).json()
    assert r["settings"] == {"when": "minutes", "minutes": 7}
    assert c.put("/api/stop-alerts/settings", json={"when": "sometimes"}).status_code == 422
    assert c.post("/api/stop-alerts/test").json() == {"sent": True}
    assert sa.notifier.sent[0][0] == "Next Stop test"
    assert c.delete(f"/api/stop-alerts/{body['added']['id']}").json()["alerts"] == []
    assert c.delete("/api/stop-alerts/xyz").status_code == 404
