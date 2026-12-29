"""Stop alerts: a phone notification as your train nears your stop.

You pick a train and the stop you're getting off at (the bell next to a stop in
a train's list of stops). The server then watches that train with the same live
data the boards use, and sends, as each device chooses:

  - "previous": when the train leaves the stop before yours,
  - "stops":    when it's N stops from yours, and again as it leaves each one after,
  - "minutes":  when it's about N minutes from your stop,
  - "arrived":  when the live data shows the train at your station,
  - "delays":   when it's DELAY_STEP or more later (or earlier) than you were last told,

and, once, any Metra alert naming your stop (an elevator out, an entrance closed).

CTA 'L' trains have the trip id "cta:<run>". Their stops are matched by station,
since a CTA train's list of stops shrinks as it goes, and their "delay" is how much
later the train is due at your stop than when the alert was set.

The app makes a device id once (a fingerprint of the browser), keeps it, and sends
it as X-Device-Id. The server gives each device its own random ntfy topic; a device
only sees, and only hears about, its own alerts.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from zoneinfo import ZoneInfo

import httpx2 as httpx
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from .cta_live import TrainTrackerError
from .identity import current_user, user_key
from .util import Repeating, atomic_write, haversine_m as distance_m, json_response as _json

if TYPE_CHECKING:
    from .config import Settings
    from .cta import CtaTracker
    from .tracker import Tracker

CHICAGO = ZoneInfo("America/Chicago")

log = logging.getLogger("metra.stop_alerts")

ALERT_KINDS = ("previous", "stops", "minutes", "arrived")
DEFAULT_ALERTS = ["previous", "minutes"]
# What the "when" setting of the first version meant.
WHEN_TO_ALERTS = {"both": ["previous", "minutes"], "previous": ["previous"], "minutes": ["minutes"]}
# What a device chooses, and one alert can override; and its commute notifications.
SETTINGS = ("alerts", "minutes", "stops", "delays")
COMMUTE_SETTINGS = ("leave_morning", "leave_evening", "walk_home", "walk_work", "line_news")
ARRIVE_RADIUS = 200       # m: a train this close to the station is there (as the GPS estimates use)
ARRIVE_FIX_AGE = 120      # s: an older GPS fix says nothing about arriving now
ARRIVE_LATE = 120         # s: with no position, an arrival time this far past still counts
MAX_MINUTES = 30
MAX_STOPS = 10
DELAY_STEP = 300          # s: a delay change this big is news
CTA_EVERY = 30            # s between Train Tracker looks at a watched CTA train
CTA_MISSES = 4            # looks in a row without the run before a CTA alert is dropped
CTA_PREFIX = "cta:"
CHECK_EVERY = 15          # seconds between looks at the watched trains
RETRY_AFTER = 30          # seconds before a failed notification is tried again
MAX_WATCHES = 20          # per device
MAX_DEVICES = 200
GIVE_UP_AFTER = 6 * 3600  # a watch older than this is dropped, whatever happened
NEWS_KEEP = 2 * 86400     # s: an alert told to a device isn't told again for this long
SEND_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
DEVICE_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
# A signed-in account has one device, whatever phone or computer it uses, so its
# alerts and topic follow it. Its id is this plus identity.user_key(email); no
# browser can ask for such an id with X-Device-Id.
ACCOUNT_PREFIX = "acct-"
TOPIC_PREFIX = "nextstop-"


def new_topic() -> str:
    """A topic nobody can guess: on ntfy, knowing the topic is all it takes to read it."""
    return TOPIC_PREFIX + secrets.token_urlsafe(18)  # 144 random bits


# ---- where notifications go ---------------------------------------------------------------
class Notifier:
    """Sends one notification to one device. `send` raises if it didn't go."""

    channel = "none"
    name = ""
    setting = ""

    def __init__(self, url: str, token: str | None = None, client: httpx.AsyncClient | None = None):
        self.url, self.token = url.rstrip("/"), token
        self.host = self.url.split("://", 1)[-1]
        self._client = client

    def describe(self) -> str:
        return f"{self.name} ({self.host})"

    def subscribe_info(self, topic: str) -> dict:
        """What a device needs to start receiving its notifications."""
        return {}

    async def _request(self, method: str, path: str = "", **kw) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        if self._client is not None:
            r = await self._client.request(method, self.url + path, headers=headers, **kw)
        else:
            async with httpx.AsyncClient(timeout=SEND_TIMEOUT, follow_redirects=False) as client:
                r = await client.request(method, self.url + path, headers=headers, **kw)
        if r.status_code in (401, 403):
            raise RuntimeError(f"{self.name} refused it (HTTP {r.status_code}): check {self.setting}")
        r.raise_for_status()
        return r

    async def send(self, to: str, title: str, message: str, *, tags: tuple[str, ...] = (),
                   urgent: bool = True) -> None:
        raise NotImplementedError


class NtfyNotifier(Notifier):
    """ntfy (https://ntfy.sh or your own ntfy server). `to` is the device's topic."""

    channel = name = "ntfy"
    setting = "NTFY_TOKEN"

    def subscribe_info(self, topic: str) -> dict:
        return {"server": self.url, "topic": topic,
                "web_url": f"{self.url}/{topic}",
                # Opens the ntfy app (Android) straight on "subscribe to this topic".
                "app_url": f"ntfy://{self.host}/{topic}"}

    async def send(self, to: str, title: str, message: str, *, tags: tuple[str, ...] = (),
                   urgent: bool = True) -> None:
        # JSON publishing (POST to the server's root) keeps titles with any
        # characters out of HTTP headers, and the topic out of the logged address.
        await self._request("POST", json={"topic": to, "title": title, "message": message,
                                          "tags": list(tags), "priority": 5 if urgent else 3})


# A Home Assistant notify service's name: "mobile_app_pixel_8" (notify.mobile_app_pixel_8).
HA_SERVICE = re.compile(r"^[a-z0-9_]{1,80}$")


