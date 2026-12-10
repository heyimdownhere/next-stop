/* On-time history page (#history): Metra trains day by day, from the server's
   daily summaries. Two views:
   - all trains (or your lines): the share on time each day, the period's
     totals, and the worst days;
   - one train (opened from its sheet): how late it reached its last stop each
     day, with cancelled days marked.
   One series per chart, a bar per day, a tooltip on hover or focus, and the
   same numbers as a table underneath. */
(() => {
  const $ = (id) => document.getElementById(id);
  let host = null;
  const st = { days: 90, lines: "mine", train: null, req: 0, data: null };
  const ON_TIME_MIN = 6;  // Metra: under 6 minutes late is on time

  function init(h) {
    host = h;
    $("hist-back").addEventListener("click", close);
    $("hist-range").addEventListener("change", (e) => { st.days = Number(e.target.value); load(); });
    $("hist-lines").addEventListener("change", (e) => { st.lines = e.target.value; load(); });
    $("hist-body").addEventListener("click", (e) => {
      const b = e.target.closest("[data-hist-all]");
      if (b) { st.train = null; load(); }
    });
    window.addEventListener("hashchange", () => { if (location.hash !== "#history" && !$("history-page").hidden) hide(); });
    let resize = null;
    window.addEventListener("resize", () => { clearTimeout(resize); resize = setTimeout(() => { if (!$("history-page").hidden) render(); }, 150); });
  }

  // train: {route, train} for one train; nothing for all trains.
  function open(train) {
    st.train = train && train.route && train.train ? train : null;
    const page = $("history-page");
    if (page.hidden) {
      document.body.classList.add("history-open");
      window.scrollTo(0, 0);
      host.enter(page);
      // From a train's sheet (#train): take its place, so Back returns to the board.
      if (location.hash === "#train") history.replaceState({ history: 1 }, "", "#history");
      else if (location.hash !== "#history") history.pushState({ history: 1 }, "", "#history");
    }
    load();
  }
  function close() {
    if (location.hash === "#history") history.back(); else hide();
  }
  function hide() {
    host.leave($("history-page"), () => document.body.classList.remove("history-open"));
  }

  async function load() {
    const req = ++st.req;
    document.querySelectorAll("#hist-range input").forEach((r) => { r.checked = Number(r.value) === st.days; });
    document.querySelectorAll("#hist-lines input").forEach((r) => { r.checked = r.value === st.lines; });
    const mine = host.myRoutes();
    $("hist-lines").hidden = !!st.train || !mine.length;
    $("hist-body").setAttribute("aria-busy", "true");
    let url;
    if (st.train) {
      url = `/api/history/train?route=${encodeURIComponent(st.train.route)}&train=${encodeURIComponent(st.train.train)}&days=${st.days}`;
    } else {
      const routes = st.lines === "mine" && mine.length ? `&routes=${encodeURIComponent(mine.join(","))}` : "";
      url = `/api/history/days?days=${st.days}${routes}`;
    }
    let data;
    try { data = await host.api(url); } catch (e) {
      if (req !== st.req) return;
      st.data = null;
      $("hist-body").removeAttribute("aria-busy");
      $("hist-body").innerHTML = `<p class="hist-empty">${/HTTP 404/.test(e.message)
        ? "History needs Metra's live data: set METRA_API_TOKEN on the server (and leave HISTORY_DAYS above 0)."
        : "Couldn't load the history. Check your connection and try again."}</p>`;
      return;
    }
    if (req !== st.req) return;
    st.data = data;
    $("hist-body").removeAttribute("aria-busy");
    render();
  }

  // ---------- formatting ----------
  const dayFmt = (iso, opts) => new Date(`${iso}T12:00:00`).toLocaleDateString([], opts);
  const shortDay = (iso) => dayFmt(iso, { month: "short", day: "numeric" });
  const longDay = (iso) => dayFmt(iso, { weekday: "short", month: "short", day: "numeric" });
  const pct = (v) => (v == null ? "–" : `${Math.round(v)}%`);
  const mins = (s) => Math.round(Math.max(0, s || 0) / 60);
  const tile = (label, value, note) => `<div class="hist-tile"><span class="hist-tile-k">${host.esc(label)}</span><b>${value}</b>${note ? `<span class="hist-tile-n">${host.esc(note)}</span>` : ""}</div>`;

  function render() {
    const d = st.data;
    if (!d) return;
    if (st.train) renderTrain(d); else renderDays(d);
  }

  // ---------- all trains: share on time, day by day ----------
  function renderDays(d) {
    const days = d.by_day || [];
    const t = d.total || {};
    $("hist-title").textContent = "On-time history";
    const who = d.routes && d.routes.length ? d.routes.map((r) => r.route_short).join(", ") : "All Metra lines";
    if (!days.length) {
      $("hist-body").innerHTML = `<p class="hist-sub">${host.esc(who)}</p><p class="hist-empty">Nothing recorded yet. The first day shows up after a few hours of live data.</p>`;
      return;
    }
    const today = days[days.length - 1];
    const points = days.map((x) => ({
      key: x.service_date, value: x.on_time_pct, label: shortDay(x.service_date),
      tip: `<b>${host.esc(longDay(x.service_date))}${x === today && isToday(x.service_date) ? " (so far)" : ""}</b><br>${pct(x.on_time_pct)} on time<br>`
        + `${x.trains} trains: ${x.late} late, ${x.cancelled} cancelled`,
    }));
    const worst = (d.worst || []).map((x) => `<li><span>${host.esc(longDay(x.service_date))}</span><b>${pct(x.on_time_pct)}</b><span class="muted">${x.late} late${x.cancelled ? ` · ${x.cancelled} cancelled` : ""} of ${x.trains}</span></li>`).join("");
    $("hist-body").innerHTML = `
      <p class="hist-sub">${host.esc(who)} · last ${days.length} day${days.length === 1 ? "" : "s"} with data</p>
      <div class="hist-tiles">${tile("On time", pct(t.on_time_pct), `${t.on_time} of ${t.trains - t.cancelled} trains`)}${tile("Late", String(t.late || 0), "6+ min at the end of the line")}${tile("Cancelled", String(t.cancelled || 0))}</div>
      <section class="hist-card" aria-labelledby="hist-c1">
        <h3 id="hist-c1">Trains on time, each day</h3>
        <div class="hist-chart" id="hist-chart"></div>
        <p class="hint">A train is on time if it reached the last stop Metra reported less than 6 minutes late.</p>
      </section>
      ${worst ? `<section class="hist-card" aria-labelledby="hist-c2"><h3 id="hist-c2">Worst days</h3><ol class="hist-worst">${worst}</ol></section>` : ""}
      <details class="hist-table"><summary>Show as a table</summary><table><thead><tr><th>Day</th><th>On time</th><th>Late</th><th>Cancelled</th><th>Trains</th></tr></thead><tbody>
        ${days.slice().reverse().map((x) => `<tr><td>${host.esc(longDay(x.service_date))}</td><td>${pct(x.on_time_pct)}</td><td>${x.late}</td><td>${x.cancelled}</td><td>${x.trains}</td></tr>`).join("")}
      </tbody></table></details>`;
    columns($("hist-chart"), points, { max: 100, ticks: [0, 50, 100], unit: "%", label: "Share of trains on time, by day" });
  }

  // ---------- one train: minutes late at its last stop, day by day ----------
  function renderTrain(d) {
    const runs = d.runs || [];
    const s = d.summary || {};
    $("hist-title").textContent = `Train #${d.train}`;
    const head = `<p class="hist-sub">${host.chip(d.route_short, d.color, d.text_color)} #${host.esc(d.train)}${d.headsign ? ` to ${host.esc(d.headsign)}` : ""}
      · <button type="button" class="link-btn" data-hist-all>All trains</button></p>`;
    if (!runs.length) {
      $("hist-body").innerHTML = `${head}<p class="hist-empty">No days recorded for this train yet in the last ${d.days} days. Each day it runs with live data adds one.</p>`;
      return;
    }
    const most = Math.max(...runs.map((r) => mins(r.end_delay)));
    const step = most <= 20 ? 5 : most <= 60 ? 15 : 30;
    const top = Math.max(10, Math.ceil(most / step) * step);
    const ticks = [];
    for (let v = 0; v <= top; v += step) ticks.push(v);
    const points = runs.map((r) => ({
      key: r.service_date, label: shortDay(r.service_date), cancelled: !!r.cancelled,
      value: r.cancelled ? null : mins(r.end_delay),
      tip: `<b>${host.esc(longDay(r.service_date))}</b><br>${r.cancelled ? "Cancelled"
        : `${mins(r.end_delay) ? `${mins(r.end_delay)} min late` : "On time"} at the last stop${mins(r.max_delay) > mins(r.end_delay) ? `<br>${mins(r.max_delay)} min late at worst` : ""}`}`,
    }));
    $("hist-body").innerHTML = `${head}
      <div class="hist-tiles four">${tile("On time", pct(s.on_time_pct), `${s.on_time} of ${s.trains - s.cancelled} days`)}${tile("Average", `${Math.round(s.avg_delay_min || 0)} min`, "late at the last stop")}${tile("Worst", `${Math.round(s.worst_delay_min || 0)} min`)}${tile("Cancelled", String(s.cancelled || 0), s.cancelled === 1 ? "day" : "days")}</div>
      <section class="hist-card" aria-labelledby="hist-c1">
        <h3 id="hist-c1">Minutes late at the last stop</h3>
        <div class="hist-chart" id="hist-chart"></div>
        <p class="hint">The line is 6 minutes: under it counts as on time. × marks a day it was cancelled.</p>
      </section>
      <details class="hist-table"><summary>Show as a table</summary><table><thead><tr><th>Day</th><th>Late at the end</th><th>Worst</th></tr></thead><tbody>
        ${runs.slice().reverse().map((r) => `<tr><td>${host.esc(longDay(r.service_date))}</td><td>${r.cancelled ? "Cancelled" : `${mins(r.end_delay)} min`}</td><td>${r.cancelled ? "" : `${mins(r.max_delay)} min`}</td></tr>`).join("")}
      </tbody></table></details>`;
    columns($("hist-chart"), points, { max: top, ticks, unit: " min", threshold: ON_TIME_MIN, label: "Minutes late at the last stop, by day" });
  }

  function isToday(iso) {
    const now = new Intl.DateTimeFormat("en-CA", { timeZone: host.tz() }).format(new Date(host.serverNow() * 1000));
    return now === iso;
  }

  // ---------- the column chart (SVG) ----------
  // A column per day from one baseline, at most 24 px wide, a 2 px gap between
  // touching columns, 4 px rounded tops. Hairline gridlines at the ticks.
  function columns(el, points, { max, ticks, unit, threshold, label }) {
    const W = Math.max(260, el.clientWidth || 320), H = 190;
    const pad = { l: 34, r: 6, t: 10, b: 22 };
    const pw = W - pad.l - pad.r, ph = H - pad.t - pad.b;
    const n = points.length;
    const band = pw / Math.max(n, 1);
    const bw = Math.max(1, Math.min(24, band - 2));
    const y = (v) => pad.t + ph - (Math.min(v, max) / max) * ph;
    const x = (i) => pad.l + band * i + band / 2;
    const parts = [];
    for (const v of ticks) {
      parts.push(`<line class="hc-grid" x1="${pad.l}" x2="${W - pad.r}" y1="${y(v)}" y2="${y(v)}"/>`,
        `<text class="hc-tick" x="${pad.l - 6}" y="${y(v) + 4}" text-anchor="end">${v}${unit === "%" && v === ticks[ticks.length - 1] ? "%" : ""}</text>`);
    }
    if (threshold != null) {
      parts.push(`<line class="hc-threshold" x1="${pad.l}" x2="${W - pad.r}" y1="${y(threshold)}" y2="${y(threshold)}"/>`);
      if (!ticks.includes(threshold)) parts.push(`<text class="hc-tick hc-th" x="${pad.l - 6}" y="${y(threshold) + 4}" text-anchor="end">${threshold}</text>`);
    }
    const base = y(0);
    points.forEach((p, i) => {
      const cx = x(i);
      if (p.cancelled) {
        parts.push(`<text class="hc-x" x="${cx}" y="${base - 3}" text-anchor="middle">×</text>`);
      } else if (p.value != null && p.value > 0) {
        const top = y(p.value), h = base - top, r = Math.min(4, bw / 2, h);
        const l = cx - bw / 2, rr = cx + bw / 2;
        parts.push(`<path class="hc-bar" d="M${l},${base}V${top + r}Q${l},${top} ${l + r},${top}H${rr - r}Q${rr},${top} ${rr},${top + r}V${base}Z"/>`);
      }
      // A hit target the whole height of the day's band, bigger than the column.
      const aria = p.tip.replace(/<br>/g, ", ").replace(/<[^>]+>/g, "");
      parts.push(`<rect class="hc-hit" data-i="${i}" x="${pad.l + band * i}" y="${pad.t}" width="${band}" height="${ph}" tabindex="0" role="img" aria-label="${host.esc(aria)}"/>`);
    });
    parts.push(`<line class="hc-axis" x1="${pad.l}" x2="${W - pad.r}" y1="${base}" y2="${base}"/>`);
    // Three day labels at most (first, middle, last), so they never collide.
    const marks = n <= 2 ? [...Array(n).keys()] : [0, Math.floor((n - 1) / 2), n - 1];
    for (const i of new Set(marks)) {
      const anchor = i === 0 ? "start" : i === n - 1 ? "end" : "middle";
      const tx = i === 0 ? pad.l : i === n - 1 ? W - pad.r : x(i);
      parts.push(`<text class="hc-day" x="${tx}" y="${H - 6}" text-anchor="${anchor}">${host.esc(points[i].label)}</text>`);
    }
    el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="group" aria-label="${host.esc(label)}">${parts.join("")}</svg><div class="hc-tip" role="tooltip" hidden></div>`;
    const tip = el.querySelector(".hc-tip");
    const show = (rect) => {
      const p = points[Number(rect.dataset.i)];
      el.querySelectorAll(".hc-hit.on").forEach((r) => r.classList.remove("on"));
      rect.classList.add("on");
      tip.innerHTML = p.tip;
      tip.hidden = false;
      const bx = Number(rect.getAttribute("x")) + band / 2;
      const left = Math.min(Math.max(bx - tip.offsetWidth / 2, 0), W - tip.offsetWidth);
      // Just above the column (or the baseline), kept inside the chart.
      const top = p.value != null && p.value > 0 ? y(p.value) : base;
      tip.style.left = `${left}px`;
      tip.style.top = `${Math.max(0, top - tip.offsetHeight - 6)}px`;
    };
    const hideTip = () => { tip.hidden = true; el.querySelectorAll(".hc-hit.on").forEach((r) => r.classList.remove("on")); };
    el.querySelectorAll(".hc-hit").forEach((rect) => {
      rect.addEventListener("pointerenter", () => show(rect));
      rect.addEventListener("focus", () => show(rect));
      rect.addEventListener("blur", hideTip);
    });
    el.querySelector("svg").addEventListener("pointerleave", hideTip);
  }

  window.HistoryPage = { init, open };
})();
