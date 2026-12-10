"""Small server-side settings (e.g. the home station), one set per account.

The owner's settings are the file given (e.g. /config/settings.json), as
before accounts existed. Each other account (see app/identity.py) has its own
copy in /config/users/<key>/<same name>, where <key> is a hash of the email.
Which one is used follows the account of the request being handled
(identity.current_user; background tasks set it with identity.as_user).
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Callable

from .identity import current_user, user_key
from .util import atomic_write

# None means "not set here": the owner falls back to the environment
# (HOME_STATION etc.); other accounts have no fallback.
DEFAULTS = {
    "home_station": None,
    "home_dest": None,
    "work_station": None,
    "switch_time": None,  # "HH:MM": before it the app shows home -> work, after it work -> home
    "work_days": None,    # list of weekdays, Monday = 0
}


class SettingsFile:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        # The file as last read, with its modification time and size: boards ask
        # for the settings on every refresh, and the file rarely changes.
        self._seen: tuple[tuple[int, int] | None, dict] | None = None

    def _stamp(self) -> tuple[int, int] | None:
        try:
            st = self.path.stat()
            return st.st_mtime_ns, st.st_size
        except OSError:
            return None

    def load(self) -> dict:
        stamp = self._stamp()
        seen = self._seen
        if seen is None or seen[0] != stamp:
            try:
                data = json.loads(self.path.read_text()) if stamp else {}
            except (OSError, ValueError):
                data = {}
            if not isinstance(data, dict):
                data = {}
            seen = self._seen = (stamp, {**DEFAULTS, **{k: v for k, v in data.items() if k in DEFAULTS}})
        return dict(seen[1])

    def update(self, changes: dict, check: Callable[[dict], None] | None = None) -> dict:
        """Save changes. `check` is given the settings as they would be saved and
        may raise to refuse them: nothing is written then. One update at a time."""
        with self._lock:
            data = self.load()
            data.update({k: v for k, v in changes.items() if k in DEFAULTS})
            if check is not None:
                check(data)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(self.path, json.dumps(data, indent=2).encode())
            self._seen = None
            return data


class UserSettings:
    """The settings file of the current account."""

    def __init__(self, path: Path, users_dir: Path | None = None):
        self.path = path
        self.users_dir = users_dir or path.parent / "users"
        self._owner = SettingsFile(path)
        self._files: dict[str, SettingsFile] = {}
        self._lock = threading.Lock()

    def file(self) -> SettingsFile:
        email = current_user.get()
        if not email:
            return self._owner
        key = user_key(email)
        with self._lock:
            f = self._files.get(key)
            if f is None:
                f = self._files[key] = SettingsFile(self.users_dir / key / self.path.name)
            return f

    def load(self) -> dict:
        return self.file().load()

    def update(self, changes: dict, check: Callable[[dict], None] | None = None) -> dict:
        return self.file().update(changes, check)
