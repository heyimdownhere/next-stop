"""Stop alerts: a phone notification as your Metra train nears your stop.

You pick a train and the stop you're getting off at (the bell next to a stop in
a train's list of stops). The server then watches that train, using the same
live data the boards use, and sends a notification:

  - "previous": when the train leaves the stop before yours, and/or
  - "minutes":  when it's about N minutes from your stop.

Nothing runs on the phone, so alerts arrive with the screen locked and the app
closed.

Each device is its own: the app works out a device id once, a fingerprint of
the device (hardware, screen, browser, language, time zone, how it draws text),
keeps it in the browser's storage, and sends it with every stop-alert request
(X-Device-Id). The
server gives each new device id its own random ntfy topic and remembers it in
/config/stop-alert-devices.json, along with that device's alert timing. A
device only sees, and is only notified about, its own alerts.

Notifications go through a Notifier. ntfy is the one built in today; another
(e.g. Home Assistant's notify service) only needs a new Notifier class and a
line in make_notifier().
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import httpx2 as httpx
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from .util import atomic_write, json_response as _json

if TYPE_CHECKING:
    from .config import Settings
    from .tracker import Tracker

log = logging.getLogger("metra.stop_alerts")

DEFAULT_WHEN = "both"
DEFAULT_MINUTES = 3
MAX_MINUTES = 30
CHECK_EVERY = 15          # seconds between looks at the watched trains
RETRY_AFTER = 30          # seconds before a failed notification is tried again
MAX_WATCHES = 20          # per device
MAX_DEVICES = 200
GIVE_UP_AFTER = 6 * 3600  # a watch older than this is dropped, whatever happened
SEND_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
# What the app sends: 32 hex characters from the browser's random generator.
DEVICE_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
TOPIC_PREFIX = "nextstop-"


def new_topic() -> str:
    """A topic nobody can guess: on ntfy, knowing the topic is all it takes to read it."""
    return TOPIC_PREFIX + secrets.token_urlsafe(18)  # 144 random bits


# ---- where notifications go ---------------------------------------------------------------
class Notifier:
    """Sends one notification to one device. `send` raises if it didn't go."""

    channel = "none"

    def describe(self) -> str:
        return self.channel

    def subscribe_info(self, topic: str) -> dict:
        """What a device needs to start receiving its notifications."""
        return {}

    async def send(self, to: str, title: str, message: str, *, tags: tuple[str, ...] = (),
                   urgent: bool = True) -> None:
        raise NotImplementedError


class NtfyNotifier(Notifier):
    """ntfy (https://ntfy.sh or your own ntfy server). `to` is the device's topic."""

    channel = "ntfy"

    def __init__(self, url: str, token: str | None = None, client: httpx.AsyncClient | None = None):
        self.url, self.token = url.rstrip("/"), token
        self.host = self.url.split("://", 1)[-1]
        self._client = client

    def describe(self) -> str:
        return f"ntfy ({self.host})"

    def subscribe_info(self, topic: str) -> dict:
        return {"server": self.url, "topic": topic,
                "web_url": f"{self.url}/{topic}",
                # Opens the ntfy app (Android) straight on "subscribe to this topic".
                "app_url": f"ntfy://{self.host}/{topic}"}

    async def send(self, to: str, title: str, message: str, *, tags: tuple[str, ...] = (),
                   urgent: bool = True) -> None:
        # JSON publishing (POST to the server's root) keeps titles with any
        # characters out of HTTP headers, and the topic out of the logged address.
        body = {"topic": to, "title": title, "message": message,
                "tags": list(tags), "priority": 5 if urgent else 3}
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        if self._client is not None:
            r = await self._client.post(self.url, json=body, headers=headers)
        else:
            async with httpx.AsyncClient(timeout=SEND_TIMEOUT, follow_redirects=False) as client:
                r = await client.post(self.url, json=body, headers=headers)
        if r.status_code in (401, 403):
            raise RuntimeError(f"ntfy refused it (HTTP {r.status_code}): check NTFY_TOKEN")
        r.raise_for_status()


def make_notifier(settings: Settings) -> Notifier | None:
    """The configured notifier, or None when stop alerts are turned off."""
    if settings.stop_alerts:
        return NtfyNotifier(settings.ntfy_url, settings.ntfy_token)
    return None


# ---- devices and the trains they watch ----------------------------------------------------
@dataclass
class Device:
    id: str
    topic: str
    created_at: float
    when: str = DEFAULT_WHEN       # "both", "previous" or "minutes"
    minutes: int = DEFAULT_MINUTES
    last_seen: float = 0.0


