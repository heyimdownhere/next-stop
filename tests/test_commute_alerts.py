"""Commute notifications: leave now, and news on your lines."""

from __future__ import annotations

from google.transit import gtfs_realtime_pb2 as pb

from app.commute_alerts import CommuteAlerts
from app.stop_alerts import StopAlerts
from tests.test_stop_alerts import PHONE, FakeNotifier, at, run
from tests.test_tracker import _alert, _app_with_fixture, _apply, _tu, tracker  # noqa: F401  (fixture)

# t-0800: Alpha 8:00 → Central 8:40 (L1); u-0815: Alpha 8:15 → Central 8:55 (L2);
# t-0830: Alpha 8:30 → Central 9:10 (L1). Home Alpha, work Central.
PROFILE = {"home_station": "A", "work_station": "C", "home_dest": None, "work_days": [0, 1, 2, 3, 4],
           "switch_time": "12:00", "leg": {"leg": "to_work", "from": "A", "to": "C"}}


def _setup(tracker, tmp_path, **commute):  # noqa: F811
    a = StopAlerts(tracker, tmp_path, FakeNotifier())
    dev = a.device(PHONE, now=at(6, 0))
    a.update_commute(dev, commute)
    return a, dev, CommuteAlerts(a, lambda: PROFILE)


def test_leave_now_comes_5_min_before_you_need_to_go(tracker, tmp_path):  # noqa: F811
    a, dev, c = _setup(tracker, tmp_path, leave_morning="08:00", walk_home=10)
    run(c.check(at(7, 40)))
    assert a.notifier.sent == []
    run(c.check(at(7, 46)))
    to, title, msg = a.notifier.sent[0]
    assert to == dev.topic and title == "Leave by 7:50 AM"
    assert msg == "For the 8:00 AM from Alpha to Central. 10 min to the station."
    run(c.check(at(7, 50)))
    assert len(a.notifier.sent) == 1                       # once a day


def test_leave_now_follows_a_late_train(tracker, tmp_path):  # noqa: F811
    _apply(tracker, [_tu("t-0800", [("A", 300)])])
    a, dev, c = _setup(tracker, tmp_path, leave_morning="08:00", walk_home=10)
    run(c.check(at(7, 47)))
    assert a.notifier.sent == []                           # it leaves at 8:05: go by 7:55
    run(c.check(at(7, 50)))
    assert a.notifier.titles() == ["Leave by 7:55 AM"]
    assert "running 5 min late: it leaves about 8:05 AM" in a.notifier.sent[0][2]


def test_leave_now_skips_a_cancelled_train(tracker, tmp_path):  # noqa: F811
    _apply(tracker, [_tu("t-0800", [], relationship=pb.TripDescriptor.CANCELED)])
    a, dev, c = _setup(tracker, tmp_path, leave_morning="08:00", walk_home=10)
    run(c.check(at(8, 1)))
    assert a.notifier.titles() == ["Leave by 8:05 AM"]
    assert a.notifier.sent[0][2].startswith("For the 8:15 AM from Alpha")
    assert a.notifier.sent[0][2].endswith("The 8:00 AM is cancelled.")


def test_no_leave_now_on_days_off_or_when_off(tracker, tmp_path):  # noqa: F811
    a, dev, c = _setup(tracker, tmp_path, leave_morning="08:00")
    PROFILE["work_days"] = [5, 6]
    try:
        run(c.check(at(7, 46)))
    finally:
        PROFILE["work_days"] = [0, 1, 2, 3, 4]
    a.update_commute(dev, {"leave_morning": None})
    run(c.check(at(7, 46)))
    assert a.notifier.sent == []


def test_line_news_schedule_changes_and_cancellations(tracker, tmp_path):  # noqa: F811
    _apply(tracker, [_tu("t-0830", [], relationship=pb.TripDescriptor.CANCELED)],
           [_alert("sc1", None, "Extra trains Saturday for the parade", route_id="L1"),
            _alert("sc2", None, "Extra trains on Line Two", route_id="L2"),
            _alert("d1", None, "Signal problems", route_id="L1")])            # not a schedule change
    a, dev, c = _setup(tracker, tmp_path, line_news=True)
    assert c.lines(PROFILE) == {"L1", "L2"}
    run(c.check(at(7, 50)))
    titles = a.notifier.titles()
    assert "L1: Extra trains Saturday for the parade" in titles
    assert "Cancelled: the 8:30 AM" in titles
    assert "L2: Extra trains on Line Two" in titles        # L2 also runs Alpha → Central
    assert not any("Signal" in t for t in titles)
    n = len(a.notifier.sent)
    run(c.check(at(7, 55)))
    assert len(a.notifier.sent) == n                       # each once


