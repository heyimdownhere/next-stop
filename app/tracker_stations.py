"""Station queries: names, the stations list, where you can go from a
station, and which way a train is heading."""

from __future__ import annotations

from collections import Counter

from .static_gtfs import S_ARR, S_SEQ, S_STOP, T_ROUTE, dist_m
from .tracker_core import TrackerCore
from .tracker_helpers import LOOP, STATION_ALIASES, AmbiguousStation, _norm_name
from .util import StaticJson


class StationQueries(TrackerCore):
    def station_label(self, station_id: str) -> str:
        """Display name; stations sharing a name get their line(s), e.g. 'Lake Forest (UP-N)'."""
        s = self.static
        return self._once("labels", self._build_labels).get(station_id) or s.stop_name(station_id) or station_id

    def _build_labels(self) -> dict[str, str]:
        s = self.static
        names = {sid: s.stops[sid]["name"] for sid in s.station_children}
        shared = Counter(names.values())
        return {sid: name if shared[name] == 1 else f"{name} ({'/'.join(self._lines_at(sid)) or sid})"
                for sid, name in names.items()}

    def _lines_at(self, station_id: str) -> list[str]:
        s = self.static
        return sorted({s.trips[trip_id][T_ROUTE] for c in s.station_children[station_id]
                       for _, trip_id, _ in s.stop_departures.get(c, [])})

    # ---- public queries --------------------------------------------------
    def stations(self) -> list[dict]:
        """Every station with its lines, A-Z. Built once per schedule."""
        if not self.static:
            return []
        return self._once("stations", self._build_stations)

    def stations_json(self) -> StaticJson:
        return self._once("stations_json", lambda: StaticJson(self.stations()))

    def _build_stations(self) -> list[dict]:
        s = self.static
        out = [{"id": sid, "name": self.station_label(sid), "lat": s.stops[sid]["lat"], "lon": s.stops[sid]["lon"],
                "routes": self._lines_at(sid)} for sid in s.station_children]
        return sorted(out, key=lambda x: x["name"].lower())

    def destinations(self, station_id: str) -> list[dict]:
        """Stations you can reach from `station_id` on a direct train, nearest first (by
        distance): {id, minutes (shortest scheduled ride), direction (inbound/outbound)}."""
        s = self.static
        if not s:
            return []
        parent, memo = self._once("destinations", lambda: (
            {c: sid for sid, kids in s.station_children.items() for c in kids}, {}))
        if station_id in memo:
            return memo[station_id]
        try:
            here = set(self.station_stops(station_id))
        except KeyError:
            if station_id in s.stops:
                return []  # a stop no train leaves from
            raise
        best: dict[str, tuple[int, str | None]] = {}
        seen_trips: set[str] = set()
        for stop_id in here:
            for dep, trip_id, seq in s.stop_departures.get(stop_id, []):
                if trip_id in seen_trips:
                    continue
                seen_trips.add(trip_id)
                sts = s.trip_stops[trip_id]
                direction = self._direction(stop_id, sts[-1][S_STOP])
                for x in sts:
                    dest = parent.get(x[S_STOP], x[S_STOP])
                    if x[S_SEQ] <= seq or dest == station_id or x[S_STOP] in here:
                        continue
                    mins = max(0, round((x[S_ARR] - dep) / 60))
                    if dest not in best or mins < best[dest][0]:
                        best[dest] = (mins, direction)
        # Order by distance from here, which follows the line; ride times jump around
        # because express trains skip stops.
        home = s.stops.get(station_id) or s.stops[next(iter(here))]

        def dist(sid: str) -> float:
            st = s.stops.get(sid)
            return dist_m(home["lat"], home["lon"], st["lat"], st["lon"]) if st else float("inf")

        out = [{"id": d, "minutes": m, "direction": direc} for d, (m, direc) in best.items()]
        out.sort(key=lambda r: (dist(str(r["id"])), str(r["id"])))
        memo[station_id] = out
        return out

    def _loop_dist(self, stop_id: str | None) -> float | None:
        stop = self.static.stops.get(stop_id or "")
        if not stop:
            return None
        return dist_m(stop["lat"], stop["lon"], *LOOP)

    def _direction(self, from_stop: str, final_stop: str | None) -> str | None:
        """'inbound' if the train ends closer to downtown than where you board. By
        geography, not GTFS direction_id, so it keeps working if Metra renumbers things."""
        here, there = self._loop_dist(from_stop), self._loop_dist(final_stop)
        if here is None or there is None:
            return None
        return "inbound" if there < here else "outbound"

    def find_station(self, query: str, partial: bool = False) -> str:
        """Resolve a station id or name (case/punctuation-insensitive) to its id.

        `partial`: if nothing matches the whole name or its start, also try part of a
        name ("union station"). Settings don't use it, so a mistyped HOME_STATION is
        reported rather than guessed."""
        s = self.static
        if query in s.station_children:
            return query
        q = _norm_name(query)
        idx = self._name_index()
        if q in idx["ids"]:
            return idx["ids"][q]
        if STATION_ALIASES.get(q) in s.station_children:
            return STATION_ALIASES[q]
        labelled = idx["labels"].get(q, [])
        if len(labelled) == 1:
            return labelled[0]
        names = idx["names"]
        matches = ([sid for name, sid in names if name == q]
                   or [sid for name, sid in names if q and name.startswith(q)]
                   or [sid for name, sid in names if partial and len(q) >= 3 and q in name])
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            # e.g. "Lake Forest" is two different stations (MD-N and UP-N).
            lines = {st["id"]: st["routes"] for st in self.stations()}
            raise AmbiguousStation(query, [
                {"id": sid, "name": self.station_label(sid), "lines": lines.get(sid, [])} for sid in sorted(matches)
            ])
        raise KeyError(query)

    def _name_index(self) -> dict:
        """Every station's id, label and name, normalised once per schedule."""
        def build() -> dict:
            s = self.static
            ids: dict[str, str] = {}
            labels: dict[str, list[str]] = {}
            for sid in s.station_children:
                ids.setdefault(_norm_name(sid), sid)
                labels.setdefault(_norm_name(self.station_label(sid)), []).append(sid)
            names = [(_norm_name(s.stops[sid]["name"]), sid) for sid in s.station_children]
            return {"ids": ids, "labels": labels, "names": names}
        return self._once("name_index", build)

    def find_destination(self, query: str, partial: bool = False) -> str:
        """Like find_station, but a destination only needs arrivals, so an
        arrival-only stop (e.g. the end of a line) matches too, by id or exact name."""
        try:
            return self.find_station(query, partial)
        except AmbiguousStation:
            raise
        except KeyError:
            s, q = self.static, _norm_name(query)
            matches = [sid for sid, st in s.stops.items()
                       if sid == query or _norm_name(sid) == q or _norm_name(st["name"]) == q]
            if len(matches) == 1:
                return matches[0]
            raise

    def station_stops(self, station_id: str) -> list[str]:
        """Stop ids belonging to a station id that trains leave from. Raises KeyError."""
        s = self.static
        stop_ids = s.station_children.get(station_id)
        if stop_ids is None and (station_id in s.stop_departures):
            stop_ids = [station_id]
        if not stop_ids:
            raise KeyError(station_id)
        return stop_ids

    def _arrival_stops(self, station_id: str) -> set[str]:
        """Like station_stops, but a stop trains only arrive at counts too."""
        s = self.static
        stops = s.station_children.get(station_id) or ([station_id] if station_id in s.stops else [])
        if not stops:
            raise KeyError(station_id)
        return set(stops)
