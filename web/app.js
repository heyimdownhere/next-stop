/* Next Stop frontend. Talks only to this server's /api endpoints. */
(function () {
  "use strict";

  const STATION_KEY = "metra.station";
  const THEME_KEY = "metra.theme";
  const DEST_KEY = "metra.dest";
  const TAB_KEY = "metra.tab";
  const VIEW_KEY = "metra.view";
  const DISMISSED_KEY = "metra.alerts.dismissed";

  const state = {
    tz: "America/Chicago",
    interval: 30,
    stations: [],
    stationById: new Map(),
    station: localStorage.getItem(STATION_KEY),
    dest: localStorage.getItem(DEST_KEY),
    home: { home_station: null, home_dest: null },
    departures: null,
    status: null,
  };

  const $ = (id) => document.getElementById(id);
  // Wall display (/?kiosk, set up in index.html): the board for the commute
  // leg of the moment, in large type, with no map, boxes or buttons.
  const KIOSK = document.documentElement.classList.contains("kiosk");

  // ---------- motion: one set of helpers so everything moves the same way ----------
  const reduceMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
  // Show an element with its enter animation (see .anim-enter in style.css).
  function enter(el) {
    if (!el) return;
    const wasHidden = el.hidden;
    const wasLeaving = el.classList.contains("anim-leave");
    el._animToken = (el._animToken || 0) + 1;  // cancels a leave() still in progress
    el.hidden = false;
    el.classList.remove("anim-leave");
    if (!wasHidden && !wasLeaving) return;
    if (reduceMotion()) return;
    el.classList.remove("anim-enter");
    void el.offsetWidth;  // restart the animation
    el.classList.add("anim-enter");
    el.addEventListener("animationend", () => el.classList.remove("anim-enter"), { once: true });
  }
  // Hide an element after its leave animation; `done` runs once it's hidden.
  function leave(el, done) {
    if (!el) return;
    if (el.hidden || reduceMotion()) { el.hidden = true; if (done) done(); return; }
    let finished = false;
    const token = el._animToken = (el._animToken || 0) + 1;
    const fin = () => {
      if (finished || el._animToken !== token) return;  // re-opened meanwhile
      finished = true;
      el.classList.remove("anim-leave");
      el.hidden = true;
      if (done) done();
    };
    el.classList.remove("anim-enter");
    el.classList.add("anim-leave");
    el.addEventListener("animationend", fin, { once: true });
    setTimeout(fin, 320);  // in case the animation never runs
  }
  // Fade/slide a list's items in one after another (only when the view changes).
  function staggerIn(container) {
    if (!container || reduceMotion()) return;
    [...container.children].forEach((c, i) => c.style.setProperty("--i", String(Math.min(i, 10))));
    container.classList.remove("list-enter");
    void container.offsetWidth;
    container.classList.add("list-enter");
    clearTimeout(container._animT);
    container._animT = setTimeout(() => container.classList.remove("list-enter"), 700);
  }
  // A short message at the bottom of the screen.
  function toast(text) {
    let el = document.getElementById("toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "toast"; el.className = "toast"; el.setAttribute("role", "status"); el.hidden = true;
      document.body.appendChild(el);
    }
    el.textContent = text;
    enter(el);
    clearTimeout(el._t);
    el._t = setTimeout(() => leave(el), 4000);
  }
  function fadeIn(el) {
    if (!el || reduceMotion()) return;
    el.classList.remove("fade-in");
    void el.offsetWidth;
    el.classList.add("fade-in");
    el.addEventListener("animationend", () => el.classList.remove("fade-in"), { once: true });
  }
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  // Only http(s) links from the transit agencies' alerts become links.
  const safeUrl = (u) => (typeof u === "string" && /^https?:\/\//i.test(u.trim()) ? u.trim() : null);

  // Changing settings. If the server has an ADMIN_TOKEN, ask for it once and keep it on this device.
  const TOKEN_KEY = "nextstop.adminToken";
  const putJson = (path, values) => sendJson("PUT", path, values);
  async function sendJson(method, path, values, extraHeaders) {
    const send = () => fetch(path, {
      method,
      headers: { "Content-Type": "application/json", "X-Admin-Token": localStorage.getItem(TOKEN_KEY) || "", ...extraHeaders },
      body: values === undefined ? undefined : JSON.stringify(values),
    });
    let r = await send();
    if (r.status === 401) {
      const token = prompt("This server needs its admin token (ADMIN_TOKEN) to change settings:");
      if (token) { localStorage.setItem(TOKEN_KEY, token.trim()); r = await send(); }
    }
    if (r.status === 401) localStorage.removeItem(TOKEN_KEY);
    return r;
  }

  // Live answers skip the browser's cache. The ones that only change with the
  // schedule (stations, line shapes: STATIC_API) are kept and revalidated: the
  // server answers an empty 304 while its ETag still matches.
  const STATIC_API = /^\/api\/(?:cta\/)?(?:stations|lines)$/;
  async function api(path) {
    const r = await fetch(path, { cache: STATIC_API.test(path) ? "no-cache" : "no-store" });
    if (!r.ok) throw new Error(`${path}: HTTP ${r.status}`);
    // With no connection the service worker (sw.js) answers with the copy it
    // saved, marked with when (ms).
    const savedAt = Number(r.headers.get("x-saved-at")) || 0;
    setOffline(savedAt);
    const data = await r.json();
    // Countdowns use the server's clock, not the phone's (which may be off).
    // A saved answer's clock is old, so it's left out.
    if (!savedAt && data && typeof data.generated_at === "number") {
      state.clockOffset = data.generated_at - Date.now() / 1000;
    }
    return data;
  }

  // ---------- offline: the last board, saved on this phone ----------
  state.savedAt = null;  // ms: when the oldest saved answer on screen was saved; null when online
  function setOffline(savedAt) {
    const was = state.savedAt;
    state.savedAt = savedAt ? Math.min(was || savedAt, savedAt) : null;
    if (was !== state.savedAt) showOffline();
  }
  function showOffline() {
    const el = $("offline-note");
    el.hidden = !state.savedAt;
    if (state.savedAt) {
      const at = state.savedAt / 1000;
      const when = Date.now() / 1000 - at > 12 * 3600 ? fmtDateTime(at) : fmtTime(at);
      el.textContent = `No connection. Showing trains saved at ${when}; times may have changed.`;
      const pill = $("mode-pill");
      pill.classList.remove("live");
      pill.classList.add("warn");
      pill.textContent = "Offline";
      pill.title = `No connection to the server. Saved at ${when}.`;
    } else if (state.status) {
      refreshStatus();  // back online: the pill says Live again
    }
  }
  // The app opens instantly next time, even with no signal (https only:
  // browsers allow service workers on secure addresses and localhost).
  if ("serviceWorker" in navigator && window.isSecureContext) {
    addEventListener("load", () => {
      navigator.serviceWorker.register("/sw.js").then(() => navigator.serviceWorker.ready).then((reg) => {
        // Files loaded before the worker was in charge (the first visit): save them too.
        const urls = performance.getEntriesByType("resource").map((e) => e.name).filter((u) => u.startsWith(location.origin));
        if (reg.active) reg.active.postMessage({ type: "save", urls });
      }).catch((e) => console.warn("Offline start unavailable:", e));
    });
  }
  const serverNow = () => Date.now() / 1000 + (state.clockOffset || 0);

  // ---------- Metra data statement (license: shown with the data) ----------
  // "When Metra last updated this data" + "not sponsored, affiliated, or operated by Metra".
  let dateTimeFmt = null;
  function fmtDateTime(epoch) {
    if (!dateTimeFmt) dateTimeFmt = new Intl.DateTimeFormat([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZone: state.tz });
    return dateTimeFmt.format(new Date(epoch * 1000));
  }
  const DISCLAIMER = "Not sponsored, affiliated, or operated by Metra.";
  function dataStatement(asOf, what) {
    const a = asOf || {};
    const when = a.realtime_updated ? `Metra ${what} data last updated ${fmtDateTime(a.realtime_updated)}.`
      : a.schedule_published ? `Metra schedule data published ${a.schedule_published}.`
      : "Data from Metra.";
    return `${when} Not sponsored, affiliated, or operated by Metra.`;
  }

  // ---------- formatting ----------
  let timeFmt = null;
  function fmtTime(epoch) {
    if (!timeFmt) timeFmt = new Intl.DateTimeFormat([], { hour: "numeric", minute: "2-digit", timeZone: state.tz });
    return timeFmt.format(new Date(epoch * 1000));
  }
  // "10:26 AM" with a smaller AM/PM, kept on one line.
  function bigTime(epoch) {
    const t = fmtTime(epoch);
    const m = t.match(/^(.*?)\s*([AaPp]\.?\s?[Mm]\.?)$/);
    return m ? `${esc(m[1])}<span class="ampm">${esc(m[2])}</span>` : esc(t);
  }
  // Metra counts a train as on time if it's less than 6 minutes late:
  // amber for 1-5 min, red from 6.
  function delayHtml(delay, approx) {
    if (delay == null) return "";
    const m = Math.round(delay / 60);
    const pre = approx ? "~" : "";
    if (m >= 6) return `<span class="delay late">${pre}${m} min late</span>`;
    if (m >= 1) return `<span class="delay minor">${pre}${m} min late</span>`;
    if (m <= -1) return `<span class="delay early">${-m} min early</span>`;
    return `<span class="delay ontime">On time</span>`;
  }
  function chip(short, color, text) {
    return `<span class="chip" style="background:${esc(color)};color:${esc(text)}">${esc(short)}</span>`;
  }
  function ago(epoch) {
    const s = Math.max(0, Math.round(serverNow() - epoch));
    return s < 60 ? `${s}s ago` : `${Math.round(s / 60)} min ago`;
  }

  // ---------- theme ----------
  $("theme-toggle").addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    const root = document.documentElement;
    if (!reduceMotion()) {
      root.classList.add("theme-anim");
      clearTimeout(root._themeT);
      root._themeT = setTimeout(() => root.classList.remove("theme-anim"), 450);
    }
    root.dataset.theme = next;
    localStorage.setItem(THEME_KEY, next);
    document.querySelector('meta[name="theme-color"]').content = next === "light" ? "#ffffff" : "#0f1216";
    mapView.onThemeChange();
  });

  // ---------- map ----------
  function trainPopup(t) {
    const title = `${chip(t.route_short || "?", t.color, t.text_color)} ${esc(t.route_name || "Metra")}`;
    const rows = [];
    if (t.train) rows.push(["Train", esc(t.train)]);
    rows.push(["To", esc(t.destination || "—")]);
    rows.push([t.stopped ? "At" : "Next", esc(t.next_stop || "—")]);
    const status = !t.live ? '<span class="muted">Estimated from schedule</span>'
      : t.tracking ? `${delayHtml(t.delay, true) || "On time"} <span class="muted">(from GPS)</span>`
      : (delayHtml(t.delay) || "Live");
    rows.push(["Status", status]);
    if (t.delay_reason) rows.push(["Reason", esc(t.delay_reason)]);
    if (t.timestamp) rows.push(["Updated", ago(t.timestamp)]);
    if (t.snapped_m >= 5) rows.push(["Map spot", `<span class="muted">Drawn on the track line. Metra's GPS put it ${t.snapped_m} m away.</span>`]);
    // Is this train on the board you're looking at?
    const d = state.departures;
    const row = d && t.trip_id && (d.departures || []).find((r) => r.trip_id === t.trip_id);
    const from = d && d.station ? d.station.name : "";
    const foot = row && row.skipped
      ? `<div class="popup-board"><span>Skips ${esc(from)} (was due <b>${esc(fmtTime(row.time))}</b>)</span></div>`
      : row
      ? `<div class="popup-board"><span>Leaves ${esc(from)} <b>${esc(fmtTime(row.time))}</b></span></div>`
      : (from ? `<div class="popup-board muted">Not in the ${esc(from)} list</div>` : "");
    return `<div class="popup"><h3>${title}</h3><dl>${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>${foot}</div>`;
  }

  // Made (and MapLibre downloaded) only once the map is about to be seen: see lazyMap in map.js.
  const mapView = MetraMap.lazy({
    container: $("map"),
    dataCredit: () => (CTA.active() ? "Data: CTA" : "Data: Metra"),
    // The map exists now: fetch its trains (skipped until then).
    onCreate: () => refreshTrains(),
    onStationClick: (id) => (CTA.active() ? CTA.selectStation(id, { pan: false }) : selectStation(id, { pan: false })),
    popupHtml: (t) => (t.system === "cta" ? CTA.popup(t) : trainPopup(t)),
    onLineFocus: (rid) => {
      mapView.closePopups();
      renderMapHead(rid);
      // Redraw the trains once the zoom to the line has finished, not during it.
      clearTimeout(state.lineFocusT);
      state.lineFocusT = setTimeout(refreshTrains, rid ? 750 : 0);
    },
    // A train tapped on the map: highlight it on the board too.
    onTrainSelect: (t) => {
      state.selectedTrip = t ? t.trip_id : null;
      // Highlight its row; on a computer also scroll the board to it (on a phone that would leave the map).
      markBoardSelection(!narrow());
    },
  });

  // ---------- Map tab: header with line chips, and a card for the focused line ----------
  function mapRoutes() {
    if (CTA.active()) return CTA.routes();
    const routes = ((state.status && state.status.routes) || []).slice();
    return routes.sort((a, b) => String(a.short_name).localeCompare(String(b.short_name)));
  }
  // Let the map's buttons and notes sit clear of the header and the line card.
  function measureMapOverlays() {
    const wrap = document.querySelector(".map-wrap");
    const head = $("map-head"), card = $("line-card");
    if (!head.hidden) wrap.style.setProperty("--map-head-h", `${head.offsetHeight + 4}px`);
    if (!card.hidden) wrap.style.setProperty("--line-card-h", `${card.offsetHeight + 12}px`);
  }
  window.addEventListener("resize", () => requestAnimationFrame(measureMapOverlays));
  function renderMapHead(focus = mapView.lineFocus) {
    const routes = mapRoutes();
    const chip = (id, label, color) => `<button type="button" class="line-chip${(focus || null) === id ? " on" : ""}" data-route="${esc(id || "")}" role="tab" aria-selected="${(focus || null) === id}">${color ? `<i style="background:${esc(color)}"></i>` : ""}${esc(label)}</button>`;
    $("line-pin").innerHTML = chip(null, "All", null);
    $("line-chips").innerHTML = routes.map((r) => chip(r.id, r.short_name, r.color)).join("");
    const on = $("line-chips").querySelector(".line-chip.on");
    if (on && on.scrollIntoView) on.scrollIntoView({ block: "nearest", inline: "nearest" });
    renderLineCard(focus);
  }
  function renderLineCard(focus) {
    const card = $("line-card");
    const r = focus && mapRoutes().find((x) => x.id === focus);
    document.querySelector(".map-wrap").classList.toggle("has-line-card", !!r);
    if (!r) { if (!card.hidden) leave(card); return; }
    const nStations = (CTA.active() ? CTA.stations() : state.stations).filter((s) => s.routes.includes(r.id)).length;
    const trains = ((mapView.lastTrains && mapView.lastTrains.trains) || []).filter((t) => t.route_id === r.id);
    const late = trains.filter((t) => t.delay >= 360).length;
    $("line-card-top").innerHTML = `${chip(r.short_name, r.color, r.text_color)}<b>${esc(r.long_name || r.short_name)}</b>`;
    $("line-card-info").textContent = `${nStations} stations · ${trains.length} train${trains.length === 1 ? "" : "s"} on the map`
      + (late ? ` · ${late} running 6+ min late` : "") + ". Tap a station to see its trains.";
    if (card.hidden) enter(card);
    requestAnimationFrame(measureMapOverlays);
  }
  $("map-chip-bar").addEventListener("click", (e) => {
    const b = e.target.closest(".line-chip");
    if (b) mapView.setLineFocus(b.dataset.route || null);
  });
  $("line-card-x").addEventListener("click", () => mapView.setLineFocus(null));
  // Tap the line card: open the Timetable tab for this line, direction by time of day.
  state.ttLine = null;  // {route, direction} while the Timetable shows a whole line
  function defaultDirection() {
    // Toward downtown before the commute switch time (or noon), away from downtown after.
    const sw = (state.home && state.home.switch_time) || "12:00";
    const hhmm = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: state.tz })
      .format(new Date(serverNow() * 1000));
    return hhmm < sw ? "inbound" : "outbound";
  }
  // Show one line's timetable (null: back to your station's timetable).
  function setTtLine(rid) {
    const dir = state.ttLine ? state.ttLine.direction : defaultDirection();
    state.ttLine = rid ? { route: rid, direction: dir } : null;
    state.departures = null;
    if (state.tab !== "timetable") { $("tab-timetable").click(); return; }
    applyView();
    refreshDepartures();
  }
  $("line-card-open").addEventListener("click", () => {
    if (!mapView.lineFocus) return;
    state.ttLine = null;  // start from the time-of-day direction
    setTtLine(mapView.lineFocus);
  });
  // Timetable tab: a strip of lines on top; "My station" goes back to the station timetable.
  function renderTtHead() {
    if (CTA.active()) return CTA.renderTtHead();
    const focus = state.ttLine ? state.ttLine.route : null;
    const chip = (id, label, color) => `<button type="button" class="line-chip${focus === id ? " on" : ""}" data-route="${esc(id || "")}" role="tab" aria-selected="${focus === id}">${color ? `<i style="background:${esc(color)}"></i>` : ""}${esc(label)}</button>`;
    $("tt-line-pin").innerHTML = chip(null, "📍 Station", null);
    $("tt-line-chips").innerHTML = mapRoutes().map((r) => chip(r.id, r.short_name, r.color)).join("");
    const on = $("tt-line-chips").querySelector(".line-chip.on");
    if (on && on.scrollIntoView) on.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
  $("tt-chip-bar").addEventListener("click", (e) => {
    const b = e.target.closest(".line-chip");
    if (!b) return;
    const rid = b.dataset.route || null;
    if (CTA.active()) return CTA.setTtLine(rid);
    if (rid === (state.ttLine ? state.ttLine.route : null)) return;
    setTtLine(rid);
  });

  // ---------- train selection (board <-> map) ----------
  function markBoardSelection(scroll) {
    let hit = null;
    document.querySelectorAll("#board-list .dep[data-trip]").forEach((li) => {
      const on = !!state.selectedTrip && li.dataset.trip === state.selectedTrip;
      li.classList.toggle("selected", on);
      const b = li.querySelector(".dep-hit");
      if (b) b.setAttribute("aria-pressed", String(on));
      if (on) hit = li;
    });
    if (hit && scroll) hit.scrollIntoView({ behavior: "smooth", block: "center" });
    updateClear();
    return hit;
  }
  const narrow = () => matchMedia("(max-width: 820px)").matches;
  // A tap on a train on the board: it's picked out on the map too (the tap also opens
  // its stops, see "Tap any train" below).
  function pickBoardTrain(li) {
    if (mapHidden()) return;
    const trip = li.dataset.trip;
    if (state.selectedTrip === trip) return;
    state.selectedTrip = trip;
    markBoardSelection(false);
    selectOnMap(trip, li.dataset.route);
  }
  // Pick a train out on the map. If the map has been off screen, its trains are
  // fetched first, so a running train isn't taken for one that hasn't started.
  async function selectOnMap(trip, route) {
    if (trainsOld()) await refreshTrains(true);
    if (state.selectedTrip !== trip) return;
    if (!mapView.selectTrip(trip, route)) {
      const note = $("map-note");
      note.textContent = "That train isn't running yet; its line is highlighted";
      note.hidden = false;
    }
  }
  $("board-list").addEventListener("click", (e) => {
    if (CTA.active() || e.target.closest("a, button:not(.dep-hit)")) return;
    const li = e.target.closest(".dep[data-trip]");
    if (li) pickBoardTrain(li);
  });
  $("board-list").addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const li = e.target.closest(".dep[data-trip]");
    if (li) { e.preventDefault(); pickBoardTrain(li); }
  });

  // The "Going to" station the map's trains are filtered to, or null. Only trains
  // from your station toward it are shown, unless you chose all trains, or picked a
  // line (Map tab chips) that doesn't run between the two: then that line's trains
  // are all shown, rather than an empty line.
  function onTrip(routeId) {
    const dest = state.dest && state.stationById.get(state.dest);
    const from = state.station && state.stationById.get(state.station);
    return !!dest && (dest.routes || []).includes(routeId) && (!from || (from.routes || []).includes(routeId));
  }
  function mapTripDest(focus = mapView.lineFocus) {
    const dest = view.mapTrains !== "all" && state.dest && state.stationById.get(state.dest);
    return dest && (!focus || onTrip(focus)) ? dest : null;
  }

  // Train positions are only for the map: while it's off screen (on a phone it's
  // below the board) they aren't asked for, and scrolling to it catches up at once.
  state.mapOnScreen = true;  // until the observer below says otherwise
  state.trainsAt = 0;        // ms: when train positions were last asked for
  state.trainsStale = false; // a refresh was skipped since
  // Whether to ask for train positions now (force: even with the map off screen).
  function trainsWanted(force) {
    if (!force && !state.mapOnScreen) { state.trainsStale = true; return false; }
    state.trainsAt = Date.now();
    state.trainsStale = false;
    return true;
  }
  const trainsOld = () => state.trainsStale || Date.now() - state.trainsAt > state.interval * 1000;
  if ("IntersectionObserver" in window) {
    new IntersectionObserver((entries) => {
      const was = state.mapOnScreen;
      state.mapOnScreen = entries[entries.length - 1].isIntersecting;
      if (state.mapOnScreen && !was && state.stations.length && trainsOld()) refreshTrains();
    }).observe(document.querySelector(".map-wrap"));
  }

  async function refreshTrains(force = false) {
    if (CTA.active()) return CTA.refreshTrains(force);
    if (mapHidden()) return;  // timetable only: no train positions needed
    if (!mapView.created) return;  // not made yet: its trains are fetched when it is (onCreate)
    if (!trainsWanted(force)) return;  // made, but scrolled off screen
    let data;
    const dest = mapTripDest();
    updateClear();
    const from = dest && state.station ? `&from=${encodeURIComponent(state.station)}` : "";
    try { data = await api(dest ? `/api/trains?to=${encodeURIComponent(state.dest)}${from}` : "/api/trains"); } catch (e) { console.warn(e); return; }
    mapView.updateTrains(data);
    $("map-data").textContent = DISCLAIMER;
    if (mapView.lineFocus) renderLineCard(mapView.lineFocus);
    const asOf = data.data_as_of || {};
    const when = asOf.realtime_updated ? ` · ${fmtDateTime(asOf.realtime_updated)}` : "";
    $("map-data").hidden = false;
    const focus = mapView.lineFocus;
    const n = focus ? data.trains.filter((t) => t.route_id === focus).length : data.trains.length;
    const focusName = focus ? `${(mapRoutes().find((r) => r.id === focus) || {}).short_name || focus} ` : "";
    const note = $("map-note");
    const going = state.dest && state.stationById.get(state.dest);
    const offTrip = focus && !dest && going && view.mapTrains !== "all"
      ? ` · not on your trip, so all shown` : "";
    note.textContent = `${n} ${focusName}train${n === 1 ? "" : "s"}${dest ? ` to ${dest.name}` : ""}${offTrip} · ${data.source === "schedule" ? "positions estimated from schedule" : "live positions"}${when}`;
    note.hidden = false;
  }

  // ---------- station pickers ----------
  function routeChips(ids) {
    const routes = (state.status && state.status.routes) || [];
    return ids.map((id) => {
      const r = routes.find((x) => x.id === id);
      return r ? chip(r.short_name, r.color, r.text_color) : chip(id, "#888", "#fff");
    }).join("");
  }

  // "upn", "UP-N" and "up n" all match the UP-N line.
  const norm = (x) => String(x).toLowerCase().replace(/[^a-z0-9]/g, "");

  function stationMatches(q) {
    const raw = q.trim().toLowerCase();
    const nq = norm(q);
    if (!nq) return state.stations.slice();
    const routes = (state.status && state.status.routes) || [];
    const lineIds = new Set(routes
      .filter((r) => norm(r.id) === nq || norm(r.short_name) === nq || norm(r.long_name).startsWith(nq))
      .map((r) => r.id));
    const scored = [];
    for (const s of state.stations) {
      const name = s.name.toLowerCase();
      let score = -1;
      if (name.startsWith(raw)) score = 0;
      else if (name.includes(raw) || norm(s.name).includes(nq) || norm(s.id).includes(nq)) score = 1;
      else if (s.routes.some((r) => lineIds.has(r))) score = 2;
      if (score >= 0) scored.push([score, s]);
    }
    scored.sort((a, b) => a[0] - b[0] || a[1].name.localeCompare(b[1].name));
    return scored.map((x) => x[1]);
  }

  // Going-to suggestions: only stations with a direct train from "From",
  // grouped by direction and nearest first. Loaded once per From station.
  state.dests = {};
  const destsLoading = {};
  function loadDests(id) {
    if (!id || state.dests[id]) return Promise.resolve();
    if (!destsLoading[id]) {
      destsLoading[id] = api(`/api/destinations?station=${encodeURIComponent(id)}`)
        .then((list) => { state.dests[id] = list; })
        .catch((e) => { console.warn(e); state.dests[id] = "error"; })
        .finally(() => { delete destsLoading[id]; });
    }
    return destsLoading[id];
  }
  function destSuggestions(q) {
    const list = state.station && state.dests[state.station];
    if (list === "error") return stationMatches(q);  // couldn't load: don't block picking
    if (!list) {
      if (!state.station) return stationMatches(q);
      // Not loaded yet: wait for it rather than offering every station.
      loadDests(state.station).then(() => toPicker.refresh());
      return [{ header: "Loading stations…" }];
    }
    const reach = new Map(list.map((d) => [d.id, d]));
    const withHint = (st) => ({ ...st, hint: `${reach.get(st.id).minutes} min` });
    const from = state.stationById.get(state.station);
    if (!q.trim()) {
      const out = [];
      for (const [dir, label] of [["inbound", "Toward downtown"], ["outbound", "Away from downtown"], [null, "Other direct trains"]]) {
        const group = list.filter((d) => (d.direction || null) === dir && state.stationById.has(d.id));
        if (!group.length) continue;
        out.push({ header: label });
        group.forEach((d) => out.push(withHint(state.stationById.get(d.id))));
      }
      return out.length ? out : [{ header: `No direct trains from ${from ? from.name : "here"}` }];
    }
    // Typing: only stations with a direct train can be picked. Others that match are
    // shown greyed out with their line, so it's clear why they aren't offered.
    const all = stationMatches(q).filter((st) => st.id !== state.station);
    const direct = all.filter((st) => reach.has(st.id)).map(withHint);
    const other = all.filter((st) => !reach.has(st.id)).slice(0, 8)
      .map((st) => ({ ...st, disabled: true, hint: "no direct train" }));
    return direct.concat(other.length ? [{ header: `No direct train from ${from ? from.name : "here"}` }, ...other] : []);
  }

  function makePicker({ inputId, listId, getValue, onSelect, allowClear, clearLabel = "Any destination", suggest = stationMatches,
                       nameOf = (id) => { const st = state.stationById.get(id); return st ? st.name : ""; } }) {
    const input = $(inputId);
    const list = $(listId);
    let matches = [];
    let active = -1;
    const current = () => nameOf(getValue()) || "";

    function open(isOpen) {
      if (isOpen) enter(list); else list.hidden = true;
      input.setAttribute("aria-expanded", String(isOpen));
    }
    function render() {
      const items = suggest(input.value).slice(0, 120);
      matches = items.filter((x) => !x.header && !x.disabled);
      active = matches.length ? 0 : -1;
      const clear = allowClear && getValue() ? `<li role="option" data-id="" class="clear-opt">${esc(clearLabel)}</li>` : "";
      let i = -1;
      list.innerHTML = clear + (items.length
        ? items.map((st) => {
          if (st.header) return `<li class="group" role="presentation">${esc(st.header)}</li>`;
          if (st.disabled) return `<li class="disabled" aria-disabled="true"><span>${esc(st.name)} <small class="muted">${esc(st.hint || "")}</small></span><span class="chips">${routeChips(st.routes)}</span></li>`;
          i += 1;
          return `<li role="option" id="${listId}-${i}" data-id="${esc(st.id)}" aria-selected="${i === active}"><span>${esc(st.name)}${st.hint ? ` <small class="muted">${esc(st.hint)}</small>` : ""}</span><span class="chips">${st.chips != null ? st.chips : routeChips(st.routes)}</span></li>`;
        }).join("")
        : '<li class="empty">No matching stations</li>');
      open(true);
    }
    function setActive(i) {
      if (!matches.length) return;
      active = (i + matches.length) % matches.length;
      list.querySelectorAll("li[id]").forEach((li) => li.setAttribute("aria-selected", String(li.id === `${listId}-${active}`)));
      const el = $(`${listId}-${active}`);
      if (el) el.scrollIntoView({ block: "nearest" });
      input.setAttribute("aria-activedescendant", `${listId}-${active}`);
    }
    function choose(id) {
      open(false);
      input.blur();
      onSelect(id);
      input.value = current();
    }

    input.addEventListener("focus", () => { input.select(); render(); });
    input.addEventListener("input", render);
    input.addEventListener("search", () => { if (allowClear && !input.value) choose(""); });
    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") { e.preventDefault(); if (list.hidden) render(); else setActive(active + 1); }
      else if (e.key === "ArrowUp") { e.preventDefault(); setActive(active - 1); }
      else if (e.key === "Enter") {
        e.preventDefault();
        if (allowClear && !input.value.trim()) choose("");
        else if (matches[active]) choose(matches[active].id);
      }
      else if (e.key === "Escape") { open(false); input.value = current(); input.blur(); }
    });
    list.addEventListener("mousedown", (e) => {
      const li = e.target.closest("li[data-id]");
      if (li) { e.preventDefault(); choose(li.dataset.id); }
    });
    input.addEventListener("blur", () => setTimeout(() => { open(false); input.value = current(); }, 120));
    return {
      sync: () => { input.value = current(); },
      open: () => input.focus(),
      refresh: () => { if (!list.hidden && document.activeElement === input) render(); },
    };
  }

  const fromPicker = makePicker({
    inputId: "station-input", listId: "station-list",
    getValue: () => state.station,
    onSelect: (id) => selectStation(id),
  });
  const toPicker = makePicker({
    inputId: "dest-input", listId: "dest-list", allowClear: true, suggest: destSuggestions,
    getValue: () => state.dest,
    onSelect: (id) => selectDest(id),
  });

  $("board-swap").addEventListener("click", () => (CTA.active() ? CTA.swap() : $("swap-btn").click()));

  // "Clear": drop the Going-to station and any selected train, and show every train.
  // Clear everything: From, Going to, any line view and selected train. The map
  // shows every train; "To home"/"To work" brings the commute back.
  function clearView() {
    if (CTA.active()) return CTA.clear();
    state.selectedTrip = null;
    state.line = null;
    state.ttLine = null;
    mapView.clearSelection(false);
    mapView.closePopups();
    state.station = null;
    localStorage.removeItem(STATION_KEY);
    fromPicker.sync();
    selectDest("");  // also refreshes the board and the map's trains
    if (pickersHidden()) { pickersOpen = true; applyView(); }  // so a station can be picked
    mapView.fitLines();
  }
  function updateClear() {
    $("clear-btn").hidden = !(state.station || state.dest || state.selectedTrip || state.line || state.ttLine);
    const chip = $("map-clear");
    const dest = state.dest && state.stationById.get(state.dest);
    if (dest) chip.innerHTML = `Trains to <b>${esc(dest.name)}</b> <span>· Show all ✕</span>`;
    // Hidden while a line that isn't on the trip is picked: the map shows all its trains then.
    const filtering = dest && (view.mapTrains === "all" || mapTripDest());
    if (state.tab === "map" && filtering) { if (chip.hidden) enter(chip); } else chip.hidden = true;
  }
  $("clear-btn").addEventListener("click", clearView);
  $("map-clear").addEventListener("click", clearView);
  // Tap a station name in the board title: centre the map on it.
  $("board-title").addEventListener("click", (e) => {
    const b = e.target.closest(".title-stn");
    const st = b && state.stationById.get(b.dataset.stn);
    if (!st) return;
    mapView.flyTo(st.lat, st.lon);
    if (narrow()) $("map").scrollIntoView({ behavior: "smooth", block: "center" });
  });
  $("swap-btn").addEventListener("click", () => {
    if (!state.station || !state.dest) return;
    const from = state.station;
    state.station = state.dest;
    state.dest = from;
    loadDests(state.station);
    localStorage.setItem(STATION_KEY, state.station);
    localStorage.setItem(DEST_KEY, state.dest);
    fromPicker.sync();
    toPicker.sync();
    updateHomeUi();
    refreshDepartures();
    refreshTrains();
  });

  function selectStation(id, opts = {}) {
    const st = state.stationById.get(id);
    if (!st) return;
    state.station = id;
    state.line = null;
    state.ttLine = null;
    localStorage.setItem(STATION_KEY, id);
    loadDests(id).then(() => {
      if (state.station !== id) return;
      // A "Going to" with no direct train from the new From station can't show anything: drop it.
      const reach = state.dests[id];
      if (state.dest && Array.isArray(reach) && !reach.some((x) => x.id === state.dest)) {
        const gone = state.stationById.get(state.dest);
        selectDest("");
        toast(`No direct train from ${st.name} to ${gone ? gone.name : "that station"}, so "Going to" was cleared.`);
      } else renderBoard();
    });
    if (state.dest === id) selectDest("", { refresh: false });
    fromPicker.sync();
    $("board-title").textContent = st.name;
    updateHomeUi();
    renderAlerts();
    if (opts.pan !== false) mapView.flyTo(st.lat, st.lon);
    refreshDepartures();
    refreshTrains();
  }

  function selectDest(id, opts = {}) {
    state.dest = id && state.stationById.has(id) ? id : null;
    if (state.dest) state.line = null;
    if (state.dest) localStorage.setItem(DEST_KEY, state.dest); else localStorage.removeItem(DEST_KEY);
    toPicker.sync();
    updateHomeUi();
    renderAlerts();
    if (opts.refresh !== false) { refreshDepartures(); refreshTrains(); }
  }

  // ---------- home / work / commute ----------
  // state.home is the server's commute profile: home_station, home_dest,
  // work_station, switch_time, work_days, source/work_source ("app"/"env"),
  // and leg = {leg: "to_work"|"to_home"|"home", from, to} for right now.
  const viewIs = (from, to) => !!from && state.station === from && (state.dest || null) === (to || null);
  const isHome = () => viewIs(state.home.home_station, state.home.home_dest);
  const isWork = () => !!state.home.work_station && state.station === state.home.work_station;
  const onLeg = () => !!state.home.leg && viewIs(state.home.leg.from, state.home.leg.to);

  // Tag shown next to the board title for the commute views.
  function viewTag() {
    const p = state.home;
    if (viewIs(p.home_station, p.work_station) && p.work_station) return "TO WORK";
    if (viewIs(p.work_station, p.home_station) && p.work_station) return "TO HOME";
    if (isHome()) return "HOME";
    if (isWork()) return "WORK";
    return "";
  }

  // Home / work / current-station markers on the map.
  function syncMapPlaces() {
    const pick = (id) => {
      const st = id && state.stationById.get(id);
      return st ? { id: st.id, name: st.name, lat: st.lat, lon: st.lon } : null;
    };
    return mapView.setPlaces({
      home: pick(state.home.home_station),
      work: pick(state.home.work_station),
      current: pick(state.station),
    });
  }

  function updateHomeUi() {
    if (CTA.active()) return;  // the CTA side draws its own Home/Work
    if (state.stations.length) syncMapPlaces();
    const p = state.home;
    const homeBtn = $("home-btn"), workBtn = $("work-btn"), go = $("go-home-btn");
    const atHome = !!p.home_station && state.station === p.home_station;
    const atWork = !!p.work_station && state.station === p.work_station;
    // Home and Work are always there (From row: jump to that station; "Set as …" when not set yet).
    homeBtn.hidden = false;
    workBtn.hidden = false;
    $("board-swap").hidden = !(state.station && state.dest) || (state.tab === "timetable" && !!state.ttLine);
    updateClear();
    homeBtn.classList.toggle("is-home", atHome);
    $("home-btn-text").textContent = p.home_station ? "Home" : "Set as home";
    homeBtn.title = p.home_station ? (atHome ? "Your home station" : "Show your home station") : "Make this your home station";
    homeBtn.disabled = !p.home_station && (!state.station || atWork);
    workBtn.classList.toggle("is-home", atWork);
    $("work-btn-text").textContent = p.work_station ? "Work" : "Set as work";
    workBtn.title = p.work_station ? (atWork ? "Your work station" : "Show your work station") : "Make this your work station";
    workBtn.disabled = !p.work_station && (!state.station || atHome);
    // Board: To home / To work are always there; the trip you're looking at is highlighted.
    const goWork = $("go-work-btn");
    const both = !!(p.home_station && p.work_station);
    const onToWork = both ? viewIs(p.home_station, p.work_station) : !!p.work_station && atWork && !state.dest;
    const onToHome = both ? viewIs(p.work_station, p.home_station) : isHome();
    go.classList.toggle("is-on", onToHome);
    goWork.classList.toggle("is-on", onToWork);
    $("go-home-text").textContent = p.home_station ? "Home" : "Set home";
    $("go-work-text").textContent = p.work_station ? "Work" : "Set work";
    go.title = p.home_station ? (p.work_station ? "Trains from work to home" : "Trains from your home station") : "Make the From station your home";
    goWork.title = p.work_station ? (p.home_station ? "Trains from home to work" : "Trains from your work station") : "Make the From station your work";
  }

  async function saveProfile(values, what) {
    try {
      const r = await putJson("/api/settings", values);
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
      state.home = await r.json();
      localStorage.setItem(HAS_HOME_KEY, state.home.home_station ? "1" : "0");
      // Home just set: the boxes would hide (pickers "auto"); keep them open until Done.
      if (pickersHidden() && !$("picker").hidden) { pickersOpen = true; applyView(); }
      if (!$("settings-page").hidden) fillSettings();
    } catch (e) {
      console.warn(e);
      alert(`Couldn't save the ${what}: ${e.message}`);
    }
    updateHomeUi();
    renderBoard();
    renderAlerts();
  }

  const envNote = (name) => `This comes from the ${name} setting on the server (Docker/Unraid). Change it there, or set a different one here to override it.`;

  $("home-btn").addEventListener("click", () => {
    const p = state.home;
    if (p.home_station) {
      if (state.station !== p.home_station) selectStation(p.home_station);
    } else {
      // Keep a "Going to" as the home destination only when no work station is set.
      saveProfile({ home_station: state.station, home_dest: p.work_station ? null : (state.dest || null) }, "home station");
    }
  });

  $("work-btn").addEventListener("click", () => {
    const p = state.home;
    if (p.work_station) {
      if (state.station !== p.work_station) selectStation(p.work_station);
    } else {
      saveProfile({ work_station: state.station }, "work station");
    }
  });

  function goToLeg() {
    const leg = state.home.leg;
    if (!leg) return;
    if (pickersOpen && pickersHidden()) { pickersOpen = false; applyView(); }  // opened by Clear
    selectDest(leg.to || "", { refresh: false });
    selectStation(leg.from);
  }
  // To home / To work: the commute in that direction (or just the station if only one is set).
  function goTrip(kind) {
    if (CTA.active()) return CTA.goTrip(kind);
    const p = state.home;
    const target = kind === "home" ? p.home_station : p.work_station;
    const other = kind === "home" ? p.work_station : p.home_station;
    if (!target) {
      if (!state.station) { openSettings(); return; }
      if (state.station === other) { alert(`That's your ${kind === "home" ? "work" : "home"} station.`); return; }
      saveProfile(kind === "home" ? { home_station: state.station } : { work_station: state.station }, `${kind} station`);
      return;
    }
    if (pickersOpen && pickersHidden()) { pickersOpen = false; applyView(); }  // opened by Clear
    if (other) { selectDest(target, { refresh: false }); selectStation(other); }
    else { selectDest(kind === "home" ? (p.home_dest || "") : "", { refresh: false }); selectStation(target); }
  }
  $("go-home-btn").addEventListener("click", () => goTrip("home"));
  $("go-work-btn").addEventListener("click", () => goTrip("work"));

  // ---------- commute settings panel ----------
  // Works whether or not anything is configured: unset stations show
  // "Not set", time and days show their defaults. Values that come from the
  // Docker/Unraid settings are labelled, and only sent back if changed.
  const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  // Typical times to start looking at trains home; any other time can be typed in.
  const TIME_PRESETS = [["12:00", "Noon"], ["14:00", "2 PM"], ["15:00", "3 PM"], ["16:00", "4 PM"],
    ["17:00", "5 PM"], ["18:00", "6 PM"], ["19:00", "7 PM"]];
  const draft = { home: null, work: null };
  // The commute editor edits the commute of the system you're on: Metra's, or CTA's.
  let cmCta = false;
  const cmSuggest = (q) => (cmCta ? CTA.suggest(q) : stationMatches(q));
  const cmName = (id) => (cmCta ? CTA.stationName(id) : (state.stationById.get(id) || {}).name || "");
  const homePick = makePicker({
    inputId: "cm-home", listId: "cm-home-list", allowClear: true, clearLabel: "Not set", suggest: cmSuggest, nameOf: cmName,
    getValue: () => draft.home, onSelect: (id) => { draft.home = id || null; syncDraft(); },
  });
  const workPick = makePicker({
    inputId: "cm-work", listId: "cm-work-list", allowClear: true, clearLabel: "No work station", suggest: cmSuggest, nameOf: cmName,
    getValue: () => draft.work, onSelect: (id) => { draft.work = id || null; syncDraft(); },
  });
  $("cm-days").innerHTML = DAYS.map((d, i) =>
    `<label class="day"><input type="checkbox" name="day" value="${i}"><span>${d}</span></label>`).join("");
  $("cm-time-presets").innerHTML = TIME_PRESETS.map(([t, label]) =>
    `<button type="button" class="chip-btn" data-time="${t}">${label}</button>`).join("");
  $("cm-time-presets").addEventListener("click", (e) => {
    const b = e.target.closest("[data-time]");
    if (b) { $("cm-time").value = b.dataset.time; syncDraft(); }
  });
  $("cm-time").addEventListener("input", syncDraft);

  function syncDraft() {
    homePick.sync();
    workPick.sync();
    const hasWork = !!draft.work;
    $("cm-work-fields").hidden = !hasWork;
    $("cm-work-note").hidden = hasWork;
    const t = $("cm-time").value;
    document.querySelectorAll("#cm-time-presets [data-time]").forEach((b) => b.classList.toggle("on", b.dataset.time === t));
  }

  function openCommute() {
    cmCta = CTA.active();
    const p = cmCta ? CTA.profile() : state.home;
    draft.home = p.home_station || null;
    draft.work = p.work_station || null;
    const src = (s, name) => (!cmCta && s === "env" ? `from ${name}` : "");
    $("cm-home-src").textContent = src(p.source, "HOME_STATION");
    $("cm-work-src").textContent = src(p.work_source, "WORK_STATION");
    $("cm-time").value = p.switch_time || "12:00";
    document.querySelectorAll("#cm-days input").forEach((cb) => { cb.checked = (p.work_days || [0, 1, 2, 3, 4]).includes(Number(cb.value)); });
    syncDraft();
    $("commute-dialog").showModal();
    if (!draft.home) setTimeout(() => $("cm-home").focus(), 50);
  }

  $("commute-cancel").addEventListener("click", () => $("commute-dialog").close());
  $("commute-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const p = cmCta ? CTA.profile() : state.home;
    if (draft.home && draft.work && draft.home === draft.work) { alert("Home and work need to be different stations."); return; }
    if (draft.work && !draft.home) { alert("Pick a home station too, so the app knows where to take you after work."); return; }
    const days = [...document.querySelectorAll("#cm-days input:checked")].map((cb) => Number(cb.value));
    if (draft.work && !days.length) { alert("Pick at least one workday."); return; }
    const values = { switch_time: $("cm-time").value || null, work_days: days };
    // Only send stations that changed, so values from the environment aren't copied into the app.
    if (draft.home !== (p.home_station || null)) { values.home_station = draft.home; values.home_dest = null; }
    if (draft.work !== (p.work_station || null)) values.work_station = draft.work;
    $("commute-dialog").close();
    if (cmCta) { await CTA.saveCommute(values); fillSettings(); return; }
    await saveProfile(values, "commute");
    goToLeg();
  });

  // First run: nothing configured anywhere -> invite the user to set it up.
  // ✕ closes it for good on this device (per system); Settings → Edit commute still sets it up.
  const SETUP_CLOSED = (sys) => `next.setup.closed.${sys}`;
  const setupClosed = (sys) => localStorage.getItem(SETUP_CLOSED(sys)) === "1";
  function setupCardHtml(sys = "metra", hasHome = !!state.home.home_station) {
    if (hasHome || setupClosed(sys)) return "";
    return `<li class="setup-card" data-sys="${sys}"><div><b>Set up your commute</b><br><span class="muted small">Pick your home (and work) station so the app opens on the right trains.</span></div><button type="button" class="primary" id="setup-commute">Set up</button><button type="button" class="setup-x" aria-label="Close" title="Close (set it up later in Settings)">✕</button></li>`;
  }
  document.addEventListener("click", (e) => {
    if (e.target.id === "setup-commute") openCommute();
    const x = e.target.closest(".setup-x");
    if (x) {
      const card = x.closest(".setup-card");
      localStorage.setItem(SETUP_CLOSED(card.dataset.sys || "metra"), "1");
      card.remove();
    }
  });

  // ---------- departure board ----------
  // Which list the board shows: to a destination, one line in one direction, or line cards.
  state.line = null;  // {route, direction} after tapping a train on a line card
  function lineQuery() {
    if (state.dest) return `&limit=${boardCount()}`;
    if (state.line) return `&route=${encodeURIComponent(state.line.route)}${state.line.direction ? `&direction=${state.line.direction}` : ""}&limit=${Math.max(boardCount(), 15)}`;
    return "&limit=40";
  }

  // The last data for each board, by request, so a tab switch can draw it at once
  // (instead of an empty board) while the fresh copy loads.
  const boardCache = new Map();
  const BOARD_CACHE_MS = 3 * 60 * 1000;
  function departuresUrl(tab) {
    if (tab === "timetable" && state.ttLine) {
      return `/api/line?route=${encodeURIComponent(state.ttLine.route)}&direction=${state.ttLine.direction}`;
    }
    if (!state.station) return null;
    const to = state.dest ? `&to=${encodeURIComponent(state.dest)}` : "";
    return tab === "timetable"
      ? `/api/timetable?station=${encodeURIComponent(state.station)}`
      : `/api/departures?station=${encodeURIComponent(state.station)}${to}${lineQuery()}&skipped=1`;
  }
  function cacheBoard(url, d) {
    boardCache.delete(url);
    boardCache.set(url, { d, at: Date.now() });
    if (boardCache.size > 12) boardCache.delete(boardCache.keys().next().value);
  }
  function cachedBoard(tab) {
    const url = departuresUrl(tab);
    const hit = url && boardCache.get(url);
    if (!hit || Date.now() - hit.at > BOARD_CACHE_MS) return null;
    return { ...hit.d, tab };
  }

  async function refreshDepartures() {
    if (CTA.active()) return;  // cta.js loads CTA's boards
    if (state.tab === "timetable" && state.ttLine) {
      const { route, direction } = state.ttLine;
      const url = departuresUrl("timetable");
      let d;
      try { d = await api(url); } catch (e) { console.warn(e); return; }
      if (state.tab !== "timetable" || !state.ttLine || state.ttLine.route !== route || state.ttLine.direction !== direction) return;
      d.tab = "timetable";
      d.kind = "line";
      cacheBoard(url, d);
      state.departures = d;
      renderBoard();
      return;
    }
    if (!state.station) {
      $("data-line").hidden = true;
      state.departures = null;  // so the 15 s re-render doesn't bring the old board back
      lastBoardKey = null;
      $("board-title").textContent = "Choose a station";
      $("board-list").innerHTML = "";
      $("board-notice").hidden = true;
      showEmpty(KIOSK ? "No commute set yet. Open the app without ?kiosk, set your home (and work) station, then reload this page."
        : state.home.home_station || state.home.work_station
          ? "Search for a station above, tap one on the map, or tap Home / Work."
          : "Search for a station above, or tap one on the map.");
      updateHomeUi();
      return;
    }
    try {
      const tab = state.tab;
      const url = departuresUrl(tab);
      const d = await api(url);
      if (tab !== state.tab) return;  // switched tabs while loading
      d.tab = tab;
      cacheBoard(url, d);
      state.departures = d;
    } catch (e) {
      console.warn(e);
      showEmpty("Couldn't load departures. Retrying…");
      return;
    }
    renderBoard();
  }

  function showEmpty(msg) {
    const p = $("board-empty");
    p.textContent = msg;
    p.hidden = !msg;
  }

  // Estimated arrival at the end of the line (skipped when it's the chosen destination).
  function finalHtml(r, d) {
    if (!r.final_stop || !r.final_arrival || r.cancelled) return "";
    if (d.to && r.arrival && r.final_stop === d.to.name) return "";
    return `<div class="final">Arrives ${esc(r.final_stop)} ${timeChange(r.final_arrival_scheduled, r.final_arrival)}</div>`;
  }

  // Like the departure time: if the estimate differs from the timetable,
  // cross out the scheduled time and show the estimate next to it.
  function timeChange(scheduled, estimate) {
    const est = `<b>${fmtTime(estimate)}</b>`;
    if (!scheduled || fmtTime(scheduled) === fmtTime(estimate)) return est;
    return `<s class="was">${fmtTime(scheduled)}</s> ${est}`;
  }

  // "On time 85% · avg 3 min late · 30 days": this train's record at this
  // station on the same kind of day (weekday/Sat/Sun). Server only sends it
  // once the train has been seen on enough days.
  function historyHtml(h) {
    if (!h) return "";
    const days = `${h.observations} days`;
    if (h.on_time_pct == null) return `<div class="hist"><span class="bad">Cancelled</span> on all ${days} seen</div>`;
    const pct = Math.round(h.on_time_pct);
    const cls = pct >= 90 ? "good" : pct >= 75 ? "ok" : "bad";
    const avg = Math.round(h.avg_delay_min || 0);
    const parts = [`<span class="${cls}">${pct}%</span> on time`];
    if (avg >= 1) parts.push(`avg ${avg} min late`);
    if (h.cancelled) parts.push(`${h.cancelled} cancelled`);
    parts.push(days);
    return `<div class="hist" title="Based on the last ${h.days} days of Metra's predictions for this train at this station (weekdays, Saturdays and Sundays counted separately). Metra counts under 6 minutes late as on time.">${parts.map((x) => `<span class="part">${x}</span>`).join(" · ")}</div>`;
  }

  const untilText = (m) => (m < 60 ? `${m} min` : `${Math.floor(m / 60)} hr${m % 60 ? ` ${m % 60} min` : ""}`);

  // Timetable for a whole line in one direction (opened from the Map tab's line card).
  // Running trains are cards with a progress bar coloured by how late they are;
  // the rest are a compact list.
  function delayClass(delay) {
    if (delay == null) return "sched";
    const m = Math.round(delay / 60);
    return m >= 6 ? "late" : m >= 1 ? "minor" : m <= -1 ? "early" : "ontime";
  }
  // "On the way now" on a line's page: big cards with progress bars, or a compact list
  // (one row per train, with a small bar). Shared by Metra's and CTA's line pages; the
  // choice is remembered on this device.
  const LINE_VIEW_KEY = "next.lineView";
  const lineView = () => (localStorage.getItem(LINE_VIEW_KEY) === "list" ? "list" : "cards");
  function lineViewToggle() {
    const v = lineView();
    return `<span class="lt-view" role="group" aria-label="Show running trains as">
      <button type="button" data-line-view="cards" aria-pressed="${v === "cards"}" title="Cards with progress bars" aria-label="Cards">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5h16v6H4zM4 13h16v6H4z"/></svg></button>
      <button type="button" data-line-view="list" aria-pressed="${v === "list"}" title="Compact list" aria-label="List">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5h16v2H4zM4 11h16v2H4zM4 17h16v2H4z"/></svg></button>
    </span>`;
  }
  // One running train as a compact row: start time, destination, next stop, a small bar.
  function runningRow(t, pct, cls, status, extra = "") {
    return `<li class="lt-row lt-run" data-trip="${esc(t.trip_id)}"${extra}>
      <span class="lt-time">${bigTime(t.origin_time)}</span>
      <span class="lt-main"><span>${esc(t.destination || "")}${t.train ? ` <span class="muted small">#${esc(t.train)}</span>` : ""}</span>
        <span class="muted small">${t.next_stop ? `Next <b>${esc(t.next_stop)}</b> · ` : ""}${status}</span></span>
      <span class="lt-mini-wrap"><span class="lt-bar lt-mini ${cls}"><span style="width:${pct.toFixed(1)}%"></span></span>
        <b class="lt-arr small">${esc(fmtTime(t.dest_time))}</b></span>
    </li>`;
  }
  document.addEventListener("click", (e) => {
    const b = e.target.closest("[data-line-view]");
    if (!b || b.getAttribute("aria-pressed") === "true") return;
    localStorage.setItem(LINE_VIEW_KEY, b.dataset.lineView);
    renderBoard();
  });

  function renderLineTimetable(d, now) {
    const dirLabel = d.direction === "inbound" ? "toward downtown" : "away from downtown";
    $("board-title").textContent = "Line timetable";
    $("board-swap").hidden = true;  // the direction toggle below swaps here
    const asOf = d.data_as_of || {};
    $("board-updated").textContent = asOf.realtime_updated ? `Metra ${fmtDateTime(asOf.realtime_updated)}` : "Metra data";
    $("board-updated").title = dataStatement(asOf, "train");
    $("data-line").textContent = dataStatement(asOf, "train");  // in full: the line above may be cut short
    $("data-line").hidden = false;
    $("board-list").innerHTML = "";
    showEmpty("");
    const running = d.trains.filter((t) => t.running);
    const later = d.trains.filter((t) => !t.running);
    const counts = [running.length ? `${running.length} on the way` : "", later.length ? `${later.length} more today` : ""]
      .filter(Boolean).join(" · ") || "No more trains today";
    const html = [`<div class="lt-hero" style="--line:${esc(d.color || "")}">
        <div class="lt-name">${chip(d.route_short, d.color, d.text_color)}<b>${esc(d.route_name)}</b></div>
        <div class="lt-sub">${esc(counts)}${asOf.realtime_updated ? ` · <span title="${esc(dataStatement(asOf, "train"))}">Metra data ${esc(fmtDateTime(asOf.realtime_updated))}</span>` : ""}</div>
        <button type="button" class="lt-full" data-schedule="${esc(d.route)}" data-sch-dir="${esc(d.direction)}">Full schedule ›</button>
      </div>
      <div class="lt-dir" role="group" aria-label="Direction">
        <button type="button" data-dir="inbound" aria-pressed="${d.direction === "inbound"}">Toward downtown</button>
        <button type="button" data-dir="outbound" aria-pressed="${d.direction === "outbound"}">Away from downtown</button>
      </div>`];
    if (!d.trains.length) {
      html.push(`<p class="muted tt-none">No more ${esc(d.route_short)} trains ${dirLabel} today.</p>`);
      $("tt").innerHTML = html.join("");
      return;
    }
    const status = (t) => t.cancelled ? '<span class="badge cancel">Cancelled</span>'
      : (t.live || t.tracking) && t.delay != null ? delayHtml(t.delay, t.tracking)
      : '<span class="tt-sched">Scheduled</span>';
    const compact = lineView() === "list";
    if (running.length) {
      html.push(`<h3 class="lt-head"><span class="lt-live"></span>On the way now${lineViewToggle()}</h3>${compact ? '<ol class="lt-list lt-running">' : '<div class="lt-cards">'}`);
      for (const t of running) {
        // How far along: time since it (likely) left vs. its scheduled run time.
        const late = Math.max(0, t.delay || 0);
        const span = Math.max(60, (t.dest_time_scheduled || t.dest_time) - t.origin_time);
        const pct = Math.max(3, Math.min(97, ((now - t.origin_time - late) / span) * 100));
        const cls = (t.live || t.tracking) ? delayClass(t.delay) : "sched";
        if (compact) { html.push(runningRow(t, pct, cls, status(t))); continue; }
        html.push(`<div class="lt-card" data-trip="${esc(t.trip_id)}">
          <div class="lt-card-top"><b>${t.train ? `#${esc(t.train)} ` : ""}to ${esc(t.destination || "")}</b>${status(t)}</div>
          <div class="lt-bar ${cls}"><span style="width:${pct.toFixed(1)}%"></span></div>
          <div class="lt-card-foot">
            <span class="muted">${esc(t.origin)} ${fmtTime(t.origin_time)}</span>
            ${t.next_stop ? `<span class="lt-next"><span class="muted">Next</span> <b>${esc(t.next_stop)}</b></span>` : ""}
            <b class="lt-arr" title="Arrives ${esc(t.destination || "")}${t.dest_time !== t.dest_time_scheduled ? ` (scheduled ${fmtTime(t.dest_time_scheduled)})` : ""}">${fmtTime(t.dest_time)}</b>
          </div>
        </div>`);
      }
    }
    if (running.length) html.push(compact ? "</ol>" : "</div>");
    if (later.length) {
      html.push(`<h3 class="lt-head">${running.length ? "Later today" : "Still to come today"}</h3><ol class="lt-list">`);
      for (const t of later) {
        const m = Math.round((t.origin_time - now) / 60);
        html.push(`<li class="lt-row${t.cancelled ? " cancelled" : ""}"${t.trip_id ? ` data-trip="${esc(t.trip_id)}" tabindex="0" role="button"` : ""}>
          <span class="lt-time">${bigTime(t.origin_time)}</span>
          <span class="lt-main"><span>${esc(t.destination || "")}${t.train ? ` <span class="muted small">#${esc(t.train)}</span>` : ""}</span>
            <span class="muted small">arrives ${timeChange(t.dest_time_scheduled, t.dest_time)}${t.cancelled || t.live ? ` · ${status(t)}` : ""}</span></span>
          <span class="lt-in">${m > 0 ? untilText(m) : ""}</span>
        </li>`);
      }
      html.push("</ol>");
    }
    $("tt").innerHTML = html.join("");
  }
  // "Full schedule": the line's whole timetable, like the printed one (schedule.js).
  $("tt").addEventListener("click", (e) => {
    const b = e.target.closest("[data-schedule]");
    if (b) Schedule.open({ route: b.dataset.schedule, direction: b.dataset.schDir || "inbound", station: state.ttLine ? state.station : (state.departures && state.departures.station && state.departures.station.id) || state.station });
  });
  $("tt").addEventListener("click", (e) => {
    const b = e.target.closest(".lt-dir button");
    if (!b) return;
    b.parentElement.querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    if (!state.ttLine) {
      if (b.dataset.dir === state.ttStationDir) return;
      state.ttStationDir = b.dataset.dir;
      renderBoard();
      return;
    }
    if (b.dataset.dir === state.ttLine.direction) return;
    state.ttLine = { ...state.ttLine, direction: b.dataset.dir };
    state.departures = null;
    refreshDepartures();
  });

  // Today's timetable: every train still to come, compact, grouped by hour.
  // Timetable tab, "Station": every train still to come today from the From station,
  // one direction at a time (same toggle as a line's timetable).
  state.ttStationDir = null;
  function renderTimetable(d, now, from) {
    const el = $("tt");
    showEmpty("");
    const dir = state.ttStationDir || (state.ttStationDir = defaultDirection());
    const rows = d.departures.filter((r) => (r.direction || "outbound") === dir);
    const asOf = d.data_as_of || {};
    const st = (d.station && state.stationById.get(d.station.id)) || {};
    const lines = (st.routes || []).map((rid) => mapRoutes().find((x) => x.id === rid)).filter(Boolean);
    const left = rows.filter((r) => !r.cancelled).length;
    const arriving = rows.length && rows.every((r) => r.arriving);
    const counts = left ? `${left} train${left === 1 ? "" : "s"} ${arriving ? "arriving" : "left"} today · last ${fmtTime(rows[rows.length - 1].time)}` : "No more trains today";
    const html = [`<div class="lt-hero" style="--line:${esc((lines[0] && lines[0].color) || "var(--accent)")}">
        <div class="lt-sub lt-sub-only">${lines.length <= 2 ? lines.map((r) => chip(r.short_name, r.color, r.text_color)).join("") + " " : ""}${esc(counts)}${asOf.realtime_updated ? ` · <span title="${esc(dataStatement(asOf, "train"))}">Metra data ${esc(fmtDateTime(asOf.realtime_updated))}</span>` : ""}</div>
        ${lines.length ? `<button type="button" class="lt-full" data-schedule="${esc(lines[0].id)}" data-sch-dir="${esc(dir)}">Full schedule ›</button>` : ""}
      </div>
      <div class="lt-dir" role="group" aria-label="Direction">
        <button type="button" data-dir="inbound" aria-pressed="${dir === "inbound"}">Toward downtown</button>
        <button type="button" data-dir="outbound" aria-pressed="${dir === "outbound"}">Away from downtown</button>
      </div>`];
    if (!rows.length) {
      html.push(`<p class="muted tt-none">No more trains ${dir === "inbound" ? "toward" : "away from"} downtown from ${esc(from)} today.</p>`);
      el.innerHTML = html.join("");
      return;
    }
    const next = rows.find((r) => !r.cancelled);
    html.push('<ol class="lt-list tt-list">');
    for (const r of rows) {
      const mins = Math.round((r.time - now) / 60);
      const status = r.cancelled ? '<span class="badge cancel">Cancelled</span>'
        : r.added ? '<span class="badge extra">Extra</span>'
        : (r.live || r.tracking) ? delayHtml(r.delay, r.tracking) : "";
      const changed = r.scheduled && fmtTime(r.scheduled) !== fmtTime(r.time);
      const arr = r.arriving ? (r.origin_time ? `left ${fmtTime(r.origin_time)}` : "")
        : r.final_arrival && !r.cancelled ? `arrives ${timeChange(r.final_arrival_scheduled, r.final_arrival)}` : "";
      html.push(`<li class="lt-row${r.cancelled ? " cancelled" : ""}${r === next ? " next" : ""}" data-trip="${esc(r.trip_id)}">
        <span class="lt-time">${bigTime(r.time)}${changed ? `<s class="was">${fmtTime(r.scheduled)}</s>` : ""}</span>
        <span class="lt-main"><span>${lines.length > 1 ? chip(r.route_short, r.color, r.text_color) + " " : ""}${r.arriving ? `${arriving ? "" : '<span class="lt-arrtag">Arriving</span> '}From ${esc(r.origin || "")}` : esc(r.destination || r.route_name)}${r.train ? ` <span class="muted small">#${esc(r.train)}</span>` : ""}</span>
          <span class="muted small">${[arr, status].filter(Boolean).join(" · ")}</span></span>
        <span class="lt-in">${r.cancelled ? "" : mins <= 0 ? "Now" : untilText(mins)}</span>
      </li>`);
    }
    html.push("</ol>");
    el.innerHTML = html.join("");
  }

  // The board re-renders every 15-30 s; only animate when the view itself changes
  // (another station, direction or line), so a refresh never flickers. A tab switch
  // doesn't animate the rows either: the panel's slide is enough (quietBoard).
  let lastBoardKey = null;
  let quietBoard = false;
  function renderBoard() {
    // The board is on screen: from now on the map loads when it nears the screen.
    if (state.departures || CTA.active()) mapView.observe();
    if (CTA.active()) return CTA.render();
    renderBoardInner();
    const d = state.departures;
    if (!d) return;
    const key = [d.tab, d.station && d.station.id, d.to && d.to.id, d.route, d.direction, d.tab === "timetable" && !d.kind ? state.ttStationDir : ""].join("|");
    if (key !== lastBoardKey) {
      if (lastBoardKey !== null && !quietBoard) {
        if (d.tab === "timetable") $("tt").querySelectorAll(".lt-cards, .lt-list, .tt-list").forEach(staggerIn);
        else staggerIn($("board-list"));
        fadeIn($("board-title"));
        const hero = $("tt").querySelector(".lt-hero");
        if (hero && d.tab === "timetable") { hero.classList.remove("hero-in"); void hero.offsetWidth; hero.classList.add("hero-in"); }
        if (d.tab === "timetable" && !reduceMotion()) {
          $("tt").querySelectorAll(".lt-bar").forEach((b, i) => { b.style.setProperty("--i", String(Math.min(i, 8))); b.classList.add("grow"); });
        }
      }
      lastBoardKey = key;
    }
    quietBoard = false;
  }

  // Screen readers hear the board only when its first train changes (a new next train, or
  // its time moved), not on every refresh.
  let lastFirst = null;
  function announceFirst(d) {
    const r = (d.departures || []).find((x) => !x.skipped && !x.cancelled);
    const key = r ? `${d.station && d.station.id}|${r.trip_id}|${fmtTime(r.time)}` : "";
    if (lastFirst !== null && key !== lastFirst) {
      const late = r && r.delay >= 60 ? `, ${Math.round(r.delay / 60)} min late` : "";
      $("board-live").textContent = r ? `Next train ${fmtTime(r.time)} to ${r.destination || r.route_name || ""}${late}.` : "No upcoming trains.";
    }
    lastFirst = key;
  }
  function renderBoardInner() {
    let d = state.departures;
    renderBoardNotice();
    if (!d) return;
    const now = serverNow();
    // A saved board (no connection): trains that have left by now are gone.
    if (state.savedAt && Array.isArray(d.departures)) d = { ...d, departures: d.departures.filter((r) => r.time >= now - 60) };
    if (d.kind === "line") { renderLineTimetable(d, now); return; }
    const from = d.station ? d.station.name : "";
    const tag = viewTag();
    // Station names are buttons that show that station on the map (not on the timetable tab, which has no map).
    const stn = (id, name) => (mapHidden() || !id ? esc(name)
      : `<button type="button" class="title-stn" data-stn="${esc(id)}" title="Show ${esc(name)} on the map">${esc(name)}</button>`);
    const lineTitle = () => {
      const r = d.departures.find((x) => !x.skipped) || d.departures[0];
      const dir = { inbound: "toward downtown", outbound: "away from downtown" }[d.direction] || "";
      return ` <span class="title-line">${r ? chip(r.route_short, r.color, r.text_color) : esc(d.route)} ${esc(dir)}</span>`;
    };
    $("board-title").innerHTML = (d.to ? `${stn(d.station && d.station.id, from)} → ${stn(d.to.id, d.to.name)}`
      : stn(d.station && d.station.id, from) + (d.route ? lineTitle() : ""))
      ;
    $("board-tag").hidden = true;  // the highlighted To home / To work button says it
    const asOf = d.data_as_of || {};
    // License: when Metra last updated the data (here) + the disclaimer (small line below).
    $("board-updated").textContent = asOf.realtime_updated ? `Metra ${fmtDateTime(asOf.realtime_updated)}`
      : asOf.schedule_published ? `Metra schedule ${asOf.schedule_published.split(" ")[0]}` : "Metra data";
    $("board-updated").title = dataStatement(asOf, "train");
    $("data-line").textContent = dataStatement(asOf, "train");  // in full: the line above may be cut short
    $("data-line").hidden = false;
    if (d.tab !== "timetable") announceFirst(d);
    if (d.tab === "timetable") { renderTimetable(d, now, from); return; }
    if (!d.departures.length) {
      $("board-list").innerHTML = "";
      const reach = state.dests[d.station && d.station.id];
      const toSt = d.to && state.stationById.get(d.to.id);
      const noDirect = d.to && Array.isArray(reach) && !reach.some((x) => x.id === d.to.id);
      const toLines = toSt ? toSt.routes.join(", ") : "";
      showEmpty(noDirect
        ? `There's no direct train from ${from} to ${d.to.name}${toLines ? ` (it's on the ${toLines} line${toSt.routes.length > 1 ? "s" : ""})` : ""}. Pick another "Going to" station, or tap Clear.`
        : d.to
        ? `No upcoming trains from ${from} to ${d.to.name}. They may be on different lines; try "Any destination".`
        : "No upcoming departures found in the schedule.");
      return;
    }
    showEmpty("");
    if (!d.to && !d.route) { renderLineCards(d, now); return; }
    $("board-list").innerHTML = setupCardHtml() + d.departures.map((r) => {
      if (r.skipped) return skippedRowHtml(r);
      const mins = Math.max(0, Math.round((r.time - now) / 60));
      // Under an hour: "45 min". From an hour: "2 hr" with the minutes underneath.
      const minsHtml = r.cancelled ? "<b>—</b>" : mins === 0 ? "<b>Now</b>"
        : mins < 60 ? `<b>${mins}</b><span>min</span>`
        : `<b>${Math.floor(mins / 60)}<small>hr</small></b><span>${mins % 60 ? `${mins % 60} min` : "&nbsp;"}</span>`;
      const changed = r.scheduled && fmtTime(r.scheduled) !== fmtTime(r.time);
      const badge = r.cancelled ? '<span class="badge cancel">Cancelled</span>'
        : r.live ? '<span class="badge live">Live</span>'
        : r.tracking ? '<span class="badge tracking" title="Metra sent no prediction for this train; delay estimated from its GPS position">Tracking</span>'
        : '<span class="badge sched">Scheduled</span>';
      const meta = [
        chip(r.route_short, r.color, r.text_color),
        badge,
        r.added ? '<span class="badge extra" title="Not in the published timetable">Extra train</span>' : "",
        r.schedule_change && !r.cancelled ? `<span class="badge schedchg" title="${esc(r.schedule_change)}">Changed</span>` : "",
        r.train ? `<span>#${esc(r.train)}</span>` : "",
        (r.live || r.tracking) && !r.cancelled ? delayHtml(r.delay, r.tracking) : "",
      ].filter(Boolean).join("");
      const sel = r.trip_id && r.trip_id === state.selectedTrip;
      return `<li class="dep${r.cancelled ? " cancelled" : ""}${sel ? " selected" : ""}" style="--line:${esc(r.color)}"${r.trip_id ? ` data-trip="${esc(r.trip_id)}" data-route="${esc(r.route_id || "")}" title="Show this train on the map"` : ""}>
        ${depHit(r, sel)}<div class="timecol"><div class="time">${bigTime(r.time)}${changed ? `<span class="sched">${fmtTime(r.scheduled)}</span>` : ""}</div></div>
        ${r.arrival && d.to
          ? `<div class="main"><div class="dest arr-head"${r.arrival_scheduled && fmtTime(r.arrival_scheduled) !== fmtTime(r.arrival) ? ` title="Scheduled ${esc(fmtTime(r.arrival_scheduled))}"` : ""}>Arrives <b>${fmtTime(r.arrival)}</b> <span class="trip">· ${Math.round((r.arrival - r.time) / 60)} min</span></div>
        <div class="meta">${meta}${r.destination && r.destination !== d.to.name ? `<span class="beyond" title="Continues to ${esc(r.destination)}${r.final_arrival ? `, arriving ${esc(fmtTime(r.final_arrival))}` : ""}">→ ${esc(r.destination)}</span>` : ""}</div>`
          : `<div class="main"><div class="dest" title="${esc(r.destination)}">${esc(r.destination || r.route_name)}</div>
        <div class="meta">${meta}</div>
        ${r.arrival ? `<div class="arrive">Arrives ${esc(d.to.name)} ${timeChange(r.arrival_scheduled, r.arrival)} · ${Math.round((r.arrival - r.time) / 60)} min</div>` : ""}`}
        ${r.arrival && d.to ? "" : finalHtml(r, d)}
        ${historyHtml(r.history)}
        ${r.delay_reason ? `<div class="reason" title="${esc(r.delay_reason)}">${esc(r.delay_reason)}</div>`
          : r.schedule_change ? `<div class="reason schedchg" title="${esc(r.schedule_change)}">${esc(r.schedule_change)}</div>` : ""}</div>
        <div class="mins">${minsHtml}</div>
      </li>`;
    }).join("");
    mapView.refreshPopups();  // "Leaves … at" in an open train popup follows the board
  }

  // A board row is a list item with a button over it (tap, Enter or Space): the row itself
  // stays plain text for screen readers, and the button names the train and its action.
  function depHit(r, sel) {
    if (!r.trip_id) return "";
    const what = `${fmtTime(r.time)} to ${r.destination || r.route_name || "?"}`
      + (r.skipped ? `, skips ${r.skips || "this stop"}` : r.cancelled ? ", cancelled" : "");
    return `<button type="button" class="dep-hit" aria-pressed="${!!sel}" aria-label="${esc(what)}: show on the map and its stops" title="Show this train on the map"></button>`;
  }

  // A train Metra now says won't stop here: crossed out, with "Skips <station>".
  function skippedRowHtml(r) {
    return `<li class="dep cancelled skipped" style="--line:${esc(r.color)}"${r.trip_id ? ` data-trip="${esc(r.trip_id)}" data-route="${esc(r.route_id || "")}" title="Show this train on the map"` : ""}>
        ${depHit(r, false)}<div class="timecol"><div class="time">${bigTime(r.time)}</div></div>
        <div class="main"><div class="dest" title="${esc(r.destination)}">${esc(r.destination || r.route_name)}</div>
        <div class="meta">${chip(r.route_short, r.color, r.text_color)}<span class="badge cancel">Skips ${esc(r.skips || "this stop")}</span>${r.train ? `<span>#${esc(r.train)}</span>` : ""}</div>
        ${r.schedule_change ? `<div class="reason schedchg" title="${esc(r.schedule_change)}">${esc(r.schedule_change)}</div>` : ""}</div>
        <div class="mins"><b>—</b></div>
      </li>`;
  }

  // No destination picked: one card per line and direction, with the next train
  // big and the following ones as small times. Tapping a train opens the board
  // to that train's final station (with arrival times), the train highlighted.
  function untilHtml(r, now) {
    const mins = Math.max(0, Math.round((r.time - now) / 60));
    if (r.cancelled) return "<b>—</b>";
    if (mins === 0) return "<b>Now</b>";
    return mins < 60 ? `<b>${mins}</b><small>min</small>` : `<b>${Math.floor(mins / 60)}</b><small>hr${mins % 60 ? ` ${mins % 60}m` : ""}</small>`;
  }
  function renderLineCards(d, now) {
    const groups = new Map();
    for (const r of d.departures) {
      const key = `${r.route_id}|${r.direction || ""}`;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(r);
    }
    const dirLabel = { inbound: "Toward downtown", outbound: "Away from downtown" };
    // Tap: the train's stops, and the train picked out on the map. As on CTA.
    const pickAttrs = (r) => (r.trip_id
      ? ` data-trip="${esc(r.trip_id)}" data-route="${esc(r.route_id || "")}" title="Show this train on the map"` : "");
    const selTrip = state.selectedTrip;
    const html = [...groups.values()].map((all) => {
      // The big "next" train is the first that stops here; trains skipping the stop are
      // crossed-out pills ("Skips …") among the later ones.
      const first = all.find((x) => !x.skipped);
      if (!first) return "";
      const rs = [first, ...all.filter((x) => x !== first)];
      const r = first;
      const changed = r.scheduled && fmtTime(r.scheduled) !== fmtTime(r.time);
      const badge = r.cancelled ? '<span class="badge cancel">Cancelled</span>'
        : r.live ? '<span class="badge live">Live</span>'
        : r.tracking ? '<span class="badge tracking">Tracking</span>'
        : '<span class="badge sched">Scheduled</span>';
      const status = [badge, r.train ? `<span class="muted">#${esc(r.train)}</span>` : "",
        (r.live || r.tracking) && !r.cancelled ? delayHtml(r.delay, r.tracking) : ""].filter(Boolean).join(" ");
      const later = rs.slice(1, 4).map((x) => {
        const late = (x.live || x.tracking) && x.delay >= 60 ? (x.delay >= 360 ? " late" : " minor") : "";
        if (x.skipped) return `<button type="button" class="lc-pill cancelled skipped"${pickAttrs(x)} aria-label="${esc(fmtTime(x.time))} to ${esc(x.destination || "")}: skips ${esc(x.skips || "this stop")}"><b>${esc(fmtTime(x.time))}</b> · Skips ${esc(x.skips || "")}</button>`;
        return `<button type="button" class="lc-pill${x.cancelled ? " cancelled" : ""}${late}${selTrip && selTrip === x.trip_id ? " selected" : ""}"${pickAttrs(x)}><b>${esc(fmtTime(x.time))}</b> · ${esc(x.destination || "")}</button>`;
      }).join("");
      return `<li class="lc${r.cancelled ? " cancelled" : ""}${selTrip && selTrip === r.trip_id ? " selected" : ""}" style="--line:${esc(r.color)}">
        <div class="lc-top">${chip(r.route_short, r.color, r.text_color)}<span class="lc-name">${esc(r.route_name)}</span><span class="lc-dir">${dirLabel[r.direction] || ""}</span></div>
        <button type="button" class="lc-next"${pickAttrs(r)}>
          <span class="lc-time">${bigTime(r.time)}${changed ? `<s class="was">${fmtTime(r.scheduled)}</s>` : ""}</span>
          <span class="lc-main"><span class="lc-dest">${esc(r.destination || r.route_name)}</span><span class="lc-status">${status}</span>
            ${r.delay_reason ? `<span class="reason">${esc(r.delay_reason)}</span>` : r.schedule_change ? `<span class="reason schedchg">${esc(r.schedule_change)}</span>` : ""}</span>
          <span class="lc-in">${untilHtml(r, now)}</span>
        </button>
        ${later ? `<div class="lc-later"><span class="muted">Then</span>${later}</div>` : ""}
      </li>`;
    });
    $("board-list").innerHTML = setupCardHtml() + html.join("");
    mapView.refreshPopups();
  }
  $("board-list").addEventListener("click", (e) => {
    if (CTA.active()) return;
    const b = e.target.closest(".lc [data-trip]");
    if (b) pickTrain(b.dataset.trip, b.dataset.route);
  });
  // A tap on a train on the board (Metra or CTA): pick it out on the map.
  function pickTrain(trip, route) {
    if (mapHidden() || state.selectedTrip === trip) return;
    state.selectedTrip = trip;
    selectOnMap(trip, route);
    renderBoard();
  }

  // ---------- train detail sheet (tap any train) ----------
  // Opens half-height: a summary and the timeline around the train; drag up for every stop.
  // follow: keep the train in view as it moves down the list, until you scroll the list yourself.
  const sheet = { trip: null, mode: "closed", data: null, timer: null, firstRender: false, follow: true };
  const SHEET = { half: () => Math.round(window.innerHeight * 0.46), full: () => 0 };
  function sheetY(mode) { return mode === "full" ? SHEET.full() : mode === "half" ? SHEET.half() : window.innerHeight; }
  function setSheetMode(mode, { animate = true } = {}) {
    const panel = $("ts-panel");
    sheet.mode = mode;
    panel.style.transition = animate && !reduceMotion() ? "" : "none";
    panel.style.transform = `translateY(${sheetY(mode)}px)`;
    panel.style.setProperty("--sheet-off", `${mode === "half" ? SHEET.half() : 0}px`);
    $("trip-sheet").classList.toggle("is-full", mode === "full");
    $("ts-scrim").style.opacity = mode === "closed" ? "0" : "1";
    renderSheetMore();
  }
  async function openTrip(tripId) {
    if (!tripId) return;
    sheet.trip = tripId;
    sheet.firstRender = true;
    sheet.follow = true;
    if (sheet.data && sheet.data.trip_id === tripId) renderTrip(sheet.data);  // seen it: show it now, refresh below
    else { sheet.data = null; $("ts-head").innerHTML = '<p class="muted">Loading…</p>'; $("ts-tl").innerHTML = ""; }
    const wrap = $("trip-sheet");
    if (wrap.hidden) {
      wrap.hidden = false;
      document.body.classList.add("sheet-open");
      setSheetMode("closed", { animate: false });
      void $("ts-panel").offsetWidth;
      requestAnimationFrame(() => setSheetMode("half"));
      if (location.hash !== "#train") history.pushState({ sheet: 1 }, "", "#train");
    }
    clearInterval(sheet.timer);
    sheet.timer = setInterval(loadTrip, 30000);
    loadStopAlerts();  // redraws the sheet when it arrives
    await loadTrip();
  }
  async function loadTrip() {
    const id = sheet.trip;
    if (!id) return;
    let d;
    const cta = CTA.isTrip(id);
    try { d = await api(cta ? CTA.tripPath(id) : `/api/trip?trip_id=${encodeURIComponent(id)}`); if (cta) d = CTA.toTrip(d); } catch (e) {
      if (sheet.firstRender) $("ts-head").innerHTML = '<p class="muted">Couldn\'t load this train.</p>';
      return;
    }
    if (sheet.trip !== id) return;
    sheet.data = d;
    renderTrip(d);
    // An alert that has fired and finished disappears from the server's list: keep the sheet in step.
    const sa = stopAlerts.data;
    if (sa && sa.alerts.some((a) => a.trip_id === id)) loadStopAlerts();
  }
  function closeTrip(fromHistory) {
    if ($("trip-sheet").hidden || sheet.mode === "closed") return;
    clearInterval(sheet.timer);
    sheet.trip = null;
    setSheetMode("closed");
    const done = () => { $("trip-sheet").hidden = true; document.body.classList.remove("sheet-open"); };
    if (reduceMotion()) done(); else setTimeout(done, 480);
    if (!fromHistory && location.hash === "#train") history.back();
  }
  window.addEventListener("popstate", () => { if (location.hash !== "#train") closeTrip(true); });
  $("ts-x").addEventListener("click", () => closeTrip());
  $("ts-scrim").addEventListener("click", () => closeTrip());
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && sheet.trip) closeTrip(); });
  $("ts-more").addEventListener("click", () => setSheetMode("full"));
  function renderSheetMore() {
    const b = $("ts-more"), d = sheet.data;
    b.hidden = sheet.mode !== "half" || !d;
    if (d) b.textContent = `⌃ Drag up for all ${d.stops.length} stops`;
  }

  // A Metra train's own on-time record (history.js), when the server keeps history.
  const trainNumber = (d) => d.train || ((String(d.trip_id || "").match(/^[^_]+_[A-Z]+(\d+)_/) || [])[1]) || null;
  function histButton(d) {
    const h = state.status && state.status.history;
    const num = !d.cta && trainNumber(d);
    if (!h || !h.enabled || !num || !d.route_id) return "";
    return `<button type="button" class="link-btn ts-hist" data-hist-route="${esc(d.route_id)}" data-hist-train="${esc(num)}">On-time record for #${esc(num)} ›</button>`;
  }
  $("ts-head").addEventListener("click", (e) => {
    const b = e.target.closest("[data-hist-train]");
    if (!b) return;
    closeTrip(true);  // the history page takes the sheet's place in the back history
    HistoryPage.open({ route: b.dataset.histRoute, train: b.dataset.histTrain });
  });

  function renderTrip(d) {
    const now = serverNow();
    const stops = d.stops;
    const ni = d.next_index;
    const last = stops[stops.length - 1];
    const minsTo = (t) => Math.max(0, Math.round((t - now) / 60));
    const inText = (t) => (minsTo(t) < 1 ? "Now" : untilText(minsTo(t)));
    const status = d.status_html ? d.status_html : d.cancelled ? '<span class="badge cancel">Cancelled</span>'
      : (d.live || d.tracking) && d.delay != null ? delayHtml(d.delay, d.tracking) : '<span class="muted">Scheduled</span>';
    const cell = (label, value) => `<div><span class="ts-k">${esc(label)}</span><b>${value}</b></div>`;
    let cells;
    if (d.running && ni != null) {
      cells = [cell("Next stop", esc(stops[ni].name)), cell("In", inText(stops[ni].time)),
        cell("Status", status), cell("Arrives", esc(fmtTime(last.time)))];
    } else if (!d.running && last.time < now) {
      cells = [cell("Arrived", esc(last.name)), cell("At", esc(fmtTime(last.time))), cell("Status", status), cell("", "")];
    } else {
      cells = [cell(`Leaves ${stops[0].name}`, esc(fmtTime(stops[0].time))), cell("In", inText(stops[0].time)),
        cell("Status", status), cell("Arrives", esc(fmtTime(last.time)))];
    }
    const pill = d.live ? '<span class="ts-live">Live</span>' : d.tracking ? '<span class="ts-live gps">GPS</span>' : "";
    const sa = stopAlerts.data;
    // CTA: only a running train (Train Tracker follows it by its run number).
    const canAlert = (!d.cta || String(d.trip_id || "").startsWith("cta:")) && sa && sa.configured && !d.cancelled;
    // This train's alerts (one per stop, any number of stops), in the order of its stops.
    const mineAlerts = sa ? sa.alerts.filter((a) => a.trip_id === d.trip_id && d.stops.some((st, i) => alertAt(a, d, i))) : [];
    const stopOf = (a) => d.stops.findIndex((st, i) => alertAt(a, d, i));
    mineAlerts.sort((x, y) => stopOf(x) - stopOf(y));
    const alertable = (st, i) => canAlert && (i > 0 || d.cta) && !st.passed && !st.skipped;
    let alertLine = "";
    if (mineAlerts.length) {
      alertLine = mineAlerts.map((a) => {
        const err = a.last_error ? ` <span class="delay late">Couldn't send: ${esc(a.last_error)}</span>` : "";
        const eff = a.settings || sa.settings;
        return `<div class="ts-alert"><span>🔔 Alert set for <b>${esc(a.stop_name)}</b> (${esc(stopAlertWhen(eff))}${a.custom ? ", this stop only" : ""})</span>${err}
        <span class="ts-alert-btns"><button type="button" class="link-btn" data-edit-alert="${esc(a.id)}" aria-expanded="${stopAlerts.editing === a.id}">Change</button>
        <button type="button" class="link-btn" data-cancel-alert="${esc(a.id)}">Cancel</button></span></div>
        ${stopAlerts.editing === a.id ? alertEditorHtml(a, eff) : ""}`;
      }).join("") + (d.stops.some(alertable) ? '<div class="ts-alert muted small">Tap 🔔 next to another stop for an alert there too.</div>' : "");
    } else if (canAlert && d.stops.some(alertable)) {
      alertLine = '<div class="ts-alert muted">Tap 🔔 next to your stop to get a phone alert before it.</div>';
    }
    $("ts-head").innerHTML = `<div class="ts-title">${chip(d.route_short, d.color, d.text_color)}
        <b id="ts-title">${d.train ? `#${esc(d.train)} ` : ""}to ${esc(d.destination || last.name)}</b>${pill}</div>
      <div class="ts-sum">${cells.join("")}</div>${alertLine}${histButton(d)}`;
    const home = (d.cta ? CTA.profile() : state.home) || {};
    const tag = (st) => st.station_id && st.station_id === home.home_station ? '<span class="ts-tag home">Home</span>'
      : st.station_id && st.station_id === home.work_station ? '<span class="ts-tag work">Work</span>' : "";
    // Times on the timeline without AM/PM (the summary above has them), like a printed timetable.
    const hm = (t) => fmtTime(t).replace(/\s?[AP]\.?M\.?$/i, "");
    const tc = (sch, est) => (!sch || hm(sch) === hm(est) ? `<b>${esc(hm(est))}</b>` : `<s class="was">${esc(hm(sch))}</s> <b>${esc(hm(est))}</b>`);
    const rows = [];
    stops.forEach((st, i) => {
      const cls = [st.passed ? "passed" : "", i === ni ? "next" : "", tag(st) ? "mine" : "", st.skipped ? "skipped" : ""].filter(Boolean).join(" ");
      const t = st.skipped ? '<span class="muted">Skipped</span>'
        : st.passed ? `<span class="muted">${esc(hm(st.time))}</span>` : tc(st.scheduled, st.time);
      const on = mineAlerts.some((a) => alertAt(a, d, i));
      const bell = alertable(st, i) || on
        ? `<button type="button" class="ts-bell${on ? " on" : ""}" data-alert-stop="${i}" aria-pressed="${on}" aria-label="${on ? "Cancel the alert" : "Alert me before"} ${esc(st.name)}">🔔</button>`
        : canAlert ? '<span class="ts-bell-gap"></span>' : "";
      rows.push(`<li class="ts-st ${cls}"><span class="ts-dot"></span><span class="ts-nm">${esc(st.name)}${tag(st)}</span><span class="ts-t">${t}</span>${bell}</li>`);
      if (d.running && ni != null && i === ni - 1) {
        const age = d.position_at ? Math.max(0, Math.round(now - d.position_at)) : null;
        const src = d.source_note ? d.source_note : age != null ? `Metra GPS · ${age < 60 ? `${age}s` : `${Math.round(age / 60)} min`} ago` : d.live ? "From Metra's predictions" : "Estimated from the schedule";
        rows.push(`<li class="ts-now"><span class="ts-train" aria-hidden="true"></span><span class="ts-nowtxt"><span><b>Now</b> · between ${esc(stops[ni - 1].name)} and ${esc(stops[ni].name)}</span><span class="muted small">${esc(src)}</span></span></li>`);
      }
    });
    // A Metra train heading away from Chicago is listed far end first, so Chicago is always at
    // the bottom (as for a train heading in) and the train moves up the list.
    $("ts-tl").innerHTML = (tripReversed(d) ? rows.reverse() : rows).join("");
    $("ts-panel").style.setProperty("--line", d.color || "var(--accent)");
    renderSheetMore();
    // Only once the sheet is on screen: a hidden list can't be scrolled (reopening a train
    // draws the saved copy before the sheet appears).
    if ((sheet.firstRender || sheet.follow) && !$("trip-sheet").hidden) {
      sheet.firstRender = false;
      scrollToTrain(d);
    }
  }

  const tripReversed = (d) => !d.cta && d.direction === "outbound";
  // Put the train (or the next stop) in view with a stop or two behind it still showing: near
  // the top of the list, or near the bottom of what's on screen when the list runs upward
  // (heading away from Chicago), so the stops ahead show above it. A train that has arrived
  // shows its last stop; one that hasn't left yet, its first.
  function scrollToTrain(d) {
    const sc = $("ts-scroll"), tl = $("ts-tl");
    const rev = tripReversed(d);
    const finished = !d.running && d.stops.length && d.stops[d.stops.length - 1].time < serverNow();
    const lastStop = rev ? tl.firstElementChild : tl.lastElementChild;
    const firstStop = rev ? tl.lastElementChild : tl.firstElementChild;
    const at = tl.querySelector(".ts-now") || tl.querySelector(".ts-st.next") || (finished ? lastStop : firstStop);
    let top = 0;
    if (at) {
      const r = at.getBoundingClientRect(), box = sc.getBoundingClientRect();
      const y = r.top - box.top + sc.scrollTop;
      if (rev) {
        // The part of the list that's on screen once the sheet has settled (it may still be
        // sliding up, and at half height it's partly off the bottom).
        const moving = new DOMMatrix(getComputedStyle($("ts-panel")).transform).m42;
        const settledTop = box.top - moving + sheetY(sheet.mode === "closed" ? "half" : sheet.mode);
        const shown = Math.min(box.bottom - moving + sheetY(sheet.mode === "closed" ? "half" : sheet.mode), window.innerHeight) - settledTop;
        top = y - Math.max(0, shown - r.height - 84);
      } else {
        top = y - 84;
      }
      top = Math.max(0, top);
    }
    if (Math.abs(sc.scrollTop - top) > 2) sc.scrollTop = top;
  }
  // Scrolling the list yourself stops it following the train (until the sheet is opened again).
  for (const ev of ["wheel", "touchmove", "keydown"]) {
    $("ts-scroll").addEventListener(ev, () => { sheet.follow = false; }, { passive: true });
  }

  // Drag the header: up for full height, down to half or to close.
  (() => {
    const handle = $("ts-drag"), panel = $("ts-panel");
    let startY = null, startT = 0, base = 0, lastY = 0, lastT = 0, vel = 0;
    handle.addEventListener("pointerdown", (e) => {
      if (e.target.closest("button")) return;
      startY = lastY = e.clientY; startT = lastT = performance.now(); base = sheetY(sheet.mode); vel = 0;
      panel.style.transition = "none";
      handle.setPointerCapture(e.pointerId);
    });
    handle.addEventListener("pointermove", (e) => {
      if (startY == null) return;
      const y = Math.max(0, base + e.clientY - startY);
      panel.style.transform = `translateY(${y}px)`;
      const t = performance.now();
      vel = (e.clientY - lastY) / Math.max(1, t - lastT);
      lastY = e.clientY; lastT = t;
    });
    const end = (e) => {
      if (startY == null) return;
      const y = Math.max(0, base + e.clientY - startY);
      const moved = Math.abs(e.clientY - startY);
      startY = null;
      panel.style.transition = "";
      if (moved < 6) { setSheetMode(sheet.mode === "half" ? "full" : sheet.mode); return; }  // a tap on the header
      const half = SHEET.half();
      if (vel > 0.9 || y > half + 110) return closeTrip();
      if (vel < -0.6 || y < half / 2) return setSheetMode("full");
      setSheetMode("half");
    };
    handle.addEventListener("pointerup", end);
    handle.addEventListener("pointercancel", end);
    window.addEventListener("resize", () => { if (sheet.trip) setSheetMode(sheet.mode, { animate: false }); });
  })();

  // Tap any train: on the board, the timetable (running or not yet) or the map: its stops.
  const tripOf = (el) => {
    const x = el && el.closest && el.closest("[data-trip]");
    if (!x || x.closest("#trip-sheet")) return null;
    return x.dataset.trip || null;
  };
  document.addEventListener("click", (e) => {
    if (e.target.closest && e.target.closest("[data-line-view], .lt-dir, a")) return;
    const trip = tripOf(e.target);
    if (trip) openTrip(trip);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const x = e.target.closest && e.target.closest(".dep[data-trip], .lt-row[data-trip], .lt-card[data-trip]");
    if (!x || x.closest("#trip-sheet")) return;
    e.preventDefault();
    openTrip(x.dataset.trip);
  });

  // ---------- display options (this device only) ----------
  // pickers: "auto" hides the From/Going-to boxes once a home station is saved (the board
  // is then your commute, and Change or Home/Work move it); "show" and "hide" are fixed.
  const view = { pickers: "auto", alerts: "bell", alertLines: "all", mapTrains: "dest", count: "5" };
  try { Object.assign(view, JSON.parse(localStorage.getItem(VIEW_KEY) || "{}")); } catch (e) { /* ignore */ }
  // Before "auto", every saved set of options carried the old default "show": move it over once.
  if (!view.pv) { if (view.pickers === "show") view.pickers = "auto"; view.pv = 2; }
  // Until the server has answered, go by the last answer (no boxes flashing up on every start).
  const HAS_HOME_KEY = "next.hasHome";
  function hasCommute() {
    const p = CTA.active() ? CTA.profile() : state.homeLoaded && state.home;
    return p ? !!p.home_station : localStorage.getItem(HAS_HOME_KEY) === "1";
  }
  const pickersHidden = () => view.pickers === "hide" || (view.pickers === "auto" && hasCommute());
  // The old "Timetable only" display option is now the Timetable tab.
  if (view.map === "hide" && !localStorage.getItem(TAB_KEY)) localStorage.setItem(TAB_KEY, "timetable");
  delete view.map;
  // Earlier versions stored the line choice in "alerts".
  if (view.alerts === "all" || view.alerts === "mine") { view.alertLines = view.alerts; view.alerts = "bell"; }
  let pickersOpen = false;  // "Change" shows hidden pickers for a moment

  // ---------- tabs: next trains + map / today's timetable ----------
  state.tab = !KIOSK && ["timetable", "map"].includes(localStorage.getItem(TAB_KEY)) ? localStorage.getItem(TAB_KEY) : "live";
  const mapHidden = () => state.tab === "timetable" || KIOSK;
  // The wall display shows your lines' alerts across the top (it has no bell to tap). Not saved.
  if (KIOSK) Object.assign(view, { alerts: "banner", alertLines: "mine", pickers: "hide" });
  const COUNT_PRESETS = ["3", "5", "8", "10"];
  const clampCount = (v) => Math.min(50, Math.max(1, parseInt(v, 10) || 5));
  const boardCount = () => clampCount(view.count);
  function syncCountUi() {
    const custom = !COUNT_PRESETS.includes(String(view.count));
    document.querySelectorAll("#view-form input[name=count]").forEach((r) => { r.checked = custom ? r.value === "custom" : r.value === String(view.count); });
    $("count-custom").hidden = !custom;
    $("count-input").value = boardCount();
  }
  // Custom: type any number of trains; saved as you type.
  $("count-input").addEventListener("input", () => {
    const raw = $("count-input").value;
    if (!raw) return;
    view.count = String(clampCount(raw));
    localStorage.setItem(VIEW_KEY, JSON.stringify(view));
    clearTimeout(syncCountUi.t);
    syncCountUi.t = setTimeout(refreshDepartures, 400);
  });
  $("count-input").addEventListener("change", () => { $("count-input").value = boardCount(); });
  document.querySelectorAll(".tabs [data-tab]").forEach((b) => b.addEventListener("click", () => {
    if (state.tab === b.dataset.tab) return;
    const prevTab = state.tab;
    const boardKind = (t) => (t === "timetable" ? "timetable" : "board");
    const reload = boardKind(state.tab) !== boardKind(b.dataset.tab);
    state.tab = b.dataset.tab;
    localStorage.setItem(TAB_KEY, state.tab);
    // Draw the last copy of this board right away (if recent), then refresh it.
    if (reload) state.departures = CTA.active() ? null : cachedBoard(state.tab);
    quietBoard = true;
    tabSwitching = true;
    applyView();
    tabSwitching = false;
    // The new tab starts at the top (keeping the header in view), as one fade.
    const tabsTop = document.querySelector(".tabs").getBoundingClientRect().top + window.scrollY;
    if (window.scrollY > tabsTop) window.scrollTo(0, 0);
    slidePanel(TAB_ORDER.indexOf(state.tab) > TAB_ORDER.indexOf(prevTab) ? "right" : "left");
    if (CTA.active()) CTA.tabChanged();
    else if (reload) { if (state.departures) renderBoard(); refreshDepartures(); }
  }));

  const TAB_ORDER = ["live", "timetable", "map"];
  function slidePanel(from) {
    const p = document.querySelector(".panel");
    if (reduceMotion()) return;
    p.classList.remove("tab-in-left", "tab-in-right");
    void p.offsetWidth;
    p.classList.add(`tab-in-${from}`);
    clearTimeout(p._slideT);
    p._slideT = setTimeout(() => p.classList.remove("tab-in-left", "tab-in-right"), 700);
  }
  let tabSwitching = false;  // applyView during a tab switch: show/hide without per-part animations
  const showEl = (el) => { if (tabSwitching) el.hidden = false; else enter(el); };
  function applyView() {
    const tabs = [...document.querySelectorAll(".tabs [data-tab]")];
    tabs.forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === state.tab)));
    const tabBar = document.querySelector(".tabs");
    tabBar.style.setProperty("--tab-i", String(Math.max(0, tabs.findIndex((b) => b.dataset.tab === state.tab))));
    tabBar.style.setProperty("--tab-n", String(tabs.length));
    const wasMapOnly = document.body.classList.contains("map-only");
    $("board-list").hidden = state.tab === "timetable";
    $("tt").hidden = state.tab !== "timetable";
    const wasHidden = document.body.classList.contains("no-map");
    document.body.classList.toggle("no-map", mapHidden());
    document.body.classList.toggle("map-only", state.tab === "map");
    if (state.tab === "map") { mapView.start(); if ($("map-head").hidden) { renderMapHead(); showEl($("map-head")); requestAnimationFrame(measureMapOverlays); } }
    else {
      $("map-head").hidden = true;
      if (mapView.lineFocus) mapView.setLineFocus(null, { fit: false });
    }
    if (!tabSwitching && (wasMapOnly !== (state.tab === "map") || (wasHidden && !mapHidden()))) fadeIn(document.querySelector(".map-wrap"));
    // The map's box changes size between tabs: fit it again (and catch up on trains if it was hidden).
    requestAnimationFrame(() => {
      if (mapHidden()) return;
      mapView.resize();
      if (wasHidden && state.stations.length) refreshTrains();
    });
    updateClear();
    const lineMode = state.tab === "timetable" && !!state.ttLine;
    document.body.classList.toggle("tt-line-mode", lineMode);
    document.body.classList.toggle("tt-station-mode", state.tab === "timetable" && !lineMode);
    if (state.tab === "timetable") { renderTtHead(); if ($("tt-head").hidden) showEl($("tt-head")); }
    else $("tt-head").hidden = true;
    const show = !lineMode && (state.tab === "timetable" || !pickersHidden() || pickersOpen);
    if (show && $("picker").hidden) showEl($("picker")); else if (!show) $("picker").hidden = true;
    const btn = $("change-btn");
    btn.hidden = !pickersHidden();
    if (!btn._icon) btn._icon = btn.innerHTML;
    btn.innerHTML = pickersOpen ? "Done" : btn._icon;
    btn.classList.toggle("icon-only", !pickersOpen);
    btn.setAttribute("aria-expanded", String(show));
    if (CTA.active()) {
      // CTA has its own station boxes and its own line chips (lines at the station).
      $("picker").hidden = true;
      if (state.tab === "timetable") { CTA.renderTtHead(); $("tt-head").hidden = false; } else $("tt-head").hidden = true;
      $("map-clear").hidden = true;
      document.body.classList.remove("tt-line-mode");
      CTA.render();
    }
    renderAlerts();
  }

  $("hide-pickers-btn").addEventListener("click", () => {
    view.pickers = "hide";
    pickersOpen = false;
    localStorage.setItem(VIEW_KEY, JSON.stringify(view));
    applyView();
  });
  $("change-btn").addEventListener("click", () => {
    pickersOpen = !pickersOpen;
    applyView();
    if (pickersOpen) $(CTA.active() ? "cta-from" : "station-input").focus();
  });

  // ---------- find my train: which Metra train the phone is on, from its location ----------
  // The phone takes location readings for up to FIND_FOR ms while the app is open. The server
  // compares each with every running train (see app/find_train.py). One clear match opens that
  // train; several show a short list to pick from. Location only works on https pages.
  const FIND_FOR = 20000;
  const finder = { watch: null, timer: null, fixes: [], asked: 0, busy: false, last: null };
  function findShow(html) {
    const out = $("find-out");
    out.innerHTML = `<div class="find-head">${html.head}<button type="button" class="find-x" aria-label="Close">✕</button></div>${html.body || ""}`;
    out.hidden = false;
  }
  function findStop() {
    if (finder.watch != null) navigator.geolocation.clearWatch(finder.watch);
    clearTimeout(finder.timer);
    finder.watch = null; finder.busy = false;
    $("find-btn").removeAttribute("aria-busy");
    $("find-btn-text").textContent = "My train";
  }
  // Direction and speed: from the phone if it gives them, else from the first and last good
  // readings of the last 20 seconds.
  function findMotion() {
    const f = finder.fixes, last = f[f.length - 1];
    if (last.speed != null && last.heading != null && !Number.isNaN(last.heading) && last.speed > 0) return { heading: last.heading, speed: last.speed };
    const good = f.filter((x) => x.acc <= 100 && last.t - x.t <= 20);
    if (good.length < 2) return {};
    const a = good[0], b = good[good.length - 1], dt = b.t - a.t;
    if (dt < 3) return {};
    const rad = Math.PI / 180, y = Math.sin((b.lon - a.lon) * rad) * Math.cos(b.lat * rad);
    const x = Math.cos(a.lat * rad) * Math.sin(b.lat * rad) - Math.sin(a.lat * rad) * Math.cos(b.lat * rad) * Math.cos((b.lon - a.lon) * rad);
    const dist = 6371000 * 2 * Math.asin(Math.sqrt(Math.sin((b.lat - a.lat) * rad / 2) ** 2 + Math.cos(a.lat * rad) * Math.cos(b.lat * rad) * Math.sin((b.lon - a.lon) * rad / 2) ** 2));
    return { heading: (Math.atan2(y, x) / rad + 360) % 360, speed: dist / dt };
  }
  function findRow(c) {
    const where = c.live
      ? `${c.distance_m < 1000 ? `${c.distance_m} m away` : `${(c.distance_m / 1609.34).toFixed(1)} mi away`}${c.position_age_s != null ? ` · GPS ${c.position_age_s}s ago` : ""}`
      : "by the timetable (no live position)";
    const next = c.next_stop ? `${c.stopped ? "At" : "Next:"} ${c.next_stop} · ` : "";
    return `<li data-trip="${esc(c.trip_id)}" tabindex="0">${c.route_short ? chip(c.route_short, c.color, c.text_color) : ""}
      <span class="find-txt"><b>${c.train ? `#${esc(c.train)} ` : ""}to ${esc(c.destination || "?")}</b><span class="muted small">${esc(next + where)}</span></span></li>`;
  }
  async function findAsk(final) {
    const last = finder.fixes[finder.fixes.length - 1];
    const m = findMotion();
    const q = new URLSearchParams({ lat: last.lat.toFixed(6), lon: last.lon.toFixed(6), accuracy: String(Math.round(last.acc)) });
    if (m.heading != null && m.speed != null) { q.set("heading", m.heading.toFixed(0)); q.set("speed", m.speed.toFixed(1)); }
    finder.asked = Date.now();
    let r;
    try { r = await api(`/api/locate?${q}`); } catch (e) {
      if (final) findShow({ head: "<p>Couldn't reach the server.</p>" });
      return;
    }
    if (!finder.busy && !final) return;  // closed meanwhile
    finder.last = r;
    if (r.confidence === "high") {
      const c = r.candidates[0];
      findStop();
      if (!stopAlerts.data) await loadStopAlerts();
      const sa = stopAlerts.data;
      const head = `<p><b>You're on ${c.train ? `#${esc(c.train)}` : "this train"}</b> to ${esc(c.destination || "?")}.`;
      const tip = sa && sa.configured ? " Tap 🔔 next to your stop for a phone alert before it." : "";
      findShow({ head: `${head}${esc(tip)}</p>`, body: `<ul class="find-list">${findRow(c)}</ul>` });
      await openTrip(c.trip_id);
      // One tap for the usual stop: home or work, whichever this train is heading to.
      const mine = sa && sa.configured && sheet.data && sheet.data.trip_id === c.trip_id ? findMyStop(sheet.data) : null;
      const already = mine && sa.alerts.some((a) => a.trip_id === c.trip_id && a.stop_index === mine.index);
      if (mine && !already) {
        findShow({ head: `${head}</p>`, body: `<ul class="find-list">${findRow(c)}</ul>
          <button type="button" class="secondary-btn find-alert" data-find-alert="${mine.index}">🔔 Alert me before ${esc(mine.name)}</button>
          <p class="muted small">Or tap 🔔 next to another stop.</p>` });
      } else if (tip) {
        findShow({ head: `${head}${esc(tip)}</p>`, body: `<ul class="find-list">${findRow(c)}</ul>` });
      }
      return;
    }
    if (r.confidence === "low") {
      findShow({ head: `<p>${esc(r.message)}${final ? "" : " <span class=\"muted\">Still looking…</span>"}</p>`, body: `<ul class="find-list">${r.candidates.map(findRow).join("")}</ul>` });
    } else if (final) {
      const lead = "Not on a train.";
      findShow({ head: r.message.startsWith(lead)
        ? `<p><b>${lead}</b>${esc(r.message.slice(lead.length))}</p>`
        : `<p>${esc(r.message)}</p>` });
    }
    if (final) findStop();
  }
  // Home or work, if this train still stops there: the one the commute is heading to now
  // (state.home.leg), else the farther one along.
  function findMyStop(d) {
    const p = state.home || {};
    const want = [p.leg && p.leg.to, p.work_station, p.home_station].filter(Boolean);
    const ahead = d.stops.map((st, index) => ({ ...st, index }))
      .filter((st) => st.index > 0 && !st.passed && !st.skipped && want.includes(st.station_id));
    if (!ahead.length) return null;
    const leg = p.leg && ahead.find((st) => st.station_id === p.leg.to);
    return leg || ahead[ahead.length - 1];
  }
  function findMyTrain() {
    if (finder.busy) { findStop(); $("find-out").hidden = true; return; }
    if (!window.isSecureContext || !navigator.geolocation) {
      findShow({ head: "<p>Your browser only shares your location with <b>https://</b> pages. Open the app at its https address (see the README: Tailscale) to use this.</p>" });
      return;
    }
    finder.fixes = []; finder.busy = true; finder.asked = 0; finder.last = null;
    $("find-btn").setAttribute("aria-busy", "true");
    $("find-btn-text").textContent = "Looking…";  // a second tap stops (see findMyTrain)
    findShow({ head: '<p class="muted">Getting your location. Keep the app open for a few seconds (tap <b>My train</b> again to stop).</p>' });
    finder.watch = navigator.geolocation.watchPosition((pos) => {
      const c = pos.coords;
      finder.fixes.push({ lat: c.latitude, lon: c.longitude, acc: c.accuracy, t: pos.timestamp / 1000, heading: c.heading, speed: c.speed });
      // Ask once there's a usable reading, then every 5 s with more readings (and so direction).
      if (c.accuracy <= 300 && Date.now() - finder.asked >= 5000) findAsk(false);
    }, (err) => {
      findStop();
      findShow({ head: `<p>${err.code === 1
        ? "Location is blocked for this app. Allow it in your browser's site settings, then try again."
        : "Couldn't get your location. Try again with a clearer view of the sky (near a window)."}</p>` });
    }, { enableHighAccuracy: true, maximumAge: 0, timeout: FIND_FOR });
    finder.timer = setTimeout(() => {
      if (!finder.busy) return;
      if (finder.fixes.length) findAsk(true);
      else { findStop(); findShow({ head: "<p>Couldn't get your location in time. Try again near a window.</p>" }); }
    }, FIND_FOR);
  }
  $("find-btn").addEventListener("click", findMyTrain);
  $("find-out").addEventListener("click", async (e) => {
    if (e.target.closest(".find-x")) { findStop(); $("find-out").hidden = true; return; }
    const b = e.target.closest("[data-find-alert]");
    if (b && sheet.data) {
      b.disabled = true;
      await toggleStopAlert(Number(b.dataset.findAlert));
      const set = stopAlerts.data && stopAlerts.data.alerts.some((a) => a.trip_id === sheet.data.trip_id && a.stop_index === Number(b.dataset.findAlert));
      if (set) b.outerHTML = `<p class="small">🔔 Alert set for <b>${esc(sheet.data.stops[Number(b.dataset.findAlert)].name)}</b>.</p>`;
      else b.disabled = false;
    }
  });
  $("find-out").addEventListener("keydown", (e) => {
    const li = (e.key === "Enter" || e.key === " ") && e.target.closest(".find-list [data-trip]");
    if (li) { e.preventDefault(); openTrip(li.dataset.trip); }
  });

  // ---------- stop alerts: a phone notification (ntfy) as your train nears your stop ----------
  // The server watches the train and sends the notification, so it arrives with the app closed.
  const stopAlerts = { data: null, editing: null };

  // This device's id: a fingerprint of the device itself (hardware, screen, browser, language,
  // time zone, how it draws text), worked out once and then kept in this browser's storage.
  // The server gives each id its own ntfy topic. If the storage is cleared, the same device
  // usually works out the same id again, so it keeps its topic. Version numbers are left out
  // of the browser name so an update doesn't change it.
  // The hash is plain JavaScript: crypto.subtle only exists on https pages, and the app is
  // often opened over plain http on the home network.
  const DEVICE_KEY = "nextstop.deviceId";
  function cyrb53(str, seed) {
    let h1 = 0xdeadbeef ^ seed, h2 = 0x41c6ce57 ^ seed;
    for (let i = 0; i < str.length; i++) {
      const ch = str.charCodeAt(i);
      h1 = Math.imul(h1 ^ ch, 2654435761);
      h2 = Math.imul(h2 ^ ch, 1597334677);
    }
    h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
    h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
    return (4294967296 * (2097151 & h2) + (h1 >>> 0)).toString(16).padStart(14, "0");
  }
  function canvasPrint() {
    try {
      const c = document.createElement("canvas");
      c.width = 220; c.height = 30;
      const g = c.getContext("2d");
      g.textBaseline = "top";
      g.font = "16px Arial";
      g.fillStyle = "#f60"; g.fillRect(100, 1, 60, 20);
      g.fillStyle = "#069"; g.fillText("Next Stop 🚆 Ωμ, 7:42", 2, 4);
      g.fillStyle = "rgba(102, 204, 0, 0.7)"; g.fillText("Next Stop 🚆 Ωμ, 7:42", 4, 6);
      return c.toDataURL();
    } catch (e) { return ""; }
  }
  function deviceFingerprint() {
    const n = navigator, s = window.screen || {};
    const parts = [
      (n.userAgent || "").replace(/[\d._]+/g, ""),
      n.platform, (n.languages || [n.language]).join(","),
      n.hardwareConcurrency, n.deviceMemory, n.maxTouchPoints,
      // Screen size either way round, so turning the phone doesn't matter.
      [s.width, s.height].sort((a, b) => a - b).join("x"), s.colorDepth, window.devicePixelRatio,
      Intl.DateTimeFormat().resolvedOptions().timeZone,
      canvasPrint(),
    ].map((v) => String(v ?? "")).join("|");
    return "fp-" + [1, 2, 3].map((seed) => cyrb53(parts, seed)).join("");
  }
  function deviceId() {
    let id = null;
    try { id = localStorage.getItem(DEVICE_KEY); } catch (e) { /* storage blocked */ }
    if (!id || !/^[A-Za-z0-9_-]{16,64}$/.test(id)) {
      id = deviceFingerprint();
      try { localStorage.setItem(DEVICE_KEY, id); } catch (e) { /* works for this visit anyway */ }
    }
    return id;
  }
  const deviceHeaders = () => ({ "X-Device-Id": deviceId() });
  // The trip sheet's "Change": this one alert's own settings, on top of the device's.
  function alertEditorHtml(a, eff) {
    const box = (k, label) => `<label><input type="checkbox" name="saOne" value="${k}"${eff.alerts.includes(k) ? " checked" : ""}><span>${label}</span></label>`;
    return `<div class="ts-alert-edit" data-watch="${esc(a.id)}">
      <div class="seg">${box("previous", "Stop before")}${box("stops", "Stops away")}${box("minutes", "Minutes")}${box("arrived", "Arrived")}</div>
      <div class="ts-alert-nums">
        ${eff.alerts.includes("stops") ? `<label>Stops <input type="number" name="saOneStops" min="1" max="10" value="${eff.stops}" inputmode="numeric"></label>` : ""}
        ${eff.alerts.includes("minutes") ? `<label>Minutes <input type="number" name="saOneMinutes" min="1" max="30" value="${eff.minutes}" inputmode="numeric"></label>` : ""}
        <label class="check-row"><input type="checkbox" name="saOneDelays"${eff.delays ? " checked" : ""}><span>Delay updates</span></label>
      </div>
      <p class="hint">For this stop only.${a.custom ? ' <button type="button" class="link-btn" data-reset-alert="1">Use my usual settings</button>' : ""}</p>
    </div>`;
  }
  async function saveOneAlert(id, values) {
    const data = await stopAlertRequest("PUT", `/api/stop-alerts/${encodeURIComponent(id)}`, values);
    if (data) { stopAlerts.data = data; stopAlertsChanged(); }
  }
  function stopAlertWhen(st) {
    const names = { previous: "stop before", stops: `from ${st.stops} stops out`, minutes: `${st.minutes} min before`, arrived: "on arrival" };
    return (st.alerts || []).map((k) => names[k]).filter(Boolean).join(" + ");
  }
  async function loadStopAlerts() {
    try {
      const r = await fetch("/api/stop-alerts", { cache: "no-store", headers: deviceHeaders() });
      if (!r.ok) return;
      stopAlerts.data = await r.json();
    } catch (e) { return; }
    stopAlertsChanged();
  }
  function stopAlertsChanged() {
    if (sheet.data && sheet.trip === sheet.data.trip_id && !$("trip-sheet").hidden) renderTrip(sheet.data);
    if (!$("settings-page").hidden) fillStopAlerts();
  }
  async function stopAlertRequest(method, path, body) {
    let r;
    try { r = await sendJson(method, path, body, deviceHeaders()); } catch (e) { toast("Couldn't reach the server."); return null; }
    const data = await r.json().catch(() => ({}));
    if (!r.ok) { toast(data.detail || `Didn't work (HTTP ${r.status}).`); return null; }
    return data;
  }
  // Is this alert for stop i of the train? A CTA train's list of stops shrinks as it goes,
  // so its alerts are matched by station.
  const alertAt = (a, d, i) => (d.cta ? a.station_id === d.stops[i].station_id : a.stop_index === i);
  async function toggleStopAlert(i) {
    const d = sheet.data, sa = stopAlerts.data;
    if (!d || !sa) return;
    const cur = sa.alerts.find((a) => a.trip_id === d.trip_id && alertAt(a, d, i));
    let data;
    if (cur) {
      data = await stopAlertRequest("DELETE", `/api/stop-alerts/${encodeURIComponent(cur.id)}`);
      if (data) toast("Stop alert cancelled.");
    } else {
      data = await stopAlertRequest("POST", "/api/stop-alerts", d.cta
        ? { trip_id: d.trip_id, station_id: d.stops[i].station_id }
        : { trip_id: d.trip_id, stop_index: i });
      if (data) {
        toast(data.confirmation === "sent"
          ? `Alert set for ${d.stops[i].name}. A confirmation is on its way to ntfy.`
          : `Alert set for ${d.stops[i].name}, but the confirmation didn't reach ntfy (${data.confirmation}). Check your ntfy subscription in Settings.`);
      }
    }
    if (data) { stopAlerts.data = data; stopAlertsChanged(); }
  }
  async function cancelStopAlert(id) {
    const data = await stopAlertRequest("DELETE", `/api/stop-alerts/${encodeURIComponent(id)}`);
    if (data) { stopAlerts.data = data; stopAlertsChanged(); toast("Stop alert cancelled."); }
  }
  $("ts-tl").addEventListener("click", (e) => {
    const b = e.target.closest("[data-alert-stop]");
    if (b) toggleStopAlert(Number(b.dataset.alertStop));
  });
  $("ts-head").addEventListener("click", (e) => {
    const b = e.target.closest("[data-cancel-alert]");
    if (b) { stopAlerts.editing = null; cancelStopAlert(b.dataset.cancelAlert); return; }
    const ed = e.target.closest("[data-edit-alert]");
    if (ed) {
      stopAlerts.editing = stopAlerts.editing === ed.dataset.editAlert ? null : ed.dataset.editAlert;
      stopAlertsChanged();
      return;
    }
    const reset = e.target.closest("[data-reset-alert]");
    if (reset) saveOneAlert(reset.closest("[data-watch]").dataset.watch, { reset: true });
  });
  $("ts-head").addEventListener("change", (e) => {
    const box = e.target.closest("[data-watch]");
    if (!box) return;
    const id = box.dataset.watch;
    if (e.target.name === "saOne") {
      const chosen = [...box.querySelectorAll("input[name=saOne]:checked")].map((r) => r.value);
      if (!chosen.length) { toast("Keep at least one alert on."); e.target.checked = true; return; }
      saveOneAlert(id, { alerts: chosen });
    } else if (e.target.name === "saOneDelays") {
      saveOneAlert(id, { delays: e.target.checked });
    } else if (e.target.name === "saOneStops" || e.target.name === "saOneMinutes") {
      const n = Math.round(Number(e.target.value));
      const stopsField = e.target.name === "saOneStops";
      const max = stopsField ? 10 : 30;
      if (n >= 1 && n <= max) saveOneAlert(id, stopsField ? { stops: n } : { minutes: n });
      else { toast(`Pick 1 to ${max}.`); stopAlertsChanged(); }
    }
  });
  function fillStopAlerts() {
    const sa = stopAlerts.data;
    const card = $("stop-alerts-card");
    if (!sa) { card.hidden = true; return; }
    card.hidden = false;
    $("stop-alerts-off").hidden = sa.configured;
    $("stop-alerts-form").hidden = !sa.configured;
    if (!sa.configured) return;
    $("stop-alerts-to").textContent = sa.sends_to;
    $("sa-device").textContent = deviceId().slice(0, 11);
    const viaHa = sa.channel === "homeassistant";
    $("sa-ha").hidden = !viaHa;
    $("sa-ntfy").hidden = viaHa;
    if (viaHa) fillHaServices(sa.ha_service);
    const sub = sa.subscribe || {};
    $("sa-topic").value = sub.topic || "";
    $("sa-app-link").href = sub.app_url || "#";
    $("sa-web-link").href = sub.web_url || "#";
    document.querySelectorAll("#stop-alerts-form input[name=saAlert]").forEach((r) => { r.checked = sa.settings.alerts.includes(r.value); });
    const mins = $("sa-minutes");
    if (document.activeElement !== mins) mins.value = sa.settings.minutes;
    $("sa-minutes-wrap").hidden = !sa.settings.alerts.includes("minutes");
    $("sa-delays").checked = sa.settings.delays !== false;
    const cm = sa.commute || {};
    const setIfIdle = (id, v) => { const el = $(id); if (document.activeElement !== el) el.value = v == null ? "" : v; };
    setIfIdle("sa-leave-am", cm.leave_morning); setIfIdle("sa-leave-pm", cm.leave_evening);
    setIfIdle("sa-walk-home", cm.walk_home); setIfIdle("sa-walk-work", cm.walk_work);
    $("sa-line-news").checked = !!cm.line_news;
    const stops = $("sa-stops");
    if (document.activeElement !== stops) stops.value = sa.settings.stops;
    $("sa-stops-wrap").hidden = !sa.settings.alerts.includes("stops");
    $("stop-alerts-list").innerHTML = sa.alerts.length
      ? sa.alerts.map((a) => `<li><span>${a.route_short ? chip(a.route_short, a.color, a.text_color) : ""} ${a.train ? `#${esc(a.train)} ` : ""}to <b>${esc(a.stop_name)}</b>${a.eta ? ` · ${esc(fmtTime(a.eta))}` : ""}${a.custom ? ` <span class="muted small">(${esc(stopAlertWhen(a.settings))})</span>` : ""}${a.last_error ? ` <span class="delay late">Couldn't send: ${esc(a.last_error)}</span>` : ""}</span>
          <button type="button" class="link-btn" data-cancel-alert="${esc(a.id)}">Cancel</button></li>`).join("")
      : '<li class="muted">None set. Open a train and tap 🔔 next to your stop.</li>';
  }
  $("stop-alerts-list").addEventListener("click", (e) => {
    const b = e.target.closest("[data-cancel-alert]");
    if (b) cancelStopAlert(b.dataset.cancelAlert);
  });
  async function saveCommuteAlerts(values) {
    const data = await stopAlertRequest("PUT", "/api/stop-alerts/commute", values);
    if (data) { stopAlerts.data = data; stopAlertsChanged(); toast("Saved."); }
  }
  async function saveStopAlertSettings(values) {
    const data = await stopAlertRequest("PUT", "/api/stop-alerts/settings", values);
    if (data) { stopAlerts.data = data; stopAlertsChanged(); }
  }
  $("stop-alerts-form").addEventListener("change", (e) => {
    if (e.target.name === "saAlert") {
      const chosen = [...document.querySelectorAll("#stop-alerts-form input[name=saAlert]:checked")].map((r) => r.value);
      if (!chosen.length) { toast("Keep at least one alert on."); e.target.checked = true; return; }
      saveStopAlertSettings({ alerts: chosen });
    }
    else if (e.target.id === "sa-minutes") {
      const m = Math.round(Number(e.target.value));
      if (m >= 1 && m <= 30) saveStopAlertSettings({ minutes: m });
      else { toast("Pick 1 to 30 minutes."); fillStopAlerts(); }
    }
    else if (e.target.id === "sa-delays") saveStopAlertSettings({ delays: e.target.checked });
    else if (e.target.id === "sa-line-news") saveCommuteAlerts({ line_news: e.target.checked });
    else if (e.target.id === "sa-leave-am" || e.target.id === "sa-leave-pm") {
      saveCommuteAlerts({ [e.target.id === "sa-leave-am" ? "leave_morning" : "leave_evening"]: e.target.value || null });
    }
    else if (e.target.id === "sa-walk-home" || e.target.id === "sa-walk-work") {
      const n = Math.round(Number(e.target.value));
      if (n >= 1 && n <= 90) saveCommuteAlerts({ [e.target.id === "sa-walk-home" ? "walk_home" : "walk_work"]: n });
      else { toast("Pick 1 to 90 minutes."); fillStopAlerts(); }
    }
    else if (e.target.id === "sa-stops") {
      const n = Math.round(Number(e.target.value));
      if (n >= 1 && n <= 10) saveStopAlertSettings({ stops: n });
      else { toast("Pick 1 to 10 stops."); fillStopAlerts(); }
    }
  });
  $("sa-copy").addEventListener("click", async () => {
    const box = $("sa-topic");
    box.focus(); box.select();
    let ok = false;
    // The clipboard API only works on https pages; the older command works on plain http.
    try { await navigator.clipboard.writeText(box.value); ok = true; } catch (e) {
      try { ok = document.execCommand("copy"); } catch (e2) { ok = false; }
    }
    toast(ok ? "Topic copied. Paste it into ntfy → Subscribe to topic." : "Select the topic and copy it.");
  });
  $("sa-topic").addEventListener("focus", (e) => e.target.select());
  $("sa-new-topic").addEventListener("click", async () => {
    if (!confirm("Give this device a new topic? The old one stops getting alerts, so you'll need to subscribe again in ntfy.")) return;
    const data = await stopAlertRequest("POST", "/api/stop-alerts/new-topic");
    if (data) { stopAlerts.data = data; stopAlertsChanged(); toast("New topic made. Subscribe to it in ntfy."); }
  });
  // Home Assistant: which notify service is this phone. The list is asked for once per visit.
  let haServices = null;
  async function fillHaServices(current) {
    const sel = $("sa-ha-service");
    if (haServices === null) {
      haServices = [];
      try {
        const r = await fetch("/api/stop-alerts/notify-services", { cache: "no-store", headers: deviceHeaders() });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
        haServices = data.services || [];
        $("sa-ha-note").textContent = "Phones show as mobile_app_…: Home Assistant's notify service for each phone with the companion app.";
      } catch (e) {
        haServices = null;  // ask again next time
        $("sa-ha-note").textContent = `Couldn't get the list from Home Assistant (${e.message}).`;
      }
    }
    const names = [...new Set([...(haServices || []), ...(current ? [current] : [])])];
    sel.innerHTML = `<option value="">${names.length ? "Choose this phone…" : "None found"}</option>`
      + names.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("");
    sel.value = current || "";
  }
  $("sa-ha-service").addEventListener("change", async (e) => {
    const data = await stopAlertRequest("PUT", "/api/stop-alerts/notify-service", { service: e.target.value || null });
    if (data) { stopAlerts.data = data; stopAlertsChanged(); toast(e.target.value ? "Saved. Send a test to check it." : "Cleared."); }
  });
  $("sa-test").addEventListener("click", async () => {
    if (await stopAlertRequest("POST", "/api/stop-alerts/test")) toast("Test sent. Check your phone.");
  });

  // ---------- settings page (#settings, so the phone's back button closes it) ----------
  function openSettings() {
    if (location.hash !== "#settings") location.hash = "settings";
    else showSettings(true);
  }
  function closeSettings() {
    if (location.hash === "#settings") history.back();
    else showSettings(false);
  }
  function showSettings(on) {
    const page = $("settings-page");
    if (on === !page.hidden && !page.classList.contains("anim-leave")) return;
    if (on) {
      document.body.classList.add("settings-open");
      fillSettings();
      fillAccount();
      fillStopAlerts();
      loadStopAlerts();
      window.scrollTo(0, 0);
      enter(page);
    } else {
      leave(page, () => {
        document.body.classList.remove("settings-open");
        fadeIn(document.querySelector(".layout"));
        // The map may have been resized while hidden.
        requestAnimationFrame(() => { if (!mapHidden()) mapView.resize(); });
      });
    }
  }
  window.addEventListener("hashchange", () => showSettings(location.hash === "#settings"));
  $("settings-back").addEventListener("click", closeSettings);
  $("settings-done").addEventListener("click", closeSettings);
  $("settings-commute-edit").addEventListener("click", () => openCommute());
  $("settings-history-open").addEventListener("click", () => HistoryPage.open());

  // Signed in through Cloudflare Access: who you are, and a way out. Your own
  // account (not the server's owner) has its commute and alerts for itself.
  async function fillAccount() {
    let me;
    try { me = await api("/api/me"); } catch (e) { return; }
    const own = me.account === "user";
    $("account-card").hidden = !me.sign_out;
    $("account-email").textContent = me.email || "";
    if (me.sign_out) $("account-sign-out").href = me.sign_out;
    $("commute-scope").textContent = own ? "Your account" : "All devices";
    $("stop-alerts-scope").textContent = own ? "Your account" : "This device";
  }

  function fillSettings() {
    const cta = CTA.active();
    const p = (cta ? CTA.profile() : state.home) || {};
    const name = (id) => (!id ? null : cta ? CTA.stationName(id) || null : state.stationById.get(id) ? state.stationById.get(id).name : null);
    $("settings-commute-title").textContent = cta ? "Your CTA commute" : "Your Metra commute";
    const DAYN = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
    const days = (p.work_days || []).map((d) => DAYN[d]).join(", ");
    const clock = (hhmm) => {
      const [h, m] = hhmm.split(":").map(Number);
      return `${h % 12 || 12}:${String(m).padStart(2, "0")} ${h < 12 ? "AM" : "PM"}`;
    };
    const kv = (rows) => rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v == null || v === "" ? '<span class="muted">Not set</span>' : esc(v)}</dd>`).join("");
    $("settings-commute").innerHTML = kv([
      ["Home", name(p.home_station)],
      ["Work", name(p.work_station)],
      ["Trains home from", p.work_station && p.switch_time ? clock(p.switch_time) : null],
      ["Workdays", p.work_station ? days : null],
    ]);
    const s = state.status || {};
    const mapSt = s.map || {};
    $("settings-about").innerHTML = kv([
      ["Realtime", s.mode === "schedule-only" ? "Off (no API key)" : s.realtime_live ? `Live (${Math.round(s.realtime_age || 0)}s old)` : "Unavailable right now"],
      ["Schedule", s.static_version ? `Published ${(() => {
        const m = String(s.static_version).match(/^(\d+)\/(\d+)\/(\d+)/);
        return m ? new Date(2000 + +m[3], m[1] - 1, +m[2]).toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" }) : s.static_version;
      })()}` : null],
      ["Map", {
        ready: `Stored on the server (${Math.round((mapSt.size || 0) / 1e6)} MB)`,
        downloading: "The server is downloading it",
        missing: "Not downloaded yet",
        error: `Download failed: ${mapSt.error || "unknown error"}`,
        disabled: "The server's map is off (MAP_DOWNLOAD=false); using online maps",
      }[mapSt.state] || null],
      ["Trains update", `every ${state.interval}s`],
    ]);
    $("settings-history").hidden = !(s.history && s.history.enabled);
    const theme = document.documentElement.dataset.theme;
    document.querySelectorAll("input[name=theme]").forEach((r) => { r.checked = r.value === theme; });
    syncCountUi();
    for (const k of ["mapTrains", "pickers", "alerts", "alertLines"]) {
      document.querySelectorAll(`#view-form input[name=${k}]`).forEach((r) => { r.checked = r.value === view[k]; });
    }
  }
  document.querySelectorAll("input[name=theme]").forEach((r) => r.addEventListener("change", () => {
    if (r.checked && document.documentElement.dataset.theme !== r.value) $("theme-toggle").click();
  }));

  $("view-btn").addEventListener("click", () => openSettings());
  $("view-form").addEventListener("change", (e) => {
    if (!e.target.name) return;
    if (e.target.name === "count") {
      if (e.target.value === "custom") {
        // Start from the current number (or 12 if it was a preset) and let them type.
        if (COUNT_PRESETS.includes(String(view.count))) view.count = "12";
        localStorage.setItem(VIEW_KEY, JSON.stringify(view));
        syncCountUi();
        refreshDepartures();
        $("count-input").focus();
        $("count-input").select();
        return;
      }
      view.count = e.target.value;
      localStorage.setItem(VIEW_KEY, JSON.stringify(view));
      syncCountUi();
      refreshDepartures();
      return;
    }
    view[e.target.name] = e.target.value;
    localStorage.setItem(VIEW_KEY, JSON.stringify(view));
    if (e.target.name === "mapTrains") refreshTrains();
    pickersOpen = false;
    applyView();
  });

  // ---------- alerts ----------
  // Alert ids hidden with the banner's ✕; the banner returns when a new alert appears.
  let dismissed = new Set();
  try { dismissed = new Set(JSON.parse(localStorage.getItem(DISMISSED_KEY) || "[]")); } catch (e) { /* ignore */ }
  let bannerIds = [];
  $("alerts-dismiss").addEventListener("click", () => {
    // Remember only alerts that still exist, so the list never grows.
    const live = new Set((state.alerts || []).map((a) => a.id));
    dismissed = new Set([...dismissed, ...bannerIds].filter((id) => live.has(id)));
    localStorage.setItem(DISMISSED_KEY, JSON.stringify([...dismissed]));
    renderAlerts();
  });

  // Bell: alerts stay out of the way until you open them. The badge counts
  // alerts you haven't looked at yet; opening the bell marks them seen.
  const bellOpen = () => !$("bell-panel").hidden && !$("bell-panel").classList.contains("anim-leave");
  function setBell(open) {
    const wasOpen = bellOpen();
    if (open) enter($("bell-panel")); else leave($("bell-panel"));
    $("bell-btn").setAttribute("aria-expanded", String(open));
    // New ones keep their dot while the list is open; they count as seen once you close it.
    if (wasOpen && !open) {
      const live = new Set((state.alerts || []).map((a) => a.id));
      dismissed = new Set([...dismissed, ...bannerIds].filter((id) => live.has(id)));
      localStorage.setItem(DISMISSED_KEY, JSON.stringify([...dismissed]));
      renderAlerts();
    }
  }
  $("bell-btn").addEventListener("click", (e) => { e.stopPropagation(); setBell(!bellOpen()); });
  document.addEventListener("click", (e) => {
    if (bellOpen() && !$("bell-panel").contains(e.target)) setBell(false);
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && bellOpen()) setBell(false); });

  $("alerts-toggle").addEventListener("click", () => {
    const listEl = $("alerts-list");
    const opening = listEl.hidden;
    if (opening) enter(listEl); else leave(listEl);
    $("alerts-toggle").setAttribute("aria-expanded", String(opening));
  });

  async function refreshAlerts() {
    if (CTA.active()) return;  // cta.js loads CTA's alerts
    let alerts;
    try { alerts = await api("/api/alerts"); } catch (e) { console.warn(e); return; }
    state.alerts = alerts;
    renderAlerts();
    renderBoardNotice();
  }

  // The banner only features alerts for lines you use (the selected station,
  // its destination and your home station); everything else sits behind a
  // quiet "N alerts on other lines".
  function renderAlerts() {
    const alerts = state.alerts || [];
    const box = $("alerts");
    const bell = view.alerts === "bell";
    $("bell-btn").hidden = !bell;
    if (!bell) $("bell-panel").hidden = true;
    if (view.alerts === "off") { box.hidden = true; return; }
    const myLines = CTA.active() ? CTA.myLines() : new Set();
    if (!CTA.active()) {
      for (const id of [state.station, state.dest, state.home.home_station, state.home.home_dest, state.home.work_station]) {
        const st = state.stationById.get(id);
        if (st) st.routes.forEach((r) => myLines.add(r));
      }
    }
    // Your own stations: an alert naming one (an elevator out, an entrance closed) is yours
    // whatever line it's filed under.
    const myStations = CTA.active() ? new Set()
      : new Map([[state.home.home_station, "Home"], [state.home.work_station, "Work"], [state.station, "Here"]].filter(([id]) => id).reverse());
    const atMine = (a) => (a.station_ids || []).find((id) => myStations.has(id));
    const isMine = (a) => a.routes.some((r) => myLines.has(r.id)) || !!atMine(a);
    // Alerts you haven't hidden come first, so a new one leads the banner.
    // Then timetable changes and your stations before other notices (construction...).
    const fresh = (a) => (dismissed.has(a.id) ? 2 : 0) + (a.schedule_change || atMine(a) ? 0 : 1);
    const stationTag = (a) => {
      const id = atMine(a);
      if (!id) return "";
      const st = state.stationById.get(id);
      return ` <span class="badge stn" title="${esc(st ? st.name : "")}">${esc(myStations.get(id) === "Here" ? (st ? st.name : "This station") : `${myStations.get(id)} station`)}</span>`;
    };
    const mine = alerts.filter(isMine).sort((x, y) => fresh(x) - fresh(y));
    const other = view.alertLines === "mine" ? [] : alerts.filter((a) => !isMine(a)).sort((x, y) => fresh(x) - fresh(y));
    bannerIds = [...mine, ...other].map((a) => a.id);
    const item = (a) => `<li class="${dismissed.has(a.id) ? "" : "unseen"}">
      <div>${a.routes.map((r) => chip(r.short_name, r.color, r.text_color)).join(" ")}${a.schedule_change ? ' <span class="badge schedchg">Schedule change</span>' : ""}${stationTag(a)}</div>
      <h3>${esc(a.header)}</h3>
      ${a.description && a.description !== a.header ? `<p>${esc(a.description)}</p>` : ""}
      ${safeUrl(a.url) ? `<p><a href="${esc(safeUrl(a.url))}" target="_blank" rel="noopener noreferrer">More info</a></p>` : ""}
    </li>`;
    const listHtml = mine.map(item).join("")
      + (other.length && mine.length ? '<li class="alerts-divider">Other lines</li>' : "")
      + other.map(item).join("");
    if (bell) {
      box.hidden = true;
      // The number counts new alerts on your lines, like the top of the panel; new ones on
      // other lines only get a small grey dot.
      const unseen = bannerIds.filter((id) => !dismissed.has(id)).length;
      const unseenMine = mine.filter((a) => !dismissed.has(a.id)).length;
      const badge = $("bell-badge");
      badge.hidden = !unseen;
      badge.textContent = unseenMine > 9 ? "9+" : unseenMine ? String(unseenMine) : "";
      badge.classList.toggle("mine", !!unseenMine);
      badge.classList.toggle("dot", !unseenMine);
      const s = (n) => (n === 1 ? "" : "s");
      const label = !bannerIds.length ? "Alerts: none right now"
        : `Alerts: ${unseenMine ? `${unseenMine} new on your lines` : mine.length ? `${mine.length} on your lines` : "none on your lines"}`
          + `${unseen - unseenMine ? `, ${unseen - unseenMine} new on other lines` : ""} (${bannerIds.length} alert${s(bannerIds.length)} in all)`;
      $("bell-btn").title = label;
      $("bell-btn").setAttribute("aria-label", label);
      $("bell-sub").textContent = !bannerIds.length ? "" : mine.length ? `${mine.length} on your lines` : "None on your lines";
      $("bell-list").innerHTML = listHtml || `<li class="empty">No alerts${view.alertLines === "mine" ? " on your lines" : ""} right now.</li>`;
      return;
    }
    if (!bannerIds.length || bannerIds.every((id) => dismissed.has(id))) { box.hidden = true; return; }
    box.hidden = false;
    box.classList.toggle("quiet", !mine.length);
    if (mine.length) {
      $("alerts-headline").textContent = mine[0].header;
      const extra = mine.length - 1;
      $("alerts-count").textContent = extra > 0 ? `+${extra} more` + (other.length ? ` · ${other.length} other lines` : "")
        : other.length ? `${other.length} on other lines` : "Details";
    } else {
      $("alerts-headline").textContent = `${other.length} alert${other.length === 1 ? "" : "s"} on other lines`;
      $("alerts-count").textContent = "Show";
    }
    $("alerts-list").innerHTML = listHtml;
  }

  // A line above the board when Metra says trains on the lines shown won't
  // match the published timetable (special or modified service, extra trains...).
  function renderBoardNotice() {
    const el = $("board-notice");
    if (CTA.active()) { el.hidden = true; return; }
    const d = state.departures;
    const routes = new Set(((d && d.departures) || []).map((r) => r.route_id));
    // Schedule changes on the lines shown, and alerts at the board's own stations.
    const here = new Set([d && d.station && d.station.id, d && d.to && d.to.id].filter(Boolean));
    const atHere = (a) => (a.station_ids || []).find((id) => here.has(id));
    const hits = view.alerts === "off" ? []
      : (state.alerts || []).filter((a) => (a.schedule_change && a.routes.some((r) => routes.has(r.id))) || atHere(a))
        .sort((x, y) => (noticeHidden.has(x.id) - noticeHidden.has(y.id))   // ones you haven't hidden first
          || ((y.schedule_change ? 1 : 0) - (x.schedule_change ? 1 : 0)));
    noticeIds = hits.map((a) => a.id);
    // Hidden once swiped away / ✕'d, until an alert we haven't hidden shows up.
    const show = hits.length && !hits.every((a) => noticeHidden.has(a.id));
    el.style.transform = ""; el.style.opacity = "";
    if (!show) { el.hidden = true; return; }
    if (el.hidden) enter(el);
    const first = hits[0];
    const lines = [...new Set(hits.filter((a) => a.schedule_change).flatMap((a) => a.routes.filter((r) => routes.has(r.id)).map((r) => r.short_name)))];
    const stn = !(first.schedule_change && lines.length) && state.stationById.get(atHere(first));
    const badge = first.schedule_change ? '<span class="badge schedchg">Schedule change</span>' : '<span class="badge stn">At this station</span>';
    $("board-notice-main").innerHTML = `${badge}
      <span class="txt">${(() => {
        const who = stn ? stn.name : lines.join(", ");
        // Metra's alerts often start with the station's name already.
        return first.header.toLowerCase().startsWith(who.toLowerCase()) ? "" : `<b>${esc(who)}:</b> `;
      })()}${esc(first.header)}</span>
      ${hits.length > 1 ? `<span class="more">+${hits.length - 1}</span>` : ""}`;
    el.title = hits.map((a) => a.header).join("\n");
  }
  // Hidden schedule-change strips (alert ids), kept on this device.
  const NOTICE_KEY = "metra.notice.hidden";
  let noticeIds = [];
  let noticeHidden = new Set();
  try { noticeHidden = new Set(JSON.parse(localStorage.getItem(NOTICE_KEY) || "[]")); } catch (e) { /* ignore */ }
  function hideNotice() {
    const live = new Set((state.alerts || []).map((a) => a.id));
    noticeHidden = new Set([...noticeHidden, ...noticeIds].filter((id) => live.has(id)));
    localStorage.setItem(NOTICE_KEY, JSON.stringify([...noticeHidden]));
    const el = $("board-notice");
    if (el.style.opacity === "0") el.hidden = true;  // already swiped off screen
    else leave(el);
  }
  $("board-notice-x").addEventListener("click", (e) => { e.stopPropagation(); hideNotice(); });
  // Swipe left or right to hide it.
  (() => {
    const el = $("board-notice");
    let x0 = null, dx = 0, dragged = false;
    el.addEventListener("pointerdown", (e) => { x0 = e.clientX; dx = 0; dragged = false; });
    el.addEventListener("pointermove", (e) => {
      if (x0 === null) return;
      dx = e.clientX - x0;
      if (Math.abs(dx) > 8) {
        dragged = true;
        el.style.transition = "none";
        el.style.transform = `translateX(${dx}px)`;
        el.style.opacity = String(Math.max(0.2, 1 - Math.abs(dx) / 260));
      }
    });
    const end = () => {
      if (x0 === null) return;
      x0 = null;
      el.style.transition = "transform .2s ease, opacity .2s ease";
      if (Math.abs(dx) > 90) {
        el.style.transform = `translateX(${dx > 0 ? 120 : -120}%)`;
        el.style.opacity = "0";
        setTimeout(hideNotice, 200);
      } else {
        el.style.transform = ""; el.style.opacity = "";
      }
    };
    el.addEventListener("pointerup", end);
    el.addEventListener("pointercancel", end);
    // A swipe isn't a tap: don't open the alerts after one.
    el.addEventListener("click", (e) => { if (dragged) { e.stopPropagation(); e.preventDefault(); dragged = false; } }, true);
  })();
  $("board-notice-main").addEventListener("click", (e) => {
    if (view.alerts === "bell") { e.stopPropagation(); setBell(true); }
    else { $("alerts-list").hidden = false; $("alerts-toggle").setAttribute("aria-expanded", "true"); $("alerts").scrollIntoView({ behavior: "smooth" }); }
  });

  // ---------- status ----------
  async function refreshStatus() {
    try { state.status = await api("/api/status"); state.unreachable = false; } catch (e) { state.unreachable = !(e.message || "").includes("HTTP"); return false; }
    const s = state.status;
    if (s.timezone !== state.tz) { state.tz = s.timezone; timeFmt = null; dateTimeFmt = null; }
    state.interval = Math.max(30, s.realtime_interval || 30);
    const pill = $("mode-pill");
    pill.classList.remove("live", "warn");
    if (s.mode === "schedule-only") {
      pill.textContent = "Schedule only";
      pill.title = "No METRA_API_TOKEN configured; showing scheduled times.";
    } else if (s.realtime_live) {
      const age = s.realtime_age;
      pill.classList.add("live");
      if (age != null && age >= 90) {
        pill.textContent = `Live · ${Math.round(age / 60)} min old`;
        pill.classList.add("warn");
      } else {
        pill.textContent = "Live";
      }
      pill.title = age != null ? `Realtime data from Metra, ${Math.round(age)}s old` : "Realtime data from Metra";
    } else {
      pill.textContent = s.realtime_age != null ? `Realtime stale (${Math.round(s.realtime_age / 60)} min)` : "Realtime unavailable";
      pill.classList.add("warn");
      const errs = Object.entries(s.feeds || {}).filter(([, f]) => f.error).map(([n, f]) => `${n}: ${f.error}`);
      pill.title = errs.join("\n") || "Waiting for realtime data; showing schedule.";
    }
    $("data-version").textContent = s.static_version ? `Schedule version: ${s.static_version}.` : "";
    if (s.static_loaded && state.stations.length) refreshProfile();
    mapView.setMapStatus(s.map);
    if (!$("map-head").hidden && state.stations.length) renderMapHead();
    if (!$("tt-head").hidden) renderTtHead();
    if (CTA.active()) CTA.updatePill();
    if (state.savedAt) showOffline();  // the pill says Offline, not what the saved status said
    return s.static_loaded;
  }

  async function refreshProfile() {
    let p;
    try { p = await api("/api/settings"); } catch (e) { return; }
    const wasOnLeg = onLeg();
    const changed = JSON.stringify(p.leg) !== JSON.stringify(state.home.leg);
    state.home = p;
    if (CTA.active()) return;  // Metra's commute; applied when you switch back
    // Follow the commute only if you were on it (the wall display always does).
    if (changed && (wasOnLeg || KIOSK) && p.leg) goToLeg();
    else updateHomeUi();
  }

  // ---------- boot ----------
  // Resolves once the board (or timetable) has something in it, or after a few seconds anyway.
  function boardShown() {
    return new Promise((resolve) => {
      const lists = [$("board-list"), $("tt")];
      const shown = () => lists.some((el) => el.children.length);
      if (shown()) { resolve(); return; }
      const done = () => { watch.disconnect(); clearTimeout(timer); resolve(); };
      const watch = new MutationObserver(() => { if (shown()) done(); });
      lists.forEach((el) => watch.observe(el, { childList: true }));
      const timer = setTimeout(done, 4000);
    });
  }

  async function boot() {
    // The map library loads once the board is up, so it never holds the board up.
    // The wall display has no map, so there it never loads.
    if (!KIOSK) boardShown().then(() => mapView.load());
    // Ask for everything at once (one round trip instead of four in a row);
    // only if the server is still downloading the schedule do we wait and ask again.
    const fetchAll = () => [
      api("/api/stations").catch(() => null),
      api("/api/settings").catch(() => null),
      api("/api/lines").catch(() => null),
    ];
    let pending = fetchAll();
    if (!(await refreshStatus())) {
      while (!(await refreshStatus())) {
        showEmpty(state.unreachable ? "Can't reach the Next Stop server. Check your connection; retrying…"
          : "Downloading Metra schedule… this takes a few seconds on first start.");
        await new Promise((r) => setTimeout(r, 3000));
      }
      pending = fetchAll();
    }
    showEmpty("");
    // The board needs only the stations and settings; the line shapes (the
    // biggest answer) are for the map, and are waited for once the board is on its way.
    let [stations, settings] = await Promise.all(pending.slice(0, 2));
    if (!Array.isArray(stations) || !stations.length) stations = await api("/api/stations");
    state.stations = stations;
    state.stationById = new Map(stations.map((s) => [s.id, s]));
    if (settings) state.home = settings;
    else { try { state.home = await api("/api/settings"); } catch (e) { console.warn(e); } }
    state.homeLoaded = true;
    localStorage.setItem(HAS_HOME_KEY, state.home.home_station ? "1" : "0");
    if (pickersHidden() !== $("picker").hidden) applyView();
    const leg = state.home.leg;
    if (leg && state.stationById.has(leg.from)) {
      // Every device opens on the commute leg for right now (or home).
      state.station = leg.from;
      state.dest = leg.to || null;
    }
    if (state.dest && !state.stationById.has(state.dest)) state.dest = null;
    toPicker.sync();
    // selectStation asks for the board and the map's trains.
    if (state.station && state.stationById.has(state.station)) selectStation(state.station, { pan: false });
    else { state.station = null; refreshDepartures(); refreshTrains(); }
    // The board comes first; the map gets its data right after.
    mapView.setStations(stations);
    if (!$("map-head").hidden) renderMapHead();
    const lines = await pending[2];
    state.linesGeo = lines || await api("/api/lines").catch(() => null);
    if (state.linesGeo && !CTA.active()) mapView.setLines(state.linesGeo);
    // Open the map framed on your commute rather than the whole system.
    if (!CTA.active()) syncMapPlaces().then(() => mapView.fitPlaces(false));
    refreshAlerts();
    CTA.start();
    setTimeout(mapView.observe, 4000);  // in case no board comes (e.g. no station yet)

    // Poll only while the app is on screen: a hidden tab or locked phone
    // uses no data. Coming back refreshes immediately. (cta.js polls the CTA side.)
    const tick = () => { if (!CTA.active()) { refreshTrains(); refreshDepartures(); refreshAlerts(); } };
    // Ask just after the server's own poll of Metra (every realtime_interval, plus
    // a quarter second), so each answer carries the newest data instead of data up
    // to one interval old. Without live data (schedule only), every interval.
    const nextTickMs = () => {
      const f = state.status && state.status.feeds && state.status.feeds.tripupdates;
      if (!f || !f.last_attempt) return state.interval * 1000;
      const period = state.interval + 0.25;
      // The server has the new data a little after it asks: as long as Metra took last time, plus 2 s.
      const took = f.last_success >= f.last_attempt ? Math.min(f.last_success - f.last_attempt, 6) : 0;
      let wait = (f.last_attempt + took + 2 - serverNow()) % period;
      if (wait < 0) wait += period;
      if (wait < 5) wait += period;  // that one was just asked for: the next
      return wait * 1000;
    };
    let timers = [], tickTimer = null;
    const scheduleTick = () => {
      clearTimeout(tickTimer);
      tickTimer = setTimeout(() => { tick(); scheduleTick(); }, nextTickMs());
    };
    const start = () => {
      timers.forEach(clearInterval);
      scheduleTick();
      timers = [
        setInterval(renderBoard, 15000),  // keep "minutes until" current between polls
        setInterval(refreshStatus, 60000),
      ];
    };
    const stop = () => { timers.forEach(clearInterval); timers = []; clearTimeout(tickTimer); };
    start();
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") {
        refreshStatus();
        tick();
        start();
      } else {
        stop();
      }
    });
  }

  // The CTA side (cta.js) shares these; it takes over the board and map while it's on.
  Schedule.init({
    api, esc, chip, enter, leave, reduceMotion, serverNow,
    tz: () => state.tz,
    routes: () => ((state.status && state.status.routes) || []).slice().sort((a, b) => String(a.short_name).localeCompare(String(b.short_name))),
    station: () => state.station,
    homeStation: () => state.home && state.home.home_station,
    workStation: () => state.home && state.home.work_station,
  });
  HistoryPage.init({
    api, esc, chip, enter, leave, serverNow,
    tz: () => state.tz,
    // "My lines": your commute's lines: those serving both home and work (just home's with no work set).
    myRoutes: () => {
      const routes = (id) => ((id && state.stationById.get(id)) || {}).routes || [];
      const home = routes(state.home && state.home.home_station), work = routes(state.home && state.home.work_station);
      const both = home.filter((r) => work.includes(r));
      return both.length ? both : home;
    },
  });
  CTA.init({
    api, esc, chip, enter, toast, putJson, fmtTime, fmtDateTime, bigTime, untilText, serverNow, lineView, lineViewToggle, runningRow,
    boardCount: () => boardCount(), mapTrainsAll: () => view.mapTrains === "all", trainsWanted, updateClear: () => updateClear(), openCommute: () => openCommute(),
    hidePickers: () => $("hide-pickers-btn").click(),
    setupCardHtml: (hasHome) => setupCardHtml("cta", hasHome), mapView, applyView, showEmpty, renderMapHead,
    tab: () => state.tab,
    savedAt: () => state.savedAt,
    selectedTrip: () => state.selectedTrip,
    pickersShown: () => state.tab === "timetable" || !pickersHidden() || pickersOpen,
    setAlerts: (list) => { state.alerts = list; renderAlerts(); },
    pickTrain: (trip, route) => pickTrain(trip, route),
    // Back to Metra: its lines, stations, trains and board again.
    onMetra: () => {
      state.selectedTrip = null;
      $("map-data").textContent = DISCLAIMER;  // Metra's statement again (CTA's was showing)
      mapView.updateTrains({ trains: [] });
      if (state.stations.length) mapView.setStations(state.stations);
      if (state.linesGeo) mapView.setLines(state.linesGeo);
      $("cta-picker").hidden = true;
      state.departures = null;
      $("board-list").innerHTML = "";
      $("tt").innerHTML = "";
      applyView();
      renderMapHead();
      syncMapPlaces();
      if (state.station && state.stationById.has(state.station)) selectStation(state.station, { pan: false });
      else refreshDepartures();
      refreshTrains();
      refreshAlerts();
    },
  });
  // Wall display: a big clock, and the screen kept on while it's showing.
  if (KIOSK) {
    const clock = $("kiosk-clock");
    clock.hidden = false;
    const tickClock = () => { clock.textContent = fmtTime(serverNow()); };
    tickClock();
    setInterval(tickClock, 5000);
    const keepAwake = () => {
      if (document.visibilityState === "visible" && navigator.wakeLock) navigator.wakeLock.request("screen").catch(() => {});
    };
    keepAwake();
    document.addEventListener("visibilitychange", keepAwake);
  }
  applyView();
  boot().catch((e) => { console.error(e); showEmpty("Something went wrong loading the app. Reload to retry."); });
})();
