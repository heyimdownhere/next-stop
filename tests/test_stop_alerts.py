"""Stop alerts: when they fire, what they say, one topic per device, and the API."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime

import httpx2 as httpx
import pytest

from app.config import Settings
from app.stop_alerts import TOPIC_PREFIX, HomeAssistantNotifier, NtfyNotifier, StopAlerts, ha_service_name, make_notifier
from tests.test_tracker import TZ, _app_with_fixture, tracker  # noqa: F401  (fixture)

PHONE = "fp-" + "a" * 42
TABLET = "fp-" + "b" * 42


def at(h, m, s=0):
    return datetime(2026, 11, 9, h, m, s, tzinfo=TZ).timestamp()  # a Monday


class FakeNotifier:
    channel = "fake"

    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def describe(self):
        return "fake"

    def subscribe_info(self, topic):
        return {"topic": topic}

    async def send(self, to, title, message, *, tags=(), urgent=True):
        if self.fail:
            raise RuntimeError("offline")
        self.sent.append((to, title, message))

    def titles(self):
        return [t for _, t, _ in self.sent]


def run(coro):
    return asyncio.run(coro)


def _alerts(tracker, tmp_path, alerts=None, minutes=None, notifier=None):  # noqa: F811
    a = StopAlerts(tracker, tmp_path, notifier or FakeNotifier())
    dev = a.device(PHONE, now=at(7, 0))
    a.update_settings(dev, alerts, minutes)
    return a, dev


# t-0800 (schedule only): Alpha 8:00, Bravo 8:10, Central 8:40.
def test_previous_stop_alert_fires_once_when_the_train_leaves_the_stop_before(tracker, tmp_path):  # noqa: F811
    a, dev = _alerts(tracker, tmp_path, alerts=["previous"])
    a.add(dev, "t-0800", 2, now=at(7, 50))
    run(a.check(at(8, 5)))            # between Alpha and Bravo: not yet
    assert a.notifier.sent == []
    run(a.check(at(8, 11)))           # left Bravo: next stop is Central
    to, title, msg = a.notifier.sent[0]
    assert to == dev.topic and title == "Next stop: Central"
    assert "has left Bravo" in msg and "8:40 AM" in msg and "timetable only" in msg
    run(a.check(at(8, 12)))
    assert len(a.notifier.sent) == 1  # once only


def test_minutes_alert_uses_the_devices_setting(tracker, tmp_path):  # noqa: F811
    a, dev = _alerts(tracker, tmp_path, alerts=["minutes"], minutes=5)
    a.add(dev, "t-0800", 2, now=at(7, 50))
    run(a.check(at(8, 11)))           # left Bravo, but "previous" is off
    run(a.check(at(8, 34)))           # 6 min out
    assert a.notifier.sent == []
    run(a.check(at(8, 35, 30)))       # under 5 min
    assert a.notifier.titles() == ["Central in about 4 min"]


def test_both_alerts_fire_and_combine_when_due_together(tracker, tmp_path):  # noqa: F811
    # Bravo is 10 minutes after Alpha: with a 15-minute setting both are due as it leaves Alpha.
    b, dev = _alerts(tracker, tmp_path / "b", alerts=["previous", "minutes"], minutes=15)
    w = b.add(dev, "t-0800", 1, now=at(7, 50))
    run(b.check(at(8, 1)))
    assert b.notifier.titles() == ["Next stop: Bravo"]
    assert sorted(w.sent) == ["minutes", "previous"]

    # (Time only moves forward in one test: the tracker caches the trains for a moment.)
    a, dev = _alerts(tracker, tmp_path, alerts=["previous", "minutes"], minutes=3)
    a.add(dev, "t-0800", 2, now=at(7, 50))
    run(a.check(at(8, 11)))
    run(a.check(at(8, 38)))
    assert a.notifier.titles() == ["Next stop: Central", "Central in about 2 min"]


def test_stops_away_alert_counts_down_at_every_stop(tracker, tmp_path):  # noqa: F811
    a, dev = _alerts(tracker, tmp_path, alerts=["stops"])
    a.update_settings(dev, None, None, stops=2)
    w = a.add(dev, "t-0800", 2, now=at(7, 50))
    title, msg = a.confirmation(w, dev, now=at(7, 50))
    assert "from 2 stops out, as it leaves each stop" in msg
    run(a.check(at(7, 59, 30)))       # still at Alpha: 3 stops to go, more than 2
    assert a.notifier.sent == []
    run(a.check(at(8, 1)))            # left Alpha: Bravo, then Central
    assert a.notifier.titles() == ["2 stops to Central"]
    assert "has left Alpha. Next: Bravo." in a.notifier.sent[0][2]
    run(a.check(at(8, 5)))
    assert len(a.notifier.sent) == 1  # once per stop
    run(a.check(at(8, 11)))           # left Bravo: Central is next
    assert a.notifier.titles() == ["2 stops to Central", "Next stop: Central"]
    assert sorted(w.sent) == ["previous", "stops:1", "stops:2"]


def test_stops_away_starts_at_the_current_count_and_shares_next_stop(tracker, tmp_path):  # noqa: F811
    # Set late (already 2 stops out with a 5-stop setting): only the current count goes out,
    # and with "Stop before" also on, "next stop" comes once, not twice.
    a, dev = _alerts(tracker, tmp_path, alerts=["previous", "stops"])
    a.update_settings(dev, None, None, stops=5)
    a.add(dev, "t-0800", 2, now=at(8, 1))
    run(a.check(at(8, 2)))
    run(a.check(at(8, 11)))
    run(a.check(at(8, 12)))
    assert a.notifier.titles() == ["2 stops to Central", "Next stop: Central"]


def test_stops_away_turned_on_after_stop_before_went_out_says_nothing_more(tracker, tmp_path):  # noqa: F811
    a, dev = _alerts(tracker, tmp_path, alerts=["previous"])
    a.add(dev, "t-0800", 2, now=at(7, 50))
    run(a.check(at(8, 11)))           # left Bravo: "Next stop: Central"
    a.update_settings(dev, ["previous", "stops"], None, stops=2)
    run(a.check(at(8, 12)))           # it was "1 stops to Central"
    a.update_settings(dev, ["stops"], None, stops=2)
    run(a.check(at(8, 13)))
    assert a.notifier.titles() == ["Next stop: Central"]


def test_delay_updates_come_when_the_train_gets_5_min_later(tracker, tmp_path):  # noqa: F811
    from tests.test_tracker import _apply, _tu
    a, dev = _alerts(tracker, tmp_path, alerts=["arrived"])
    w = a.add(dev, "t-0800", 2, now=at(7, 50))
    assert w.told_delay is None                               # no live data when set
    _apply(tracker, [_tu("t-0800", [("A", 120)])])
    run(a.check(at(7, 51)))
    assert a.notifier.sent == []                              # 2 min: not news
    _apply(tracker, [_tu("t-0800", [("A", 600)])])
    run(a.check(at(7, 52)))
    assert a.notifier.titles() == ["Your train now 10 min late"]
    assert "Due at Central about 8:50 AM (timetable 8:40 AM)" in a.notifier.sent[0][2]
    _apply(tracker, [_tu("t-0800", [("A", 780)])])
    run(a.check(at(7, 53)))
    assert len(a.notifier.sent) == 1                          # 3 more minutes: not yet
    _apply(tracker, [_tu("t-0800", [("A", 960)])])
    run(a.check(at(7, 54)))
    assert a.notifier.titles()[-1].endswith("now 16 min late (was 10)")
    _apply(tracker, [_tu("t-0800", [("A", 0)])])
    run(a.check(at(7, 55)))
    assert a.notifier.titles()[-1].endswith("back on time")
    assert w.sent == []                                       # the stop alerts are still to come


def test_delay_updates_can_be_turned_off(tracker, tmp_path):  # noqa: F811
    from tests.test_tracker import _apply, _tu
    a, dev = _alerts(tracker, tmp_path, alerts=["arrived"])
    a.update_settings(dev, None, None, delays=False)
    a.add(dev, "t-0800", 2, now=at(7, 50))
    _apply(tracker, [_tu("t-0800", [("A", 900)])])
    run(a.check(at(7, 51)))
    assert a.notifier.sent == []


def test_one_alert_can_have_its_own_settings(tracker, tmp_path):  # noqa: F811
    a, dev = _alerts(tracker, tmp_path, alerts=["minutes"], minutes=3)
    w = a.add(dev, "t-0800", 2, now=at(7, 50))
    a.update_watch(dev, w.id, alerts=["stops"], stops=2)
    assert dev.alerts == ["minutes"]                          # the device's own are untouched
    v = a.view(w, now=at(7, 50))
    assert v["custom"] and v["settings"]["alerts"] == ["stops"] and v["settings"]["stops"] == 2
    assert "from 2 stops out" in a.confirmation(w, dev, now=at(7, 50))[1]
    run(a.check(at(8, 1)))
    assert a.notifier.titles() == ["2 stops to Central"]
    with pytest.raises(KeyError):
        a.update_watch(a.device(TABLET), w.id, minutes=5)    # not the tablet's alert
    a.update_watch(dev, w.id, reset=True)
    assert not a.view(w)["custom"] and a.view(w)["settings"]["alerts"] == ["minutes"]


def test_each_device_has_its_own_topic_alerts_and_settings(tracker, tmp_path):  # noqa: F811
    a, phone = _alerts(tracker, tmp_path, alerts=["previous"])
    tablet = a.device(TABLET)
    assert phone.topic != tablet.topic and phone.topic.startswith(TOPIC_PREFIX) and len(phone.topic) > 30
    assert a.device(PHONE) is phone                       # the same id gets the same device back
    assert tablet.alerts == ["previous", "minutes"]       # settings are per device
    a.add(phone, "t-0800", 2, now=at(7, 50))
    a.add(tablet, "t-0800", 1, now=at(7, 50))             # same train, another device: both kept
    assert len(a.watches) == 2
    assert [v["stop_name"] for v in a.views(tablet, now=at(7, 50))] == ["Bravo"]
    phone_watch = next(w for w in a.watches.values() if w.device_id == PHONE)
    assert not a.remove(tablet, phone_watch.id)           # can't cancel another device's alert
    run(a.check(at(8, 1)))                                # tablet: left Alpha, next is Bravo
    assert [(to, t) for to, t, _ in a.notifier.sent] == [(tablet.topic, "Next stop: Bravo")]
    with pytest.raises(ValueError):
        a.device("short")
    old = phone.topic
    assert a.new_topic_for(phone).topic != old


def test_devices_and_watches_are_saved_across_restarts(tracker, tmp_path):  # noqa: F811
    a, dev = _alerts(tracker, tmp_path, minutes=7)
    w = a.add(dev, "t-0800", 2, now=at(7, 50))
    again = StopAlerts(tracker, tmp_path, FakeNotifier())
    assert again.devices[PHONE].topic == dev.topic and again.devices[PHONE].minutes == 7
    assert list(again.watches) == [w.id] and again.watches[w.id].stop_name == "Central"
    run(again.check(at(9, 30)))       # long arrived
    assert again.watches == {}
    assert json.loads((tmp_path / "stop-alerts.json").read_text()) == []


def test_failed_sends_are_retried_not_lost(tracker, tmp_path):  # noqa: F811
    a, dev = _alerts(tracker, tmp_path, alerts=["previous"], notifier=FakeNotifier(fail=True))
    w = a.add(dev, "t-0800", 2, now=at(7, 50))
    run(a.check(at(8, 11)))
    assert w.sent == [] and w.last_error == "offline"
    a.notifier.fail = False
    run(a.check(at(8, 11, 10)))       # too soon to retry
    assert a.notifier.sent == []
    run(a.check(at(8, 11, 45)))
    assert len(a.notifier.sent) == 1 and w.last_error is None


def test_add_refuses_bad_stops_and_replaces_per_train(tracker, tmp_path):  # noqa: F811
    a, dev = _alerts(tracker, tmp_path)
    with pytest.raises(ValueError):
        a.add(dev, "t-0800", 0, now=at(7, 50))           # the first stop
    with pytest.raises(ValueError):
        a.add(dev, "t-0800", 1, now=at(8, 20))           # already passed Bravo
    with pytest.raises(KeyError):
        a.add(dev, "nope", 1, now=at(7, 50))
    a.add(dev, "t-0800", 1, now=at(7, 50))
    a.add(dev, "t-0800", 2, now=at(7, 50))
    a.add(dev, "t-0800", 2, now=at(7, 51))                 # the same stop again: still one there
    assert sorted(w.stop_name for w in a.watches.values()) == ["Bravo", "Central"]


def test_several_stops_on_one_train_each_alert_but_delays_come_once(tracker, tmp_path):  # noqa: F811
    from tests.test_tracker import _apply, _tu
    a, dev = _alerts(tracker, tmp_path, alerts=["previous"])
    bravo = a.add(dev, "t-0800", 1, now=at(7, 50))
    central = a.add(dev, "t-0800", 2, now=at(7, 50))
    _apply(tracker, [_tu("t-0800", [("A", 600)])])
    run(a.check(at(7, 51)))
    assert a.notifier.titles() == ["Your train now 10 min late"]   # once, not once per stop
    assert bravo.told_delay == central.told_delay == 600
    run(a.check(at(8, 11)))                                         # left Alpha (10 min late): Bravo next
    assert a.notifier.titles()[-1] == "Next stop: Bravo"
    run(a.check(at(8, 21)))                                         # left Bravo: Central next
    assert a.notifier.titles()[-1] == "Next stop: Central"
    assert len(a.notifier.sent) == 3


def test_ntfy_posts_json_to_the_server_root():
    seen = {}

    def handler(request):
        seen.update(url=str(request.url), auth=request.headers.get("authorization"), body=json.loads(request.content))
        return httpx.Response(200, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    n = NtfyNotifier("https://ntfy.example/", "tk", client=client)
    run(n.send("my-topic", "Next stop: Central", "Hi", tags=("train",)))
    assert seen["url"] == "https://ntfy.example"
    assert seen["auth"] == "Bearer tk"
    assert seen["body"] == {"topic": "my-topic", "title": "Next stop: Central", "message": "Hi",
                            "tags": ["train"], "priority": 5}
    assert n.subscribe_info("t1") == {"server": "https://ntfy.example", "topic": "t1",
                                      "web_url": "https://ntfy.example/t1", "app_url": "ntfy://ntfy.example/t1"}


def test_on_unless_turned_off(tmp_path):
    base = dict(api_token=None, config_dir=tmp_path, static_url="", published_url="", realtime_base="",
                realtime_interval=30, static_check_interval=300, port=8080)
    assert make_notifier(Settings(**base)).channel == "ntfy"
    assert make_notifier(Settings(**base, stop_alerts=False)) is None


def test_api(tracker, tmp_path, monkeypatch):  # noqa: F811
    main, c = _app_with_fixture(tracker, tmp_path, monkeypatch, STOP_ALERTS="false")
    r = c.get("/api/stop-alerts", headers={"X-Device-Id": PHONE}).json()
    assert r["configured"] is False and r["settings"] == {"alerts": ["previous", "minutes"], "minutes": 3, "stops": 3, "delays": True}
    assert c.post("/api/stop-alerts", json={"trip_id": "t-0800", "stop_index": 2},
                  headers={"X-Device-Id": PHONE}).status_code == 409

    main, c = _app_with_fixture(tracker, tmp_path / "on", monkeypatch, STOP_ALERTS="true")
    sa = main.app.state.stop_alerts
    sa.notifier = FakeNotifier()
    monkeypatch.setattr("app.stop_alerts.time.time", lambda: at(7, 50))
    phone, tablet = {"X-Device-Id": PHONE}, {"X-Device-Id": TABLET}
    assert c.get("/api/stop-alerts").status_code == 400                           # no device id
    assert c.get("/api/stop-alerts", headers={"X-Device-Id": "../x"}).status_code == 400
    topic = c.get("/api/stop-alerts", headers=phone).json()["subscribe"]["topic"]
    assert topic == c.get("/api/stop-alerts", headers=phone).json()["subscribe"]["topic"]  # remembered
    assert topic != c.get("/api/stop-alerts", headers=tablet).json()["subscribe"]["topic"]
    r = c.post("/api/metra/stop-alerts", json={"trip_id": "t-0800", "stop_index": 2}, headers=phone)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["added"]["stop_name"] == "Central" and len(body["alerts"]) == 1
    assert body["confirmation"] == "sent" and sa.notifier.sent[0][:2] == (topic, "Alert set: Central")
    assert c.get("/api/stop-alerts", headers=tablet).json()["alerts"] == []        # not the tablet's
    assert c.post("/api/stop-alerts", json={"trip_id": "t-0800", "stop_index": 0}, headers=phone).status_code == 422
    assert c.post("/api/stop-alerts", json={"trip_id": "nope", "stop_index": 1}, headers=phone).status_code == 404
    r = c.put("/api/stop-alerts/settings", json={"alerts": ["arrived", "minutes"], "minutes": 7}, headers=phone).json()
    assert r["settings"] == {"alerts": ["minutes", "arrived"], "minutes": 7, "stops": 3, "delays": True}
    r = c.put("/api/stop-alerts/settings", json={"alerts": ["stops"], "stops": 4}, headers=phone).json()
    assert r["settings"]["alerts"] == ["stops"] and r["settings"]["stops"] == 4
    assert c.put("/api/stop-alerts/settings", json={"stops": 11}, headers=phone).status_code == 422
    assert c.put("/api/stop-alerts/settings", json={"delays": False}, headers=phone).json()["settings"]["delays"] is False
    wid = body["added"]["id"]
    r = c.put(f"/api/stop-alerts/{wid}", json={"alerts": ["arrived"]}, headers=phone).json()
    assert r["alerts"][0]["custom"] and r["alerts"][0]["settings"]["alerts"] == ["arrived"]
    assert r["settings"]["alerts"] == ["stops"]                                   # the device's own
    assert c.put(f"/api/stop-alerts/{wid}", json={"minutes": 5}, headers=tablet).status_code == 404
    assert c.put(f"/api/stop-alerts/{wid}", json={"reset": True}, headers=phone).json()["alerts"][0]["custom"] is False
    assert c.get("/api/stop-alerts", headers=tablet).json()["settings"]["alerts"] == ["previous", "minutes"]
    assert c.put("/api/stop-alerts/settings", json={"alerts": []}, headers=phone).status_code == 400
    assert c.put("/api/stop-alerts/settings", json={"alerts": ["soon"]}, headers=phone).status_code == 422
    # The first version's setting still works.
    assert c.put("/api/stop-alerts/settings", json={"when": "previous"}, headers=phone).json()["settings"]["alerts"] == ["previous"]
    assert c.put("/api/stop-alerts/settings", json={"when": "sometimes"}, headers=phone).status_code == 422
    assert c.post("/api/stop-alerts/test", headers=phone).json() == {"sent": True}
    assert sa.notifier.sent[-1][:2] == (topic, "Next Stop test")
    assert c.post("/api/stop-alerts/new-topic", headers=phone).json()["subscribe"]["topic"] != topic
    assert c.delete(f"/api/stop-alerts/{body['added']['id']}", headers=tablet).status_code == 404
    assert c.delete(f"/api/stop-alerts/{body['added']['id']}", headers=phone).json()["alerts"] == []


# ---- the "arrived" alert: Metra's data shows the train at your station ----------------------
def _vehicle(lat, lon, ts, status=2, stop_id=None, trip="t-0800"):
    from app.realtime import TripRef, VehicleInfo
    return VehicleInfo(key="v1", trip=TripRef(trip, "L1", None, None, None, 0), label=None, lat=lat, lon=lon,
                       bearing=None, speed=None, stop_id=stop_id, status=status, timestamp=int(ts))


def test_arrived_when_metra_reports_the_train_stopped_at_the_station(tracker, tmp_path):  # noqa: F811
    a, dev = _alerts(tracker, tmp_path, alerts=["arrived"])
    w = a.add(dev, "t-0800", 2, now=at(7, 50))
    tracker.rt.vehicles = [_vehicle(41.95, -87.80, at(8, 37), status=2, stop_id="C")]   # on its way
    run(a.check(at(8, 37, 10)))
    assert a.notifier.sent == []
    tracker.rt.vehicles = [_vehicle(41.95, -87.80, at(8, 39), status=1, stop_id="C")]   # STOPPED_AT Central
    run(a.check(at(8, 39, 10)))
    to, title, msg = a.notifier.sent[0]
    assert title == "Now at Central" and "Metra reports it stopped there" in msg
    assert sorted(w.sent) == ["arrived", "minutes", "previous", "stops:0"]
    run(a.check(at(8, 39, 40)))
    assert len(a.notifier.sent) == 1                                                     # once only


def test_arrived_when_the_trains_gps_is_at_the_station(tracker, tmp_path):  # noqa: F811
    a, dev = _alerts(tracker, tmp_path, alerts=["arrived"])
    a.add(dev, "t-0800", 2, now=at(7, 50))
    tracker.rt.vehicles = [_vehicle(41.8900, -87.6400, at(8, 38))]                       # ~1.1 km out
    run(a.check(at(8, 38, 10)))
    assert a.notifier.sent == []
    tracker.rt.vehicles = [_vehicle(41.8810, -87.6400, at(8, 38, 40))]                   # ~110 m from Central
    run(a.check(at(8, 38, 50)))
    assert a.notifier.titles() == ["Now at Central"] and "GPS puts it at the station" in a.notifier.sent[0][2]


def test_an_old_fix_near_the_station_says_nothing(tracker, tmp_path):  # noqa: F811
    a, dev = _alerts(tracker, tmp_path, alerts=["arrived"])
    a.add(dev, "t-0800", 2, now=at(7, 50))
    tracker.rt.vehicles = [_vehicle(41.8805, -87.6400, at(8, 30))]                       # 9 minutes old
    run(a.check(at(8, 39)))
    assert a.notifier.sent == []


def test_arrived_without_a_position_goes_by_the_arrival_time_and_says_so(tracker, tmp_path):  # noqa: F811
    a, dev = _alerts(tracker, tmp_path, alerts=["arrived", "previous"])
    a.add(dev, "t-0800", 2, now=at(7, 50))
    tracker.rt.vehicles = []
    run(a.check(at(8, 11)))                                                              # left Bravo
    run(a.check(at(8, 39, 50)))                                                          # not yet 8:40
    assert a.notifier.titles() == ["Next stop: Central"]
    run(a.check(at(8, 40, 20)))
    assert a.notifier.titles() == ["Next stop: Central", "Now at Central"]
    assert "By the timetable" in a.notifier.sent[1][2]


def test_arrived_is_off_unless_chosen(tracker, tmp_path):  # noqa: F811
    a, dev = _alerts(tracker, tmp_path, alerts=["previous"])
    a.add(dev, "t-0800", 2, now=at(7, 50))
    tracker.rt.vehicles = [_vehicle(41.95, -87.80, at(8, 39), status=1, stop_id="C")]
    run(a.check(at(8, 39, 10)))
    assert a.notifier.titles() == ["Next stop: Central"]                                 # no "Now at"
    assert StopAlerts(tracker, tmp_path / "x", FakeNotifier()).device(PHONE).alerts == ["previous", "minutes"]


def test_first_version_settings_carry_over(tracker, tmp_path):  # noqa: F811
    (tmp_path / "stop-alert-devices.json").write_text(json.dumps([
        {"id": PHONE, "topic": "nextstop-x", "created_at": 1.0, "when": "minutes", "minutes": 6}]))
    dev = StopAlerts(tracker, tmp_path, FakeNotifier()).devices[PHONE]
    assert dev.alerts == ["minutes"] and dev.minutes == 6 and dev.topic == "nextstop-x"


def test_a_second_alert_soon_after_the_first_isnt_held_back(tracker, tmp_path):  # noqa: F811
    a, dev = _alerts(tracker, tmp_path, alerts=["previous", "arrived"])
    a.add(dev, "t-0800", 2, now=at(7, 50))
    tracker.rt.vehicles = []
    run(a.check(at(8, 11)))                                                              # left Bravo
    tracker.rt.vehicles = [_vehicle(41.95, -87.80, at(8, 11, 5), status=1, stop_id="C")]
    run(a.check(at(8, 11, 10)))                                                          # 10 s later: at Central
    assert a.notifier.titles() == ["Next stop: Central", "Now at Central"]


# ---- the confirmation sent when an alert is set ---------------------------------------------
def test_confirmation_names_the_train_stop_time_and_alerts(tracker, tmp_path):  # noqa: F811
    a, dev = _alerts(tracker, tmp_path, alerts=["previous", "minutes", "arrived"], minutes=4)
    w = a.add(dev, "t-0800", 2, now=at(7, 50))
    title, msg = a.confirmation(w, dev, now=at(7, 50))
    assert title == "Alert set: Central"
    assert msg == ("Your train (L1) to Central, due at Central about 8:40 AM. You'll be alerted when it leaves "
                   "Bravo, 4 min before and when it gets there. You'll also hear if it gets 5+ min later.")
    a.update_settings(dev, ["arrived"], None)
    assert a.confirmation(w, dev, now=at(7, 50))[1].endswith("You'll be alerted when it gets there. You'll also hear if it gets 5+ min later.")


def test_alert_is_set_even_if_the_confirmation_fails(tracker, tmp_path, monkeypatch):  # noqa: F811
    main, c = _app_with_fixture(tracker, tmp_path, monkeypatch, STOP_ALERTS="true")
    main.app.state.stop_alerts.notifier = FakeNotifier(fail=True)
    monkeypatch.setattr("app.stop_alerts.time.time", lambda: at(7, 50))
    r = c.post("/api/stop-alerts", json={"trip_id": "t-0800", "stop_index": 2}, headers={"X-Device-Id": PHONE})
    assert r.status_code == 200 and r.json()["confirmation"] == "offline" and len(r.json()["alerts"]) == 1


# ---- CTA 'L' trains: followed through Train Tracker -----------------------------------------
class FakeCta:
    """Train Tracker's follow answer for run 409, set by the test as the train moves."""
    loaded = True

    def __init__(self):
        self.ahead, self.passed, self.running = [], [], True

    def at(self, passed, ahead):
        self.passed = [{"station_id": s, "name": n, "time": t} for s, n, t in passed]
        self.ahead = [{"station_id": s, "name": n, "time": t, "due": due} for s, n, t, due in ahead]

    async def follow(self, run):
        if not self.running or run != "409":
            raise KeyError(run)
        return {"run": run, "route_short": "Brown", "color": "#62361B", "text_color": "#FFFFFF",
                "destination": "Kimball", "passed": self.passed, "stops": self.ahead}


