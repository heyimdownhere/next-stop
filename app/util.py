"""Small helpers shared by every part of the server."""

from __future__ import annotations

import asyncio
import csv
import gzip
import hashlib
import io
import json
import logging
import math
import os
import pickle
import re
import threading
import time
from datetime import datetime, tzinfo
from functools import lru_cache, partial
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Sequence

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

USER_AGENT = "next-stop/1.0 (self-hosted)"
NO_STORE = {"Cache-Control": "no-store"}
_MISSING = object()


log = logging.getLogger(__name__)


# ---- geometry ----------------------------------------------------------------------
def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Metres between two points."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6_371_000 * math.asin(math.sqrt(a))


def initial_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compass direction (0-360, north = 0) from the first point to the second."""
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def nearest_on_path(points: Sequence[tuple[float, float] | None], lat: float, lon: float, lo: int = 0,
                    hi: int | None = None) -> tuple[float, int, float] | None:
    """Where a path of (lat, lon) points comes closest to lat/lon, looking at
    segments lo..hi-1: (distance² in m², segment, fraction along it). Segments
    with an unknown end (None) are left out; None if there are no others."""
    coslat = math.cos(math.radians(lat))
    best = None
    for i in range(lo, len(points) - 1 if hi is None else hi):
        a, b = points[i], points[i + 1]
        if a is None or b is None:
            continue
        ax, ay = (a[1] - lon) * 111320 * coslat, (a[0] - lat) * 110540
        dx, dy = (b[1] - lon) * 111320 * coslat - ax, (b[0] - lat) * 110540 - ay
        seg2 = dx * dx + dy * dy
        f = 0.0 if seg2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / seg2))
        px, py = ax + f * dx, ay + f * dy
        d2 = px * px + py * py
        if best is None or d2 < best[0]:
            best = (d2, i, f)
    return best


# ---- files, secrets and background work ----------------------------------------------
def atomic_write(path: Path, content: bytes) -> None:
    """Write a file so a crash never leaves it half-written."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(content)
    os.replace(tmp, path)


async def save_download(response, path: Path, limit: int, what: str) -> None:
    """Write a streamed answer straight to disk, never whole into memory."""
    size = 0
    with path.open("wb") as fh:
        async for chunk in response.aiter_bytes(1 << 16):
            size += len(chunk)
            if size > limit:
                raise ValueError(f"the {what} is larger than {limit >> 20} MB")
            fh.write(chunk)


class Repeating:
    """Calls `work` every `seconds` in the background. An error is logged and it carries on."""

    def __init__(self, work: Callable[[], Awaitable[Any]], seconds: float, name: str):
        self.work, self.seconds, self.name = work, seconds, name
        self._task: asyncio.Task | None = None

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self.seconds)
            try:
                await self.work()
            except Exception:
                log.exception("Checking %s failed", self.name)

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name=self.name)

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)


def read_secret(name: str, warnings: list[str], fallback: str) -> str | None:
    """NAME, or the contents of the file named by NAME_FILE (for Docker/compose
    secrets). The variable wins if both are set. `fallback` says what happens
    without it, for the warning."""
    value = os.environ.get(name, "").strip()
    if value:
        return value
    path = os.environ.get(f"{name}_FILE", "").strip()
    if not path:
        return None
    try:
        return Path(path).read_text().strip() or None
    except OSError as exc:
        warnings.append(f"{name}_FILE={path!r} could not be read ({exc}); {fallback}")
        return None


def mask(secret: str | None, unset: str) -> str:
    """How a secret is shown in the startup log: never the value itself."""
    return f"set ({len(secret)} chars)" if secret else unset


# ---- values from outside feeds that end up in the page ------------------------------
_HEX_COLOR = re.compile(r"#?([0-9A-Fa-f]{6})")


def hex_color(value: str | None, default: str) -> str:
    """A colour from a schedule as '#RRGGBB', or `default` if it isn't one.
    Colours go into style attributes in the page, so nothing else gets through."""
    m = _HEX_COLOR.fullmatch((value or "").strip())
    return "#" + m.group(1).upper() if m else default


def safe_url(value: str | None) -> str | None:
    """An http(s) link from a transit agency, or None. Keeps javascript: and
    other schemes out of the page's links."""
    v = (value or "").strip()
    return v if re.match(r"https?://", v, re.IGNORECASE) else None


def check_zip_size(zf, limit: int = 1 << 30) -> None:
    """Refuse a zip that would unpack to more than `limit` bytes (a zip bomb).
    CTA's whole feed, buses included, is well under 1 GB."""
    total = sum(i.file_size for i in zf.infolist())
    if total > limit:
        raise ValueError(f"it would unpack to {total >> 20} MB (limit {limit >> 20} MB)")