def ha_service_name(raw: str | None) -> str | None:
    """'notify.mobile_app_x' or 'mobile_app_x' -> 'mobile_app_x'; None if it isn't a valid name."""
    name = (raw or "").strip().lower().removeprefix("notify.")
    return name if HA_SERVICE.match(name) else None


class HomeAssistantNotifier(Notifier):
    """Home Assistant's notify services (the companion app on each phone).
    `to` is the device's service name, e.g. "mobile_app_pixel_8"."""

    channel = "homeassistant"
    name = "Home Assistant"
    setting = "HOME_ASSISTANT_TOKEN"
    # Not phones: these don't reach a person's pocket.
    NOT_PHONES = {"send_message", "persistent_notification", "notify"}

    async def services(self) -> list[str]:
        """The notify services Home Assistant has, phones (mobile_app_...) first."""
        r = await self._request("GET", "/api/services")
        names = {n for d in r.json() if isinstance(d, dict) and d.get("domain") == "notify"
                 for n in (d.get("services") or {}) if HA_SERVICE.match(n) and n not in self.NOT_PHONES}
        return sorted(names, key=lambda n: (not n.startswith("mobile_app_"), n))

    async def send(self, to: str, title: str, message: str, *, tags: tuple[str, ...] = (),
                   urgent: bool = True) -> None:
        service = ha_service_name(to)
        if not service:
            raise RuntimeError("No Home Assistant notify service picked for this device (Settings → Stop alerts)")
        # The companion app's options: its own channel on Android, and for an
        # alert about your stop, delivered at once even if the phone is dozing.
        data: dict = {"channel": "Next Stop"}
        if urgent:
            data.update(priority="high", ttl=0, importance="high")
        await self._request("POST", f"/api/services/notify/{service}",
                            json={"title": title, "message": message, "data": data})


def make_notifier(settings: Settings) -> Notifier | None:
    """The configured notifier, or None when stop alerts are turned off."""
    if not settings.stop_alerts:
        return None
    if settings.home_assistant_url and settings.home_assistant_token:
        return HomeAssistantNotifier(settings.home_assistant_url, settings.home_assistant_token)
    return NtfyNotifier(settings.ntfy_url, settings.ntfy_token)


def alert_text(a: dict) -> str:
    text = a["description"] if a["description"] != a["header"] else ""
    return (text[:400] or a["header"]) + " (Metra alert)"


def station_alert_text(tracker: Tracker, station_id: str, a: dict) -> tuple[str, str]:
    """(title, message) for a Metra alert naming a station: an elevator out, an
    entrance closed, a platform moved. Used for your stop and for home/work."""
    name = tracker.station_label(station_id)
    # Metra's alerts often start with the station's name already.
    title = a["header"] if a["header"].lower().startswith(name.lower()) else f"At {name}: {a['header']}"
    return title, alert_text(a)


# ---- devices and the trains they watch ----------------------------------------------------
@dataclass
class Device:
    id: str
    topic: str
    created_at: float
    alerts: list[str] = field(default_factory=lambda: list(DEFAULT_ALERTS))  # some of ALERT_KINDS
    minutes: int = 3
    stops: int = 3                    # "stops": start this many stops from yours
    delays: bool = True               # delay updates
    last_seen: float = 0.0
    # Commute notifications (commute_alerts.py): leave-now times ("HH:MM", the
    # earliest train you aim for), minutes to walk to each station, line news,
    # and what has been sent (key -> when).
    leave_morning: str | None = None
    leave_evening: str | None = None
    walk_home: int = 10
    walk_work: int = 10
    line_news: bool = False
    news_sent: dict[str, float] = field(default_factory=dict)
    # With Home Assistant: this device's notify service ("mobile_app_pixel_8").
    ha_service: str | None = None
    # The email of a signed-in account; None: one of the owner's browsers.
    user: str | None = None


@dataclass
class Watch:
    id: str
    device_id: str
    trip_id: str
    stop_index: int   # position in the train's list of stops (a line can pass a station twice)
    station_id: str | None
    stop_name: str
    created_at: float
    sent: list[str] = field(default_factory=list)  # "previous", "minutes", "stops:3", ...
    last_error: str | None = None
    last_try: float = 0.0
    told_delay: int | None = None     # the delay (s) last told, or at the start; None: on time
    # This alert's own settings; None: the device's.
    alerts: list[str] | None = None
    minutes: int | None = None
    stops: int | None = None
    delays: bool | None = None
    # CTA: what the train is and when it was due at the stop when set (for the
    # delay), the latest due time, and looks in a row that didn't find the run.
    info: dict | None = None
    base_eta: float | None = None
    eta: float | None = None
    misses: int = 0
    last_look: float = 0.0

    @property
    def cta(self) -> bool:
        return self.trip_id.startswith(CTA_PREFIX)

    @property
    def own(self) -> dict:
        """This alert's own settings, where it has them."""
        return {k: v for k in SETTINGS if (v := getattr(self, k)) is not None}


def _given(alerts: list[str] | None, minutes: int | None, stops: int | None, delays: bool | None) -> dict:
    """The settings that are given (not None). ValueError for no alert at all."""
    if alerts is not None:
        alerts = [k for k in ALERT_KINDS if k in alerts]
        if not alerts:
            raise ValueError("Pick at least one alert.")
    return {k: v for k, v in zip(SETTINGS, (alerts, minutes, stops, delays)) if v is not None}