def test_cta_alerts_count_down_and_arrive_by_station(tracker, tmp_path):  # noqa: F811
    cta = FakeCta()
    a = StopAlerts(tracker, tmp_path, FakeNotifier(), cta)
    dev = a.device(PHONE, now=at(7, 0))
    a.update_settings(dev, ["stops", "arrived"], None, stops=3, delays=True)
    cta.at([("1", "Merchandise Mart", at(8, 0))],
           [("2", "Chicago", at(8, 2), False), ("3", "Sedgwick", at(8, 4), False),
            ("4", "Armitage", at(8, 6), False), ("5", "Diversey", at(8, 8), False)])
    w, d = run(a.add_cta(dev, "cta:409", "4", now=at(8, 1)))
    assert w.stop_name == "Armitage" and a.view(w)["system"] == "cta"
    title, msg = a.confirmation(w, dev, d=d)
    assert title == "Alert set: Armitage" and msg.startswith("Run #409 (Brown) to Kimball")
    with pytest.raises(ValueError):
        run(a.add_cta(dev, "cta:409", "1", now=at(8, 1)))     # already left Merchandise Mart
    with pytest.raises(KeyError):
        run(a.add_cta(dev, "cta:999", "4", now=at(8, 1)))     # not running

    run(a.check(at(8, 1, 40)))
    assert a.notifier.titles() == ["3 stops to Armitage"]
    run(a.check(at(8, 1, 50)))                                # too soon to ask Train Tracker again
    cta.at([("1", "Merchandise Mart", at(8, 0)), ("2", "Chicago", at(8, 2)), ("3", "Sedgwick", at(8, 4))],
           [("4", "Armitage", at(8, 12), False), ("5", "Diversey", at(8, 14), False)])
    run(a.check(at(8, 5)))                                    # next stop, and 6 min later than when set
    assert a.notifier.titles()[-1] == "Next stop: Armitage"
    assert w.told_delay == 360                                # the alert gave the new time
    cta.at([("3", "Sedgwick", at(8, 4))], [("4", "Armitage", at(8, 12), True), ("5", "Diversey", at(8, 14), False)])
    run(a.check(at(8, 11, 40)))
    assert a.notifier.titles()[-1] == "Now at Armitage"
    assert "CTA Train Tracker shows it arriving" in a.notifier.sent[-1][2]
    assert a.watches == {}                                    # done