def test_line_news_is_off_by_default_and_quiet_at_night(tracker, tmp_path):  # noqa: F811
    _apply(tracker, [], [_alert("sc1", None, "Extra trains Saturday", route_id="L1")])
    a, dev, c = _setup(tracker, tmp_path)
    run(c.check(at(7, 50)))
    assert a.notifier.sent == []
    a.update_commute(dev, {"line_news": True})
    run(c.check(at(23, 30)))
    assert a.notifier.sent == []


def test_api(tracker, tmp_path, monkeypatch):  # noqa: F811
    main, c = _app_with_fixture(tracker, tmp_path, monkeypatch, STOP_ALERTS="true")
    phone = {"X-Device-Id": PHONE}
    r = c.get("/api/stop-alerts", headers=phone).json()
    assert r["commute"] == {"leave_morning": None, "leave_evening": None, "walk_home": 10, "walk_work": 10,
                            "line_news": False}
    r = c.put("/api/stop-alerts/commute", json={"leave_morning": "7:05", "walk_home": 12, "line_news": True},
              headers=phone).json()
    assert r["commute"]["leave_morning"] == "07:05" and r["commute"]["walk_home"] == 12 and r["commute"]["line_news"]
    assert c.put("/api/stop-alerts/commute", json={"leave_evening": "25:00"}, headers=phone).status_code == 400
    assert c.put("/api/stop-alerts/commute", json={"walk_work": 0}, headers=phone).status_code == 422
    r = c.put("/api/stop-alerts/commute", json={"leave_morning": ""}, headers=phone).json()
    assert r["commute"]["leave_morning"] is None and r["commute"]["walk_home"] == 12


def _stop_alert(aid, header, stop_id):
    e = pb.FeedEntity(id=aid)
    e.alert.header_text.translation.add(text=header, language="en")
    e.alert.effect = pb.Alert.ACCESSIBILITY_ISSUE
    e.alert.informed_entity.add().stop_id = stop_id
    return e


def test_alerts_at_your_own_stations(tracker, tmp_path):  # noqa: F811
    """An alert naming your home or work station (an elevator, an entrance) is
    line news for you, whatever line it's filed under; one at another station isn't."""
    _apply(tracker, [], [_stop_alert("e1", "Alpha elevator out of service", "A"),
                         _stop_alert("e2", "Bravo entrance closed", "B")])
    assert [a["station_ids"] for a in tracker.alerts()] == [["A"], ["B"]]
    a, dev, c = _setup(tracker, tmp_path, line_news=True)
    run(c.check(at(7, 50)))
    titles = a.notifier.titles()
    assert "Alpha elevator out of service" in titles     # already says where: not "At Alpha: Alpha ..."
    assert not any("Bravo" in t for t in titles)          # not your station
    n = len(a.notifier.sent)
    run(c.check(at(7, 55)))
    assert len(a.notifier.sent) == n                      # once


def test_alert_at_the_stop_a_stop_alert_is_set_for(tracker, tmp_path):  # noqa: F811
    """An alert naming the stop you set 🔔 for is sent once, with the stop alerts;
    Line news doesn't send it again when that stop is also work."""
    _apply(tracker, [], [_stop_alert("e1", "Elevator out of service", "B"),
                         _stop_alert("e2", "Alpha entrance closed", "A")])
    a, dev, _ = _setup(tracker, tmp_path, line_news=True)
    c = CommuteAlerts(a, lambda: {**PROFILE, "home_station": "C", "work_station": "B"})
    a.add(dev, "t-0800", 1, now=at(7, 45))                   # 🔔 for Bravo
    run(a.check(at(7, 50)))
    assert a.notifier.titles() == ["At Bravo: Elevator out of service"]
    assert a.notifier.sent[0][2] == "Elevator out of service (Metra alert)"
    run(a.check(at(7, 51)))
    run(c.check(at(7, 52)))                                  # Bravo is work here too
    assert a.notifier.titles().count("At Bravo: Elevator out of service") == 1
    assert not any("Alpha" in t for t in a.notifier.titles())  # not your stop
    # Remembered across a restart, like Line news.
    again = StopAlerts(tracker, tmp_path, FakeNotifier())
    run(again.check(at(7, 53)))
    assert again.notifier.sent == []


def test_no_stop_alert_station_news_without_an_alert_there(tracker, tmp_path):  # noqa: F811
    _apply(tracker, [], [_stop_alert("e2", "Alpha entrance closed", "A")])
    a, dev, _ = _setup(tracker, tmp_path)
    a.add(dev, "t-0800", 1, now=at(7, 45))
    run(a.check(at(7, 50)))
    assert a.notifier.sent == []
