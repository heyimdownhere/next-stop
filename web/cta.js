/* CTA 'L' side of Next Stop: shown when the Metra | CTA switch is on CTA.
 *
 * It has its own stations, home/work (kept by the server in cta-settings.json) and choices
 * on this device (cta.*), but shares the page with app.js: the same tabs, board, map and
 * train sheet. app.js passes the helpers it shares to CTA.init(host), and checks
 * CTA.active() to stand aside while CTA is showing.
 */
(function () {
  "use strict";
  const KEY = { system: "next.system", station: "cta.station", dest: "cta.dest" };
  // CTA's data terms: shown with its data, as Metra's statement is with Metra's.
  const CTA_CREDIT = "Data provided by CTA. Not affiliated with or endorsed by CTA.";
  const st = {
    active: localStorage.getItem(KEY.system) === "cta",
    loaded: false,
    stations: [], byId: new Map(), lines: [], geo: null,
    station: localStorage.getItem(KEY.station), dest: localStorage.getItem(KEY.dest),
    profile: {}, board: null, timetable: null, trains: null, alerts: [],
    timers: [],
  };
  let host = null;
  const $ = (id) => document.getElementById(id);

  // ---------- small helpers ----------
  const esc = (s) => host.esc(s);
  const lineOf = (rid) => st.lines.find((l) => l.id === rid) || { id: rid, short_name: rid, color: "#565a5c", text_color: "#fff" };
  const chipFor = (rid) => { const l = lineOf(rid); return host.chip(l.short_name, l.color, l.text_color); };
  function untilHtml(x, now) {
    const m = Math.max(0, Math.round((x.time - now) / 60));
    return host.countdown(x.due ? 0 : m, "Due");
  }
  const badge = (x) => (x.delayed ? '<span class="badge cancel" title="CTA says this train is delayed">Delayed</span>'
    : x.live ? '<span class="badge live">Live</span>' : '<span class="badge sched">Scheduled</span>');
  // In timetables: CTA doesn't say how late a train is, only that it's tracked live or delayed.
  const liveText = (x) => (x.delayed ? '<span class="delay late" title="CTA says this train is delayed">Delayed</span>'
    : x.live ? '<span class="delay ontime" title="Live from CTA Train Tracker">Live</span>' : "");
  const dayWord = { weekday: "weekdays", saturday: "Saturdays", sunday: "Sundays" };
  function historyHtml(h) {
    if (!h) return "";
    const parts = [`<b>${h.on_time_pct}% on time</b>`, `every ${h.avg_gap_min} min (scheduled ${h.sched_gap_min})`];
    if (h.long_waits) parts.push(`longest wait ${h.longest_wait_min} min`);
    if (h.delays_7d) parts.push(`${h.delays_7d} delay${h.delays_7d === 1 ? "" : "s"} this week`);
    const title = `Last ${h.days} days, ${dayWord[h.day_type] || h.day_type} around this time. On time = no wait more than twice the scheduled gap.`;
    return `<div class="cta-hist" title="${esc(title)}">${parts.join(" · ")}</div>`;
  }
  const tripId = (run) => (run ? `cta:${run}` : null);
  // A scheduled train that isn't running yet (no run number): which group, a station it
  // calls at, when, and its sign. Its sheet comes from the schedule (/api/cta/planned).
  const plannedId = (key, station, time, sign) => (key && station && time
    ? `ctap:${new URLSearchParams({ key, station, t: String(Math.round(time)), ...(sign ? { sign } : {}) })}` : null);
  const plannedAttr = (id) => (id ? ` data-trip="${esc(id)}" tabindex="0" role="button"` : "");

  // CTA names stations like "Belmont (Red/Brown/Purple)". Show "Belmont" with
  // coloured dots for its lines instead; keep any words that aren't line names
  // ("Harlem (O'Hare Branch)", "Lake (Subway)") since the dots can't tell those apart.
  const LINE_WORDS = new Set(["red", "blue", "brown", "green", "orange", "purple", "pink", "yellow"]);
  function cleanName(name) {
    const m = /^(.*?)\s*\(([^)]*)\)\s*$/.exec(name || "");
    if (!m) return name || "";
    const rest = m[2].split(/\/| - /).map((x) => x.trim()).filter((x) => x && !LINE_WORDS.has(x.toLowerCase()));
    return rest.length ? `${m[1]} (${rest.join(", ")})` : m[1];
  }
  const nameOf = (id, fallback) => { const s = st.byId.get(id); return s ? s.display : cleanName(fallback || id); };
  function dotsHtml(routes) {
    if (!routes || !routes.length) return "";
    const names = routes.map((r) => lineOf(r).short_name);
    return `<span class="cta-dots" role="img" aria-label="${esc(names.join(", "))} Line${names.length > 1 ? "s" : ""}" title="${esc(names.join(", "))}">${routes.map((r) => `<i style="background:${esc(lineOf(r).color)}"></i>`).join("")}</span>`;
  }
  const stationHtml = (s) => `${esc(s.display)}${dotsHtml(s.routes)}`;

  // ---------- data ----------
  async function load() {
    if (st.loaded) return true;
    try {
      const [stations, lines, profile] = await Promise.all([
        host.api("/api/cta/stations"), host.api("/api/cta/lines"), host.api("/api/cta/settings")]);
      st.stations = stations.map((x) => ({ ...x, display: cleanName(x.name) }));
      st.byId = new Map(st.stations.map((s) => [s.id, s]));
      st.lines = lines.lines;
      st.geo = lines.geojson;
      st.profile = profile;
      st.loaded = true;
    } catch (e) {
      console.warn(e);
      host.showEmpty("CTA isn't available yet: the server is still downloading CTA's schedule, or CTA is turned off.");
      return false;
    }
    if (st.station && !st.byId.has(st.station)) st.station = null;
    if (st.dest && !st.byId.has(st.dest)) st.dest = null;
    const leg = st.profile.leg;
    if (leg && st.byId.has(leg.from) && !sessionStorage.getItem("cta.opened")) {
      // Opens on the commute leg for right now, like the Metra side.
      st.station = leg.from;
      st.dest = leg.to || null;
    }
    sessionStorage.setItem("cta.opened", "1");
    return true;
  }

  async function refreshBoard() {
    if (!st.active || !st.station) { st.board = null; return; }
    const id = st.station, to = st.dest;
    // "Trains on the board" in Settings: per line and direction here, up to 10.
    const limit = Math.max(1, Math.min(10, host.boardCount()));
    const q = `station=${encodeURIComponent(id)}${to ? `&to=${encodeURIComponent(to)}` : ""}&limit=${limit}`;
    try {
      const d = await host.api(`/api/cta/arrivals?${q}`);
      if (id === st.station && to === st.dest) st.board = d;
    } catch (e) { console.warn(e); }
  }
  async function refreshTimetable() {
    if (st.active && st.ttLine) return refreshLine();
    if (!st.active || !st.station) { st.timetable = null; return; }
    // Every train from the station: "Going to" is for Next trains.
    const id = st.station;
    try {
      const d = await host.api(`/api/cta/timetable?station=${encodeURIComponent(id)}`);
      if (id === st.station) st.timetable = d;
    } catch (e) { console.warn(e); }
  }
  // force: even with the map scrolled off screen (see trainsWanted in app.js).
  async function refreshTrains(force = false) {
    if (!st.active || host.tab() === "timetable") return;
    if (!host.mapView.created) return;  // the map isn't made yet; it asks once it is
    if (!host.trainsWanted(force)) return;
    let d;
    try { d = await host.api("/api/cta/trains"); } catch (e) { console.warn(e); return; }
    st.trains = d;
    const focus = host.mapView.lineFocus;
    // "Trains on the map" in Settings, as on Metra: with a Going to station, only the
    // trains on the board, unless a line that doesn't run between the two is picked.
    const tripLines = st.board && st.dest ? new Set(st.board.groups.map((g) => g.route_id)) : null;
    const offTrip = !!(focus && tripLines && !host.mapTrainsAll() && !tripLines.has(focus));
    const runs = st.board && st.dest && !host.mapTrainsAll() && !offTrip
      ? new Set(st.board.groups.flatMap((g) => g.trains.map((x) => String(x.run)))) : null;
    const list = d.trains.filter((t) => !runs || runs.has(String(t.run))).map((t) => ({
      ...t, system: "cta", id: tripId(t.run), trip_id: tripId(t.run), train: t.run,
      live: true, delay: t.delayed ? 360 : 0, next_stop: nameOf(t.next_station_id, t.next_station),
    }));
    host.mapView.updateTrains({ trains: list });
    const n = focus ? list.filter((t) => t.route_id === focus).length : list.length;
    const note = $("map-note");
    note.textContent = d.source === "live"
      ? `${n} ${focus ? `${lineOf(focus).short_name} ` : ""}train${n === 1 ? "" : "s"}`
        + (offTrip ? " · not on your trip, so all shown" : "")
        + ` · live positions${d.as_of ? ` · ${host.fmtDateTime(d.as_of)}` : ""}`
      : "No live CTA trains (add CTA_TRAIN_TRACKER_KEY on the server)";
    note.hidden = false;
    $("map-data").textContent = CTA_CREDIT;
    setAttribution(true);
    $("map-data").hidden = false;
  }
  async function refreshAlerts() {
    try { st.alerts = await host.api("/api/cta/alerts"); } catch (e) { console.warn(e); return; }
    host.setAlerts(alertsForBell());
  }
  // In the shape the bell and banner already use for Metra.
  function alertsForBell() {
    return st.alerts.map((a) => ({
      id: `cta-${a.id}`, header: a.headline, description: a.description, url: a.url,
      schedule_change: a.major || /reroute|no service|suspend|single-track|bus shuttle/i.test(`${a.impact} ${a.headline}`),
      routes: a.routes.map(lineOf),
    }));
  }

  // ---------- rendering ----------
  function renderTitle() {
    const from = st.byId.get(st.station), to = st.byId.get(st.dest);
    $("board-title").innerHTML = from
      ? `${stationHtml(from)}${to ? ` <span class="arrow">→</span> ${stationHtml(to)}` : ""}`
      : "Choose a station";
    $("board-swap").hidden = !(from && to);
    $("clear-btn").hidden = !(st.station || st.dest);
    const p = st.profile;
    const tag = from && to && st.station === p.home_station && st.dest === p.work_station ? "TO WORK"
      : from && to && st.station === p.work_station && st.dest === p.home_station ? "TO HOME"
      : st.station && st.station === p.home_station && !st.dest ? "HOME" : "";
    $("board-tag").hidden = !tag;
    $("board-tag").textContent = tag;
    $("go-home-text").textContent = p.home_station ? "Home" : "Set home";
    $("go-work-text").textContent = p.work_station ? "Work" : "Set work";
    $("go-home-btn").classList.toggle("is-on", tag === "TO HOME" || tag === "HOME");
    $("go-work-btn").classList.toggle("is-on", tag === "TO WORK");
    $("cta-home-btn-text").textContent = p.home_station ? "Home" : "Set as home";
    $("cta-work-btn-text").textContent = p.work_station ? "Work" : "Set as work";
  }

  // Under the board: CTA's credit, and whether these are live times.
  function showCredit(d) {
    $("data-line").hidden = false;
    $("data-line").textContent = d.source === "live" ? d.credit
      : `${d.error ? "Live CTA data unavailable, showing the schedule. " : "CTA schedule (no live data). "}${d.credit}`;
  }
  // The status pill at the top: CTA's live data, not Metra's.
  function updatePill() {
    // Whichever the open tab last loaded: the board, the timetable, or the map's trains.
    const shown = host.tab() === "timetable" ? st.timetable : st.board;
    const src = (shown && shown.source) || (st.trains && st.trains.source);
    const error = shown && shown.error;
    if (host.savedAt()) host.setPill("Offline", "No connection to the server; showing saved trains.", "warn");
    else if (src === "live") host.setPill("Live", "Live from CTA Train Tracker", "live");
    else if (!src) host.setPill("CTA", "");
    else if (error) host.setPill("Schedule only", `CTA live data unavailable: ${error}`, "warn");
    else host.setPill("Schedule only", "No CTA key on the server; showing the schedule.");
  }

  function renderBoard() {
    if (!st.active) return;
    updatePill();
    renderTitle();
    const d = st.board, list = $("board-list");
    const now = host.serverNow();
    const upd = $("board-updated");
    if (!st.station) {
      list.innerHTML = "";
      host.showEmpty(st.profile.home_station || st.profile.work_station
        ? "Search for a station above, tap one on the map, or tap Home / Work."
        : "Search for a station above, or tap one on the map.");
      upd.textContent = "";
      return;
    }
    if (!d) { list.innerHTML = ""; host.showEmpty("Loading…"); return; }
    host.showEmpty(d.groups.length ? "" : st.dest ? "No direct trains to that station soon." : "No trains in the next few hours.");
    upd.textContent = d.source === "live" ? `CTA · ${host.fmtTime(d.as_of)}` : "CTA schedule";
    const draw = st.dest ? tripRows : lineCards;
    list.innerHTML = host.setupCardHtml(!!st.profile.home_station) + draw(d, now, host.selectedTrip());
    showCredit(d);
  }
  function lineCards(d, now, sel) {
    const directions = Object.fromEntries(host.DIRECTIONS);
    return d.groups.map((g) => {
      const x = g.trains[0], trip = tripId(x.run);
      const number = x.run ? ` <span class="muted">#${esc(x.run)}</span>` : "";
      return host.lineCard({
        // Downtown, where a direction means nothing, the platform instead.
        cls: " cta-lc", line: g, dir: directions[g.direction] || g.platform || "",
        selected: !!trip && sel === trip, attrs: host.tripData(trip, g.route_id) + host.MAP_TITLE, time: x.time,
        dest: g.destinations.length > 1 ? x.destination : g.label,
        status: badge(x) + number + (x.arrives ? ` · arrives ${esc(host.fmtTime(x.arrives))}` : ""),
        until: untilHtml(x, now),
        later: g.trains.slice(1).map((t) => host.linePill(`${t.delayed ? " late" : ""}${t.run && sel === tripId(t.run) ? " selected" : ""}`,
          host.tripData(tripId(t.run), g.route_id), t.time, t.destination || g.label)).join(""),
        extra: historyHtml(g.history),
      });
    }).join("");
  }
  // With a Going to station: one row per trip, soonest first.
  function tripRows(d, now, sel) {
    const to = nameOf(st.dest);
    const rows = d.groups.flatMap((g) => g.trains.map((t) => ({ ...t, g })))
      .sort((a, b) => a.time - b.time).slice(0, host.boardCount());
    return rows.map(({ g, ...r }) => {
      const trip = tripId(r.run);
      const beyond = r.destination && r.destination !== to ? `<span class="beyond" title="Continues to ${esc(r.destination)}">→ ${esc(r.destination)}</span>` : "";
      return host.boardRow({
        cls: " cta-dep", color: g.color, trip, route: g.route_id, selected: !!trip && sel === trip, time: r.time,
        label: `${host.fmtTime(r.time)} to ${r.destination || g.label}`,
        main: `<div class="dest arr-head">${r.arrives ? `Arrives <b>${esc(host.fmtTime(r.arrives))}</b> <span class="trip">· ${Math.round((r.arrives - r.time) / 60)} min</span>` : esc(r.destination || g.label)}</div>
          <div class="meta">${host.routeChip(g)} ${badge(r)}${r.run ? ` <span class="muted">#${esc(r.run)}</span>` : ""}${beyond}</div>`,
        mins: untilHtml(r, now),
      });
    }).join("");
  }

  // Timetable tab: every train still to come today, laid out like Metra's. The next few
  // trains of each line have live times.
  st.ttDir = null;
  // The line chips above the timetable, like Metra's: "Station" (that station's trains)
  // or a line (its own page: trains on the way now, then still to start today).
  st.ttLine = null;
  st.lineDir = null;
  st.lineData = null;
  const renderTtHead = () => host.renderTtChips(st.lines, st.ttLine);
  function setTtLine(rid) {
    if ((rid || null) === st.ttLine) return;
    st.ttLine = rid || null;
    st.lineData = null;
    renderTtHead();
    render();
    if (st.ttLine) refreshLine().then(render);
  }
  // In a line's page the station boxes and board title go away, as on Metra.
  function syncLineMode() {
    document.body.classList.toggle("cta-line-mode", !!(st.active && st.ttLine && host.tab() === "timetable"));
  }
  async function refreshLine() {
    const rid = st.ttLine;
    if (!rid) return;
    const dir = st.lineDir ? `&direction=${encodeURIComponent(st.lineDir)}` : "";
    try {
      const d = await host.api(`/api/cta/line?route=${encodeURIComponent(rid)}${dir}`);
      if (rid === st.ttLine) { st.lineData = d; st.lineDir = d.direction; }
    } catch (e) { console.warn(e); }
  }
  const ctaUpdated = (d) => ["CTA", d.as_of, "When CTA last updated this data"];
  const originName = (t) => (t.origin === "Loop" ? "Loop" : nameOf(t.origin_id, t.origin));
  function renderLine() {
    const d = st.lineData, now = host.serverNow(), l = lineOf(st.ttLine);
    renderTtHead();
    $("board-updated").textContent = d && d.source === "live" ? `CTA ${host.fmtDateTime(d.as_of)}` : "CTA schedule";
    if (!d) { $("tt").innerHTML = ""; host.showEmpty("Loading…"); return; }
    host.showEmpty("");
    const label = (d.directions.find((x) => x.id === d.direction) || {}).label || "";
    const sel = host.selectedTrip();
    host.linePage({
      trains: d.trains.map((t) => ({ ...t, origin: originName(t), next_stop: t.next_stop && nameOf(t.next_id, t.next_stop) })), now,
      hero: { color: l.color, name: `${chipFor(l.id)}<b>${esc(d.route_name || l.name || "")}</b>`, updated: ctaUpdated(d) },
      toggle: host.dirToggle("cta-ldir", d.directions.map((x) => [x.id, x.label]), d.direction),
      none: `No more ${l.short_name} Line trains ${label.toLowerCase()} today.`,
      running: (t) => ({
        status: liveText(t) || '<span class="tt-sched">Scheduled</span>', cls: t.delayed ? "late" : "ontime",
        attrs: ` data-route="${esc(st.ttLine)}"`, selected: sel === t.trip_id,
      }),
      later: (t) => {
        const m = Math.round((t.origin_time - now) / 60);
        return host.timetableRow({
          attrs: plannedAttr(plannedId(t.key, t.origin_id, t.origin_time, t.destination)), time: t.origin_time,
          main: `${esc(t.destination || "")} <span class="muted small">from ${esc(t.origin)}</span>`,
          sub: t.dest_time ? `arrives <b>${esc(host.fmtTime(t.dest_time))}</b>` : "", until: m > 0 ? host.untilText(m) : "",
        });
      },
    });
    if (d.trains.length) showCredit(d);
  }
  function renderTimetable() {
    if (!st.active) return;
    updatePill();
    renderTitle();
    syncLineMode();
    if (st.ttLine) return renderLine();
    const tt = $("tt"), d = st.timetable;
    const now = host.serverNow();
    $("board-updated").textContent = d && d.source === "live" ? `CTA · ${host.fmtTime(d.as_of)}` : "CTA schedule";
    if (!st.station) { tt.innerHTML = ""; host.showEmpty("Pick a CTA station to see today's trains."); return; }
    if (!d) { tt.innerHTML = ""; host.showEmpty("Loading…"); return; }
    host.showEmpty("");
    renderTtHead();
    const from = nameOf(st.station);
    // Downtown (in the Loop) "toward downtown" means nothing: one list.
    const split = !d.downtown && d.departures.some((r) => r.direction);
    const dir = split ? (st.ttDir || (st.ttDir = host.defaultDirection(st.profile.switch_time))) : null;
    const rows = d.departures.filter((r) => !split || r.direction === dir);
    const lines = ((st.byId.get(st.station) || {}).routes || []).map(lineOf);
    const many = new Set(rows.map((r) => r.route_id)).size > 1;
    const left = rows.length;
    const html = [host.heroHtml({
      color: lines.length ? lines[0].color : "var(--accent)", chips: lines.length <= 2 ? lines.map((l) => chipFor(l.id)).join("") : "",
      counts: left ? `${left} train${left === 1 ? "" : "s"} left today · last ${host.fmtTime(rows[left - 1].time)}` : "No more trains today",
      updated: ctaUpdated(d),
    })];
    if (split) html.push(host.dirToggle("cta-dir", host.DIRECTIONS, dir));
    if (!left) {
      const where = split ? ` ${dir === "inbound" ? "toward" : "away from"} downtown` : "";
      html.push(`<p class="muted tt-none">No more trains${where} from ${esc(from)} today.</p>`);
    } else {
      const sel = host.selectedTrip();
      html.push(`<ol class="lt-list tt-list">${rows.map((r, i) => {
        const mins = Math.round((r.time - now) / 60);
        const arr = r.final_arrival ? `arrives <b>${esc(host.fmtTime(r.final_arrival))}</b>` : "";
        return host.timetableRow({
          cls: `${i === 0 ? " next" : ""}${r.run && sel === tripId(r.run) ? " selected" : ""}`,
          attrs: r.run ? `${host.tripData(tripId(r.run), r.route_id)} tabindex="0" role="button"` : plannedAttr(plannedId(r.key, st.station, r.time, r.destination)),
          time: r.time, main: `${many ? `${host.routeChip(r)} ` : ""}${esc(r.destination || r.route_name)}${host.trainNumber(r.run)}`,
          sub: [arr, liveText(r)].filter(Boolean).join(" · "), until: r.due || mins <= 0 ? "Now" : host.untilText(mins),
        });
      }).join("")}</ol>`);
    }
    tt.innerHTML = html.join("");
    showCredit(d);
  }
  $("tt").addEventListener("click", (e) => {
    if (!st.active) return;
    const b = e.target.closest("[data-cta-dir]");
    if (b) { st.ttDir = b.dataset.ctaDir; renderTimetable(); return; }
    const l = e.target.closest("[data-cta-ldir]");
    if (l && l.dataset.ctaLdir !== st.lineDir) {
      st.lineDir = l.dataset.ctaLdir;
      st.lineData = null;
      renderTimetable();
      refreshLine().then(renderTimetable);
    }
  });

  function render() {
    if (!st.active) return;
    syncLineMode();
    renderPicker();
    if (host.tab() === "timetable") renderTimetable(); else renderBoard();
  }

  // ---------- station picker (From / Going to) ----------
  const norm = (x) => String(x).toLowerCase().replace(/[^a-z0-9]/g, "");
  function matches(q) {
    const raw = q.trim().toLowerCase(), nq = norm(q);
    const lineIds = new Set(st.lines.filter((l) => nq && (norm(l.id) === nq || norm(l.short_name).startsWith(nq) || norm(l.name).startsWith(nq))).map((l) => l.id));
    // Best match first: the start of the name, then anywhere in it, then a line. -1: no match.
    const score = (s) => {
      const name = s.display.toLowerCase();
      if (!nq) return 1;
      if (name.startsWith(raw)) return 0;
      if (name.includes(raw) || norm(s.name).includes(nq)) return 1;
      return s.routes.some((r) => lineIds.has(r)) ? 2 : -1;
    };
    return st.stations.map((s) => [score(s), s]).filter(([n]) => n >= 0)
      .sort((a, b) => a[0] - b[0] || a[1].name.localeCompare(b[1].name)).map(([, s]) => s);
  }
  function pickerFor(inputId, listId, getValue, onSelect, allowClear) {
    const input = $(inputId), list = $(listId);
    let items = [];
    const current = () => (st.byId.get(getValue()) || {}).display || "";
    const dots = $(`${inputId}-dots`);
    const syncDots = () => { if (dots) dots.innerHTML = dotsHtml((st.byId.get(getValue()) || {}).routes); };
    function render() {
      items = matches(input.value).slice(0, 80);
      list.innerHTML = (allowClear && getValue() ? '<li role="option" data-id="" class="clear-opt">Any destination</li>' : "")
        + (items.length ? items.map((s) => `<li role="option" data-id="${esc(s.id)}"><span>${stationHtml(s)}</span></li>`).join("")
          : '<li class="empty">No matching stations</li>');
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
    }
    function choose(id) { list.hidden = true; input.blur(); onSelect(id); input.value = current(); syncDots(); }
    input.addEventListener("focus", () => { input.select(); render(); if (dots) dots.hidden = true; });
    input.addEventListener("input", render);
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); if (allowClear && !input.value.trim()) choose(""); else if (items[0]) choose(items[0].id); }
      else if (e.key === "Escape") { list.hidden = true; input.value = current(); input.blur(); }
    });
    input.addEventListener("search", () => { if (allowClear && !input.value) choose(""); });
    list.addEventListener("mousedown", (e) => { const li = e.target.closest("li[data-id]"); if (li) { e.preventDefault(); choose(li.dataset.id); } });
    input.addEventListener("blur", () => setTimeout(() => {
      list.hidden = true; input.setAttribute("aria-expanded", "false"); input.value = current();
      if (dots) { dots.hidden = false; syncDots(); }
    }, 120));
    return { sync: () => { if (document.activeElement !== input) input.value = current(); syncDots(); } };
  }
  let fromPick, toPick;
  function renderPicker() {
    $("cta-picker").hidden = !!st.station && !host.pickersShown();
    fromPick.sync();
    toPick.sync();
  }

  // ---------- actions ----------
  function save() {
    if (st.station) localStorage.setItem(KEY.station, st.station); else localStorage.removeItem(KEY.station);
    if (st.dest) localStorage.setItem(KEY.dest, st.dest); else localStorage.removeItem(KEY.dest);
  }
  async function refreshAll() {
    if (host.tab() === "timetable") await refreshTimetable(); else await refreshBoard();
    render();
    refreshTrains();
    syncPlaces();
  }
  // Show another station (and Going to).
  function show(station, dest) {
    if (station !== st.station) st.timetable = null;
    st.station = station;
    st.dest = dest;
    st.board = null;
    save();
    render();
    refreshAll();
  }
  function selectStation(id, opts = {}) {
    const s = st.byId.get(id);
    if (!s) return;
    show(id, st.dest === id ? null : st.dest);
    if (opts.pan !== false) host.mapView.flyTo(s.lat, s.lon);
  }
  const selectDest = (id) => show(st.station, st.byId.has(id) && id !== st.station ? id : null);
  function clear() {
    st.station = null; st.dest = null; save();
    st.board = null; st.timetable = null;
    host.mapView.clearSelection(false);
    render();
    syncPlaces();
    host.mapView.fitLines();
  }
  function swap() {
    if (st.station && st.dest) show(st.dest, st.station);
  }
  async function saveProfile(values, what) {
    try {
      st.profile = await host.saveSettings("/api/cta/settings", values);
      host.toast(`CTA ${what} saved`);
    } catch (e) { alert(`Couldn't save the CTA ${what}: ${e.message}`); }
    render(); syncPlaces();
  }
  // The commute editor (Settings, or "Set up" on the board) saving CTA's commute: then open
  // the board on the leg for right now, as the Metra side does.
  async function saveCommute(values) {
    await saveProfile(values, "commute");
    const leg = st.profile.leg;
    if (leg && st.byId.has(leg.from)) show(leg.from, leg.to || null);
    else show(st.station, st.dest);
  }
  // Stations for the commute editor's search: name, line chips.
  function suggest(q) {
    return matches(q).slice(0, 120).map((s) => ({ id: s.id, name: s.display, routes: s.routes, chips: s.routes.map(chipFor).join("") }));
  }
  const stationName = (id) => (st.byId.get(id) || {}).display || "";

  // Home / Work on the board: the commute that way, or set it from the current station.
  function goTrip(kind) {
    const p = st.profile;
    const target = kind === "home" ? p.home_station : p.work_station;
    const other = kind === "home" ? p.work_station : p.home_station;
    if (!target) {
      if (!st.station) { $("cta-from").focus(); return; }
      if (st.station === other) { alert(`That's your CTA ${kind === "home" ? "work" : "home"} station.`); return; }
      saveProfile({ [`${kind}_station`]: st.station }, `${kind} station`);
      return;
    }
    if (other) show(other, target); else show(target, null);
  }
  function syncPlaces() {
    if (!st.active) return;
    const pick = (id) => { const s = id && st.byId.get(id); return s ? { id: s.id, name: s.display, lat: s.lat, lon: s.lon } : null; };
    host.mapView.setPlaces({ home: pick(st.profile.home_station), work: pick(st.profile.work_station), current: pick(st.station) });
  }

  // ---------- train sheet (tap a train): CTA's follow data in the sheet's shape ----------
  function toTrip(d) {
    const now = host.serverNow();
    const stop = (s) => ({ station_id: s.station_id, name: nameOf(s.station_id, s.name), time: s.time, scheduled: null });
    const line = { route_short: d.route_short, color: d.color, text_color: d.text_color, destination: d.destination, cta: true };
    if (d.planned) {
      return {
        ...line, trip_id: null, train: null, stops: d.stops.map((s) => ({ ...stop(s), passed: s.time < now })), next_index: null,
        running: false, live: false, delay: null, status_html: '<span class="muted">Scheduled</span>',
      };
    }
    const passed = (d.passed || []).map((s) => ({ ...stop(s), passed: true }));
    const delays = d.delays_today || [];
    return {
      ...line, trip_id: tripId(d.run), train: d.run, stops: passed.concat(d.stops.map(stop)), next_index: passed.length,
      running: true, live: true, delay: d.delayed ? 360 : null,
      status_html: d.delayed ? '<span class="badge cancel">Delayed</span>'
        : delays.length ? `<span class="muted">Delayed ${delays.length}× today</span>` : "On the move",
      source_note: (d.passed || []).some((s) => s.source === "estimated") ? "From CTA Train Tracker · earlier stops estimated" : "From CTA Train Tracker",
    };
  }
  const tripPath = (id) => (id.startsWith("ctap:") ? `/api/cta/planned?${id.slice(5)}`
    : `/api/cta/follow?run=${encodeURIComponent(id.slice(4))}`);
  const isTrip = (id) => id.startsWith("cta:") || id.startsWith("ctap:");

  function popup(t) {
    const rows = [["Run", `#${esc(t.run)}`], ["To", esc(t.destination || "—")], ["Next", t.next_station_id && st.byId.has(t.next_station_id) ? stationHtml(st.byId.get(t.next_station_id)) : esc(t.next_station || "—")],
      ["Status", t.delayed ? '<span class="badge cancel">Delayed</span>' : t.due ? "Arriving" : "Live"]];
    const row = st.board && st.board.groups.flatMap((g) => g.trains).find((x) => x.run === t.run);
    const foot = row ? `<div class="popup-board"><span>At ${esc(nameOf(st.board.station.id))} <b>${esc(host.fmtTime(row.time))}</b></span></div>` : "";
    return host.popupHtml(`${chipFor(t.route_id)} ${esc(lineOf(t.route_id).name || "")}`, rows, `${foot}<p class="muted small">Tap the train for every stop</p>`);
  }

  // The map's corner credit names whose data is on it.
  function setAttribution(cta) {
    for (const el of document.querySelectorAll(".maplibregl-ctrl-attrib-inner")) {
      el.innerHTML = cta ? el.innerHTML.replace("Data: Metra", "Data: CTA") : el.innerHTML.replace("Data: CTA", "Data: Metra");
    }
  }

  // ---------- switching ----------
  const onScreen = () => document.visibilityState === "visible";
  function startTimers() {
    stopTimers();
    st.timers = [
      setInterval(() => { if (onScreen()) refreshAll(); }, 30000),
      setInterval(() => { if (onScreen()) refreshAlerts(); }, 120000),
      setInterval(() => { if (onScreen() && host.tab() !== "timetable") renderBoard(); }, 15000),
    ];
  }
  function stopTimers() { st.timers.forEach(clearInterval); st.timers = []; }

  function markSystem() {
    document.body.classList.toggle("sys-cta", st.active);
    document.querySelectorAll(".sys-switch [data-sys]").forEach((b) => b.setAttribute("aria-selected", String((b.dataset.sys === "cta") === st.active)));
  }
  async function setActive(on) {
    st.active = on;
    localStorage.setItem(KEY.system, on ? "cta" : "metra");
    markSystem();
    host.mapView.closePopups();
    host.mapView.clearSelection(false);
    if (host.mapView.lineFocus) host.mapView.setLineFocus(null, { fit: false });
    if (!on) { document.body.classList.remove("cta-line-mode"); stopTimers(); setAttribution(false); host.onMetra(); return; }
    $("board-list").innerHTML = ""; $("tt").innerHTML = "";
    $("board-notice").hidden = true;
    host.applyView();
    // Credit CTA (not Metra) right away, before the first CTA data arrives.
    $("map-data").textContent = CTA_CREDIT;
    if (!$("data-line").hidden) $("data-line").textContent = CTA_CREDIT;
    if (!(await load())) return;
    host.mapView.updateTrains({ trains: [] });
    host.mapView.setStations(st.stations.map((x) => ({ ...x, name: x.display })));
    await host.mapView.setLines(st.geo);
    host.renderMapHead();
    render();
    refreshAlerts();
    startTimers();
    await refreshAll();
  }

  function init(h) {
    host = h;
    fromPick = pickerFor("cta-from", "cta-from-list", () => st.station, selectStation, false);
    toPick = pickerFor("cta-to", "cta-to-list", () => st.dest, selectDest, true);
    $("cta-swap").addEventListener("click", swap);
    $("cta-hide-btn").addEventListener("click", host.hidePickers);
    for (const kind of ["home", "work"]) {
      $(`cta-${kind}-btn`).addEventListener("click", () => {
        const id = st.profile[`${kind}_station`];
        if (id) selectStation(id);
        else if (st.station) saveProfile({ [`${kind}_station`]: st.station }, `${kind} station`);
      });
    }
    document.querySelectorAll(".sys-switch [data-sys]").forEach((b) => b.addEventListener("click", () => {
      const on = b.dataset.sys === "cta";
      if (on !== st.active) setActive(on);
    }));
    // A tap on a CTA train: pick it out on the map (app.js also opens its stops).
    $("board-list").addEventListener("click", (e) => {
      if (!st.active) return;
      const b = e.target.closest("[data-trip]");
      if (b && b.closest(".cta-lc, .cta-dep")) host.pickTrain(b.dataset.trip, b.dataset.route);
    });
    document.addEventListener("visibilitychange", () => { if (st.active && onScreen()) { refreshAll(); refreshAlerts(); } });
    markSystem();
  }

  window.CTA = {
    init, render, refreshTrains,
    active: () => st.active,
    profile: () => st.profile,
    updatePill,
    start: () => (st.active ? setActive(true) : null),
    routes: () => st.lines.map((l) => ({ id: l.id, short_name: l.short_name, long_name: l.name, color: l.color, text_color: l.text_color })),
    stations: () => st.stations,
    myLines: () => new Set([st.station, st.dest, st.profile.home_station, st.profile.work_station]
      .map((id) => st.byId.get(id)).filter(Boolean).flatMap((s) => s.routes)),
    selectStation, clear, swap, goTrip, popup, toTrip, tripPath, isTrip,
    renderTtHead, setTtLine, suggest, stationName, saveCommute,
    // Keep the last board and timetable (both are cleared when the station changes),
    // so the new tab draws at once instead of flashing empty while it refreshes.
    tabChanged: () => { render(); refreshAll(); },
  };
})();
