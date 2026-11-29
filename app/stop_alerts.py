"""Stop alerts: a phone notification as your Metra train nears your stop.

You pick a train and the stop you're getting off at (the bell next to a stop in
a train's list of stops). The server then watches that train, using the same
live data the boards use, and sends a notification:

  - "previous": when the train leaves the stop before yours, and/or
  - "minutes":  when it's about N minutes from your stop.

Which of the two (or both) is a setting shared by every device. Nothing runs
on the phone, so alerts arrive with the screen locked and the app closed.

Notifications go through a Notifier. ntfy is the one built in today
(NTFY_TOPIC); another (e.g. Home Assistant's notify service) only needs a new
Notifier class and a line in make_notifier().
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import httpx2 as httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .user_settings import UserSettings
from .util import atomic_write, json_response as _json

if TYPE_CHECKING:
    from .config import Settings
    from .tracker import Tracker

log = logging.getLogger("metra.stop_alerts")

WHEN = ("both", "previous", "minutes")
DEFAULTS = {
    "when": None,     # "both", "previous" or "minutes"; None = both
    "minutes": None,  # for "minutes": how long before the stop; None = 3
}
DEFAULT_WHEN = "both"
DEFAULT_MINUTES = 3
MAX_MINUTES = 30
CHECK_EVERY = 15          # seconds between looks at the watched trains
RETRY_AFTER = 30          # seconds before a failed notification is tried again
MAX_WATCHES = 20
GIVE_UP_AFTER = 6 * 3600  # a watch older than this is dropped, whatever happened
SEND_TIMEOUT = httpx.Timeout(10.0, connect=5.0)


# ---- where notifications go ---------------------------------------------------------------
class Notifier:
    """Sends one notification. `send` raises if it didn't go."""

    channel = "none"

    def describe(self) -> str:
        return self.channel

    async def send(self, title: str, message: str, *, tags: tuple[str, ...] = (), urgent: bool = True) -> None:
        raise NotImplementedError


class NtfyNotifier(Notifier):
    """ntfy (https://ntfy.sh or your own ntfy server). The topic name works like a
    password: anyone who knows it can read the notifications, so pick a long,
    unguessable one, or use your own server with an access token."""

    channel = "ntfy"

    def __init__(self, url: str, topic: str, token: str | None = None,
                 client: httpx.AsyncClient | None = None):
        self.url, self.topic, self.token = url.rstrip("/"), topic, token
        self._client = client

    def describe(self) -> str:
        host = self.url.split("://", 1)[-1]
        return f"ntfy ({host})"

    async def send(self, title: str, message: str, *, tags: tuple[str, ...] = (), urgent: bool = True) -> None:
        # JSON publishing (POST to the server's root) keeps titles with any
        # characters out of HTTP headers.
        body = {"topic": self.topic, "title": title, "message": message,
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
    """The configured notifier, or None when phone alerts aren't set up."""
    if settings.ntfy_topic:
        return NtfyNotifier(settings.ntfy_url, settings.ntfy_topic, settings.ntfy_token)
    return None


# ---- the trains being watched -------------------------------------------------------------
@dataclass
class Watch:
    id: str
    trip_id: str
    stop_index: int   # position in the train's list of stops (a line can pass a station twice)
    station_id: str | None
    stop_name: str
    created_at: float
    sent: list[str] = field(default_factory=list)  # "previous", "minutes"
    last_error: str | None = None
    last_try: float = 0.0


def _settings_view(cfg: dict) -> dict:
    return {"when": cfg.get("when") or DEFAULT_WHEN,
            "minutes": cfg.get("minutes") or DEFAULT_MINUTES}


class StopAlerts:
    def __init__(self, tracker: Tracker, config_dir: Path, notifier: Notifier | None):
        self.tracker, self.notifier = tracker, notifier
        self.path = config_dir / "stop-alerts.json"
        self.store = UserSettings(config_dir / "stop-alert-settings.json", DEFAULTS)
        self._lock = threading.Lock()
        self.watches: dict[str, Watch] = self._load()
        self._task: asyncio.Task | None = None

    # -- saving -------------------------------------------------------------------------
    def _load(self) -> dict[str, Watch]:
        try:
            rows = json.loads(self.path.read_text())
            return {r["id"]: Watch(**r) for r in rows}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError, KeyError) as exc:
            log.warning("Ignoring unreadable %s: %s", self.path.name, exc)
            return {}

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(self.path, json.dumps([asdict(w) for w in self.watches.values()], indent=2).encode())
        except OSError as exc:
            log.warning("Could not save stop alerts: %s", exc)

    # -- settings -----------------------------------------------------------------------
    def settings(self) -> dict:
        return _settings_view(self.store.load())

    def update_settings(self, when: str | None, minutes: int | None) -> dict:
        changes = {}
        if when is not None:
            changes["when"] = when
        if minutes is not None:
            changes["minutes"] = minutes
        return _settings_view(self.store.update(changes))

    # -- adding and removing ------------------------------------------------------------
    def add(self, trip_id: str, stop_index: int, now: float | None = None) -> Watch:
        """Watch `trip_id` for its stop number `stop_index`. One stop per train:
        asking again for the same train moves the alert to the new stop."""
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
            for w in [w for w in self.watches.values() if w.trip_id == trip_id]:
                del self.watches[w.id]
            if len(self.watches) >= MAX_WATCHES:
                raise ValueError(f"At most {MAX_WATCHES} stop alerts at once; cancel one first.")
            w = Watch(id=secrets.token_hex(6), trip_id=trip_id, stop_index=stop_index,
                      station_id=st["station_id"], stop_name=st["name"], created_at=now)
            self.watches[w.id] = w
            self._save()
        log.info("Stop alert set: train %s, before %s", d["train"] or trip_id, st["name"])
        return w

    def remove(self, watch_id: str) -> bool:
        with self._lock:
            gone = self.watches.pop(watch_id, None)
            if gone:
                self._save()
        return gone is not None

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

    def list(self, now: float | None = None) -> list[dict]:
        return [self.view(w, now) for w in sorted(self.watches.values(), key=lambda w: w.created_at)]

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

    def due(self, w: Watch, d: dict, now: float, cfg: dict) -> tuple[list[str], str, str] | None:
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
        want = {"previous", "minutes"} if cfg["when"] == "both" else {cfg["when"]}
        kinds = []
        left_prev = "previous" in want and d["next_index"] == k and not st["passed"]
        mins_left = (st["time"] - now) / 60
        close = "minutes" in want and not st["passed"] and mins_left <= cfg["minutes"]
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
        cfg = self.settings()
        changed = False
        for w in list(self.watches.values()):
            try:
                d = self.tracker.trip_detail(w.trip_id, now)
                if d["stops"][w.stop_index]["station_id"] != w.station_id:
                    raise KeyError("the schedule changed")
            except (KeyError, IndexError):
                log.info("Stop alert for %s dropped: the train is no longer in the schedule", w.stop_name)
                self.watches.pop(w.id, None)
                changed = True
                continue
            if now - w.created_at > GIVE_UP_AFTER:
                self.watches.pop(w.id, None)
                changed = True
                continue
            todo = self.due(w, d, now, cfg)
            if todo and self.notifier and now - w.last_try >= RETRY_AFTER:
                kinds, title, message = todo
                w.last_try = now
                try:
                    await self.notifier.send(title, message, tags=("train",))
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
            log.warning("Stop alerts are saved but NTFY_TOPIC isn't set, so none will be sent")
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