@dataclass
class Watch:
    id: str
    device_id: str
    trip_id: str
    stop_index: int   # position in the train's list of stops (a line can pass a station twice)
    station_id: str | None
    stop_name: str
    created_at: float
    sent: list[str] = field(default_factory=list)  # "previous", "minutes"
    last_error: str | None = None
    last_try: float = 0.0


def _from_dict(cls, row: dict):
    names = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in row.items() if k in names})


class StopAlerts:
    def __init__(self, tracker: Tracker, config_dir: Path, notifier: Notifier | None):
        self.tracker, self.notifier = tracker, notifier
        self.path = config_dir / "stop-alerts.json"
        self.devices_path = config_dir / "stop-alert-devices.json"
        self._lock = threading.Lock()
        self.devices: dict[str, Device] = {d.id: d for d in self._read(self.devices_path, Device)}
        self.watches: dict[str, Watch] = {w.id: w for w in self._read(self.path, Watch)
                                          if w.device_id in self.devices}
        self._task: asyncio.Task | None = None

    # -- saving -------------------------------------------------------------------------
    @staticmethod
    def _read(path: Path, cls) -> list:
        try:
            return [_from_dict(cls, r) for r in json.loads(path.read_text())]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, TypeError, KeyError) as exc:
            log.warning("Ignoring unreadable %s: %s", path.name, exc)
            return []

    def _write(self, path: Path, rows: list) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(path, json.dumps([asdict(r) for r in rows], indent=2).encode())
        except OSError as exc:
            log.warning("Could not save %s: %s", path.name, exc)

    def _save(self) -> None:
        self._write(self.path, list(self.watches.values()))

    def _save_devices(self) -> None:
        self._write(self.devices_path, list(self.devices.values()))

    # -- devices ------------------------------------------------------------------------
    def device(self, device_id: str, now: float | None = None) -> Device:
        """The device with this id, made (with its own new topic) the first time
        it's seen. ValueError for an id that isn't one the app makes."""
        if not DEVICE_ID.match(device_id or ""):
            raise ValueError("Missing or malformed device id")
        now = time.time() if now is None else now
        with self._lock:
            d = self.devices.get(device_id)
            if d is None:
                if len(self.devices) >= MAX_DEVICES:
                    self._forget_oldest_device()
                d = Device(id=device_id, topic=new_topic(), created_at=now, last_seen=now)
                self.devices[device_id] = d
                self._save_devices()
                log.info("New device for stop alerts (%d in all)", len(self.devices))
            elif now - d.last_seen > 86400:  # once a day is plenty for "last seen"
                d.last_seen = now
                self._save_devices()
            return d

    def _forget_oldest_device(self) -> None:
        busy = {w.device_id for w in self.watches.values()}
        idle = [d for d in self.devices.values() if d.id not in busy]
        if not idle:
            raise ValueError("Too many devices have stop alerts set; try again later.")
        del self.devices[min(idle, key=lambda d: d.last_seen).id]

    def new_topic_for(self, device: Device) -> Device:
        """Give a device a fresh topic (e.g. if the old one was shared by mistake)."""
        with self._lock:
            device.topic = new_topic()
            self._save_devices()
        return device

    def update_settings(self, device: Device, when: str | None, minutes: int | None) -> Device:
        with self._lock:
            if when is not None:
                device.when = when
            if minutes is not None:
                device.minutes = minutes
            self._save_devices()
        return device

    # -- adding and removing ------------------------------------------------------------
    def add(self, device: Device, trip_id: str, stop_index: int, now: float | None = None) -> Watch:
        """Watch `trip_id` for its stop number `stop_index`, for this device. One stop
        per train per device: asking again for the same train moves the alert."""
        now = time.time() if now is None else now
        d = self.tracker.trip_detail(trip_id, now)  # KeyError: unknown train
        stops = d["stops"]
        if not 0 < stop_index < len(stops):
            raise ValueError("Pick a stop after the train's first stop.")
        st = stops[stop_index]
        if d["cancelled"]:
            raise ValueError("This train is cancelled.")
        if st["skipped"]:
            raise ValueError(f"This train won't stop at {st['name']}.")
        if st["passed"] or st["time"] < now - 60:
            raise ValueError(f"This train has already been to {st['name']}.")
        with self._lock:
            for w in [w for w in self.watches.values() if w.device_id == device.id and w.trip_id == trip_id]:
                del self.watches[w.id]
            if sum(w.device_id == device.id for w in self.watches.values()) >= MAX_WATCHES:
                raise ValueError(f"At most {MAX_WATCHES} stop alerts at once; cancel one first.")
            w = Watch(id=secrets.token_hex(6), device_id=device.id, trip_id=trip_id, stop_index=stop_index,
                      station_id=st["station_id"], stop_name=st["name"], created_at=now)
            self.watches[w.id] = w
            self._save()
        log.info("Stop alert set: train %s, before %s", d["train"] or trip_id, st["name"])
        return w

    def remove(self, device: Device, watch_id: str) -> bool:
        with self._lock:
            w = self.watches.get(watch_id)
            if w is None or w.device_id != device.id:
                return False
            del self.watches[watch_id]
            self._save()
        return True

    def view(self, w: Watch, now: float | None = None) -> dict:
        out = {"id": w.id, "trip_id": w.trip_id, "stop_index": w.stop_index, "station_id": w.station_id,
               "stop_name": w.stop_name, "created_at": w.created_at, "sent": list(w.sent),
               "last_error": w.last_error, "train": None, "route_short": None, "color": None, "text_color": None,
               "eta": None}
        try:
            d = self.tracker.trip_detail(w.trip_id, now)
            out.update(train=d["train"], route_short=d["route_short"], color=d["color"], text_color=d["text_color"],
                       eta=d["stops"][w.stop_index]["time"])
        except (KeyError, IndexError):
            pass
        return out

    def views(self, device: Device, now: float | None = None) -> list[dict]:
        mine = [w for w in self.watches.values() if w.device_id == device.id]
        return [self.view(w, now) for w in sorted(mine, key=lambda w: w.created_at)]

    # -- watching -----------------------------------------------------------------------
    def _fmt(self, t: float) -> str:
        tz = self.tracker.static.tz if self.tracker.static else None
        return datetime.fromtimestamp(t, tz).strftime("%I:%M %p").lstrip("0")

    @staticmethod
    def _source(d: dict) -> str:
        if d["live"]:
            return "Metra's live prediction"
        if d["tracking"]:
            return "estimated from Metra GPS"
        return "timetable only: no live data for this train, so it may be off"

    def due(self, w: Watch, d: dict, now: float, device: Device) -> tuple[list[str], str, str] | None:
        """What to send for this watch now: (kinds, title, message), or None.
        Pure: no side effects, so it can be tested on its own."""
        k = w.stop_index
        st = d["stops"][k]
        train = f"Train #{d['train']}" if d["train"] else "Your train"
        if d["cancelled"]:
            return ["cancelled"], f"{train} is cancelled", f"Metra lists it as cancelled. Your alert for {st['name']} is off."
        if st["skipped"]:
            return ["skipped"], f"{train} won't stop at {st['name']}", "Metra now shows it skipping your stop. Your alert is off."
        if not d["running"]:
            return None
        want = {"previous", "minutes"} if device.when == "both" else {device.when}
        kinds = []
        left_prev = "previous" in want and d["next_index"] == k and not st["passed"]
        mins_left = (st["time"] - now) / 60
        close = "minutes" in want and not st["passed"] and mins_left <= device.minutes
        if left_prev and "previous" not in w.sent:
            kinds.append("previous")
        if close and "minutes" not in w.sent:
            kinds.append("minutes")
        if not kinds:
            return None
        # Both at once (e.g. the previous stop is only 2 minutes out): one notification, not two.
        mins = max(0, round(mins_left))
        when = "now" if mins == 0 else f"in about {mins} min"
        delay = d.get("delay")
        late = f", {round(delay / 60)} min late" if delay and delay >= 60 else ""
        if "previous" in kinds:
            prev = d["stops"][k - 1]["name"]
            title = f"Next stop: {st['name']}"
            body = f"{train} has left {prev}. {st['name']} {when} ({self._fmt(st['time'])}{late})."
        else:
            title = f"{st['name']} {when}"
            body = f"{train} arrives at {st['name']} about {self._fmt(st['time'])}{late}."
        return kinds, title, f"{body} Time: {self._source(d)}."

    def finished(self, w: Watch, d: dict, now: float) -> bool:
        st = d["stops"][w.stop_index]
        return (st["passed"] or now > st["time"] + 20 * 60
                or (not d["running"] and d["stops"][-1]["time"] < now))

    async def check(self, now: float | None = None) -> None:
        """Look at every watched train once; send what's due; drop what's done."""
        now = time.time() if now is None else now
        if self.tracker.static is None:
            return
        changed = False
        for w in list(self.watches.values()):
            device = self.devices.get(w.device_id)
            try:
                if device is None:
                    raise KeyError("the device was forgotten")
                d = self.tracker.trip_detail(w.trip_id, now)
                if d["stops"][w.stop_index]["station_id"] != w.station_id:
                    raise KeyError("the schedule changed")
            except (KeyError, IndexError) as exc:
                log.info("Stop alert for %s dropped: %s", w.stop_name, exc)
                self.watches.pop(w.id, None)
                changed = True
                continue
            if now - w.created_at > GIVE_UP_AFTER:
                self.watches.pop(w.id, None)
                changed = True
                continue
            todo = self.due(w, d, now, device)
            if todo and self.notifier and now - w.last_try >= RETRY_AFTER:
                kinds, title, message = todo
                w.last_try = now
                try:
                    await self.notifier.send(device.topic, title, message, tags=("train",))
                except Exception as exc:  # noqa: BLE001  (any failure: try again later)
                    w.last_error = str(exc) or exc.__class__.__name__
                    log.warning("Stop alert for %s not sent: %s", w.stop_name, w.last_error)
                else:
                    log.info("Stop alert sent: %s", title)
                    w.sent.extend(kinds)
                    w.last_error = None
                    if kinds[0] in ("cancelled", "skipped"):
                        self.watches.pop(w.id, None)
                changed = True
            if w.id in self.watches and self.finished(w, d, now):
                self.watches.pop(w.id, None)
                changed = True
        if changed:
            with self._lock:
                self._save()

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(CHECK_EVERY)
            if not self.watches:
                continue
            try:
                await self.check()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Checking stop alerts failed")

    async def start(self) -> None:
        if self.notifier is None and self.watches:
            log.warning("Stop alerts are saved but STOP_ALERTS is off, so none will be sent")
        self._task = asyncio.create_task(self._loop(), name="stop-alerts")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass


