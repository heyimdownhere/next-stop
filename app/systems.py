"""The transit systems the app serves: each a tracker plus a router with its API
under /api/<id>/. To add one, write its tracker and router and register it in
app.main.create_app."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from fastapi import APIRouter


class Tracker(Protocol):
    """What the app needs from any system's tracker."""

    @property
    def loaded(self) -> bool:
        """The schedule is in memory: the system can answer questions."""

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    def status(self) -> dict: ...


@dataclass
class System:
    id: str            # "metra", "cta": the part of the address after /api/
    name: str
    tracker: Tracker
    router: APIRouter  # routes without a prefix; mounted at /api/<id>
    enabled: bool = True
    live: bool = False  # has a key/token for live data

    def summary(self) -> dict:
        return {"id": self.id, "name": self.name, "enabled": self.enabled,
                "loaded": bool(self.enabled and self.tracker.loaded), "live": self.live,
                "api": f"/api/{self.id}"}
