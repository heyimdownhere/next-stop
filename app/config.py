"""Runtime configuration, read from environment variables.

Every setting has a sensible default, so a container runs with none set.
See README "Configuration" for the full list. Invalid values are reported in
the log and replaced by the default (or clamped to the allowed range) rather
than stopping the container.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .util import mask, read_secret

log = logging.getLogger(__name__)

DEFAULT_PORT = 8080
# Covers every Metra station (Kenosha to University Park, Harvard to the lake) with margin.
DEFAULT_BBOX = (-88.75, 41.30, -87.40, 42.70)
VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def _int_env(name: str, default: int, minimum: int, maximum: int | None = None,
             warnings: list[str] | None = None) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        if warnings is not None:
            warnings.append(f"{name}={raw!r} is not a whole number; using {default}")
        return default
    if value < minimum:
        if warnings is not None:
            warnings.append(f"{name}={value} is below the minimum {minimum}; using {minimum}")
        return minimum
    if maximum is not None and value > maximum:
        if warnings is not None:
            warnings.append(f"{name}={value} is above the maximum {maximum}; using {maximum}")
        return maximum
    return value


def _str_env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or default


def _text_env(name: str, default: str) -> str:
    """Like _str_env, for settings that always have a value."""
    return os.environ.get(name, "").strip() or default


DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULT_WORK_DAYS = (0, 1, 2, 3, 4)
DEFAULT_SWITCH_TIME = "12:00"


def parse_switch_time(value: str | None) -> str | None:
    """'7:30', '07:30', '13:05' -> 'HH:MM'; None if invalid."""
    if not value:
        return None
    parts = value.strip().split(":")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        return None
    h, m = int(parts[0]), int(parts[1])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return f"{h:02d}:{m:02d}"


def parse_work_days(value) -> tuple[int, ...] | None:
    """'mon-fri', 'mon,tue,wed', '0,1,2' or a list of 0-6 (Mon=0) -> sorted tuple; None if invalid."""
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        items = list(value)
    else:
        text = str(value).strip().lower()
        if not text:
            return None
        items = []
        for part in text.replace(" ", "").split(","):
            if "-" in part and part.split("-")[0] in DAY_NAMES:
                a, b = part.split("-", 1)
                if b not in DAY_NAMES:
                    return None
                i, j = DAY_NAMES.index(a), DAY_NAMES.index(b)
                items.extend(range(i, j + 1) if i <= j else [*range(i, 7), *range(0, j + 1)])
            elif part[:3] in DAY_NAMES:
                items.append(DAY_NAMES.index(part[:3]))
            elif part.isdigit():
                items.append(int(part))
            else:
                return None
    try:
        days = sorted({int(d) for d in items})
    except (TypeError, ValueError):
        return None
    if not all(0 <= d <= 6 for d in days):
        return None
    return tuple(days)


def _bool_env(name: str, default: bool, warnings: list[str]) -> bool:
    raw = (_str_env(name) or "").lower()
    if not raw:
        return default
    if raw in ("true", "1", "yes", "on"):
        return True
    if raw in ("false", "0", "no", "off"):
        return False
    warnings.append(f"{name}={raw!r} should be true or false; using {'true' if default else 'false'}")
    return default


@dataclass(frozen=True)
class Settings:
    api_token: str | None
    config_dir: Path
    static_url: str
    published_url: str
    realtime_base: str
    realtime_interval: int
    static_check_interval: int
    port: int
    static_full_refresh_days: int = 7
    history_days: int = 365
    # Per-stop detail is kept this long; after that only a summary per train and day.
    history_detail_days: int = 90
    # Seconds between the train positions written to history for each moving train (0: none).
    history_position_seconds: int = 120
    host: str = "0.0.0.0"
    home_station: str | None = None
    home_destination: str | None = None
    work_station: str | None = None
    commute_switch_time: str = DEFAULT_SWITCH_TIME
    work_days: tuple[int, ...] = DEFAULT_WORK_DAYS
    log_level: str = "INFO"
    map_download: bool = True
    map_source: str | None = None
    map_max_zoom: int = 15
    map_bbox: tuple[float, float, float, float] = DEFAULT_BBOX
    map_refresh_days: int = 30
    cta_enabled: bool = True
    cta_api_key: str | None = None
    cta_static_url: str = "https://www.transitchicago.com/downloads/sch_data/google_transit.zip"
    cta_static_check_hours: int = 24
    cta_history_days: int = 90
    # Host names the app answers to. Empty = IP addresses, localhost and Tailscale
    # (*.ts.net) names only; "*" = any name. See README "Security".
    allowed_hosts: tuple[str, ...] = ()
    # If set, changing settings (PUT) needs this token. See README "Security".
    admin_token: str | None = None
    # Spam protection: API requests a minute per client (IP address); 0 = off.
    client_requests_per_minute: int = 600
    # Most rows one CSV export may return.
    export_max_rows: int = 250_000
    # Stop alerts (phone notifications as your train nears your stop), via ntfy.
    # Each device gets its own random topic, so there's no topic to set here.
    stop_alerts: bool = True
    ntfy_url: str = "https://ntfy.sh"
    ntfy_token: str | None = None
    # Or through Home Assistant's notify services (the companion app), when both
    # are set. Each device then picks its own notify.mobile_app_... service.
    home_assistant_url: str | None = None
    home_assistant_token: str | None = None
    # Accounts through Cloudflare Access (see README "Sign-in with Cloudflare
    # Access"). Requests for ACCESS_HOSTS must carry Access's signed token; each
    # email gets its own settings and alerts. Requests by any other name (the
    # LAN, Tailscale) are the owner's, as before.
    access_team: str | None = None    # e.g. "yourteam.cloudflareaccess.com"
    access_aud: str | None = None     # the Access application's AUD tag
    access_hosts: tuple[str, ...] = ()
    owner_email: str | None = None    # this email is the owner, not a separate account
    warnings: tuple[str, ...] = field(default=(), compare=False)

    @property
    def access_enabled(self) -> bool:
        return bool(self.access_team and self.access_aud and self.access_hosts)

    @property
    def realtime_enabled(self) -> bool:
        return bool(self.api_token)

    def hosts_summary(self) -> str:
        if "*" in self.allowed_hosts:
            return "* (any name: DNS rebinding protection off)"
        if not self.allowed_hosts:
            return "(not set: IP addresses, localhost and *.ts.net names only)"
        return ", ".join(self.allowed_hosts)

    def summary(self) -> str:
        """Human-readable settings for the startup log. Never prints the token."""
        lines = [
            f"  METRA_API_TOKEN       {mask(self.api_token, 'not set (schedule-only mode)')}",
            f"  HOST:PORT             {self.host}:{self.port}",
            f"  CONFIG_DIR            {self.config_dir}",
            f"  TZ                    {os.environ.get('TZ', '(container default)')}",
            f"  REALTIME_INTERVAL     {self.realtime_interval}s",
            f"  STATIC_CHECK_INTERVAL {self.static_check_interval}s",
            "  STATIC_FULL_REFRESH   " + (f"every {self.static_full_refresh_days} days" if self.static_full_refresh_days else "off"),
            f"  HISTORY_DAYS          {self.history_days}" + (" (history off)" if self.history_days == 0 else ""),
            f"  HISTORY_DETAIL_DAYS   {self.history_detail_days} (then one summary per train and day)",
            "  HISTORY_POSITION_SECONDS " + (f"{self.history_position_seconds}s (train positions in history)"
                                             if self.history_position_seconds else "off (no train positions in history)"),
            f"  HOME_STATION          {self.home_station or '(not set)'}",
            f"  HOME_DESTINATION      {self.home_destination or '(not set)'}",
            f"  WORK_STATION          {self.work_station or '(not set)'}",
            f"  COMMUTE_SWITCH_TIME   {self.commute_switch_time}",
            f"  WORK_DAYS             {','.join(DAY_NAMES[d] for d in self.work_days) or '(none)'}",
            f"  MAP_DOWNLOAD          {'on' if self.map_download else 'off'} (zoom 0-{self.map_max_zoom}, refresh every {self.map_refresh_days} days)",
            f"  CTA_ENABLED           {'on' if self.cta_enabled else 'off'}",
            f"  CTA_TRAIN_TRACKER_KEY {mask(self.cta_api_key, 'not set (CTA schedule only)')}",
            f"  CTA_HISTORY_DAYS      {self.cta_history_days}" + (" (CTA history off)" if self.cta_history_days == 0 else ""),
            f"  ALLOWED_HOSTS         {self.hosts_summary()}",
            f"  ADMIN_TOKEN           {mask(self.admin_token, 'not set (anyone on the network can change settings)')}",
            f"  CLIENT_REQUESTS_PER_MINUTE {self.client_requests_per_minute or 'off'}",
            f"  STOP_ALERTS           {'on' if self.stop_alerts else 'off'}",
            f"  NTFY_URL              {self.ntfy_url}",
            f"  NTFY_TOKEN            {mask(self.ntfy_token, 'not set')}",
            f"  HOME_ASSISTANT_URL    {self.home_assistant_url or '(not set: stop alerts go through ntfy)'}",
            f"  HOME_ASSISTANT_TOKEN  {mask(self.home_assistant_token, 'not set')}",
            f"  ACCESS_HOSTS          {', '.join(self.access_hosts) or '(not set: no accounts, one shared profile)'}",
            f"  ACCESS_TEAM           {self.access_team or '(not set)'}",
            f"  ACCESS_AUD            {mask(self.access_aud, 'not set')}",
            f"  OWNER_EMAIL           {'set' if self.owner_email else '(not set)'}",
            f"  EXPORT_MAX_ROWS       {self.export_max_rows}",
            f"  LOG_LEVEL             {self.log_level}",
        ]
        return "Settings:\n" + "\n".join(lines)


def load_settings() -> Settings:
    warnings: list[str] = []
    switch = _str_env("COMMUTE_SWITCH_TIME")
    switch_time = parse_switch_time(switch) if switch else DEFAULT_SWITCH_TIME
    if switch_time is None:
        warnings.append(f"COMMUTE_SWITCH_TIME={switch!r} isn't a time like 12:00; using {DEFAULT_SWITCH_TIME}")
        switch_time = DEFAULT_SWITCH_TIME
    days_raw = _str_env("WORK_DAYS")
    work_days = parse_work_days(days_raw) if days_raw else DEFAULT_WORK_DAYS
    if work_days is None:
        warnings.append(f"WORK_DAYS={days_raw!r} isn't like 'mon-fri' or 'mon,wed,fri'; using mon-fri")
        work_days = DEFAULT_WORK_DAYS
    bbox_raw = _str_env("MAP_BBOX")
    map_bbox = DEFAULT_BBOX
    if bbox_raw:
        try:
            parts = tuple(float(v) for v in bbox_raw.split(","))
            if len(parts) != 4 or not (parts[0] < parts[2] and parts[1] < parts[3]):
                raise ValueError
            map_bbox = (parts[0], parts[1], parts[2], parts[3])
        except ValueError:
            warnings.append(f"MAP_BBOX={bbox_raw!r} isn't min_lon,min_lat,max_lon,max_lat; using the Metra area")
    hosts = tuple(h.strip().lower() for h in (_str_env("ALLOWED_HOSTS") or "").split(",") if h.strip())
    if "*" in hosts:
        warnings.append("ALLOWED_HOSTS=* accepts any host name, so a web page you visit could reach the app "
                        "through DNS rebinding. List the names you use instead.")
    ntfy_url = _text_env("NTFY_URL", "https://ntfy.sh").rstrip("/")
    if not ntfy_url.lower().startswith(("http://", "https://")):
        warnings.append(f"NTFY_URL={ntfy_url!r} should start with https://; using https://ntfy.sh")
        ntfy_url = "https://ntfy.sh"
    ha_url = (_str_env("HOME_ASSISTANT_URL") or "").rstrip("/") or None
    if ha_url and not ha_url.lower().startswith(("http://", "https://")):
        warnings.append(f"HOME_ASSISTANT_URL={ha_url!r} should start with http:// or https://; not using Home Assistant")
        ha_url = None
    ha_token = read_secret("HOME_ASSISTANT_TOKEN", warnings, "stop alerts go through ntfy") if ha_url else None
    if ha_url and not ha_token:
        warnings.append("HOME_ASSISTANT_URL is set but HOME_ASSISTANT_TOKEN isn't (a long-lived access token from "
                        "your Home Assistant profile); stop alerts go through ntfy")
    access_hosts = tuple(h.strip().lower() for h in (_str_env("ACCESS_HOSTS") or "").split(",") if h.strip())
    access_team = (_str_env("ACCESS_TEAM") or "").strip().lower().removeprefix("https://").rstrip("/") or None
    access_aud = (_str_env("ACCESS_AUD") or "").strip() or None
    if access_team and not re.fullmatch(r"[a-z0-9-]+\.cloudflareaccess\.com", access_team):
        warnings.append(f"ACCESS_TEAM={access_team!r} should look like yourteam.cloudflareaccess.com")
        access_team = None
    if access_hosts and not (access_team and access_aud):
        warnings.append("ACCESS_HOSTS is set but ACCESS_TEAM or ACCESS_AUD isn't: requests for those names "
                        "are refused until both are set")
    owner_email = (_str_env("OWNER_EMAIL") or "").strip().lower() or None
    level = (_str_env("LOG_LEVEL", "INFO") or "INFO").upper()
    if level not in VALID_LOG_LEVELS:
        warnings.append(f"LOG_LEVEL={level!r} is not one of {', '.join(VALID_LOG_LEVELS)}; using INFO")
        level = "INFO"
    # A moving train's position goes into history this often (0: not at all). Metra's
    # positions only change every 30 s, so anything shorter is 30.
    position_seconds = _int_env("HISTORY_POSITION_SECONDS", 120, 0, 3600, warnings)
    if 0 < position_seconds < 30:
        position_seconds = 30
    return Settings(
        api_token=read_secret("METRA_API_TOKEN", warnings, "running schedule-only"),
        config_dir=Path(_text_env("CONFIG_DIR", "/config")),
        static_url=_text_env("METRA_STATIC_URL", "https://schedules.metrarail.com/gtfs/schedule.zip"),
        published_url=_text_env("METRA_PUBLISHED_URL", "https://schedules.metrarail.com/gtfs/published.txt"),
        realtime_base=_text_env("METRA_REALTIME_BASE", "https://gtfspublic.metrarr.com/gtfs/public").rstrip("/"),
        # Metra asks clients not to poll faster than every 30 seconds.
        realtime_interval=_int_env("REALTIME_INTERVAL", 30, 30, 3600, warnings),
        # How often to ask Metra whether a new schedule was published (realtime polling is separate).
        static_check_interval=_int_env("STATIC_CHECK_INTERVAL", 3600, 60, 86400, warnings),
        # Re-download the whole schedule this often even if Metra says it's unchanged (0 = never).
        static_full_refresh_days=_int_env("STATIC_FULL_REFRESH_DAYS", 7, 0, 365, warnings),
        port=_int_env("PORT", DEFAULT_PORT, 1, 65535, warnings),
        host=_text_env("HOST", "0.0.0.0"),
        # Days of realtime history to keep in /config/history.db (0 disables).
        history_days=_int_env("HISTORY_DAYS", 365, 0, 3650, warnings),
        # Per-stop detail for this many days (the board's on-time lines use 30), then daily summaries.
        history_detail_days=_int_env("HISTORY_DETAIL_DAYS", 90, 31, 3650, warnings),
        history_position_seconds=position_seconds,
        home_station=_str_env("HOME_STATION"),
        home_destination=_str_env("HOME_DESTINATION"),
        work_station=_str_env("WORK_STATION"),
        commute_switch_time=switch_time,
        work_days=work_days,
        log_level=level,
        map_download=_bool_env("MAP_DOWNLOAD", True, warnings),
        map_source=_str_env("MAP_SOURCE"),
        map_max_zoom=_int_env("MAP_MAX_ZOOM", 15, 8, 15, warnings),
        map_bbox=map_bbox,
        map_refresh_days=_int_env("MAP_REFRESH_DAYS", 30, 0, 3650, warnings),
        cta_enabled=_bool_env("CTA_ENABLED", True, warnings),
        cta_api_key=read_secret("CTA_TRAIN_TRACKER_KEY", warnings, "CTA uses the schedule only"),
        cta_static_url=_text_env("CTA_STATIC_URL", "https://www.transitchicago.com/downloads/sch_data/google_transit.zip"),
        # How often to ask CTA whether its schedule changed (a small request unless it did).
        cta_static_check_hours=_int_env("CTA_STATIC_CHECK_HOURS", 24, 1, 24 * 30, warnings),
        # Days of CTA history to keep in /config/cta-history.db (0 disables). Kept apart
        # from HISTORY_DAYS because the L makes about five times as many rows a day.
        cta_history_days=_int_env("CTA_HISTORY_DAYS", 90, 0, 3650, warnings),
        allowed_hosts=hosts,
        admin_token=read_secret("ADMIN_TOKEN", warnings, "settings can be changed without a token"),
        export_max_rows=_int_env("EXPORT_MAX_ROWS", 250_000, 1_000, 5_000_000, warnings),
        client_requests_per_minute=_int_env("CLIENT_REQUESTS_PER_MINUTE", 600, 0, 100_000, warnings),
        stop_alerts=_bool_env("STOP_ALERTS", True, warnings),
        ntfy_url=ntfy_url,
        ntfy_token=read_secret("NTFY_TOKEN", warnings, "sending to ntfy without a token"),
        home_assistant_url=ha_url,
        home_assistant_token=ha_token,
        access_team=access_team,
        access_aud=access_aud,
        access_hosts=access_hosts,
        owner_email=owner_email,
        warnings=tuple(warnings),
    )
