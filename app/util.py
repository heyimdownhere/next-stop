"""Small helpers shared by every part of the server.

One copy of the things each transit system needs: safe file writes, reading
a secret from the environment, short-lived caches, reading a cached schedule
without running code from it, and JSON/CSV responses.
"""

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
from functools import lru_cache
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

USER_AGENT = "next-stop/1.0 (self-hosted)"
NO_STORE = {"Cache-Control": "no-store"}
_MISSING = object()


# ---- files -------------------------------------------------------------------------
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


def atomic_write(path: Path, content: bytes) -> None:
    """Write a file so a crash never leaves it half-written."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(content)
    os.replace(tmp, path)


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
    if not secret:
        return unset
    return f"set ({len(secret)} chars)"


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


# Unpacked size a schedule zip may have. CTA's whole feed (buses included) is
# well under 1 GB; anything bigger is a broken or hostile file.
MAX_UNZIPPED = 1024 * 1024 * 1024


def check_zip_size(zf, limit: int = MAX_UNZIPPED) -> None:
    """Refuse a zip that would unpack to more than `limit` bytes (a zip bomb)."""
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
    """Read a schedule cache written by this app.

    Only the given classes (plus dates and sets) may be created while reading,
    so a tampered file in /config can't make the server run code.
    """
    allowed = _PLAIN | {(c.__module__, c.__qualname__) for c in classes} | (extra or set())
    with path.open("rb") as fh:
        return _AllowListUnpickler(fh, frozenset(allowed)).load()


# ---- caches ------------------------------------------------------------------------
@lru_cache(maxsize=8)
def hhmm_in(tz: tzinfo) -> Callable[[float], str]:
    """A function giving the local "HH:MM" of a timestamp in `tz`, for the
    history stats, which convert every row they read. The UTC offset is worked
    out once per hour of clock time: clocks only change on the hour (US
    zones change at 2 AM local, which is a whole UTC hour)."""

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
    """Blank API keys out of log lines.

    CTA's Train Tracker takes the key in the address (?key=...), and HTTP
    libraries log addresses. Attached to the log handlers, so it covers every
    logger, whatever wrote the line.
    """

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
        clean = lambda text: self.LOCATION.sub(r"\1***", self.PATTERN.sub(r"\1***", text))  # noqa: E731
        if record.name == "uvicorn.access" and isinstance(record.args, tuple):
            # uvicorn's access log formatter unpacks the arguments (client, method,
            # path, ...): blank the values inside them and keep their shape.
            record.args = tuple(clean(a) if isinstance(a, str) else a for a in record.args)
        else:
            record.msg, record.args = clean(msg), ()
        return True


def install_redaction() -> None:
    """Put the filter on every handler in use now (ours and uvicorn's)."""
    names = ["", "uvicorn", "uvicorn.error", "uvicorn.access", "httpx2", "httpcore2"]
    for name in names:
        logger = logging.getLogger(name)
        for target in (logger, *logger.handlers):
            if not any(isinstance(f, RedactSecrets) for f in target.filters):
                target.addFilter(RedactSecrets())


# ---- responses ---------------------------------------------------------------------
def _finite(v: Any) -> Any:
    """NaN and infinities become null, as orjson wrote them (browsers can't read NaN)."""
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, dict):
        return {k: _finite(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_finite(x) for x in v]
    return v


def dumps(data: Any) -> bytes:
    """Compact UTF-8 JSON; non-string keys become strings, as orjson's OPT_NON_STR_KEYS did."""
    try:
        text = json.dumps(data, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except ValueError:  # a NaN or infinity somewhere: rare, so only then walk the data
        text = json.dumps(_finite(data), separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return text.encode()


class FastJSONResponse(JSONResponse):
    """Compact JSON (no spaces) for every answer. orjson was used here for speed,
    but its 3.13.0 has open memory-safety advisories (PYSEC-2026-4403..4406, no
    fixed release yet), so this uses the standard library until there is one."""

    def render(self, content: Any) -> bytes:
        return dumps(content)


def json_response(data: Any, status: int = 200, headers: dict | None = None) -> JSONResponse:
    """JSON that browsers don't keep (live data), unless other headers are given."""
    return FastJSONResponse(data, status_code=status, headers=headers or NO_STORE)


class StaticJson:
    """A JSON answer that only changes when the schedule does.

    It is turned into bytes once, and gzip-compressed once (the first time a
    browser that takes gzip asks), not again on every download: the line
    shapes are 170-220 KB. Browsers keep it and ask "still the same?" with its
    ETag; the answer is then an empty 304 instead of the whole body.
    """

    def __init__(self, data: Any, headers: dict | None = None):
        self.body = dumps(data)
        self.etag = 'W/"' + hashlib.sha1(self.body).hexdigest()[:20] + '"'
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
            return Response(self._gz, media_type="application/json",
                            headers={**self.headers, "Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
        return Response(self.body, media_type="application/json", headers=self.headers)


# CSV exports read a lot of rows: at most this many run at once.
EXPORT_SLOTS = threading.BoundedSemaphore(2)


class _Slot:
    """One export's place, given back once (when the download ends, or when
    it's dropped without ever starting)."""

    def __init__(self, sem: threading.BoundedSemaphore):
        self.sem, self.held = sem, True

    def release(self) -> None:
        if self.held:
            self.held = False
            self.sem.release()

    __del__ = release


def csv_response(filename: str, columns: list[str], rows: Iterable[dict],
                 headers: dict | None = None,
                 slots: threading.BoundedSemaphore | None = EXPORT_SLOTS) -> StreamingResponse:
    """Stream rows as a CSV download, a chunk at a time. Refused (429) while
    the other export slots are in use."""
    if slots is not None and not slots.acquire(blocking=False):
        raise HTTPException(429, "Other exports are running. Try again when they finish.")
    slot = _Slot(slots) if slots is not None else None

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
            if slot is not None:
                slot.release()

    return StreamingResponse(gen(), media_type="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{filename}"', **NO_STORE, **(headers or {})})