class StopAlerts:
    def __init__(self, tracker: Tracker, config_dir: Path, notifier: Notifier | None,
                 cta: CtaTracker | None = None):
        self.tracker, self.notifier, self.cta = tracker, notifier, cta
        self.path = config_dir / "stop-alerts.json"
        self.devices_path = config_dir / "stop-alert-devices.json"
        self._lock = threading.Lock()
        self.devices: dict[str, Device] = {d.id: d for d in self._read(self.devices_path, Device)}
        self.watches: dict[str, Watch] = {w.id: w for w in self._read(self.path, Watch)
                                          if w.device_id in self.devices}
        self._checks = Repeating(self.check, CHECK_EVERY, "stop alerts")

    # -- saving -------------------------------------------------------------------------
    @staticmethod
    def _read(path: Path, cls) -> list:
        try:
            rows = json.loads(path.read_text())
            for r in rows:
                if "alerts" not in r and r.get("when") in WHEN_TO_ALERTS:  # a device of the first version
                    r["alerts"] = list(WHEN_TO_ALERTS[r["when"]])
            names = {f.name for f in fields(cls)}
            return [cls(**{k: v for k, v in r.items() if k in names}) for r in rows]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, TypeError, KeyError) as exc:
            log.warning("Ignoring unreadable %s: %s", path.name, exc)
            return []

    def _write(self, path: Path, rows: dict) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(path, json.dumps([asdict(r) for r in rows.values()], indent=2).encode())
        except OSError as exc:
            log.warning("Could not save %s: %s", path.name, exc)

    def _save(self) -> None:
        self._write(self.path, self.watches)

    def save_devices(self) -> None:
        self._write(self.devices_path, self.devices)

    # -- devices ------------------------------------------------------------------------
    def device(self, device_id: str, now: float | None = None) -> Device:
        """The device with this id, made (with its own new topic) the first time
        it's seen. ValueError for an id that isn't one the app makes."""
        if not DEVICE_ID.match(device_id or "") or device_id.startswith(ACCOUNT_PREFIX):
            raise ValueError("Missing or malformed device id")
        return self._device(device_id, None, now)

    def account_device(self, email: str, now: float | None = None) -> Device:
        """A signed-in account's device (one per account), made the first time."""
        return self._device(ACCOUNT_PREFIX + user_key(email), email.strip().lower(), now)

    def _device(self, device_id: str, user: str | None, now: float | None) -> Device:
        now = time.time() if now is None else now
        with self._lock:
            d = self.devices.get(device_id)
            if d is None:
                if len(self.devices) >= MAX_DEVICES:
                    self._forget_oldest_device()
                d = Device(id=device_id, topic=new_topic(), created_at=now, last_seen=now, user=user)
                self.devices[device_id] = d
                self.save_devices()
                log.info("New %s for stop alerts (%d in all)", "account" if user else "device", len(self.devices))
            elif now - d.last_seen > 86400:  # once a day is plenty for "last seen"
                d.last_seen = now
                self.save_devices()
            return d

    def _forget_oldest_device(self) -> None:
        busy = {w.device_id for w in self.watches.values()}
        # An account's device is never dropped: its topic is the one its phone follows.
        idle = [d for d in self.devices.values() if d.id not in busy and d.user is None]
        if not idle:
            raise ValueError("Too many devices have stop alerts set; try again later.")
        del self.devices[min(idle, key=lambda d: d.last_seen).id]

    def update_device(self, device: Device, **changes) -> Device:
        with self._lock:
            for k, v in changes.items():
                setattr(device, k, v)
            self.save_devices()
        return device

    def set_ha_service(self, device: Device, raw: str | None) -> Device:
        """Pick this device's Home Assistant notify service (None or "" clears it)."""
        name = ha_service_name(raw) if raw else None
        if raw and not name:
            raise ValueError("A notify service is a name like mobile_app_pixel_8")
        return self.update_device(device, ha_service=name)

    def new_topic_for(self, device: Device) -> Device:
        """Give a device a fresh topic (e.g. if the old one was shared by mistake)."""
        return self.update_device(device, topic=new_topic())

    def update_settings(self, device: Device, alerts: list[str] | None, minutes: int | None,
                        stops: int | None = None, delays: bool | None = None) -> Device:
        return self.update_device(device, **_given(alerts, minutes, stops, delays))

    def _mine(self, device: Device, watch_id: str) -> Watch:
        """KeyError if it isn't this device's alert."""
        w = self.watches[watch_id]
        if w.device_id != device.id:
            raise KeyError(watch_id)
        return w

    def update_watch(self, device: Device, watch_id: str, alerts: list[str] | None = None,
                     minutes: int | None = None, stops: int | None = None, delays: bool | None = None,
                     reset: bool = False) -> Watch:
        """Give one alert its own settings (only the ones given change), or `reset`
        it to the device's. KeyError if it isn't this device's alert."""
        changes = {**(dict.fromkeys(SETTINGS) if reset else {}), **_given(alerts, minutes, stops, delays)}
        with self._lock:
            w = self._mine(device, watch_id)
            for k, v in changes.items():
                setattr(w, k, v)
            self._save()
        return w

    @staticmethod
    def settings_view(dev: Device) -> dict:
        return {k: getattr(dev, k) for k in SETTINGS}

    # -- adding and removing ------------------------------------------------------------
    def _set(self, w: Watch) -> Watch:
        """Keep a new watch, in place of any for the same train and stop."""
        with self._lock:
            mine = [o for o in self.watches.values() if o.device_id == w.device_id]
            same = [o for o in mine if o.trip_id == w.trip_id and
                    (o.station_id == w.station_id if w.cta else o.stop_index == w.stop_index)]
            for o in same:
                del self.watches[o.id]
            if len(mine) - len(same) >= MAX_WATCHES:
                raise ValueError(f"At most {MAX_WATCHES} stop alerts at once; cancel one first.")
            self.watches[w.id] = w
            self._save()
        return w

    def add(self, device: Device, trip_id: str, stop_index: int, now: float | None = None) -> Watch:
        """Watch `trip_id` for its stop number `stop_index`, for this device. A train
        can have alerts at several of its stops."""
        now = time.time() if now is None else now
        d = self.tracker.trip_detail(trip_id, now)  # KeyError: unknown train
        if not 0 < stop_index < len(d["stops"]):
            raise ValueError("Pick a stop after the train's first stop.")
        st = d["stops"][stop_index]
        if d["cancelled"]:
            raise ValueError("This train is cancelled.")
        if st["skipped"]:
            raise ValueError(f"This train won't stop at {st['name']}.")
        if st["passed"] or st["time"] < now - 60:
            raise ValueError(f"This train has already been to {st['name']}.")
        w = self._set(Watch(id=secrets.token_hex(6), device_id=device.id, trip_id=trip_id, stop_index=stop_index,
                            station_id=st["station_id"], stop_name=st["name"], created_at=now,
                            told_delay=self._live_delay(d)))
        log.info("Stop alert set: train %s, before %s", d["train"] or trip_id, st["name"])
        return w

    async def cta_detail(self, run: str, now: float) -> dict:
        """A running CTA train in the shape of Metra's trip_detail: the stops it
        has left (passed) and the ones ahead with Train Tracker's due times.
        KeyError if the run isn't running."""
        if self.cta is None or not self.cta.loaded:
            raise KeyError("CTA isn't available")
        f = await self.cta.follow(run)
        if not f["stops"]:
            raise KeyError(run)
        passed = f.get("passed", [])
        stops = [{"stop_id": x["station_id"], "station_id": x["station_id"], "name": x["name"],
                  "time": x["time"] or now, "scheduled": x["time"] or now, "passed": i < len(passed),
                  "skipped": False, "due": bool(x.get("due"))} for i, x in enumerate(passed + f["stops"])]
        return {"cta": True, "trip_id": CTA_PREFIX + run, "train": run,
                **{k: f.get(k) for k in ("route_short", "color", "text_color", "destination")},
                "stops": stops, "next_index": len(passed),
                "running": True, "cancelled": False, "live": True, "tracking": False, "delay": None,
                "source": "CTA Train Tracker"}

    @staticmethod
    def cta_index(d: dict, station_id: str | None) -> int | None:
        """Where this station is among the CTA train's stops still ahead."""
        return next((i for i, st in enumerate(d["stops"]) if not st["passed"] and st["station_id"] == station_id),
                    None)

    async def add_cta(self, device: Device, trip_id: str, station_id: str, now: float | None = None) -> tuple[Watch, dict]:
        """Watch a running CTA train ("cta:<run>") for a station still ahead of it."""
        now = time.time() if now is None else now
        run = trip_id[len(CTA_PREFIX):]
        if not (run.isascii() and run.isdigit() and len(run) <= 4):
            raise KeyError(trip_id)
        d = await self.cta_detail(run, now)
        k = self.cta_index(d, station_id)
        if k is None:
            raise ValueError("This train isn't stopping there next: pick a stop still ahead of it.")
        st = d["stops"][k]
        w = self._set(Watch(id=secrets.token_hex(6), device_id=device.id, trip_id=trip_id, stop_index=k,
                            station_id=station_id, stop_name=st["name"], created_at=now, told_delay=0,
                            info={x: d[x] for x in ("train", "route_short", "color", "text_color", "destination")},
                            base_eta=st["time"], eta=st["time"], last_look=now))
        log.info("Stop alert set: CTA run %s, before %s", run, st["name"])
        return w, d

    def remove(self, device: Device, watch_id: str) -> bool:
        with self._lock:
            try:
                del self.watches[self._mine(device, watch_id).id]
            except KeyError:
                return False
            self._save()
        return True

    def view(self, w: Watch, now: float | None = None) -> dict:
        device = self.devices.get(w.device_id)
        out = {"id": w.id, "trip_id": w.trip_id, "stop_index": w.stop_index, "station_id": w.station_id,
               "stop_name": w.stop_name, "created_at": w.created_at, "sent": list(w.sent),
               "last_error": w.last_error, "train": None, "route_short": None, "color": None, "text_color": None,
               "eta": None, "custom": bool(w.own),
               "settings": {**self.settings_view(device), **w.own} if device else None}
        if w.cta:
            out.update({k: v for k, v in (w.info or {}).items() if k != "destination"}, eta=w.eta, system="cta")
            return out
        try:
            d = self.tracker.trip_detail(w.trip_id, now)
            out.update({k: d[k] for k in ("train", "route_short", "color", "text_color")},
                       eta=d["stops"][w.stop_index]["time"])
        except (KeyError, IndexError):
            pass
        return out

    def views(self, device: Device, now: float | None = None) -> list[dict]:
        mine = [w for w in self.watches.values() if w.device_id == device.id]
        return [self.view(w, now) for w in sorted(mine, key=lambda w: w.created_at)]

    # -- what to say --------------------------------------------------------------------
    def confirmation(self, w: Watch, device: Device, now: float | None = None,
                     d: dict | None = None) -> tuple[str, str]:
        """The notification sent when an alert is set: which train, which stop, when,
        and which alerts will follow. Also shows the ntfy subscription works.
        `d`: the train's detail when already at hand (CTA)."""
        device = replace(device, **w.own)
        d = self.tracker.trip_detail(w.trip_id, now) if d is None else d
        st = d["stops"][w.stop_index]
        line = f" ({d['route_short']})" if d.get("route_short") else ""
        coming = []
        if "stops" in device.alerts and device.stops > 1:
            coming.append(f"from {device.stops} stops out, as it leaves each stop")
        elif "previous" in device.alerts or "stops" in device.alerts:
            coming.append(f"when it leaves {d['stops'][w.stop_index - 1]['name']}" if w.stop_index > 0
                          else "as it heads there")
        if "minutes" in device.alerts:
            coming.append(f"{device.minutes} min before")
        if "arrived" in device.alerts:
            coming.append("when it gets there")
        listed = coming[0] if len(coming) == 1 else ", ".join(coming[:-1]) + " and " + coming[-1]
        also = f" You'll also hear if it gets {DELAY_STEP // 60}+ min later." if device.delays else ""
        return (f"Alert set: {st['name']}",
                f"{self._train(d)}{line} to {d['destination'] or d['stops'][-1]['name']}, due at {st['name']} "
                f"about {self.clock(st['time'])}. You'll be alerted {listed}.{also}")

    @staticmethod
    def _train(d: dict) -> str:
        if d.get("cta"):
            return f"Run #{d['train']}"
        return f"Train #{d['train']}" if d["train"] else "Your train"

    def clock(self, t: float) -> str:
        tz = self.tracker.static.tz if self.tracker.static else CHICAGO
        return datetime.fromtimestamp(t, tz).strftime("%I:%M %p").lstrip("0")

    @staticmethod
    def _source(d: dict) -> str:
        if d.get("source"):
            return d["source"]
        if d["live"]:
            return "Metra's live prediction"
        if d["tracking"]:
            return "estimated from Metra GPS"
        return "timetable only: no live data for this train, so it may be off"

    def arrival(self, w: Watch, d: dict, now: float, vehicle) -> str | None:
        """Whether Metra's data shows the train at the watched station now, and how:
        "stopped" (Metra reports it stopped there), "near" (its GPS fix is within
        ARRIVE_RADIUS of the station), or, with no position for the train at all,
        "predicted"/"timetable" (the arrival time has come). None if not (yet)."""
        st = d["stops"][w.stop_index]
        s = self.tracker.static
        if vehicle is not None and s is not None:
            if vehicle.timestamp and now - vehicle.timestamp > ARRIVE_FIX_AGE:
                return None
            if vehicle.status == 1 and vehicle.stop_id and (  # VehicleStopStatus STOPPED_AT
                    vehicle.stop_id == st["stop_id"] or self.tracker._station_of(vehicle.stop_id) == w.station_id):
                return "stopped"
            place = s.stops.get(st["stop_id"])
            if (place and not st["passed"]
                    and distance_m(vehicle.lat, vehicle.lon, place["lat"], place["lon"]) <= ARRIVE_RADIUS):
                return "near"
            return None
        if now - ARRIVE_LATE <= st["time"] <= now:
            return "predicted" if d["live"] else "timetable"
        return None

    def due(self, w: Watch, d: dict, now: float, device: Device,
            arrived: str | None = None) -> tuple[list[str], str, str] | None:
        """What to send for this watch now: (kinds, title, message), or None.
        `arrived` is what arrival() found."""
        k = w.stop_index
        st = d["stops"][k]
        train = self._train(d)
        if d["cancelled"]:
            return ["cancelled"], f"{train} is cancelled", f"Metra lists it as cancelled. Your alert for {st['name']} is off."
        if st["skipped"]:
            return ["skipped"], f"{train} won't stop at {st['name']}", "Metra now shows it skipping your stop. Your alert is off."
        want = set(device.alerts)
        if arrived and "arrived" in want and "arrived" not in w.sent:
            how = {
                "stopped": "Metra reports it stopped there.",
                "near": "Metra's GPS puts it at the station.",
                "predicted": "By Metra's predicted arrival time: there's no GPS position for this train.",
                "timetable": "By the timetable: no live data for this train, so it may be off.",
                "arriving": "CTA Train Tracker shows it arriving.",
            }[arrived]
            # Past the earlier alerts now: they won't be sent after this one.
            return (["arrived", "previous", "minutes", "stops:0"], f"Now at {st['name']}",
                    f"{train} has reached {st['name']}. {how}")
        if not d["running"]:
            return None
        kinds = []
        togo = self.stops_to_go(d, k)
        # The countdown only goes down, and a missed step isn't sent late.
        fewest_sent = min((int(s.split(":", 1)[1]) for s in w.sent if s.startswith("stops:")), default=device.stops + 1)
        count = "stops" in want and togo is not None and togo <= device.stops and togo < fewest_sent
        if togo == 1 and "previous" in w.sent:
            count = False  # "next stop is yours" has already gone out
        if "previous" in want and togo == 1 and "previous" not in w.sent:
            kinds.append("previous")
        if count:
            kinds.append(f"stops:{togo}")
            if togo == 1 and "previous" not in w.sent + kinds:
                kinds.append("previous")  # "next stop is yours" is the same news
        mins_left = (st["time"] - now) / 60
        if "minutes" in want and not st["passed"] and mins_left <= device.minutes and "minutes" not in w.sent:
            kinds.append("minutes")
        if not kinds:
            return None
        # Several at once (e.g. the previous stop is only 2 minutes out): one notification.
        mins = max(0, round(mins_left))
        when = "now" if mins == 0 else f"in about {mins} min"
        delay = d.get("delay")
        late = f", {round(delay / 60)} min late" if delay and delay >= 60 and not d.get("cta") else ""
        at = f"{self.clock(st['time'])}{late}"
        if kinds == ["minutes"]:
            title = f"{st['name']} {when}"
            body = f"{train} arrives at {st['name']} about {at}."
        else:
            i = d["next_index"]
            left = f"has left {d['stops'][i - 1]['name']}" if i > 0 else "is on its way"
            if "previous" in kinds:
                title, following = f"Next stop: {st['name']}", ""
            else:
                title, following = f"{togo} stops to {st['name']}", f" Next: {d['stops'][i]['name']}."
            body = f"{train} {left}.{following} {st['name']} {when} ({at})."
        return kinds, title, f"{body} Time: {self._source(d)}."

    @staticmethod
    def stops_to_go(d: dict, k: int) -> int | None:
        """How many stops the train still makes up to and including stop `k`
        (1: yours is next), or None if it isn't running or is past it."""
        i = d["next_index"]
        if not d["running"] or i is None or i > k or d["stops"][k]["passed"]:
            return None
        return sum(not st["skipped"] for st in d["stops"][i:k + 1]) or None

    @staticmethod
    def _live_delay(d: dict) -> int | None:
        """The train's delay by live data (s), or None with no live data or no delay."""
        if not (d["live"] or d["tracking"]) or d.get("delay") is None:
            return None
        return int(d["delay"])

    def delay_news(self, w: Watch, d: dict) -> tuple[int, str, str] | None:
        """A delay update for this watch, if the train is now DELAY_STEP or more
        later (or earlier) than when last told: (new delay, title, message)."""
        st = d["stops"][w.stop_index]
        delay = self._live_delay(d)
        was = w.told_delay or 0
        if d["cancelled"] or st["passed"] or st["skipped"] or delay is None or abs(delay - was) < DELAY_STEP:
            return None
        train = self._train(d)
        before = f"timetable {self.clock(st['scheduled'])}"
        mins, was_mins = round(delay / 60), round(was / 60)
        if d.get("cta"):
            later = round((delay - was) / 60)
            title = f"{train} now due {abs(later)} min {'later' if later > 0 else 'sooner'}"
            before = f"was {self.clock(st['time'] - (delay - was))}"
        elif mins >= 1:
            title = f"{train} now {mins} min late" + (f" (was {was_mins})" if was_mins >= 1 else "")
        else:
            title = f"{train} back on time"
        return delay, title, (f"Due at {st['name']} about {self.clock(st['time'])} ({before}). "
                              f"Time: {self._source(d)}.")

    def finished(self, w: Watch, d: dict, now: float) -> bool:
        st = d["stops"][w.stop_index]
        return (st["passed"] or now > st["time"] + 20 * 60
                or (not d["running"] and d["stops"][-1]["time"] < now))

    # -- sending ------------------------------------------------------------------------
    async def send(self, device: Device, title: str, message: str, tag: str, urgent: bool = True) -> None:
        """Send to this device's Home Assistant notify service, or its ntfy topic."""
        assert self.notifier is not None
        home_assistant = self.notifier.channel == HomeAssistantNotifier.channel
        to = (device.ha_service or "") if home_assistant else device.topic
        await self.notifier.send(to, title, message, tags=(tag,), urgent=urgent)

    async def deliver(self, what: str, device: Device, title: str, message: str, tag: str,
                      urgent: bool = True) -> str | None:
        """Send and log it. Returns the error if it didn't go."""
        try:
            await self.send(device, title, message, tag, urgent)
        except Exception as exc:  # noqa: BLE001  (any failure: the caller tries again later)
            error = str(exc) or exc.__class__.__name__
            log.warning("%s not sent (%s): %s", what, title, error)
            return error
        log.info("%s sent: %s", what, title)
        return None

    @staticmethod
    def forget_old_news(device: Device, now: float) -> bool:
        """Drop what was sent over NEWS_KEEP ago. Returns whether there was any."""
        old = [key for key, sent_at in device.news_sent.items() if now - sent_at > NEWS_KEEP]
        for key in old:
            del device.news_sent[key]
        return bool(old)

    # -- watching -----------------------------------------------------------------------
    def vehicles_by_trip(self) -> dict:
        """Metra's latest raw vehicle reports, by the schedule's trip id."""
        return {trip_id: v for v in self.tracker.rt.vehicles if (trip_id := self.tracker.static_trip(v.trip))}

    async def _send_station_news(self, w: Watch, device: Device, alerts: list[dict], now: float) -> bool:
        """Send the Metra alerts naming this watch's station that the device hasn't
        been told about. Their keys are shared with Line news, so an alert at a stop
        that is also home or work is only sent once. Returns whether the device changed."""
        changed = self.forget_old_news(device, now)
        station_id = w.station_id or ""
        for a in alerts:
            key = f"alert:{a['id']}"
            if station_id not in a["station_ids"] or key in device.news_sent:
                continue
            title, message = station_alert_text(self.tracker, station_id, a)
            if await self.deliver("Station alert", device, title, message, "warning") is None:
                device.news_sent[key] = now
                changed = True
        return changed

    async def check(self, now: float | None = None) -> None:
        """Look at every watched train once; send what's due; drop what's done."""
        now = time.time() if now is None else now
        with self._lock:
            before = [asdict(w) for w in self.watches.values()]
        metra = self.tracker.static is not None
        vehicles = self.vehicles_by_trip() if metra and any(not w.cta for w in self.watches.values()) else {}
        # A train with alerts at several stops gets one delay update, from its first such stop
        # (the others note the new delay): so the watches are taken in order of stop.
        delay_told: dict[tuple[str, str], int] = {}
        station_alerts: list[dict] | None = None  # Metra's alerts, looked up once per check
        devices_changed = False
        for w in sorted(self.watches.values(), key=lambda w: (w.device_id, w.trip_id, w.stop_index)):
            if (now - w.last_look < CTA_EVERY - 1) if w.cta else not metra:
                continue
            try:
                device = self.devices.get(w.device_id)
                if device is None:
                    raise KeyError("the device was forgotten")
                if now - w.created_at > GIVE_UP_AFTER:
                    raise KeyError("it was set too long ago")
                d = await self._cta_state(w, now) if w.cta else self.tracker.trip_detail(w.trip_id, now)
                if d is None:
                    continue
                if not w.cta and d["stops"][w.stop_index]["station_id"] != w.station_id:
                    raise KeyError("the schedule changed")
            except (KeyError, IndexError) as exc:
                log.info("Stop alert for %s dropped: %s", w.stop_name, exc)
                self.watches.pop(w.id, None)
                continue
            if not w.cta and w.station_id and self.notifier and not self.finished(w, d, now):
                if station_alerts is None:
                    station_alerts = [a for a in self.tracker.alerts(now) if a["station_ids"]]
                if station_alerts and await self._send_station_news(w, device, station_alerts, now):
                    devices_changed = True
            device = replace(device, **w.own)
            if w.cta:
                arrived = self.cta_arrival(w, d)
                if arrived == "passed":
                    # Gone through the station since the last look: say so if wanted, then stop.
                    if "arrived" in device.alerts and "arrived" not in w.sent and self.notifier:
                        await self.deliver("Stop alert", device, f"Now at {w.stop_name}",
                                           f"{self._train(d)} has reached {w.stop_name}. "
                                           "CTA Train Tracker shows it there.", "train")
                    self.watches.pop(w.id, None)
                    continue
            else:
                arrived = self.arrival(w, d, now, vehicles.get(w.trip_id))
            todo = self.due(w, d, now, device, arrived)
            news = self.delay_news(w, d) if device.delays else None
            if news and (w.device_id, w.trip_id) in delay_told:
                w.told_delay, news = delay_told[w.device_id, w.trip_id], None  # already going out
            if news:
                delay_told[w.device_id, w.trip_id] = news[0]
                if todo:
                    w.told_delay = news[0]  # the alert going out gives the new time
                else:
                    todo = ["delay"], news[1], news[2]
            # Wait RETRY_AFTER only after a failed send, not after one that went.
            if todo and self.notifier and (w.last_error is None or now - w.last_try >= RETRY_AFTER):
                kinds, title, message = todo
                w.last_try = now
                w.last_error = await self.deliver("Stop alert", device, title, message, "train")
                if w.last_error is None:
                    if news and kinds == ["delay"]:
                        w.told_delay = news[0]
                    else:
                        w.sent.extend(kinds)
                    if kinds[0] in ("cancelled", "skipped"):
                        self.watches.pop(w.id, None)
            if (w.cta and "arrived" in w.sent) or self.finished(w, d, now):
                self.watches.pop(w.id, None)
        with self._lock:
            if [asdict(w) for w in self.watches.values()] != before:
                self._save()
            if devices_changed:
                self.save_devices()

    async def _cta_state(self, w: Watch, now: float) -> dict | None:
        """The CTA train now, with w.stop_index pointing at the watched station
        (or past the stops if it has gone through it). None when Train Tracker
        couldn't say this time. KeyError once the run has been missing a while."""
        w.last_look = now
        try:
            d = await self.cta_detail(w.trip_id[len(CTA_PREFIX):], now)
        except TrainTrackerError as exc:
            log.info("CTA stop alert for %s: Train Tracker didn't answer (%s)", w.stop_name, exc)
            return None
        except KeyError:
            w.misses += 1
            if w.misses >= CTA_MISSES:
                raise KeyError("the train isn't running any more")
            return None
        w.misses = 0
        k = self.cta_index(d, w.station_id)
        if k is None:
            w.stop_index = len(d["stops"])
            return d
        w.stop_index, w.eta = k, d["stops"][k]["time"]
        d["delay"] = int(w.eta - w.base_eta) if w.base_eta is not None else None
        return d

    @staticmethod
    def cta_arrival(w: Watch, d: dict) -> str | None:
        """"arriving": Train Tracker shows the train approaching the station, as the
        next stop; "passed": the station isn't among its stops ahead any more."""
        if w.stop_index >= len(d["stops"]):
            return "passed"
        return "arriving" if w.stop_index == d["next_index"] and d["stops"][w.stop_index]["due"] else None

    async def start(self) -> None:
        if self.notifier is None and self.watches:
            log.warning("Stop alerts are saved but STOP_ALERTS is off, so none will be sent")
        self._checks.start()

    async def stop(self) -> None:
        await self._checks.stop()


