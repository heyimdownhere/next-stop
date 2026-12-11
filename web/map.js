/* Map for Next Stop: MapLibre GL with switchable basemaps, opacity
 * controls, 3D buildings and layer toggles. Exposes window.MetraMap. */
(function () {
  "use strict";

  // A route colour for a style attribute: only #rgb/#rrggbb, anything else grey.
  const cssColor = (c) => (/^#[0-9a-f]{3}([0-9a-f]{3})?$/i.test(String(c || "")) ? c : "#888888");

  const SETTINGS_KEY = "metra.map";
  const DEFAULTS = {
    basemap: "auto",       // auto | light | dark | simple | satellite
    basemapOpacity: 100,
    rail: false,           // OpenRailwayMap track overlay
    railOpacity: 70,
    buildings: true,
    buildingOpacity: 40,
    lineOpacity: 90,
    lineWidth: 4,
    stations: true,
    trains: true,
    lines: true,
  };

  // Backgrounds. The map ones are served by the server itself from a Chicago-area
  // OpenStreetMap extract it downloads once (see app/basemap.py), so the
  // browser never contacts a map server for them. "simple" needs no map at
  // all. Satellite is the only online option and is labelled as such.
  // If the server's map isn't available yet, the map ones fall back to the matching
  // online OpenFreeMap style (free, no key), and to "simple" if that fails too.
  const OFM = (name) => `https://tiles.openfreemap.org/styles/${name}`;
  const ONLINE = { light: [OFM("positron")], dark: [OFM("dark"), OFM("fiord")] };
  const BASEMAPS = {
    auto: { label: "Map (matches theme)", local: "auto" },
    light: { label: "Map: light", local: "light", light: true },
    dark: { label: "Map: dark", local: "dark" },
    streets: { label: "Streets (online, OpenFreeMap)", styles: [OFM("liberty"), OFM("bright")], light: true },
    simple: { label: "Simple (no map)" },
    satellite: {
      label: "Satellite (online, Esri)",
      raster: {
        tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"],
        attribution: "Imagery &copy; Esri, Maxar, Earthstar Geographics",
      },
    },
  };
  const MAP_ATTR = 'Map: <a href="https://protomaps.com" target="_blank" rel="noopener">Protomaps</a> &copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a>';
  // Railway infrastructure overlay (tracks, yards, stations) from OpenStreetMap.
  const RAIL_OVERLAY = {
    tiles: ["a", "b", "c"].map((s) => `https://${s}.tiles.openrailwaymap.org/standard/{z}/{x}/{y}.png`),
    attribution: 'Rail overlay: <a href="https://www.openrailwaymap.org/" target="_blank" rel="noopener">OpenRailwayMap</a> (CC-BY-SA)',
  };
  const LOOP = [-87.6345, 41.8812];
  // Buildings appear from street level in (by the camera's zoom). The layer itself
  // starts lower: when the map is tilted, the far distance is drawn from
  // lower-zoom tiles, and a layer that skipped those left a hard edge where
  // 3D buildings stopped and flat footprints began.
  const BUILDINGS_MIN_ZOOM = 15;
  const BUILDINGS_TILE_MIN_ZOOM = 13;

  function loadSettings() {
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem(SETTINGS_KEY) || "{}"); } catch (e) { /* ignore */ }
    const s = { ...DEFAULTS, ...saved };
    // Building opacity used to start at 70%; move anyone still on that old default to 40%.
    if (!saved.v || saved.v < 2) { if (s.buildingOpacity === 70) s.buildingOpacity = 40; s.v = 2; }
    // Older versions had "none": map it onto today's options.
    if (s.basemap === "none") s.basemap = "simple";
    if (!BASEMAPS[s.basemap]) s.basemap = "auto";
    return s;
  }

  function isLight() { return document.documentElement.dataset.theme === "light"; }

  function createMap({ container, onStationClick, popupHtml, onTrainSelect, onLineFocus, dataCredit }) {
    const settings = loadSettings();
    const save = () => localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings));

    const themeBg = () => (isLight() ? "#eef1f5" : "#0f1216");

    const origin = window.location.origin;
    const localReady = () => !!(mapStatus && mapStatus.available);
    const flavorFor = (name) => (BASEMAPS[name].local === "auto" ? (isLight() ? "light" : "dark") : BASEMAPS[name].local);

    // A full map style whose tiles, fonts and icons all come from the server.
    function localStyle(flavor) {
      return {
        version: 8,
        glyphs: `${origin}/map/assets/fonts/{fontstack}/{range}.pbf`,
        sprite: `${origin}/map/assets/sprites/v4/${flavor}`,
        sources: {
          protomaps: {
            type: "vector",
            tiles: [`${origin}/map/tiles/{z}/{x}/{y}.mvt`],
            maxzoom: (mapStatus && mapStatus.max_zoom) || 15,
            attribution: MAP_ATTR,
          },
        },
        layers: basemaps.layers("protomaps", basemaps.namedFlavor(flavor), { lang: "en" }),
      };
    }

    // A style made only of our background (plus satellite imagery if chosen).
    function ownStyle(name) {
      const style = { version: 8, sources: {}, layers: [{ id: "bg", type: "background", paint: { "background-color": themeBg() } }] };
      const r = BASEMAPS[name] && BASEMAPS[name].raster;
      if (r) {
        style.sources.sat = { type: "raster", tiles: r.tiles, tileSize: 256, attribution: r.attribution, maxzoom: 19 };
        style.layers.push({ id: "sat", type: "raster", source: "sat" });
      }
      return style;
    }

    const map = new maplibregl.Map({
      container,
      style: ownStyle("simple"),
      center: [-87.85, 41.88],
      zoom: 8.6,
      maxPitch: 70,
      attributionControl: false,
      dragRotate: true,
      pitchWithRotate: true,
    });
    map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), "top-left");
    map.addControl(new maplibregl.AttributionControl({ compact: true, customAttribution: dataCredit ? dataCredit() : "Data: Metra" }), "bottom-right");
    map.addControl(new maplibregl.GeolocateControl({ positionOptions: { enableHighAccuracy: false }, trackUserLocation: false }), "top-left");

    let markReady;
    const ready = new Promise((resolve) => { markReady = resolve; });
    const trainMarkers = new Map();
    let lastTrains = null;
    let buildingsAdded = false;
    // Overlay data is kept here so it can be re-added after a background change
    // (switching styles replaces every source and layer).
    let linesData = { type: "FeatureCollection", features: [] };
    let stationsData = { type: "FeatureCollection", features: [] };
    let currentBase = "simple";
    let mapStatus = null;  // the server's map: {state, available, max_zoom, progress, ...} from /api/status
    let attempt = null;    // {target, urls, index, timer} while an online style loads
    const failedOnline = new Set();  // online targets that couldn't load (not retried until you pick again)

    // ---- apply settings ----------------------------------------------------
    function activeBasemap() { return currentBase; }

    function applyBasemap() {
      if (map.getLayer("bg")) map.setPaintProperty("bg", "background-color", themeBg());
      if (map.getLayer("base-dim")) {
        // Basemap opacity = fade the background toward the app's own colour.
        map.setPaintProperty("base-dim", "background-color", themeBg());
        map.setPaintProperty("base-dim", "background-opacity", 1 - settings.basemapOpacity / 100);
      }
      if (map.getLayer("rail")) {
        map.setLayoutProperty("rail", "visibility", settings.rail ? "visible" : "none");
        map.setPaintProperty("rail", "raster-opacity", settings.railOpacity / 100);
      }
      if (map.getLayer("buildings-3d")) {
        map.setPaintProperty("buildings-3d", "fill-extrusion-color", buildingColor());
      }
    }

    // Which style should be shown for a chosen background right now:
    // The server's map -> online fallback -> simple.
    function resolved(name) {
      const b = BASEMAPS[name] || BASEMAPS.auto;
      if (b.local) {
        const flavor = flavorFor(name);
        if (localReady()) return `local-${flavor}`;
        // Until the server says whether it has the map, don't reach for the online one.
        if (mapStatus === null) return "simple";
        const online = `online-${flavor}`;
        return failedOnline.has(online) ? "simple" : online;
      }
      if (b.styles) return failedOnline.has(`online-${name}`) ? "simple" : `online-${name}`;
      return BASEMAPS[name] ? name : "simple";
    }

    function onlineUrls(target) {
      const key = target.slice(7);
      return ONLINE[key] || (BASEMAPS[key] && BASEMAPS[key].styles) || [];
    }

    // Switch the background. Overlays are re-added on "style.load".
    function setBasemap(name) {
      if (attempt) { clearTimeout(attempt.timer); attempt = null; }
      const target = resolved(name);
      currentBase = target;
      if (target.startsWith("local-")) {
        try {
          map.setStyle(localStyle(target.slice(6)), { diff: false });
          return;
        } catch (e) {
          console.warn("map: local style failed", e);
          currentBase = "simple";
        }
      }
      if (currentBase.startsWith("online-")) {
        tryOnline(target, onlineUrls(target), 0);
        return;
      }
      map.setStyle(ownStyle(currentBase === "satellite" ? "satellite" : "simple"), { diff: false });
    }

    function tryOnline(target, urls, index) {
      if (index >= urls.length) {
        failedOnline.add(target);
        attempt = null;
        currentBase = "simple";
        console.warn(`map: ${target} unavailable; using Simple`);
        showNote("Online map couldn't load; showing Simple instead");
        map.setStyle(ownStyle("simple"), { diff: false });
        return;
      }
      const url = urls[index];
      attempt = { target, urls, index, url, timer: setTimeout(() => onlineFailed(url), 12000) };
      map.setStyle(url, { diff: false });
    }

    function onlineFailed(url) {
      if (!attempt || attempt.url !== url) return;
      clearTimeout(attempt.timer);
      const { target, urls, index } = attempt;
      tryOnline(target, urls, index + 1);
    }

    // Called with the server's map status; switches to the map once it's downloaded.
    function setMapStatus(st) {
      mapStatus = st || null;
      syncBasemap();
      updateMapStatusLine();
    }

    // Show whatever the chosen background resolves to now (e.g. the map once the server has it).
    function syncBasemap() {
      ready.then(() => { if (resolved(settings.basemap) !== currentBase) setBasemap(settings.basemap); });
    }

    function updateMapStatusLine() {
      const el = document.getElementById("map-dl-status");
      if (!el) return;
      const st = mapStatus;
      let text = "";
      if (!st) text = "";
      else if (st.state === "downloading") {
        const p = st.progress || {};
        const pct = p.stage === "tiles" && p.total ? ` ${Math.round((100 * p.done) / p.total)}%` : "";
        text = `The server is downloading the map${pct}. Using the online map (or Simple) until it's ready.`;
      } else if (st.state === "ready") text = `Map stored on the server (${Math.round((st.size || 0) / 1e6)} MB).`;
      else if (st.state === "error") text = `Map download failed: ${st.error}. Using the online map (or Simple); it will retry.`;
      else if (st.state === "disabled") text = "Map download is turned off (MAP_DOWNLOAD=false).";
      else text = "Map not downloaded yet.";
      el.textContent = text;
    }

    function showNote(text) {
      const note = document.getElementById("map-note");
      if (!note) return;
      note.textContent = text;
      note.hidden = false;
    }

    function buildingColor() {
      const active = activeBasemap();
      const light = active === "local-light" || active === "online-light" || active === "online-streets"
        || (active === "simple" && isLight());
      return [
        "interpolate", ["linear"], ["coalesce", ["get", "render_height"], 0],
        0, light ? "#d6dbe2" : "#2a3340",
        150, light ? "#b7c0cc" : "#3d4a5c",
      ];
    }

    // Fade in around street level (camera zoom), so zoomed out there are no buildings.
    function buildingOpacity() {
      const op = settings.buildingOpacity / 100;
      return ["interpolate", ["linear"], ["zoom"], BUILDINGS_MIN_ZOOM - 0.5, 0, BUILDINGS_MIN_ZOOM, op];
    }

    function ensureBuildings() {
      if (buildingsAdded) return;
      // Buildings come from the server's map too; without it there are none to show.
      let source = "protomaps";
      if (!map.getSource("protomaps")) {
        if (!localReady()) return;
        source = "buildings-src";
        map.addSource(source, {
          type: "vector", tiles: [`${origin}/map/tiles/{z}/{x}/{y}.mvt`],
          maxzoom: (mapStatus && mapStatus.max_zoom) || 15, attribution: MAP_ATTR,
        });
      }
      buildingsAdded = true;
      map.addLayer({
        id: "buildings-3d",
        type: "fill-extrusion",
        source,
        "source-layer": "buildings",
        minzoom: BUILDINGS_TILE_MIN_ZOOM,
        paint: {
          "fill-extrusion-color": buildingColor(),
          // Rise out of the ground over the first zoom level instead of popping in.
          "fill-extrusion-height": ["interpolate", ["linear"], ["zoom"], BUILDINGS_MIN_ZOOM - 0.5, 0, BUILDINGS_MIN_ZOOM + 0.5,
            ["coalesce", ["get", "height"], ["get", "render_height"], 8]],
          "fill-extrusion-base": ["coalesce", ["get", "min_height"], ["get", "render_min_height"], 0],
          "fill-extrusion-opacity": buildingOpacity(),
        },
      }, map.getLayer("lines") ? "lines" : undefined);
    }

    function applyBuildings(animate) {
      if (settings.buildings) ensureBuildings();
      if (map.getLayer("buildings-3d")) {
        map.setLayoutProperty("buildings-3d", "visibility", settings.buildings ? "visible" : "none");
        map.setPaintProperty("buildings-3d", "fill-extrusion-opacity", buildingOpacity());
      }
      if (animate) {
        if (settings.buildings && map.getPitch() < 20) {
          // Zoomed out there is nothing to extrude; show off downtown instead.
          if (map.getZoom() < 12) map.flyTo({ center: LOOP, zoom: BUILDINGS_MIN_ZOOM + 0.8, pitch: 55, bearing: -20, duration: 1500 });
          else map.easeTo({ pitch: 50, zoom: Math.max(map.getZoom(), BUILDINGS_MIN_ZOOM + 0.5), duration: 900 });
        }
        if (!settings.buildings && map.getPitch() > 0) map.easeTo({ pitch: 0, bearing: 0, duration: 700 });
      }
    }

    function applyOverlays() {
      if (map.getLayer("lines")) {
        map.setLayoutProperty("lines", "visibility", settings.lines ? "visible" : "none");
        applyLineHighlight();
      }
      if (map.getLayer("stations")) map.setLayoutProperty("stations", "visibility", settings.stations ? "visible" : "none");
      container.classList.toggle("hide-trains", !settings.trains);
    }

    function applyAll(animate) {
      applyBasemap();
      applyBuildings(animate);
      applyOverlays();
    }

    function addOverlays() {
      if (attempt) { clearTimeout(attempt.timer); attempt = null; }
      buildingsAdded = false;
      if (currentBase !== "simple") {
        // Sits on top of the background; its opacity implements "Basemap opacity".
        map.addLayer({ id: "base-dim", type: "background", paint: { "background-color": themeBg(), "background-opacity": 0 } });
      }
      map.addSource("rail", { type: "raster", tiles: RAIL_OVERLAY.tiles, tileSize: 256, attribution: RAIL_OVERLAY.attribution, maxzoom: 19 });
      map.addLayer({ id: "rail", type: "raster", source: "rail", layout: { visibility: "none" } });
      map.addSource("lines", { type: "geojson", data: linesData });
      map.addLayer({
        id: "lines", type: "line", source: "lines",
        layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": ["get", "color"], "line-width": 4, "line-opacity": 0.9 },
      });
      map.addLayer({
        id: "lines-hit", type: "line", source: "lines",
        paint: { "line-color": "#000", "line-width": 18, "line-opacity": 0 },
      });
      map.addSource("stations", { type: "geojson", data: stationsData });
      map.addLayer({
        id: "stations", type: "circle", source: "stations",
        paint: {
          "circle-radius": ["interpolate", ["linear"], ["zoom"], 8, 2.5, 13, 6],
          "circle-color": "#30363d",
          "circle-stroke-color": "#ffffff",
          "circle-stroke-width": ["interpolate", ["linear"], ["zoom"], 8, 1.2, 13, 2.5],
          "circle-pitch-alignment": "map",
        },
      });
      applyAll(false);
      applyLineFocus();
      markReady();
    }
    map.on("style.load", addOverlays);

    // Station hover/click: bound once, by layer id, so they survive style changes.
    const hover = new maplibregl.Popup({ closeButton: false, closeOnClick: false, offset: 10, className: "hover-popup" });
    map.on("mouseenter", "stations", (e) => {
      map.getCanvas().style.cursor = "pointer";
      const f = e.features[0];
      hover.setLngLat(f.geometry.coordinates).setText(f.properties.name).addTo(map);
    });
    map.on("mouseleave", "stations", () => { map.getCanvas().style.cursor = ""; hover.remove(); });
    map.on("click", "stations", (e) => onStationClick(e.features[0].properties.id));
    map.on("error", (e) => {
      const err = e && e.error;
      console.warn("map:", err ? err.message : e);
      // An online style that fails to load: try the next one, then Simple.
      if (attempt && err && (err.url === attempt.url || String(err.message || "").includes(attempt.url))) onlineFailed(attempt.url);
    });
    syncBasemap();  // e.g. a saved Satellite choice

    // ---- settings panel ----------------------------------------------------
    function buildPanel() {
      const btn = document.getElementById("map-settings-btn");
      const panel = document.getElementById("map-settings");
      const basemapOpts = Object.entries(BASEMAPS).map(([k, b]) => [k, b.label]);
      panel.innerHTML = `
        <h3>Map</h3>
        <label class="row"><span>Basemap</span>
          <select data-k="basemap">${basemapOpts.map(([v, l]) => `<option value="${v}">${l}</option>`).join("")}</select></label>
        <p class="hint" id="map-dl-status"></p>
        <label class="row slider"><span>Basemap opacity</span><input type="range" min="0" max="100" step="5" data-k="basemapOpacity"><output></output></label>
        <label class="row check"><input type="checkbox" data-k="rail"><span>Railway tracks overlay</span></label>
        <label class="row slider"><span>Tracks opacity</span><input type="range" min="10" max="100" step="5" data-k="railOpacity"><output></output></label>
        <label class="row check"><input type="checkbox" data-k="buildings"><span>3D buildings <small class="hint">(appear when zoomed in to street level)</small></span></label>
        <label class="row slider"><span>Building opacity</span><input type="range" min="10" max="100" step="5" data-k="buildingOpacity"><output></output></label>
        <h3>Metra</h3>
        <label class="row check"><input type="checkbox" data-k="lines"><span>Lines</span></label>
        <label class="row slider"><span>Line opacity</span><input type="range" min="10" max="100" step="5" data-k="lineOpacity"><output></output></label>
        <label class="row slider"><span>Line width</span><input type="range" min="1" max="10" step="1" data-k="lineWidth"><output></output></label>
        <label class="row check"><input type="checkbox" data-k="stations"><span>Stations</span></label>
        <label class="row check"><input type="checkbox" data-k="trains"><span>Trains</span></label>
        <div class="btns">
          <button type="button" data-act="reset-view">Reset view</button>
          <button type="button" data-act="defaults">Defaults</button>
        </div>
        <p class="hint">Right-drag (or two-finger drag) to tilt and rotate.</p>`;

      const sync = () => {
        panel.querySelectorAll("[data-k]").forEach((el) => {
          const v = settings[el.dataset.k];
          if (el.type === "checkbox") el.checked = !!v; else el.value = v;
          const out = el.parentElement.querySelector("output");
          if (out) out.textContent = el.dataset.k === "lineWidth" ? `${v}px` : `${v}%`;
        });
        // Nothing to fade on the Simple background.
        const op = panel.querySelector('[data-k="basemapOpacity"]');
        op.disabled = settings.basemap === "simple";
        updateMapStatusLine();
        op.closest(".row").classList.toggle("disabled", op.disabled);
      };
      sync();
      panel.addEventListener("input", (e) => {
        const el = e.target.closest("[data-k]");
        if (!el) return;
        const k = el.dataset.k;
        settings[k] = el.type === "checkbox" ? el.checked : el.type === "range" ? Number(el.value) : el.value;
        save();
        sync();
        if (k === "basemap") { failedOnline.clear(); ready.then(() => setBasemap(settings.basemap)); }
        else ready.then(() => applyAll(k === "buildings"));
      });
      panel.addEventListener("click", (e) => {
        const act = e.target.closest("[data-act]");
        if (!act) return;
        if (act.dataset.act === "reset-view") { map.easeTo({ pitch: 0, bearing: 0, duration: 600 }); fitLines(); }
        if (act.dataset.act === "defaults") {
          const baseChanged = settings.basemap !== DEFAULTS.basemap;
          Object.assign(settings, DEFAULTS); save(); sync();
          ready.then(() => (baseChanged ? setBasemap(settings.basemap) : applyAll(false)));
        }
      });
      const toggle = (open) => { panel.hidden = !open; btn.setAttribute("aria-expanded", String(open)); };
      btn.addEventListener("click", () => toggle(panel.hidden));
      document.addEventListener("keydown", (e) => { if (e.key === "Escape") toggle(false); });
      map.on("mousedown", () => toggle(false));
      map.on("touchstart", () => toggle(false));
    }
    buildPanel();

    // ---- data --------------------------------------------------------------
    let linesBounds = null;
    function fitLines() {
      if (linesBounds) map.fitBounds(linesBounds, { padding: 30, duration: 600 });
    }

    async function setLines(geo) {
      linesData = geo;
      await ready;
      if (map.getSource("lines")) map.getSource("lines").setData(geo);
      const b = new maplibregl.LngLatBounds();
      for (const f of geo.features) for (const c of f.geometry.coordinates) b.extend(c);
      if (!b.isEmpty()) { linesBounds = b; map.fitBounds(b, { padding: 20, duration: 0 }); }
    }

    async function setStations(list) {
      stationsData = {
        type: "FeatureCollection",
        features: list.map((s) => ({ type: "Feature", properties: { id: s.id, name: s.name, routes: `|${(s.routes || []).join("|")}|` }, geometry: { type: "Point", coordinates: [s.lon, s.lat] } })),
      };
      await ready;
      if (map.getSource("stations")) map.getSource("stations").setData(stationsData);
    }

    function trainEl(t) {
      const el = document.createElement("div");
      el.className = "train-marker";
      if (t.trip_id) el.dataset.trip = t.trip_id;
      if (t.route_id) el.dataset.route = t.route_id;
      el.setAttribute("role", "button");
      el.setAttribute("aria-label", `${t.route_short || "Train"} to ${t.destination || "unknown"}`);
      styleTrainEl(el, t);
      return el;
    }
    function styleTrainEl(el, t) {
      const rot = t.bearing == null ? null : `${t.bearing}deg`;
      el.innerHTML = `<div class="train-dot${t.live ? "" : " est"}${t.delay >= 360 ? " late" : ""}" style="--c:${cssColor(t.color)}">${rot ? `<span class="arrow" style="--rot:${rot}"></span>` : ""}</div>`;
    }

    // ---- one line in focus (Map tab chips / tapping a line) -------------------
    let lineFocus = null;  // route id
    function applyLineFocus() {
      if (map.getLayer("stations")) map.setFilter("stations", lineFocus ? ["in", `|${lineFocus}|`, ["get", "routes"]] : null);
      for (const m of trainMarkers.values()) {
        const el = m.getElement();
        el.classList.toggle("off-line", !!lineFocus && el.dataset.route !== lineFocus);
      }
      applyLineHighlight();
    }
    function lineBounds(rid) {
      const b = new maplibregl.LngLatBounds();
      for (const f of linesData.features) if (f.properties.route_id === rid) for (const c of f.geometry.coordinates) b.extend(c);
      return b.isEmpty() ? null : b;
    }
    // Focus one line (or null for all): highlight it, show only its trains and stations, fit it on screen.
    function setLineFocus(rid, opts = {}) {
      lineFocus = rid || null;
      ready.then(() => {
        applyLineFocus();
        if (opts.fit !== false) {
          const b = lineFocus ? lineBounds(lineFocus) : null;
          const pad = opts.padding || { top: 150, bottom: 170, left: 40, right: 40 };
          if (b) map.fitBounds(b, { padding: pad, maxZoom: 12, duration: 950, easing: (t) => 1 - Math.pow(1 - t, 4) });
          else if (!lineFocus) fitLines();
        }
      });
      if (onLineFocus && !opts.silent) onLineFocus(lineFocus);
    }
    map.on("mouseenter", "lines-hit", () => { map.getCanvas().style.cursor = "pointer"; });
    map.on("mouseleave", "lines-hit", () => { map.getCanvas().style.cursor = ""; });
    map.on("click", "lines-hit", (e) => {
      const target = e.originalEvent && e.originalEvent.target;
      if (target && target.closest && target.closest(".maplibregl-marker, .maplibregl-popup")) return;
      if (map.queryRenderedFeatures(e.point, { layers: ["stations"] }).length) return;  // a station tap wins
      const rid = e.features[0] && e.features[0].properties.route_id;
      if (rid && rid !== lineFocus) setLineFocus(rid, { fit: false });
    });

    // ---- selected train: its marker ringed, its line highlighted -------------
    let selected = null;  // {id, tripId, routeId}
    function applyLineHighlight() {
      if (!map.getLayer("lines")) return;
      const op = settings.lineOpacity / 100;
      const rid = (selected && selected.routeId) || lineFocus;
      // Zoom must be the outermost expression (only one zoom curve is allowed), so the
      // highlighted line's extra width goes inside each stop.
      const k = rid ? ["case", ["==", ["get", "route_id"], rid], 1.5, 1] : 1;
      const at = (base) => (rid ? ["*", base, k] : base);
      const w = ["interpolate", ["linear"], ["zoom"], 8, at(settings.lineWidth * 0.6), 14, at(settings.lineWidth * 1.6)];
      map.setPaintProperty("lines", "line-opacity", rid ? ["case", ["==", ["get", "route_id"], rid], Math.max(op, 0.95), op * 0.25] : op);
      map.setPaintProperty("lines", "line-width", w);
    }
    function markSelected() {
      for (const [id, m] of trainMarkers) m.getElement().classList.toggle("selected", !!selected && id === selected.id);
    }
    function setSelected(t, notify) {
      selected = t ? { id: t.id, tripId: t.trip_id, routeId: t.route_id } : null;
      markSelected();
      ready.then(applyLineHighlight);
      if (notify && onTrainSelect) onTrainSelect(t || null);
    }
    // Select a train by trip (from the board). Returns false if it isn't on the map.
    function selectTrip(tripId, routeId) {
      const t = lastTrains && lastTrains.trains.find((x) => x.trip_id === tripId);
      if (!t) {
        // Not running yet: just highlight its line.
        selected = routeId ? { id: null, tripId, routeId } : null;
        markSelected();
        ready.then(applyLineHighlight);
        for (const m of trainMarkers.values()) if (m.getPopup().isOpen()) m.togglePopup();
        return false;
      }
      setSelected(t, false);
      for (const [id, other] of trainMarkers) if (id !== t.id && other.getPopup().isOpen()) other.togglePopup();
      const m = trainMarkers.get(t.id);
      map.flyTo({ center: [t.lon, t.lat], zoom: Math.max(map.getZoom(), 13), duration: 800 });
      if (m && !m.getPopup().isOpen()) m.togglePopup();
      return true;
    }
    function clearSelection(notify) {
      if (!selected) return;
      setSelected(null, notify);
    }
    // Tapping empty map clears the selection (not taps on markers or stations).
    map.on("click", (e) => {
      const target = e.originalEvent && e.originalEvent.target;
      if (target && target.closest && target.closest(".maplibregl-marker, .maplibregl-popup")) return;
      if (map.getLayer("stations") && map.queryRenderedFeatures(e.point, { layers: ["stations"] }).length) return;
      clearSelection(true);
    });

    function updateTrains(data) {
      lastTrains = data;
      const seen = new Set();
      for (const t of data.trains) {
        seen.add(t.id);
        let m = trainMarkers.get(t.id);
        if (!m) {
          // focusAfterOpen: false: opening it (a tap on the board selects the train) must not
          // move focus, or the browser jumps the page to the map and a double-tap misses.
          // Its text is made when it opens (and kept up to date while open), not for
          // every train on every poll.
          const popup = new maplibregl.Popup({ offset: 14, maxWidth: "280px", focusAfterOpen: false });
          const el = trainEl(t);
          const id = t.id;
          popup.on("open", () => {
            const cur = lastTrains && lastTrains.trains.find((x) => x.id === id);
            if (cur) popup.setHTML(popupHtml(cur));
          });
          el.addEventListener("click", () => {
            const cur = lastTrains && lastTrains.trains.find((x) => x.id === id);
            if (cur) setSelected(cur, true);
          });
          popup.on("close", () => { if (selected && selected.id === id) clearSelection(true); });
          m = new maplibregl.Marker({ element: el, rotationAlignment: "viewport", pitchAlignment: "viewport" })
            .setLngLat([t.lon, t.lat]).setPopup(popup).addTo(map);
          trainMarkers.set(t.id, m);
        } else {
          m.setLngLat([t.lon, t.lat]);
          styleTrainEl(m.getElement(), t);
          if (m.getPopup().isOpen()) m.getPopup().setHTML(popupHtml(t));
        }
      }
      for (const [id, m] of trainMarkers) {
        if (!seen.has(id)) { m.remove(); trainMarkers.delete(id); }
      }
      // A train picked on the board before it started shows up once it's running.
      if (selected && !selected.id && selected.tripId) {
        const t = data.trains.find((x) => x.trip_id === selected.tripId);
        if (t) selected.id = t.id;
      }
      markSelected();
      if (lineFocus) applyLineFocus();
    }
    // Refresh open popups (e.g. after the board changes).
    function refreshPopups() {
      if (!lastTrains) return;
      for (const t of lastTrains.trains) {
        const m = trainMarkers.get(t.id);
        if (m && m.getPopup().isOpen()) m.getPopup().setHTML(popupHtml(t));
      }
    }

    // ---- home / work / current station markers ----------------------------
    const HOUSE = '<path d="M12 3 2 11.5h3V21h5.5v-6h3v6H19v-9.5h3L12 3Z"/>';
    const CASE = '<path d="M9 3h6a2 2 0 0 1 2 2v2h3a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2h3V5a2 2 0 0 1 2-2Zm0 4h6V5H9v2Z"/>';
    const placeMarkers = {};
    let places = {};

    function placeEl(kind, label, name) {
      const el = document.createElement("div");
      el.className = `place-marker place-${kind}`;
      el.setAttribute("role", "button");
      el.setAttribute("aria-label", `${label}: ${name}`);
      if (kind === "current") {
        el.innerHTML = '<span class="place-ring"></span>';
      } else {
        el.innerHTML = `<span class="place-pin"><svg viewBox="0 0 24 24" aria-hidden="true">${kind === "home" ? HOUSE : CASE}</svg></span>`
          + `<span class="place-label"><b>${label}</b> ${name.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]))}</span>`;
      }
      return el;
    }

    /** places: {home: {id,name,lat,lon}|null, work: ...|null, current: ...|null} */
    async function setPlaces(next) {
      await ready;
      for (const kind of ["current", "home", "work"]) {
        const p = next[kind];
        // The ring only marks a station that isn't already shown as home/work.
        const hidden = !p || (kind === "current" && [next.home, next.work].some((q) => q && q.id === p.id));
        const prev = places[kind];
        if (hidden) {
          if (placeMarkers[kind]) { placeMarkers[kind].remove(); delete placeMarkers[kind]; }
          continue;
        }
        if (placeMarkers[kind] && prev && prev.id === p.id) continue;
        if (placeMarkers[kind]) placeMarkers[kind].remove();
        const label = kind === "home" ? "Home" : kind === "work" ? "Work" : "";
        const el = placeEl(kind, label, p.name);
        el.addEventListener("click", (e) => { e.stopPropagation(); onStationClick(p.id); });
        placeMarkers[kind] = new maplibregl.Marker({
          element: el, anchor: kind === "current" ? "center" : "bottom", pitchAlignment: "viewport", rotationAlignment: "viewport",
        }).setLngLat([p.lon, p.lat]).addTo(map);
      }
      places = next;
      commuteCtl.update();
    }

    // How much of the map is covered by the panels floating over it (line chips and the
    // "Trains to …" chip on top, the note and line card at the bottom), so a fit keeps
    // the pins clear of them.
    function overlayInsets() {
      const box = map.getContainer().getBoundingClientRect();
      const wrap = map.getContainer().parentElement;
      let top = 0, bottom = 0;
      if (box.height) {
        for (const el of wrap.querySelectorAll(".map-head, .map-clear")) {
          if (el.hidden || !el.offsetParent) continue;
          const r = el.getBoundingClientRect();
          if (r.height && r.top < box.top + box.height / 2) top = Math.max(top, r.bottom - box.top);
        }
        for (const el of wrap.querySelectorAll(".map-note, .line-card")) {
          if (el.hidden || !el.offsetParent) continue;
          const r = el.getBoundingClientRect();
          if (r.height && r.bottom > box.top + box.height / 2) bottom = Math.max(bottom, box.bottom - r.top);
        }
      }
      return { top, bottom };
    }

    // The camera right after the last commute fit. While it hasn't moved since, the map is
    // still "framed on the commute", and a change in the map's size (tab switch, rotating
    // the phone, the page settling on load) fits it again instead of leaving it off-centre.
    let framedCam = null;
    const camKey = () => {
      const c = map.getCenter();
      return [c.lng.toFixed(6), c.lat.toFixed(6), map.getZoom().toFixed(4), map.getBearing().toFixed(2), map.getPitch().toFixed(2)].join();
    };

    /** Frame home and work (or whichever is set). Returns false if neither is set. */
    function fitPlaces(animate = true) {
      const pts = [places.home, places.work].filter(Boolean);
      if (!pts.length) return false;
      const box = map.getContainer();
      if (!box.clientWidth || !box.clientHeight) { framedCam = "pending"; return true; }  // hidden: fit once it's shown
      const ins = overlayInsets();
      const opts = { duration: animate ? 800 : 0 };
      if (pts.length === 1) {
        // Centre the pin in the clear part of the map.
        map.flyTo({ ...opts, center: [pts[0].lon, pts[0].lat], zoom: 12.5, offset: [0, (ins.top - ins.bottom) / 2] });
      } else {
        const b = new maplibregl.LngLatBounds();
        pts.forEach((p) => b.extend([p.lon, p.lat]));
        // Room for the pins + labels above each point, clear of the floating panels.
        const w = box.clientWidth, h = box.clientHeight;
        let top = ins.top + 84, bottom = ins.bottom + 30;
        if (top + bottom > h * 0.7) { const k = (h * 0.7) / (top + bottom); top *= k; bottom *= k; }
        const side = Math.min(140, w * 0.2);  // pin labels are centred on the pin and ~150-200px wide
        map.fitBounds(b, { ...opts, padding: { top, bottom, left: side, right: side }, maxZoom: 13 });
      }
      if (animate) {
        framedCam = null;
        map.once("moveend", () => { framedCam = camKey(); });
      } else framedCam = camKey();
      return true;
    }
    // Fit the commute again if the map is still framed on it (e.g. a panel over the map came or went).
    function keepFramed() {
      if (framedCam && (framedCam === "pending" || framedCam === camKey())) fitPlaces(false);
    }
    map.on("resize", keepFramed);
    // A panel over the map appearing or going away (the "Trains to …" chip, the note at the
    // bottom) changes the clear area: keep the commute framed inside it.
    {
      let queued = false;
      const panels = new MutationObserver(() => {
        if (queued) return;
        queued = true;
        requestAnimationFrame(() => { queued = false; keepFramed(); });
      });
      for (const el of map.getContainer().parentElement.querySelectorAll(".map-head, .map-clear, .map-note, .line-card")) {
        panels.observe(el, { attributes: true, attributeFilter: ["hidden"] });
      }
    }

    // Map button: jump back to your commute.
    const commuteCtl = {
      el: null,
      onAdd() {
        const wrap = document.createElement("div");
        wrap.className = "maplibregl-ctrl maplibregl-ctrl-group";
        wrap.innerHTML = `<button type="button" class="commute-ctl" title="Show my commute" aria-label="Show my commute"><svg viewBox="0 0 24 24" aria-hidden="true">${HOUSE}</svg></button>`;
        wrap.querySelector("button").addEventListener("click", () => fitPlaces(true));
        this.el = wrap;
        this.update();
        return wrap;
      },
      onRemove() { this.el.remove(); },
      update() { if (this.el) this.el.hidden = !(places.home || places.work); },
    };
    map.addControl(commuteCtl, "top-left");

    return {
      map,
      setLines,
      setStations,
      updateTrains,
      resize() { map.resize(); },
      selectTrip,
      clearSelection,
      fitLines,
      setLineFocus,
      get lineFocus() { return lineFocus; },
      closePopups() { for (const m of trainMarkers.values()) if (m.getPopup().isOpen()) m.togglePopup(); },
      refreshPopups,
      get selectedTrip() { return selected && selected.tripId; },
      setPlaces,
      fitPlaces,
      keepFramed,
      flyTo(lat, lon) { map.flyTo({ center: [lon, lat], zoom: Math.max(map.getZoom(), 12.5), duration: 800 }); },
      onThemeChange() {
        ready.then(() => {
          if (resolved(settings.basemap) !== currentBase) setBasemap(settings.basemap);
          else applyBasemap();
        });
      },
      setMapStatus,
      get lastTrains() { return lastTrains; },
    };
  }

  // ---- lazy start -----------------------------------------------------------
  // MapLibre is big (about 300 KB compressed, and a long task to start), and on a phone
  // the map sits below the board or on its own tab. index.html only names its files
  // (<script type="x-lazy">, <link rel="x-lazy-stylesheet">, so the server still
  // versions their addresses); they load when the map is about to be seen.
  let libs = null;
  function loadLibs() {
    if (libs) return libs;
    const url = (el) => new URL(el.getAttribute("src") || el.getAttribute("href"), document.baseURI).href;
    const css = document.getElementById("maplibre-css");
    const cssLoaded = !css || css.rel === "stylesheet" ? null : new Promise((ok) => {
      css.addEventListener("load", ok, { once: true });
      css.addEventListener("error", ok, { once: true });  // the map still works without it
      css.rel = "stylesheet";
    });
    const script = (el) => new Promise((ok, fail) => {
      const s = document.createElement("script");
      s.src = url(el);
      s.onload = ok;
      s.onerror = () => fail(new Error(`Couldn't load ${s.src}`));
      document.head.appendChild(s);
    });
    const ml = document.getElementById("maplibre-js"), bm = document.getElementById("basemaps-js");
    libs = Promise.all([
      cssLoaded,
      window.maplibregl || !ml ? null : import(url(ml)),
      window.basemaps || !bm ? null : script(bm),
    ]).catch((e) => { libs = null; throw e; });
    return libs;
  }

  /** Same interface as createMap's result, but the map is only made (and MapLibre only
   * downloaded) once the container comes near the screen, or start() is called.
   * Until then, calls that set what the map shows are kept (the last of each kind) and
   * replayed on the new map; the rest do nothing. opts.onCreate runs once it exists.
   * Nothing happens until observe() (or start()) is called. */
  function lazyMap(opts) {
    let real = null, starting = null, lastTrains = null, io = null;
    const pending = new Map();  // kind -> [method, args]
    const keep = (kind, method, args) => pending.set(kind, [method, args]);
    const pend = (kind) => pending.get(kind);

    function start() {
      if (real || starting) return starting || Promise.resolve();
      starting = loadLibs().then(async () => {
        if (io) io.disconnect();
        real = createMap(opts);
        // What the map shows first, then where it looks.
        for (const kind of ["status", "lines", "stations", "places", "trains", "camera", "focus"]) {
          const p = pend(kind);
          if (p) { pending.delete(kind); await real[p[0]](...p[1]); }
        }
        // Calls made while the map was being set up went straight to it.
        const sel = pend("select");
        pending.clear();
        if (opts.onCreate) await opts.onCreate();
        if (sel && !real.selectedTrip) real.selectTrip(...sel[1]);
      }).catch((e) => { starting = null; console.warn(e); });
      return starting;
    }

    // Watch for the map nearing the screen. Called once the board has been drawn: before
    // that the page is short, and the map would look "near" on every phone.
    function observe() {
      if (io || real || starting) return;
      if (!("IntersectionObserver" in window)) { start(); return; }
      io = new IntersectionObserver((entries) => {
        if (entries.some((e) => e.isIntersecting)) start();
      }, { rootMargin: "200px" });
      requestAnimationFrame(() => io.observe(opts.container));
    }

    const call = (method, kind, ret) => (...args) => {
      if (real) return real[method](...args);
      keep(kind, method, args);
      return ret;
    };
    const noop = (method) => (...args) => (real ? real[method](...args) : undefined);
    return {
      start,
      observe,
      get created() { return !!real; },
      get map() { return real && real.map; },
      setMapStatus: call("setMapStatus", "status"),
      setLines: call("setLines", "lines", Promise.resolve()),
      setStations: call("setStations", "stations", Promise.resolve()),
      setPlaces: call("setPlaces", "places", Promise.resolve()),
      updateTrains(data) { if (real) return real.updateTrains(data); lastTrains = data; keep("trains", "updateTrains", [data]); },
      fitPlaces: call("fitPlaces", "camera", true),
      fitLines: call("fitLines", "camera"),
      flyTo: call("flyTo", "camera"),
      selectTrip: call("selectTrip", "select", true),
      clearSelection(notify) { if (real) return real.clearSelection(notify); pending.delete("select"); },
      setLineFocus(rid, o) {
        if (real) return real.setLineFocus(rid, o);
        if (rid) keep("focus", "setLineFocus", [rid, o]); else pending.delete("focus");
      },
      get lineFocus() { return real ? real.lineFocus : (pend("focus") ? pend("focus")[1][0] : null); },
      get selectedTrip() { return real ? real.selectedTrip : (pend("select") ? pend("select")[1][0] : null); },
      get lastTrains() { return real ? real.lastTrains : lastTrains; },
      resize: noop("resize"),
      keepFramed: noop("keepFramed"),
      closePopups: noop("closePopups"),
      refreshPopups: noop("refreshPopups"),
      onThemeChange: noop("onThemeChange"),
    };
  }

  window.MetraMap = { create: createMap, lazy: lazyMap };
})();
