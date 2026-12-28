"""Commute notifications, per device, through the same notifier as stop alerts:

  - Leave now: on workdays, "Leave by 7:04 for the 7:12" for the first train
    from home to work at or after the time you set (and work to home in the
    evening), LEAVE_LEAD minutes before you need to go. The time to leave
    follows the train's live time, so a late train means a later "leave by".
    A cancelled train is passed over for the next one, and the message says so.
  - Line news: a schedule-change alert from Metra on your commute's lines, and
    a cancelled train on the leg you're on now (home -> work before the switch
    time, work -> home after it), within the next CANCEL_AHEAD.

Home, work, workdays and the switch time come from the device's account; what each
device gets, and when, is its own (Device in stop_alerts.py). Each notification is
sent once: its key is remembered on the device. Line news isn't sent at night
(QUIET_FROM to QUIET_UNTIL); anything still current goes out in the morning.
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import TYPE_CHECKING, Callable

from .identity import as_user
from .stop_alerts import alert_text, station_alert_text
from .util import Repeating

if TYPE_CHECKING:
    from .stop_alerts import Device, StopAlerts

CHECK_EVERY = 60          # s
LEAVE_LEAD = 5 * 60       # s: the notification comes this long before you need to leave
LATE_OK = 10 * 60         # s: past the time you aim for, a leave alert is no use any more
CANCEL_AHEAD = 2 * 3600   # s: cancellations this far ahead on your leg
QUIET_FROM, QUIET_UNTIL = 23, 5  # local hours with no line news
MAX_NEWS = 3              # line-news notifications per device per check


class CommuteAlerts:
    def __init__(self, alerts: StopAlerts, profile: Callable[[], dict]):
        self.alerts, self.profile = alerts, profile
        self.tracker = alerts.tracker
        self.checks = Repeating(self.check, CHECK_EVERY, "commute notifications")

    # -- what's due --------------------------------------------------------------------
    def lines(self, p: dict) -> set[str]:
        """Your commute's lines: those serving both home and work, else home's."""
        by_station = {st["id"]: set(st["routes"]) for st in self.tracker.stations()}
        home = by_station.get(p.get("home_station") or "", set())
        work = by_station.get(p.get("work_station") or "", set())
        return (home & work) or home or work

    def leave_due(self, device: Device, p: dict, now: float) -> list[tuple[str, str, str]]:
        """Leave-now notifications due for this device: (key, title, message)."""
        s = self.tracker.static
        home, work = p.get("home_station"), p.get("work_station")
        if not s or not home or not work or home == work:
            return []
        local = datetime.fromtimestamp(now, s.tz)
        if local.weekday() not in p.get("work_days", []):
            return []
        legs = [("morning", home, work, device.leave_morning, device.walk_home),
                ("evening", work, home, device.leave_evening, device.walk_work)]
        out = []
        for name, frm, to, at, walk in legs:
            if not at:
                continue
            key = f"leave:{local.date().isoformat()}:{name}"
            if key in device.news_sent:
                continue
            h, m = map(int, at.split(":"))
            target = local.replace(hour=h, minute=m, second=0, microsecond=0).timestamp()
            walk_s = walk * 60
            # Only around the time you aim for: from early enough for a long walk, to a little after.
            if not target - walk_s - LEAVE_LEAD - 3600 <= now <= target + LATE_OK:
                continue
            try:
                # The board as of the time you aim for (if that's still to come), so a cancelled
                # train due then is listed, and can be named, even after its time.
                rows = self.tracker.departures(frm, limit=8, to=to, now=min(now, target - 60))["departures"]
            except KeyError:
                continue
            rows = [r for r in rows if r["scheduled"] >= target - 60]
            pick = next((r for r in rows if not r["cancelled"] and r["time"] > now + 60), None)
            if pick is None:
                continue
            cancelled = [r for r in rows[:rows.index(pick)] if r["cancelled"]]
            leave_at = pick["time"] - walk_s
            if now < leave_at - LEAVE_LEAD:
                continue
            fmt = self.alerts.clock
            title = "Leave now" if now >= leave_at - 30 else f"Leave by {fmt(leave_at)}"
            train = f" (#{pick['train']})" if pick.get("train") else ""
            body = f"For the {fmt(pick['scheduled'])}{train} from {self.tracker.station_label(frm)} " \
                   f"to {self.tracker.station_label(to)}"
            delay = pick.get("delay")
            if (pick.get("live") or pick.get("tracking")) and delay and delay >= 60:
                body += f", running {round(delay / 60)} min late: it leaves about {fmt(pick['time'])}"
            body += f". {walk} min to the station."
            if cancelled:
                body += " " + " ".join(f"The {fmt(c['scheduled'])} is cancelled." for c in cancelled)
            out.append((key, title, body))
        return out

    def line_news(self, device: Device, p: dict, now: float) -> list[tuple[str, str, str]]:
        """Line-news notifications due for this device: (key, title, message)."""
        s = self.tracker.static
        if not s or not device.line_news or not p.get("home_station"):
            return []
        hour = datetime.fromtimestamp(now, s.tz).hour
        if hour >= QUIET_FROM or hour < QUIET_UNTIL:
            return []
        out = []
        mine = self.lines(p)
        for a in self.tracker.alerts(now):
            key = f"alert:{a['id']}"
            if key in device.news_sent:
                continue
            lines = ", ".join(r["short_name"] for r in a["routes"] if r["id"] in mine)
            at = [x for x in (p.get("home_station"), p.get("work_station")) if x and x in a["station_ids"]]
            if a["schedule_change"] and lines:
                out.append((key, f"{lines}: {a['header']}", alert_text(a)))
            elif at:
                out.append((key, *station_alert_text(self.tracker, at[0], a)))
        leg = p.get("leg") or {}
        if leg.get("leg") in ("to_work", "to_home") and leg.get("to"):
            try:
                rows = self.tracker.departures(leg["from"], limit=8, to=leg["to"], now=now)["departures"]
            except KeyError:
                rows = []
            for r in rows:
                day = datetime.fromtimestamp(r["scheduled"], s.tz).date().isoformat()
                key = f"cancel:{day}:{r['trip_id']}"
                if not r["cancelled"] or r["scheduled"] - now > CANCEL_AHEAD or key in device.news_sent:
                    continue
                due = self.alerts.clock(r["scheduled"])
                train = f" #{r['train']}" if r.get("train") else ""
                reason = f" {r['delay_reason']}." if r.get("delay_reason") else ""
                out.append((key, f"Cancelled: the {due}{train}",
                            f"The {due} from {self.tracker.station_label(leg['from'])} to "
                            f"{self.tracker.station_label(leg['to'])} is cancelled.{reason}"))
        return out[:MAX_NEWS]

    # -- sending -----------------------------------------------------------------------
    async def check(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        if self.alerts.notifier is None or self.tracker.static is None:
            return
        devices = [d for d in self.alerts.devices.values() if d.line_news or d.leave_morning or d.leave_evening]
        profiles: dict[str | None, dict] = {}
        changed = False
        for device in devices:
            # Each account's own home/work (None: the owner's).
            if device.user not in profiles:
                with as_user(device.user):
                    profiles[device.user] = self.profile()
            p = profiles[device.user]
            changed |= self.alerts.forget_old_news(device, now)
            for key, title, message in self.leave_due(device, p, now) + self.line_news(device, p, now):
                kind = key.split(":", 1)[0]
                error = await self.alerts.deliver("Commute notification", device, title, message,
                                                  "runner" if kind == "leave" else "warning", urgent=kind != "alert")
                if error is None:  # otherwise it's tried again next check
                    device.news_sent[key] = now
                    changed = True
        if changed:
            self.alerts.update_device(device)
