"""Commute notifications, per device, through the same notifier as stop alerts:

  - Leave now: on workdays, "Leave by 7:04 for the 7:12" for the first train
    from home to work at or after the time you set (and work to home in the
    evening), LEAVE_LEAD minutes before you need to go. The time to leave
    follows the train's live time, so a late train means a later "leave by".
    A cancelled train is passed over for the next one, and the message says so.
  - Line news: a schedule-change alert from Metra on your commute's lines, and
    a cancelled train on the leg you're on now (home -> work before the switch
    time, work -> home after it), within the next CANCEL_AHEAD.

Home, work, workdays and the switch time are the commute profile of the
device's account (Settings → Home and work). What each device gets,
and when, is its own (Device.leave_morning etc. in stop_alerts.py). Each
notification is sent once: its key is remembered on the device for two days.
Line news isn't sent at night (QUIET_FROM to QUIET_UNTIL); anything still
current goes out in the morning.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import TYPE_CHECKING, Callable

from .identity import as_user

if TYPE_CHECKING:
    from .stop_alerts import Device, StopAlerts

log = logging.getLogger("metra.commute_alerts")

CHECK_EVERY = 60          # s
LEAVE_LEAD = 5 * 60       # s: the notification comes this long before you need to leave
LATE_OK = 10 * 60         # s: past the time you aim for, a leave alert is no use any more
CANCEL_AHEAD = 2 * 3600   # s: cancellations this far ahead on your leg
QUIET_FROM, QUIET_UNTIL = 23, 5  # local hours with no line news
KEEP_SENT = 2 * 86400
MAX_NEWS = 3              # line-news notifications per device per check


def _hm(value: str) -> tuple[int, int]:
    h, m = value.split(":")
    return int(h), int(m)


class CommuteAlerts:
    def __init__(self, alerts: StopAlerts, profile: Callable[[], dict]):
        self.alerts, self.profile = alerts, profile
        self.tracker = alerts.tracker
        self._task: asyncio.Task | None = None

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
            h, m = _hm(at)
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
            cancelled = []
            pick = None
            for r in rows:
                if r["cancelled"]:
                    cancelled.append(r)
                elif r["time"] > now + 60:
                    pick = r
                    break
            if pick is None:
                continue
            leave_at = pick["time"] - walk_s
            if now < leave_at - LEAVE_LEAD:
                continue
            fmt = self.alerts._fmt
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
        places = [x for x in (p.get("home_station"), p.get("work_station")) if x]
        for a in self.tracker.alerts(now):
            routes = [r for r in a["routes"] if r["id"] in mine]
            key = f"alert:{a['id']}"
            if key in device.news_sent:
                continue
            text = a["description"] if a["description"] and a["description"] != a["header"] else ""
            at = [x for x in places if x in a.get("station_ids", ())]
            if a["schedule_change"] and routes:
                names = ", ".join(r["short_name"] for r in routes)
                out.append((key, f"{names}: {a['header']}", (text[:400] or a["header"]) + " (Metra alert)"))
            elif at:
                # At your own station: an elevator out, an entrance closed, a platform moved...
                name = self.tracker.station_label(at[0])
                head = a["header"] if a["header"].lower().startswith(name.lower()) else f"At {name}: {a['header']}"
                out.append((key, head,
                            (text[:400] or a["header"]) + " (Metra alert)"))
        leg = p.get("leg") or {}
        if leg.get("leg") in ("to_work", "to_home") and leg.get("to"):
            try:
                rows = self.tracker.departures(leg["from"], limit=8, to=leg["to"], now=now)["departures"]
            except KeyError:
                rows = []
            fmt = self.alerts._fmt
            for r in rows:
                day = datetime.fromtimestamp(r["scheduled"], s.tz).date().isoformat()
                key = f"cancel:{day}:{r['trip_id']}"
                if not r["cancelled"] or r["scheduled"] - now > CANCEL_AHEAD or key in device.news_sent:
                    continue
                train = f" #{r['train']}" if r.get("train") else ""
                reason = f" {r['delay_reason']}." if r.get("delay_reason") else ""
                out.append((key, f"Cancelled: the {fmt(r['scheduled'])}{train}",
                            f"The {fmt(r['scheduled'])} from {self.tracker.station_label(leg['from'])} to "
                            f"{self.tracker.station_label(leg['to'])} is cancelled.{reason}"))
        return out[:MAX_NEWS]

    # -- sending -----------------------------------------------------------------------
    async def check(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        notifier = self.alerts.notifier
        if notifier is None or self.tracker.static is None:
            return
        devices = [d for d in self.alerts.devices.values() if d.line_news or d.leave_morning or d.leave_evening]
        if not devices:
            return
        profiles: dict[str | None, dict] = {}
        changed = False
        for device in devices:
            # Each account's own home/work (None: the owner's).
            if device.user not in profiles:
                with as_user(device.user):
                    profiles[device.user] = self.profile()
            p = profiles[device.user]
            for key, sent_at in list(device.news_sent.items()):
                if now - sent_at > KEEP_SENT:
                    del device.news_sent[key]
                    changed = True
            for key, title, message in self.leave_due(device, p, now) + self.line_news(device, p, now):
                urgent = key.startswith("leave:") or key.startswith("cancel:")
                try:
                    await notifier.send(self.alerts.address(device), title, message,
                                        tags=("runner",) if key.startswith("leave:") else ("warning",), urgent=urgent)
                except Exception as exc:  # noqa: BLE001  (not marked sent: tried again next check)
                    log.warning("Commute notification not sent: %s", str(exc) or exc.__class__.__name__)
                    continue
                log.info("Commute notification sent: %s", title)
                device.news_sent[key] = now
                changed = True
        if changed:
            with self.alerts._lock:
                self.alerts._save_devices()

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(CHECK_EVERY)
            try:
                await self.check()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Checking commute notifications failed")

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="commute-alerts")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