def test_cta_delay_update_and_a_train_that_went_through_unseen(tracker, tmp_path):  # noqa: F811
    cta = FakeCta()
    a = StopAlerts(tracker, tmp_path, FakeNotifier(), cta)
    dev = a.device(PHONE, now=at(7, 0))
    a.update_settings(dev, ["arrived"], None)
    cta.at([], [("2", "Chicago", at(8, 2), False), ("4", "Armitage", at(8, 10), False)])
    w, _ = run(a.add_cta(dev, "cta:409", "4", now=at(8, 1)))
    cta.at([], [("2", "Chicago", at(8, 8), False), ("4", "Armitage", at(8, 16), False)])
    run(a.check(at(8, 1, 40)))
    assert a.notifier.titles() == ["Run #409 now due 6 min later"]
    assert "Due at Armitage about 8:16 AM (was 8:10 AM)" in a.notifier.sent[0][2]
    cta.at([("4", "Armitage", at(8, 16))], [("5", "Diversey", at(8, 18), False)])
    run(a.check(at(8, 17)))
    assert a.notifier.titles()[-1] == "Now at Armitage" and a.watches == {}


def test_cta_alert_is_dropped_once_the_run_is_gone(tracker, tmp_path):  # noqa: F811
    cta = FakeCta()
    a = StopAlerts(tracker, tmp_path, FakeNotifier(), cta)
    dev = a.device(PHONE, now=at(7, 0))
    cta.at([], [("4", "Armitage", at(8, 10), False)])
    run(a.add_cta(dev, "cta:409", "4", now=at(8, 1)))
    cta.running = False
    for i in range(4):
        assert a.watches
        run(a.check(at(8, 2 + i)))
    assert a.watches == {} and a.notifier.sent == []


