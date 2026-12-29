"""docker-compose.yml passes on the settings the docs offer, and leaves the app's defaults alone."""

from __future__ import annotations

import os
import re
from pathlib import Path

from app.config import load_settings

ROOT = Path(__file__).resolve().parent.parent
COMPOSE = (ROOT / "docker-compose.yml").read_text()
# "      NAME: ${NAME:-default}" under environment:
PASSED = dict(re.findall(r"^      ([A-Z_]+): \$\{\1:-(.*)\}$", COMPOSE, re.M))


def test_every_documented_variable_reaches_the_container():
    offered = set(re.findall(r"^(?:# )?([A-Z][A-Z_]+)=", (ROOT / ".env.example").read_text(), re.M))
    assert {"MAP_SOURCE", "ACCESS_HOSTS", "HISTORY_DETAIL_DAYS"} <= offered
    used_by_compose_itself = {"WEB_PORT", "APPDATA"}
    assert offered - used_by_compose_itself <= set(PASSED)
    rows = re.findall(r"^\| (`[A-Z].*?) \|", (ROOT / "README.md").read_text(), re.M)
    table = {name for row in rows for name in re.findall(r"`([A-Z_]+)`", row)}
    assert table - set(PASSED) == {"HOST", "CONFIG_DIR"}  # the README says to add these by hand


def test_without_an_env_file_the_app_gets_its_own_defaults(monkeypatch):
    for name in [*os.environ]:
        if name in PASSED or name.removesuffix("_FILE") in PASSED:
            monkeypatch.delenv(name)
    plain = load_settings()
    for name, value in PASSED.items():
        monkeypatch.setenv(name, value)
    composed = load_settings()
    assert composed == plain and composed.warnings == ()