def make_router(alerts: StopAlerts) -> APIRouter:
    r = APIRouter(tags=["Stop alerts"])

    def state() -> dict:
        n = alerts.notifier
        return {"configured": n is not None, "channel": n.channel if n else None,
                "sends_to": n.describe() if n else None, "settings": alerts.settings(),
                "alerts": alerts.list(), "generated_at": time.time()}

    @r.get("/stop-alerts")
    def list_alerts():
        """Your stop alerts, the alert settings, and where notifications go
        (`configured` is false until NTFY_TOPIC is set)."""
        return _json(state())

    @r.post("/stop-alerts")
    def add_alert(body: NewAlert):
        """Get a phone notification as `trip_id` nears its stop number `stop_index`
        (as listed by /trip). One per train: a new one replaces the old."""
        if alerts.notifier is None:
            raise HTTPException(409, "Phone alerts aren't set up on the server: set NTFY_TOPIC (see README).")
        if alerts.tracker.static is None:
            raise HTTPException(503, "Schedule not loaded yet")
        try:
            w = alerts.add(body.trip_id, body.stop_index)
        except KeyError:
            raise HTTPException(404, f"Unknown train {body.trip_id!r}")
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return _json({**state(), "added": alerts.view(w)})

    @r.delete("/stop-alerts/{watch_id}")
    def remove_alert(watch_id: str):
        if not alerts.remove(watch_id):
            raise HTTPException(404, "No such stop alert (it may have finished already)")
        return _json(state())

    @r.put("/stop-alerts/settings")
    def put_settings(body: AlertSettings):
        """When to alert: `when` = both, previous (the train left the stop before
        yours) or minutes (`minutes` before your stop, 1-30). Shared by all devices."""
        try:
            alerts.update_settings(body.when, body.minutes)
        except OSError as exc:
            raise HTTPException(500, f"Could not save settings ({exc.__class__.__name__}). Check that /config is writable.")
        return _json(state())

    @r.post("/stop-alerts/test")
    async def test_alert():
        """Send a test notification now."""
        if alerts.notifier is None:
            raise HTTPException(409, "Phone alerts aren't set up on the server: set NTFY_TOPIC (see README).")
        try:
            await alerts.notifier.send("Next Stop test", "Stop alerts will arrive like this.",
                                       tags=("white_check_mark",), urgent=False)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"Couldn't send it: {exc}")
        return _json({"sent": True})

    return r