# ---- API ----------------------------------------------------------------------------------
class NewAlert(BaseModel):
    trip_id: str = Field(..., min_length=1, max_length=200)
    stop_index: int = Field(..., ge=1, le=500)


class AlertSettings(BaseModel):
    when: Literal["both", "previous", "minutes"] | None = None
    minutes: int | None = Field(None, ge=1, le=MAX_MINUTES)


OFF = "Stop alerts are turned off on the server (STOP_ALERTS=false)."


def make_router(alerts: StopAlerts) -> APIRouter:
    r = APIRouter(tags=["Stop alerts"])

    def device_or_400(device_id: str | None) -> Device:
        try:
            return alerts.device(device_id or "")
        except ValueError as exc:
            raise HTTPException(400, f"{exc}: send this device's id in the X-Device-Id header.")

    def state(device: Device) -> dict:
        n = alerts.notifier
        return {"configured": n is not None, "channel": n.channel if n else None,
                "sends_to": n.describe() if n else None,
                "subscribe": n.subscribe_info(device.topic) if n else None,
                "settings": {"when": device.when, "minutes": device.minutes},
                "alerts": alerts.views(device), "generated_at": time.time()}

    @r.get("/stop-alerts")
    def list_alerts(x_device_id: str | None = Header(None)):
        """This device's stop alerts, its alert timing, and its own ntfy topic
        (`subscribe`), made the first time the device asks."""
        return _json(state(device_or_400(x_device_id)))

    @r.post("/stop-alerts")
    def add_alert(body: NewAlert, x_device_id: str | None = Header(None)):
        """Notify this device as `trip_id` nears its stop number `stop_index`
        (as listed by /trip). One per train: a new one replaces the old."""
        device = device_or_400(x_device_id)
        if alerts.notifier is None:
            raise HTTPException(409, OFF)
        if alerts.tracker.static is None:
            raise HTTPException(503, "Schedule not loaded yet")
        try:
            w = alerts.add(device, body.trip_id, body.stop_index)
        except KeyError:
            raise HTTPException(404, f"Unknown train {body.trip_id!r}")
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return _json({**state(device), "added": alerts.view(w)})

    @r.delete("/stop-alerts/{watch_id}")
    def remove_alert(watch_id: str, x_device_id: str | None = Header(None)):
        device = device_or_400(x_device_id)
        if not alerts.remove(device, watch_id):
            raise HTTPException(404, "No such stop alert on this device (it may have finished already)")
        return _json(state(device))

    @r.put("/stop-alerts/settings")
    def put_settings(body: AlertSettings, x_device_id: str | None = Header(None)):
        """When to alert this device: `when` = both, previous (the train left the
        stop before yours) or minutes (`minutes` before your stop, 1-30)."""
        device = device_or_400(x_device_id)
        alerts.update_settings(device, body.when, body.minutes)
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
        if alerts.notifier is None:
            raise HTTPException(409, OFF)
        try:
            await alerts.notifier.send(device.topic, "Next Stop test", "Stop alerts will arrive like this.",
                                       tags=("white_check_mark",), urgent=False)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"Couldn't send it: {exc}")
        return _json({"sent": True})

    return r