class _AllowListUnpickler(pickle.Unpickler):
    def __init__(self, file, allowed: frozenset[tuple[str, str]]):
        super().__init__(file)
        self._allowed = allowed

    def find_class(self, module: str, name: str):
        if (module, name) not in self._allowed:
            raise pickle.UnpicklingError(f"{module}.{name} is not allowed in a schedule cache")
        return super().find_class(module, name)


# What a cached schedule is made of besides plain lists, dicts, strings and numbers.
_PLAIN = frozenset({("datetime", "date"), ("builtins", "frozenset"), ("builtins", "set")})


def load_cache_file(path: Path, classes: Iterable[type], extra: set[tuple[str, str]] | None = None) -> Any:
    """Read a schedule cache written by this app. Only the given classes (plus dates
    and sets) may be created, so a tampered file in /config can't run code."""
    allowed = _PLAIN | {(c.__module__, c.__qualname__) for c in classes} | (extra or set())
    with path.open("rb") as fh:
        return _AllowListUnpickler(fh, frozenset(allowed)).load()


# ---- caches ------------------------------------------------------------------------
@lru_cache(maxsize=8)
def hhmm_in(tz: tzinfo) -> Callable[[float], str]:
    """A fast function giving the local "HH:MM" of a timestamp in `tz`: the history
    stats convert every row they read. The UTC offset is worked out once per hour,
    since clocks only change on the hour."""

    @lru_cache(maxsize=20000)
    def offset(hour: int) -> int:
        off = datetime.fromtimestamp(hour * 3600, tz).utcoffset()
        return int(off.total_seconds()) if off else 0

    def hhmm(ts: float) -> str:
        local = int(ts) + offset(int(ts // 3600))
        return f"{local // 3600 % 24:02d}:{local // 60 % 60:02d}"

    return hhmm


class TTLCache:
    """Values that are reused for `ttl` seconds. Old entries are dropped once
    there are more than `max_items`."""

    def __init__(self, ttl: float, max_items: int = 512):
        self.ttl = ttl
        self.max_items = max_items
        self._items: dict[Any, tuple[float, Any]] = {}

    def get(self, key: Any, default: Any = None) -> Any:
        hit = self._items.get(key)
        if hit is None or time.monotonic() >= hit[0]:
            return default
        return hit[1]

    def put(self, key: Any, value: Any, ttl: float | None = None) -> Any:
        now = time.monotonic()
        self._items[key] = (now + (self.ttl if ttl is None else ttl), value)
        if len(self._items) > self.max_items:
            for k, (expires, _) in list(self._items.items()):
                if expires <= now:
                    self._items.pop(k, None)
        return value

    def clear(self) -> None:
        self._items.clear()

    def __len__(self) -> int:
        return len(self._items)


class SingleFlight:
    """Async cache for calls to someone else's server.

    For each key only one request runs at a time (others wait for its answer),
    answers are reused for `ttl` seconds, and a failure is remembered for
    `fail_ttl` seconds so a server that is down is asked once, not by every
    caller. Nothing is kept per key once its entry has expired.
    """

    def __init__(self, fail_ttl: float = 30.0, max_items: int = 500,
                 failures: tuple[type[BaseException], ...] = (Exception,),
                 forget: tuple[type[BaseException], ...] = ()):
        self.fail_ttl = fail_ttl
        self.failures = failures
        self.forget = forget  # failures that are passed on but not remembered
        self._items = TTLCache(0, max_items)
        self._flights: dict[str, asyncio.Future] = {}

    async def get(self, key: str, ttl: float, fetch: Callable[[], Awaitable[Any]]) -> Any:
        hit = self._items.get(key, _MISSING)
        if hit is not _MISSING:
            ok, value = hit
            if ok:
                return value
            raise value
        flight = self._flights.get(key)
        if flight is None:
            flight = self._flights[key] = asyncio.ensure_future(self._run(key, ttl, fetch))
            # If every waiter goes away, don't warn about an unread error.
            flight.add_done_callback(lambda f: f.cancelled() or f.exception())
        return await asyncio.shield(flight)

    async def _run(self, key: str, ttl: float, fetch: Callable[[], Awaitable[Any]]) -> Any:
        try:
            value = await fetch()
        except self.failures as exc:
            if not isinstance(exc, self.forget):
                self._items.put(key, (False, exc), self.fail_ttl)
            raise
        else:
            self._items.put(key, (True, value), ttl)
            return value
        finally:
            self._flights.pop(key, None)

    def clear(self) -> None:
        self._items.clear()

    def __len__(self) -> int:
        return len(self._items)


# ---- logging -----------------------------------------------------------------------
class RedactSecrets(logging.Filter):
    """Blank API keys out of log lines: CTA's Train Tracker takes the key in the
    address (?key=...), and HTTP libraries log addresses."""

    PATTERN = re.compile(r"([?&]key=)[^&\s\"']+")
    # Find my train: the phone's location stays out of the log (access log lines).
    LOCATION = re.compile(r"([?&](?:lat|lon|accuracy|heading|speed)=)[^&\s\"']+")

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        if "key=" not in msg and "lat=" not in msg:
            return True

        def clean(text: str) -> str:
            return self.LOCATION.sub(r"\1***", self.PATTERN.sub(r"\1***", text))

        if record.name == "uvicorn.access" and isinstance(record.args, tuple):
            # uvicorn's access log formatter unpacks the arguments (client, method,
            # path, ...): blank the values inside them and keep their shape.
            record.args = tuple(clean(a) if isinstance(a, str) else a for a in record.args)
        else:
            record.msg, record.args = clean(msg), ()
        return True


def install_redaction() -> None:
    """Put the filter on every handler in use now (ours and uvicorn's)."""
    for name in ("", "uvicorn", "uvicorn.error", "uvicorn.access", "httpx2", "httpcore2"):
        logger = logging.getLogger(name)
        for target in (logger, *logger.handlers):
            if not any(isinstance(f, RedactSecrets) for f in target.filters):
                target.addFilter(RedactSecrets())


# ---- responses ---------------------------------------------------------------------
def _finite(v: Any) -> Any:
    """NaN and infinities become null: browsers can't read NaN."""
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, dict):
        return {k: _finite(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_finite(x) for x in v]
    return v


def dumps(data: Any) -> bytes:
    """Compact UTF-8 JSON. Standard library on purpose: orjson 3.13.0 has open
    memory-safety advisories (PYSEC-2026-4403..4406) with no fixed release yet."""
    encode = partial(json.dumps, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    try:
        return encode(data).encode()
    except ValueError:  # a NaN or infinity somewhere: rare, so only then walk the data
        return encode(_finite(data)).encode()


class FastJSONResponse(JSONResponse):
    def render(self, content: Any) -> bytes:
        return dumps(content)


def json_response(data: Any, status: int = 200, headers: dict | None = None) -> JSONResponse:
    """JSON that browsers don't keep (live data), unless other headers are given."""
    return FastJSONResponse(data, status_code=status, headers=headers or NO_STORE)


class StaticBody:
    """An answer that rarely changes (the page, or JSON that follows the schedule).

    Gzipped once, the first time it's asked for, not on every download: the line
    shapes are 170-220 KB. With its ETag, a browser that still has it gets an
    empty 304.
    """

    def __init__(self, body: bytes, media_type: str, headers: dict | None = None):
        self.body, self.media_type = body, media_type
        self.etag = 'W/"' + hashlib.sha1(body).hexdigest()[:20] + '"'
        self.headers = {"Cache-Control": "no-cache", "ETag": self.etag, **(headers or {})}
        self._gz: bytes | None = None

    def response(self, request: Request) -> Response:
        asked = request.headers.get("if-none-match", "")
        if self.etag in [t.strip() for t in asked.split(",")]:
            return Response(status_code=304, headers=self.headers)
        if len(self.body) >= 1024 and "gzip" in request.headers.get("accept-encoding", ""):
            if self._gz is None:
                self._gz = gzip.compress(self.body, 9, mtime=0)
            # Already compressed: GZipMiddleware leaves it alone.
            return Response(self._gz, media_type=self.media_type,
                            headers={**self.headers, "Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
        return Response(self.body, media_type=self.media_type, headers=self.headers)


class StaticJson(StaticBody):
    def __init__(self, data: Any, headers: dict | None = None):
        super().__init__(dumps(data), "application/json", headers)


# CSV exports read a lot of rows: at most this many run at once.
EXPORT_SLOTS = threading.BoundedSemaphore(2)


class _Slot:
    """One export's place, given back once (when the download ends, or when
    it's dropped without ever starting)."""

    held = True

    def release(self) -> None:
        if self.held:
            self.held = False
            EXPORT_SLOTS.release()

    __del__ = release


def csv_response(filename: str, columns: list[str], rows: Iterable[dict],
                 headers: dict | None = None) -> StreamingResponse:
    """Stream rows as a CSV download, a chunk at a time. Refused (429) while
    the other export slots are in use."""
    if not EXPORT_SLOTS.acquire(blocking=False):
        raise HTTPException(429, "Other exports are running. Try again when they finish.")
    slot = _Slot()

    def gen():
        try:
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(columns)
            for row in rows:
                w.writerow([row[c] for c in columns])
                if buf.tell() > 65536:
                    yield buf.getvalue()
                    buf.seek(0)
                    buf.truncate()
            yield buf.getvalue()
        finally:
            slot.release()

    return StreamingResponse(gen(), media_type="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{filename}"', **NO_STORE, **(headers or {})})
