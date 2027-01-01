<p align="center">
  <img src="web/icon-192.png" width="96" alt="Next Stop icon">
</p>

<h1 align="center">Next Stop</h1>

<p align="center">
  <b>Live Chicago trains (Metra and the CTA 'L') on a fast, phone-friendly board and map that you host yourself.</b><br>
  <sub>Uses Metra's and CTA's public data. Not sponsored, affiliated, or operated by Metra or CTA.</sub>
</p>

Next Stop is a web app you run in Docker on a home server (there's an Unraid template) and open at `http://<your-server-ip>:8080` on any phone, tablet or computer. There's also a [project page](https://heyimdownhere.github.io/next-stop/) with the design work.

<table>
  <tr>
    <td align="center" width="50%">
      <img src="docs/media/demo-metra.gif" width="300" alt="Metra walkthrough: the board, a train's stops, the map, a line and its timetable"><br>
      <b>Metra</b>: board → a train's stops → map → one line → its timetable<br>
      <sub><a href="docs/media/demo-metra.mp4">MP4</a></sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/media/demo-cta.gif" width="300" alt="CTA walkthrough: Clark/Lake arrivals and the L map"><br>
      <b>CTA 'L'</b>: arrivals at Clark/Lake → every train on the map → the Red Line<br>
      <sub><a href="docs/media/demo-cta.mp4">MP4</a></sub>
    </td>
  </tr>
</table>

<table>
  <tr>
    <td align="center"><img src="docs/screenshots/phone-board.png" width="250" alt="Next trains board"><br><b>Next trains</b><br><sub>Live delays, reasons, minutes until</sub></td>
    <td align="center"><img src="docs/screenshots/phone-timetable.png" width="250" alt="Timetable tab"><br><b>Timetable</b><br><sub>Trains on the way now and the rest of today</sub></td>
    <td align="center"><img src="docs/screenshots/phone-train.png" width="250" alt="A train's stops"><br><b>Follow a train</b><br><sub>Where it is, every stop, live times</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="docs/screenshots/phone-map.png" width="250" alt="Map framed on the commute"><br><b>Your commute</b><br><sub>The map opens on home and work</sub></td>
    <td align="center"><img src="docs/screenshots/phone-map-all.png" width="250" alt="Every Metra train"><br><b>Every train</b><br><sub>Official line colors, live positions</sub></td>
    <td align="center"><img src="docs/screenshots/phone-line.png" width="250" alt="One line in focus"><br><b>One line</b><br><sub>Its stations and trains, one tap to its timetable</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="docs/screenshots/phone-cta.png" width="250" alt="CTA arrivals"><br><b>CTA arrivals</b><br><sub>Every line at a station, live from Train Tracker</sub></td>
    <td align="center"><img src="docs/screenshots/phone-cta-map.png" width="250" alt="CTA map"><br><b>The 'L' map</b><br><sub>All trains, every 30 seconds</sub></td>
    <td align="center"><img src="docs/screenshots/phone-settings.png" width="250" alt="Settings"><br><b>Settings</b><br><sub>Commute, theme, trains on the board</sub></td>
  </tr>
</table>

<details>
<summary>Desktop, and light mode on a phone</summary>

![Desktop, dark mode](docs/screenshots/desktop-dark.png)
![Desktop, light mode](docs/screenshots/desktop-light.png)

<img src="docs/screenshots/phone-board-light.png" width="300" alt="Next trains board, light mode">

</details>

## What it does

**Next trains.** The next trains from your station, with minutes until each one, its delay and the reason if Metra gives one. Pick a "Going to" station to see only trains that stop there and when they arrive. Set home and work once, and on workdays every device opens on the trip to work in the morning and the trip home after the switch time (noon unless you change it).

Each time has a badge that says where it comes from. **Live** is Metra's own prediction. **Tracking** means Metra gives a GPS position but no prediction, so the delay is worked out from where the train is. **Scheduled** is the timetable. A delay is amber up to 5 minutes and red from 6, because Metra counts under 6 minutes as on time. Once a train has been seen on 5 days, the board also shows its record at your station over the last 30 days.

**Timetable.** The trains on their way to you now and the rest of today's. A line chip shows a whole line, and the full schedule is laid out like Metra's printed one.

**Follow a train.** Tap a train for every stop, live times, and where it is. **Find my train** (📍) compares your phone's location with every running Metra train and opens the one you're on, or lists the ones it could be. In a downtown terminal, with trains side by side, you'll usually get a list until yours moves. Your location goes only to your own server, isn't stored, and is blanked out of the log.

**Map.** Every line and train, refreshed every 30 seconds. Focus one line, or show only trains heading to your stop. Trains that haven't reported for 3 minutes are hidden.

**CTA 'L'.** The switch at the top changes to the L, with its own stations, home and work. CTA doesn't say how many minutes late a train is, so "on time" there means trains came about as often as scheduled.

**Alerts.** Service alerts are behind a bell, with yours first: the ones that change the timetable and the ones at your home or work station. Metra marks nearly every alert's type as "unknown", so the **Schedule change** tag goes by the wording and can be wrong.

**On-time history.** Settings has a chart of how your lines did day by day, and a train's sheet has that train's record. It needs a Metra API key and fills in as days go by.

**Wall display.** `/?kiosk` shows only your commute board in large type, with a clock, for a tablet by the door.

**Offline.** On an https address the app opens with no signal on the last board it showed, marked with the time it was saved.

### Notifications

The server watches the train and sends the notification, so your phone can be locked and the app closed. By default they go through [ntfy](https://ntfy.sh): in ⚙ Settings → Stop alerts, tap **Subscribe in the ntfy app**, then **Send a test alert**. To use Home Assistant's companion app instead, set `HOME_ASSISTANT_URL` and `HOME_ASSISTANT_TOKEN`, and pick each phone's notify service on that same card.

**Stop alerts**: tap 🔔 next to a stop in a train's sheet. Each device chooses any of these, and **Change** sets them for one alert only:

- *Stop before*: the train has left the stop before yours. This is the dependable one, because it goes by where the train is.
- *Stops away*: 1 to 10 stops out, then again at each stop.
- *Minutes*: 1 to 30 minutes before your stop. It can be a minute out: the server looks every 15 seconds, at data up to 30 seconds old.
- *Arrived*: the train is at your station.

While an alert is set you also hear when the train's delay changes by 5 minutes or more, and about any Metra alert naming that stop. With no live data the times come from the timetable, and the notification says so. On the L you can only set an alert on a train that's already running.

**Leave now** tells you 5 minutes before you need to set off for your usual train, following its live time ("Leave by 7:04 for the 7:12"). **Line news** sends schedule changes on your lines, alerts at your home and work stations, and cancelled trains in the next 2 hours on your current leg. It's off until you turn it on, and quiet from 11 PM to 5 AM.

Each device gets its own ntfy topic with a long random name. Devices are told apart by a fingerprint of the browser, so two identical phones set up the same way can end up sharing a topic and alerts. **New topic** replaces one you've shared by mistake.

## Install on Unraid

1. In a terminal on Unraid, add the template:
   ```sh
   wget -O /boot/config/plugins/dockerMan/templates-user/my-next-stop.xml \
     https://raw.githubusercontent.com/heyimdownhere/next-stop/main/unraid/next-stop.xml
   ```
2. Go to **Docker → Add Container** and pick **next-stop** under **Template**.
3. Fill in your **Metra API key** and **CTA Train Tracker key**. Both are optional: without them the app runs from the published schedules. Change the port if 8080 is taken. You can set stations here or later in the app.
4. Click **Apply**, then open `http://<your-server-ip>:8080`. The first start downloads the schedules and the map.

The container log starts with a summary of the settings and warns about any it couldn't use. To update, use **Check for Updates** on the Docker tab.

### Docker compose

```sh
cp .env.example .env    # then edit .env: API keys, stations, port...
docker compose up -d
```

Compose passes on every variable in `.env.example`. The few others under [Configuration](#configuration) (`HOST`, `CONFIG_DIR`, and the `_FILE` variables except `HOME_ASSISTANT_TOKEN_FILE`) need adding to `docker-compose.yml` too.

To build the image yourself, run `docker build -t next-stop:latest .` and use `next-stop:latest` as the image (compose: `IMAGE=next-stop:latest`).

### An https address with Tailscale

Find my train, opening with no signal, and installing the app on a phone need https. In Tailscale's admin console, on the DNS page, turn on MagicDNS and **HTTPS Certificates** (this puts the machine's name in public certificate logs). Then, where Tailscale runs on the server:

```sh
tailscale serve --bg --https=8443 8080     # 8080 = the app's port on the server
```

Open `https://<machine>.<tailnet>.ts.net:8443`. It counts as a new site, so each device's display settings start fresh. `tailscale serve --https=8443 off` undoes it. Never use `tailscale funnel` for this app: that puts it on the public internet.

### Backups

Back up the appdata folder. `history.db` and `cta-history.db` hold the history, which runs to a few hundred MB each at the default settings. The JSON files hold your settings and alerts. `gtfs/`, `cta/` and `map/` are caches you can skip.

## Security

The app has no login. Anyone who can reach the port can read and change your home and work stations, so keep it on your home network or Tailscale and don't port-forward it.

- `ALLOWED_HOSTS` is the list of names you open the app by. Any other name is refused, which stops a web page you visit from reaching the app (DNS rebinding). When it's empty, only IP addresses, `localhost` and `*.ts.net` work. **If you open the app by another name**, such as `nextstop.lan`, list it, along with any address you use. `*.home.arpa` matches any subdomain; `*` turns the check off.
- `ADMIN_TOKEN`, if set, is needed to change anything. The app asks for it once per device.
- `CLIENT_REQUESTS_PER_MINUTE` limits each device to 600 API requests a minute. The app makes about 7 when it opens and 3 every 30 seconds. Behind a reverse proxy, all devices may count as one.
- The container runs as `PUID`/`PGID` (99:100, Unraid's `nobody:users`), not root, and on start hands files in appdata to that user.
- API keys are never written to the log.

### Sign-in with Cloudflare Access

To share the app with friends, put it behind [Cloudflare Access](https://developers.cloudflare.com/cloudflare-one/applications/) instead of opening the port. Each person signs in with an email you've allowed and gets their own commute, alerts and ntfy topic.

1. In Cloudflare Zero Trust, add a sign-in method and a **self-hosted application** for the name you'll use, with a policy that allows your list of emails. Copy its **AUD tag**. Do this first, so the name is never reachable without it.
2. Point a Cloudflare Tunnel route for that name at `http://<server-ip>:<port>`.
3. Set `ACCESS_HOSTS` (that name), `ACCESS_TEAM` (`yourteam.cloudflareaccess.com`), `ACCESS_AUD` and `OWNER_EMAIL` (your own email).

A request for one of those names is refused unless it carries Access's signed token. `OWNER_EMAIL`, and anyone opening the app by any other name, is the owner and sees the server's original settings. Other accounts start empty.

## Configuration

Everything is optional. Home, work, the switch time and workdays can also be set in the app, and what's saved there wins.

| Variable | Default | What it does |
|---|---|---|
| `METRA_API_TOKEN` | | Metra GTFS-RT API key. Without it the app is schedule-only. |
| `CTA_TRAIN_TRACKER_KEY` | | CTA Train Tracker key, for live 'L' trains. Get one at [transitchicago.com/developers](https://www.transitchicago.com/developers/). |
| `CTA_ENABLED` | `true` | `false` turns the CTA side off and skips its schedule download (about 100 MB). |
| `CTA_STATIC_CHECK_HOURS` | `24` | Hours between checks for a new CTA schedule. |
| `HOME_STATION`, `WORK_STATION` | | An id (`NAPERVILLE`) or a name. Ids are at `/api/stations`. |
| `HOME_DESTINATION` | | "Going to" for the home board (days off, or no work station set). |
| `COMMUTE_SWITCH_TIME` | `12:00` | When to switch from trains to work to trains home. |
| `WORK_DAYS` | `mon-fri` | For example `mon,tue,thu`. |
| `HISTORY_DAYS` | `365` | Days of Metra history to keep; `0` turns it off. |
| `HISTORY_DETAIL_DAYS` | `90` | Days of per-stop detail and train positions (31 or more). Older days keep one summary per train. |
| `HISTORY_POSITION_SECONDS` | `120` | Seconds between the saved positions of a moving train; `0` saves none. |
| `CTA_HISTORY_DAYS` | `90` | Days of CTA history, about 2.6 MB each; `0` turns it off. |
| `EXPORT_MAX_ROWS` | `250000` | Most rows in one CSV export. |
| `STOP_ALERTS` | `true` | `false` turns notifications off. |
| `NTFY_URL`, `NTFY_TOKEN` | `https://ntfy.sh` | Your own ntfy server, and a token if it needs one. |
| `HOME_ASSISTANT_URL`, `HOME_ASSISTANT_TOKEN` | | Send notifications through Home Assistant. The token is a long-lived access token (your profile → Security). |
| `ALLOWED_HOSTS`, `ADMIN_TOKEN`, `CLIENT_REQUESTS_PER_MINUTE` | | See [Security](#security). |
| `ACCESS_HOSTS`, `ACCESS_TEAM`, `ACCESS_AUD`, `OWNER_EMAIL` | | See [Sign-in with Cloudflare Access](#sign-in-with-cloudflare-access). |
| `PUID`, `PGID` | `99`, `100` | User and group the app runs as. |
| `MAP_DOWNLOAD` | `true` | `false` skips the self-hosted map. |
| `MAP_MAX_ZOOM` | `15` | Most detailed level to download (8–15); `14` is about a quarter of the size. |
| `MAP_REFRESH_DAYS` | `30` | Days until the map is downloaded again; `0` = never. |
| `MAP_SOURCE`, `MAP_BBOX` | | Another `.pmtiles` URL, or area (`min_lon,min_lat,max_lon,max_lat`). |
| `REALTIME_INTERVAL` | `30` | Seconds between Metra polls. 30 is Metra's minimum. |
| `STATIC_CHECK_INTERVAL` | `3600` | Seconds between checks for a new Metra schedule. |
| `STATIC_FULL_REFRESH_DAYS` | `7` | Days between full schedule downloads, in case Metra changed it silently; `0` = never. |
| `PORT`, `HOST` | `8080`, `0.0.0.0` | Where the app listens inside the container. For the port in your browser, change the port mapping (compose: `WEB_PORT`). |
| `TZ` | `America/Chicago` | Time zone of the log. The app itself always uses Chicago time. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. |
| `CONFIG_DIR` | `/config` | Where everything is kept. |

Keys and tokens can come from a file instead: `METRA_API_TOKEN_FILE`, and the same for `CTA_TRAIN_TRACKER_KEY`, `ADMIN_TOKEN`, `NTFY_TOKEN` and `HOME_ASSISTANT_TOKEN`.

## Home Assistant

[`docs/home-assistant.yaml`](docs/home-assistant.yaml) is a package with sensors for your next train, a weekday morning notification, and one for when your train turns late or is cancelled. The steps are at the top of the file. The [Home Assistant guide](docs/home-assistant-alerts.md) explains every field and adds more automations and a trip picker card.

## API

`/api/docs` on your server lists every endpoint and lets you try it. The one to start with is `/api/next`, which takes ids or names:

```sh
curl "http://<your-server-ip>:8080/api/next?station=peterson&to=otc&limit=2"
```

```json
{
  "station": {"id": "PETERSON", "name": "Peterson/Ridge"},
  "to": {"id": "OTC", "name": "Chicago OTC"},
  "next_minutes": 4,
  "message": "Peterson/Ridge → Chicago OTC: 9:38 AM (3 min late), 10:28 AM (scheduled)",
  "trains": [{"departure": "2026-11-23T09:38:12-06:00", "status": "3 min late", "source": "live", "...": "..."}]
}
```

Metra's endpoints are at `/api/...` and also at `/api/metra/...`:

| Endpoint | What you get |
|---|---|
| `/api/next?station=&to=` or `&direction=inbound` | The next trains, in the format above. |
| `/api/commute[?from=&to=]` | The same for a trip; with no stations, your commute of the moment. |
| `/api/departures`, `/api/now`, `/api/home`, `/api/work` | The app's own boards. |
| `/api/timetable`, `/api/line`, `/api/schedule`, `/api/trip` | Today at a station, a line today, a line's full timetable, one train's stops. |
| `/api/stations`, `/api/destinations?station=`, `/api/lines` | Stations, where you can go without changing, and line shapes (GeoJSON). |
| `/api/trains`, `/api/locate?lat=&lon=` | Train positions, and which train is at a location. |
| `/api/alerts` | Active service alerts. |
| `/api/settings` (GET, PUT) | Your commute. |
| `/api/stop-alerts...` | A device's alerts and notification settings. Needs its id in `X-Device-Id`. |
| `/api/history/station`, `/days`, `/train`, `/alerts` | On-time history. |
| `/api/history/export.csv`, `/positions.csv` | History as CSV. |
| `/healthz`, `/api/status`, `/api/systems`, `/api/me`, `/api/map` | Health and status. |

CTA's are under `/api/cta/`, with CTA's own station ids (`40380` is Clark/Lake): `arrivals`, `timetable`, `line`, `trains`, `follow`, `planned`, `alerts`, `stations`, `lines`, `settings`, `now`, `status`, and `history/station`, `history/delays` and `history/export.csv`.

A CSV export returns at most `EXPORT_MAX_ROWS` rows. If more match, you get the newest ones and the header `X-Export-Truncated: true`. Ask again with an earlier `end=YYYY-MM-DD` for the rest.

## Where the data comes from

- **The browser never contacts Metra.** All Metra requests are made by the server, as Metra's license requires. One background job polls the trip and position feeds every 30 seconds and the alerts every 3 minutes, never faster, however many people have the app open.
- **Metra's license** also requires that wherever the data is shown, the app says it is not sponsored, affiliated, or operated by Metra and when the data was last updated, and that Metra's data isn't modified. The board, timetable and map each carry a small line with that statement and Metra's feed time. Predictions are shown as Metra sends them; values the app works out itself (GPS "Tracking" delays, markers drawn on the track line) are labelled as such.
- CTA's Train Tracker is asked only when someone is looking, plus every 30 seconds to record history. The server stops at 80,000 requests a day, since CTA's limit is 100,000, and shows the schedule after that.
- CTA data is used under CTA's Developer License Agreement: "Data provided by CTA. Not affiliated with or endorsed by CTA."
- A new schedule is only used if it can be read and has trains in the coming week. The previous Metra schedule is kept as a backup.
- The map is a Chicago-area extract of OpenStreetMap from [Protomaps](https://protomaps.com), a few hundred MB, which the server downloads once and serves itself. The online street and satellite backgrounds are optional, but the app falls back to the online street map while its own is missing.

## Development

```sh
pip install --require-hashes -r requirements-lock.txt && pip install -r requirements-dev.txt
CONFIG_DIR=./config ALLOWED_HOSTS=localhost uvicorn app.main:app --reload --port 8080
ruff check . && mypy && pytest
METRA_LIVE_TESTS=1 pytest       # also reads Metra's real schedule
```

After changing `requirements.txt`, make the lock file again with [pip-tools](https://pip-tools.readthedocs.io/):

```sh
pip-compile --generate-hashes --allow-unsafe --strip-extras --no-emit-index-url --output-file=requirements-lock.txt requirements.txt
```

`feature/…` branches don't run CI, so run the tests before pushing. Pull requests run the tests, and merging to `main` also publishes the image. Changes to docs only don't run anything. What's still open is in [TODO.md](TODO.md).

## Credits

Schedule and realtime data are provided by Metra. This project is not affiliated with Metra. The map uses [MapLibre GL JS](https://maplibre.org/) (BSD-3) and [Protomaps](https://protomaps.com) basemaps (© OpenStreetMap contributors), both vendored. Optional online backgrounds come from [OpenFreeMap](https://openfreemap.org) / OpenMapTiles (© OpenStreetMap contributors) and Esri World Imagery, and the rail overlay from OpenRailwayMap (CC-BY-SA).

## Licence

GPL-3.0. See [LICENSE](LICENSE).