# ---- Home Assistant ------------------------------------------------------------------------
def _ha(handler):
    return HomeAssistantNotifier("http://ha.local:8123/", "ha-token",
                                 client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_home_assistant_calls_the_devices_notify_service():
    seen = []

    def handler(request):
        seen.append((request.method, str(request.url), request.headers.get("authorization"),
                     json.loads(request.content) if request.content else None))
        return httpx.Response(200, json=[])

    n = _ha(handler)
    run(n.send("notify.mobile_app_pixel", "Next stop: Central", "Hi", tags=("train",)))
    method, url, auth, body = seen[0]
    assert (method, url, auth) == ("POST", "http://ha.local:8123/api/services/notify/mobile_app_pixel", "Bearer ha-token")
    assert body == {"title": "Next stop: Central", "message": "Hi",
                    "data": {"channel": "Next Stop", "priority": "high", "ttl": 0, "importance": "high"}}
    run(n.send("mobile_app_pixel", "Alert set", "x", urgent=False))
    assert seen[1][3]["data"] == {"channel": "Next Stop"}
    # No service picked, or one that isn't a name: nothing is sent, and it says why.
    for bad in ("", "../config", "notify.Bad Name"):
        with pytest.raises(RuntimeError, match="notify service"):
            run(n.send(bad, "t", "m"))
    assert len(seen) == 2


def test_home_assistant_refusing_the_token_says_so():
    with pytest.raises(RuntimeError, match="HOME_ASSISTANT_TOKEN"):
        run(_ha(lambda r: httpx.Response(401)).send("mobile_app_pixel", "t", "m"))


def test_home_assistant_service_list_puts_phones_first():
    services = [{"domain": "light", "services": {"turn_on": {}}},
                {"domain": "notify", "services": {"send_message": {}, "persistent_notification": {},
                                                  "family_tv": {}, "mobile_app_tablet": {}, "mobile_app_pixel": {}}}]
    assert run(_ha(lambda r: httpx.Response(200, json=services)).services()) == [
        "mobile_app_pixel", "mobile_app_tablet", "family_tv"]
    assert ha_service_name(" Notify.Mobile_App_X ") == "mobile_app_x" and ha_service_name("a/b") is None


def test_home_assistant_is_used_when_its_address_and_token_are_set(tmp_path):
    base = dict(api_token=None, config_dir=tmp_path, static_url="", published_url="", realtime_base="",
                realtime_interval=30, static_check_interval=300, port=8080)
    n = make_notifier(Settings(**base, home_assistant_url="http://ha:8123", home_assistant_token="t"))
    assert n.channel == "homeassistant" and n.describe() == "Home Assistant (ha:8123)"
    assert make_notifier(Settings(**base, home_assistant_url="http://ha:8123")).channel == "ntfy"  # no token
    assert make_notifier(Settings(**base, stop_alerts=False, home_assistant_url="http://ha:8123",
                                  home_assistant_token="t")) is None


def test_home_assistant_settings_from_the_environment(monkeypatch, tmp_path):
    from app.config import load_settings
    monkeypatch.setenv("HOME_ASSISTANT_URL", "http://ha.local:8123/")
    secret = tmp_path / "ha"
    secret.write_text("long-lived-token\n")
    monkeypatch.setenv("HOME_ASSISTANT_TOKEN_FILE", str(secret))
    s = load_settings()
    assert (s.home_assistant_url, s.home_assistant_token) == ("http://ha.local:8123", "long-lived-token")
    assert "long-lived-token" not in s.summary()
    monkeypatch.delenv("HOME_ASSISTANT_TOKEN_FILE")
    assert any("HOME_ASSISTANT_TOKEN" in w for w in load_settings().warnings)
    monkeypatch.setenv("HOME_ASSISTANT_URL", "ha.local")
    assert load_settings().home_assistant_url is None


def test_with_home_assistant_each_device_picks_its_service(tracker, tmp_path, monkeypatch):  # noqa: F811
    main, c = _app_with_fixture(tracker, tmp_path, monkeypatch, STOP_ALERTS="true")
    sa = main.app.state.stop_alerts
    sent = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json=[{"domain": "notify", "services": {"mobile_app_pixel": {}}}])
        sent.append((str(request.url).rsplit("/", 1)[-1], json.loads(request.content)["title"]))
        return httpx.Response(200, json=[])

    sa.notifier = _ha(handler)
    monkeypatch.setattr("app.stop_alerts.time.time", lambda: at(7, 50))
    phone = {"X-Device-Id": PHONE}
    r = c.get("/api/stop-alerts", headers=phone).json()
    assert r["channel"] == "homeassistant" and r["ha_service"] is None
    assert c.get("/api/stop-alerts/notify-services", headers=phone).json() == {
        "services": ["mobile_app_pixel"], "ha_service": None}
    # Before a service is picked, the test can't go anywhere and says so.
    r = c.post("/api/stop-alerts/test", headers=phone)
    assert r.status_code == 502 and "notify service" in r.json()["detail"]
    assert c.put("/api/stop-alerts/notify-service", json={"service": "bad name"}, headers=phone).status_code == 400
    r = c.put("/api/stop-alerts/notify-service", json={"service": "notify.mobile_app_pixel"}, headers=phone)
    assert r.json()["ha_service"] == "mobile_app_pixel"
    assert c.post("/api/stop-alerts/test", headers=phone).status_code == 200
    r = c.post("/api/stop-alerts", json={"trip_id": "t-0800", "stop_index": 2}, headers=phone).json()
    assert r["confirmation"] == "sent"
    assert sent == [("mobile_app_pixel", "Next Stop test"), ("mobile_app_pixel", "Alert set: Central")]
    # Remembered across restarts.
    assert StopAlerts(tracker, sa.devices_path.parent, None).devices[PHONE].ha_service == "mobile_app_pixel"


def test_the_service_list_is_only_for_home_assistant(tracker, tmp_path, monkeypatch):  # noqa: F811
    main, c = _app_with_fixture(tracker, tmp_path, monkeypatch, STOP_ALERTS="true")
    assert c.get("/api/stop-alerts/notify-services", headers={"X-Device-Id": PHONE}).status_code == 409