# ---- API ----------------------------------------------------------------------------------
class NewAlert(BaseModel):
    trip_id: str = Field(..., min_length=1, max_length=200)
    stop_index: int | None = Field(None, ge=1, le=500, description="Metra: the stop's number in /trip")
    station_id: str | None = Field(None, min_length=1, max_length=10, description="CTA: the station's id")


class AlertSettings(BaseModel):
    alerts: list[Literal["previous", "stops", "minutes", "arrived"]] | None = Field(None, max_length=4)
    when: Literal["both", "previous", "minutes"] | None = None  # the first version's setting
    minutes: int | None = Field(None, ge=1, le=MAX_MINUTES)
    stops: int | None = Field(None, ge=1, le=MAX_STOPS)
    delays: bool | None = None

    def values(self) -> tuple[list[str] | None, int | None, int | None, bool | None]:
        """In the order of SETTINGS."""
        alerts: list[str] | None = None
        if self.alerts is not None:
            alerts = list(self.alerts)
        elif self.when:
            alerts = WHEN_TO_ALERTS[self.when]
        return alerts, self.minutes, self.stops, self.delays


class CommuteSettings(BaseModel):
    """Leave-now and line-news settings for this device. Only what's sent changes;
    null (or "") turns a leave-now time off."""
    leave_morning: str | None = Field(None, max_length=5, description="HH:MM: the earliest train from home you aim for")
    leave_evening: str | None = Field(None, max_length=5, description="HH:MM: the earliest train from work you aim for")
    walk_home: int | None = Field(None, ge=1, le=90, description="Minutes from home to the home station")
    walk_work: int | None = Field(None, ge=1, le=90, description="Minutes from work to the work station")
    line_news: bool | None = None


HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


class NotifyService(BaseModel):
    service: str | None = Field(None, max_length=90, description='e.g. "mobile_app_pixel_8"')


class WatchSettings(AlertSettings):
    reset: bool = False  # back to the device's settings


GONE = "No such stop alert on this device (it may have finished already)"


@contextmanager
def refusals(missing: str = GONE):
    """A KeyError inside the block becomes a 404, a ValueError a 400."""
    try:
        yield
    except KeyError:
        raise HTTPException(404, missing)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


def make_router(alerts: StopAlerts) -> APIRouter:
    r = APIRouter(tags=["Stop alerts"])

    def device_or_400(device_id: str | None) -> Device:
        """A signed-in account's one device; otherwise (the owner) the browser's,
        by its X-Device-Id."""
        user = current_user.get()
        try:
            return alerts.account_device(user) if user else alerts.device(device_id or "")
        except ValueError as exc:
            raise HTTPException(400, f"{exc}: send this device's id in the X-Device-Id header.")

    def state(device: Device) -> dict:
        n = alerts.notifier
        return {"configured": n is not None, "channel": n.channel if n else None,
                "sends_to": n.describe() if n else None,
                "subscribe": n.subscribe_info(device.topic) if n else None,
                "ha_service": device.ha_service if n and n.channel == HomeAssistantNotifier.channel else None,
                "settings": alerts.settings_view(device),
                "commute": {k: getattr(device, k) for k in COMMUTE_SETTINGS},
                "alerts": alerts.views(device), "generated_at": time.time()}

    def need_notifier() -> None:
        if alerts.notifier is None:
            raise HTTPException(409, "Stop alerts are turned off on the server (STOP_ALERTS=false).")

    @r.get("/stop-alerts")
    def list_alerts(x_device_id: str | None = Header(None)):
        """This device's stop alerts, its alert timing, and its own ntfy topic
        (`subscribe`), made the first time the device asks."""
        return _json(state(device_or_400(x_device_id)))

    @r.post("/stop-alerts")
    async def add_alert(body: NewAlert, x_device_id: str | None = Header(None)):
        """Notify this device as `trip_id` nears its stop number `stop_index`
        (as listed by /trip), or for a running CTA train (`trip_id` "cta:<run>")
        its station `station_id`. A train can have alerts at several stops; one
        for a stop that already has one replaces it.

        A confirmation is sent to the device's topic straight away; `confirmation`
        says whether it went ("sent") or why not. The alert is set either way."""
        device = device_or_400(x_device_id)
        need_notifier()
        d = None
        try:
            with refusals(f"Unknown train {body.trip_id!r} (or it isn't running now)"):
                if body.trip_id.startswith(CTA_PREFIX):
                    if not body.station_id:
                        raise HTTPException(422, "station_id is needed for a CTA train")
                    w, d = await alerts.add_cta(device, body.trip_id, body.station_id)
                else:
                    if alerts.tracker.static is None:
                        raise HTTPException(503, "Schedule not loaded yet")
                    if body.stop_index is None:
                        raise HTTPException(422, "stop_index is needed for a Metra train")
                    w = alerts.add(device, body.trip_id, body.stop_index)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001  (Train Tracker unreachable)
            raise HTTPException(503, f"Couldn't look up the train: {exc}")
        try:
            title, message = alerts.confirmation(w, device, d=d)
            await alerts.send(device, title, message, "bell", urgent=False)
            confirmation = "sent"
        except Exception as exc:  # noqa: BLE001  (the alert is set; only the confirmation failed)
            confirmation = str(exc) or exc.__class__.__name__
            log.warning("Stop alert confirmation not sent: %s", confirmation)
        return _json({**state(device), "added": alerts.view(w), "confirmation": confirmation})

    @r.delete("/stop-alerts/{watch_id}")
    def remove_alert(watch_id: str, x_device_id: str | None = Header(None)):
        device = device_or_400(x_device_id)
        if not alerts.remove(device, watch_id):
            raise HTTPException(404, GONE)
        return _json(state(device))

    @r.put("/stop-alerts/settings")
    def put_settings(body: AlertSettings, x_device_id: str | None = Header(None)):
        """Which alerts this device gets, any of: `previous` (the train left the
        stop before yours), `stops` (from `stops` stops before yours, 1-10, and
        again at every stop after), `minutes` (`minutes` before your stop, 1-30)
        and `arrived` (Metra's data shows the train at your station)."""
        device = device_or_400(x_device_id)
        with refusals():
            alerts.update_settings(device, *body.values())
        return _json(state(device))

    @r.put("/stop-alerts/commute")
    def put_commute(body: CommuteSettings, x_device_id: str | None = Header(None)):
        """This device's commute notifications: `leave_morning`/`leave_evening`
        (HH:MM, the earliest train you aim for from home / from work, on workdays;
        null turns it off), `walk_home`/`walk_work` (minutes to the station) and
        `line_news` (schedule changes and cancellations on your commute)."""
        device = device_or_400(x_device_id)
        changes: dict = {}
        for key in body.model_fields_set:
            value = getattr(body, key)
            if key in ("leave_morning", "leave_evening"):
                if value in (None, ""):
                    value = None
                else:
                    m = HHMM.match(value.strip())
                    if not m:
                        raise HTTPException(400, f"{key} must be a time like 07:10")
                    value = f"{int(m.group(1)):02d}:{m.group(2)}"
            elif value is None:
                continue
            changes[key] = value
        alerts.update_device(device, **changes)
        return _json(state(device))

    @r.get("/stop-alerts/notify-services")
    async def notify_services(x_device_id: str | None = Header(None)):
        """With Home Assistant: its notify services this device can pick from
        (phones first), and the one it has."""
        device = device_or_400(x_device_id)
        n = alerts.notifier
        if not isinstance(n, HomeAssistantNotifier):
            raise HTTPException(409, "Stop alerts don't go through Home Assistant on this server.")
        try:
            services = await n.services()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"Couldn't ask Home Assistant: {exc}")
        return _json({"services": services, "ha_service": device.ha_service})

    @r.put("/stop-alerts/notify-service")
    def put_notify_service(body: NotifyService, x_device_id: str | None = Header(None)):
        """With Home Assistant: this device's notify service, e.g. "mobile_app_pixel_8"
        (null clears it)."""
        device = device_or_400(x_device_id)
        with refusals():
            alerts.set_ha_service(device, body.service)
        return _json(state(device))

    @r.put("/stop-alerts/{watch_id}")
    def put_alert_settings(watch_id: str, body: WatchSettings, x_device_id: str | None = Header(None)):
        """Settings for this one alert only, on top of the device's: any of `alerts`,
        `minutes`, `stops`, `delays` (as for /stop-alerts/settings). `reset`: back
        to the device's settings."""
        device = device_or_400(x_device_id)
        with refusals():
            alerts.update_watch(device, watch_id, *body.values(), body.reset)
        return _json(state(device))

    @r.post("/stop-alerts/new-topic")
    def change_topic(x_device_id: str | None = Header(None)):
        """Give this device a new topic. The old one stops getting alerts."""
        device = device_or_400(x_device_id)
        return _json(state(alerts.new_topic_for(device)))

    @r.post("/stop-alerts/test")
    async def test_alert(x_device_id: str | None = Header(None)):
        """Send a test notification to this device's topic now."""
        device = device_or_400(x_device_id)
        need_notifier()
        try:
            await alerts.send(device, "Next Stop test", "Stop alerts will arrive like this.",
                              "white_check_mark", urgent=False)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"Couldn't send it: {exc}")
        return _json({"sent": True})

    return r
