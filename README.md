<p align="center">
  <img src="web/icon-192.png" width="96" alt="Next Stop icon">
</p>

<h1 align="center">Next Stop</h1>

<p align="center">
  <b>Live Chicago trains (Metra and the CTA 'L') on a fast, phone-friendly board and map that you host yourself.</b><br>
  <sub>Uses Metra's and CTA's public data. Not sponsored, affiliated, or operated by Metra or CTA.</sub>
</p>

<p align="center">
  <a href="#install-on-unraid">Install</a> ·
  <a href="#features">Features</a> ·
  <a href="#configuration">Configuration</a> ·
  <a href="#home-assistant-morning-train-notification">Home Assistant</a> ·
  <a href="#api">API</a>
</p>

Next Stop is a self-hosted web app. It runs in Docker on a home server (an Unraid template is included), and you open it in a browser on any phone, tablet or computer on your network at `http://<your-server-ip>:8080`. Add it to your home screen and it works like an app.

**Website:** [heyimdownhere.github.io/next-stop/](https://heyimdownhere.github.io/next-stop/): an overview with links to the docs and design work.

## See it in action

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

## Screenshots

Phone screenshots are full-screen at 1080 × 2340 (a Galaxy S25 Ultra).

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
<summary><b>Desktop</b> (dark and light)</summary>

![Desktop, dark mode](docs/screenshots/desktop-dark.png)
![Desktop, light mode](docs/screenshots/desktop-light.png)

</details>

<details>
<summary><b>Light mode on a phone</b></summary>

<img src="docs/screenshots/phone-board-light.png" width="300" alt="Next trains board, light mode">

</details>

## What it does

- **When's my next train, and is it on time?** Live departures with delays, the reason when Metra posts one, and minutes until it leaves.
- **Where is it right now?** A live map of every Metra and CTA 'L' train, and a stop-by-stop view of any one train.
- **What's left today?** The day's remaining trains from your station, plus a line's full printed-style timetable.
- **Opens on your commute.** Set home and work once: mornings open on the trip to work, afternoons on the trip home, on every device.
- **Tells you when something's wrong.** Service alerts behind a 🔔 bell, with timetable-changing ones flagged.
- **Knows how reliable your train is.** A year of history gives each train an on-time record at your station.
- **Light on your data.** Your phone only downloads small summaries from your server, never from Metra or CTA.

## Features

### Next trains (Metra)

- **The board.** The next 3, 5, 8 or 10 trains (or any number up to 50) with time, minutes until (or hours and minutes), destination, line and train number.
- **No destination?** One card per line and direction: the next train big, the following ones small. Tap one to see every train on that line.
- **With a "Going to" station.** Only trains that stop there, each with its arrival time and trip length. Every train also shows its estimated arrival at the end of the line.
- **Status badges.**
  - **Live**: Metra's own prediction.
  - **Tracking**: Metra reports the train's GPS position but no prediction, so the delay is worked out from where the train is ("~3 min late").
  - **Scheduled**: no live data, so this is the timetable time.
- **Delays at a glance.** 1–5 min late is amber and 6+ min is red (Metra counts under 6 minutes as on time). A late train shows the original time crossed out and the new time beside it. Cancelled trains are struck through, and trains not in the timetable are tagged **Extra train**. Times are shown exactly as Metra predicts them.
- **Delay reasons.** Taken from an alert naming the train, or else one for its line: the cause (e.g. "Weather"), or the alert's text if the cause is unknown.
- **On-time history.** Once a train has been seen on 5+ days: "90% on time · avg 3 min late" at your station over the last 30 days, with weekdays, Saturdays and Sundays counted separately.
- **Station pickers.** Search by station or line (e.g. "upn"). **Going to** only suggests stations you can reach on a direct train, grouped *Toward downtown* / *Away from downtown*, in line order, with ride times. Typing still finds any station.
- **Quick actions.** ⇅ flips the trip. **Home** / **Work** jump to either board. Tap a station name in the title to show it on the map. The From/Going-to boxes can be hidden to give the board more room.

### Timetable and full schedule

- **Timetable tab.** *On the way now* shows the trains already running toward your station, with a progress bar and the next stop. *Later today* lists every train still to come until the end of Metra's service day, with live times where available.
- **One line's timetable.** Tap a line chip at the top of the Timetable tab to see that whole line, toward or away from downtown (picked by time of day).
- **Full schedule.** A line's complete timetable laid out like Metra's printed one: stations down the side, trains across the top, with the station names fixed while you swipe. Choose weekday, Saturday or Sunday and the direction, then jump to a station and time. Tap a station to make it the one at the top.

### Follow a train

- Tap any train on the board or the map to open its sheet: next stop, minutes away, status and arrival time.
- Chicago is always at the bottom of the list: a train heading away from Chicago is listed far end first, so it moves up the list (as a train heading in moves down to Chicago).
- Every stop with the scheduled time crossed out and the live time beside it, where the train is now ("between Harlem Ave. and Berwyn") and how old its GPS fix is.
- Drag the sheet up for all stops. The train is highlighted on the map, and tapping it on the map finds it on the board.

### Find my train (Metra)

- On a train, tap the **📍** pin next to Home / Work ("Which train am I on?"). The phone reads your location for up to 20 seconds while the app is open, and the server compares it with every running Metra train.
- One clear match opens that train's stops, ready for a 🔔 stop alert. If a few trains could be yours, it lists them to pick from. If no running train is near you, it says **Not on a train** (and how far off the nearest one is).
- If the train still stops at your home or work station, it offers **🔔 Alert me before <station>** in one tap: the station your commute is heading to now, else the farther one along.
- How it decides: it allows for how far each train could have gone since Metra's last GPS report (usually 10–20 seconds old), plus your phone's accuracy. When you're moving, trains seen going the other way are ruled out. A train's direction comes from how it has actually moved, not from Metra's "bearing", which is the way the cab faces: push-pull trains leave a terminal backwards. Trains Metra has no position for are placed by the timetable and never count as a sure match.
- How well it works: on a moving train out on the line it should name your train outright. Standing in a downtown terminal, where trains sit side by side, it usually shows a short list until the train has moved. Checked against Metra's live positions (Nov 29): with data at its usual age, 30 of 42 simulated rides were named outright, the rest got a list that included the right train, and none were named wrongly.
- **Needs the app's https address.** Browsers only give location to https pages (see "Using it away from home" below). Over plain `http://` the button explains this instead.
- Your location goes only to your own server, isn't stored, and is blanked out of the server's log.

### Stop alerts (Metra and CTA 'L')

- Tap 🔔 next to a stop in a train's sheet to get a phone notification before you get there. You can set alerts at several stops on the same train (say, your transfer and your final stop); tap a 🔔 again to cancel that one. A delay update comes once per train, not once per stop. Setting one sends a confirmation to ntfy straight away ("Alert set: Naperville", with the train, the time and which alerts will follow), which also shows your subscription works.
- The **server** watches the train and sends the notification through [ntfy](https://ntfy.sh), so it arrives with the phone locked and the app closed. Nothing runs on the phone.
- ⚙ Settings → Stop alerts sets which alerts you get (per device, any of the four): **Stop before** (the train has left the stop before yours), **Stops away** (when the train is 1–10 stops from yours, then again each time it leaves a stop after that: "3 stops to Central", "2 stops to Central", "Next stop: Central"), **Minutes** (1–30 minutes before your stop) and **Arrived** (Metra reports the train stopped at your station, or its GPS fix is within 200 m of it). New devices start with Stop before and Minutes. Alerts due at the same moment come as one notification. Once Arrived has gone out, the earlier ones aren't sent late.
- Accuracy: "Stop before" goes by where Metra says the train is, so it's the dependable one. "Minutes" goes by Metra's live prediction and can be a minute out: the server checks every 15 seconds and Metra's data is up to 30 seconds old. For a train with no live data the time comes from the timetable, and the notification says so. "Arrived" uses Metra's vehicle reports, so it comes as soon as Metra's data shows the train there; the server checks every 15 seconds and Metra's data is up to 30 seconds old. With no position for the train it goes by Metra's predicted arrival time (or the timetable) and says so.
- **Delay updates**: while an alert is set, a notification when Metra's live data shows the train 5+ min later (or earlier) than when you were last told: "Train #1234 now 12 min late (was 6)", with the new time at your stop. On unless you turn it off in Settings.
- **Alerts at your stop**: if Metra has an alert naming the stop you set 🔔 for (an elevator out, an entrance closed), it's sent once, as "At Central: Elevator out of service". If that stop is also your home or work and Line news already sent it, it isn't sent again. Metra only, and only when Metra names the station in the alert (not just the line).
- **Just this stop**: **Change** on an alert line of a train's sheet sets which alerts, how many stops or minutes, and delay updates for that alert only. **Use my usual settings** undoes it.
- **CTA 'L'**: the 🔔 works on a running CTA train's sheet too, with the same alerts. The server follows the run through Train Tracker every 30 seconds. "Arrived" comes when Train Tracker shows the train approaching your station. A CTA delay update means the train is now due at your stop 5+ min later (or sooner) than when you set the alert, since CTA gives no timetable delay. A train that isn't running yet (from the timetable) can't have an alert.
- Setup: each device gets its **own** ntfy topic automatically, a long random name nobody can guess. On a phone, open ⚙ Settings → Stop alerts, tap **Subscribe in the ntfy app** (or copy the topic into it), then **Send a test alert**. The app tells devices apart by a fingerprint of the device (hardware, screen, browser, language, time zone), worked out once and kept in its browser storage. Clearing the site's data usually gives the same fingerprint, so the device keeps its topic. Two identical phones set up the same way (same model, browser, language and settings) can come out the same; they would then count as one device and share its topic and alerts. A different browser on the same phone counts as another device. **New topic** in the same card replaces a topic you shared by mistake.
- **Through Home Assistant instead**: set `HOME_ASSISTANT_URL` and `HOME_ASSISTANT_TOKEN` (a long-lived access token) and every alert goes through Home Assistant's notify service for each phone, so the companion app shows it and no ntfy app is needed. In ⚙ Settings → Stop alerts each device picks its own service from Home Assistant's list (phones show as `mobile_app_…`), then **Send a test alert**. On Android, alerts about your stop are sent as high priority so they arrive while the phone is dozing, on a "Next Stop" notification channel you can tune in Android's settings.

### Commute notifications

In ⚙ Settings → Stop alerts → Commute, per device, sent the same way as stop alerts (ntfy, or Home Assistant). They use the home and work stations and workdays from Settings → Home and work.

- **Leave now**: set the earliest train you aim for from home in the morning (and from work in the evening) and how many minutes the walk to the station takes. On workdays, "Leave by 7:04 for the 7:12" comes 5 minutes before you need to go. The time follows the train's live departure, so a late train means a later "leave by" ("running 5 min late: it leaves about 7:17"). If that train is cancelled, you're told about the next one, and that the first is cancelled. Clear the time to turn it off.
- **Line news** (off until you turn it on): Metra's schedule-change alerts on your commute's lines (the lines serving both home and work), alerts at your home or work station (elevators, entrances), and cancelled trains in the next 2 hours on the leg you're on now (home → work before the switch time, work → home after). Each comes once, and none between 11 PM and 5 AM: anything still current goes out in the morning.

### Map

- **Every line** in its official color, with station dots and trains that refresh every 30 seconds. Arrows show which way each train is heading.
- **Your commute.** Home and work are labelled pins, and the map opens framed on your trip. 🏠 jumps back to it, and ◎ shows where you are.
- **Map tab.** The map full screen on a phone. A row of line chips focuses one line: only its stations and trains show, and a card gives its train count and a link to its timetable.
- **Trains to your stop.** With a **Going to** station set, only trains running from your station toward it (that haven't reached it yet) are shown. **Show all** or Settings → *Trains on the map* → *All trains* shows everything.
- **Map settings** (layers button), saved per device:
  - Background: self-hosted street map (matches the theme, or always light or dark), online streets or satellite, or **Simple** (lines only).
  - Background opacity, a railway-tracks overlay, and **3D buildings** (tilt with two fingers or a right-drag).
  - Line opacity and width, and on/off switches for lines, stations and trains.

### CTA 'L'

- Switch **Metra / CTA** at the top. The CTA side has its own stations, its own home and work, and remembers which side you were on.
- **Arrivals.** One group per line and direction at your station: the next train big with its run number and a **Live** badge, and the following trains as "Then" times. Pick a **Going to** station to see only trains that go there, with an estimated arrival.
- **Timetable.** Like Metra's: the trains *on the way now* and the rest of *later today* from your station, or a whole line from the line chips.
- **Map.** Every 'L' train with its heading and next stop, line chips to focus one line, and a tap to follow a train stop by stop.
- **Reliability.** With a Train Tracker key the server records departures. After 5+ days each group shows "92% on time · every 7 min (scheduled 6) · longest wait 18 min · 2 delays this week" (see [CTA history](#cta-apicta)).
- Without a Train Tracker key, boards come from CTA's schedule and the map has no trains.

### Alerts

- Shown behind a **🔔 bell** with a badge for new ones (red if they're on your lines), as a **banner** across the top, or **off**. Choose **all lines** or **my lines** (lines through your home, work and selected stations).
- Alerts that mean trains won't match the timetable (extra service, line closures, trains running express) are tagged **Schedule change**, listed first, and shown above the board for your line.
- **Your own stations**: an alert naming your home or work station (an elevator out, an entrance closed, a platform change) counts as yours whatever line it's filed under. It's tagged **Home station** / **Work station**, listed first, and shown above that station's board as **At this station**. With **Line news** on, it also comes to your phone once.
- Trains that stop updating for 3+ minutes, or still carry a trip that has ended, are hidden from the map.
- The status pill checks the age of Metra's data itself ("Live · 4 min old" when Metra falls behind) and falls back to the schedule if the feed fails.

### On-time history (Metra)

⚙ Settings → **On-time history** shows how often trains ran on time, day by day: a column per day (hover or tap one for the numbers), the period's totals, and the worst days. **My lines** (the lines serving both your home and work stations) or **All lines**, over 30 days, 90 days or a year. A train counts as on time if it reached the last stop Metra reported under 6 minutes late (Metra's own measure). In a train's sheet, **On-time record for #1234** shows that one train: minutes late at its last stop each day, with cancelled days marked. Every chart has a **Show as a table** view. Needs `METRA_API_TOKEN` (history is recorded from Metra's live data) and fills in as days go by.

### Wall display

Open `/?kiosk` (e.g. `http://<server>:8080/?kiosk`) on a tablet by the door: only the board for the commute leg of the moment (home → work in the morning, work → home after the switch time, flipping over by itself), in large type, with a clock, your lines' alerts across the top, and no map, boxes or buttons. It keeps the screen on while it's showing (where the browser allows it, usually on https) and uses the device's own trains-on-the-board count and theme. Set the commute from the normal app first.

### Your commute and settings (⚙)

- **Your commute** (shared by every device, saved on the server): home, work, the time it switches to trains home, and workdays. On workdays the app opens on home → work before the switch time and work → home after. Other days open on the home board. A first visit shows a **Set up your commute** card.
- **Appearance** (this device): light or dark theme, also on the 🌙 button at the top.
- **Display** (this device): trains on the board, trains on the map (going to my stop / all), show or hide the From/Going-to boxes, and alerts (bell / banner / off, all lines / my lines).
- **About**: realtime status, schedule version and map status.

### Under the hood

- **Works anywhere.** Phones, tablets and desktops, in dark and light mode, and installable to your home screen.
- **Opens with no signal.** On the https address (below) the app keeps itself and the last trains it showed on the phone. With no connection it opens straight away on that saved board, marked **Offline** with the time it was saved; trains that have left are dropped. It waits at most 3 s for a slow network before showing the saved copy, then updates when the network answers. Nothing is sent anywhere: the copy stays in the browser.
- **Schedule-only mode.** Without `METRA_API_TOKEN`, everything runs from the published schedule and train positions are estimated along the tracks. Add the key and the app switches to live data.
- **History** in SQLite (`/config/history.db`): every realtime prediction, cancellation and alert, and where each train was, with on-time stats and CSV export. The per-stop detail is kept for `HISTORY_DETAIL_DAYS` (default 90); each day is also summed up as one row per train (how late it reached the end of the line, the most it was late, cancelled or not), and those summaries and the alerts are kept for `HISTORY_DAYS` (default 365). That keeps a year of history to tens of MB instead of about 1 GB.
- **Train positions** in history: each moving train's GPS position every `HISTORY_POSITION_SECONDS` (default 120; a train standing still only every 10 minutes), kept for `HISTORY_DETAIL_DAYS` like the per-stop detail. About 25,000 rows (1.5 MB) a weekday, so 90 days is roughly 130 MB. `0` turns it off. Download with `/api/history/positions.csv`.
- **Home Assistant.** `/api/commute` (no stations) gives your trip for the time of day, ready for a weekday-morning phone notification ([below](#home-assistant-morning-train-notification)).
- **Self-hosted map.** Map tiles, fonts and icons come from your server ([The map](#the-map)).

### Data and licensing
- The schedule (static GTFS) comes from `https://schedules.metrarail.com/gtfs/schedule.zip`. The app checks `published.txt` every hour and reloads when it changes, and re-downloads the whole file once a week in case it changed silently. A download is only used if it reads correctly and has trains in the coming week; the previous schedule is kept as a backup.
- Live data (GTFS-Realtime: `positions`, `tripupdates`, `alerts`) comes from `https://gtfspublic.metrarr.com/gtfs/public/…` with `Authorization: Bearer $METRA_API_TOKEN`. It is polled every 30 s and never faster.
- **The browser never contacts Metra.** All Metra requests are made by the server, as Metra's license requires.
- **Metra's license** also requires that wherever the data is shown, the app says it is not sponsored, affiliated, or operated by Metra and when the data was last updated, and that Metra's data isn't modified. The board, timetable and map each carry a small line with that statement and Metra's feed time. Predictions are shown as Metra sends them; values the app works out itself (GPS "Tracking" delays, markers drawn on the track line) are labelled as such.
- Trip, service, shape and stop IDs are treated as opaque strings. If realtime trip IDs stop matching the schedule, trips are matched by route + start time + service day instead.

## Install on Unraid

GitHub builds and publishes a ready-to-run image (`ghcr.io/heyimdownhere/next-stop:latest`) on every push to `main`, and the Unraid template uses it. Nothing needs building.

1. **Add the template.** Open a terminal on Unraid (**>_** icon at top right of the web UI) and run:
   ```sh
   wget -O /boot/config/plugins/dockerMan/templates-user/my-next-stop.xml \
     https://raw.githubusercontent.com/heyimdownhere/next-stop/main/unraid/next-stop.xml
   ```
2. **Create the container.** **Docker → Add Container**, then choose **next-stop** in the **Template** dropdown (under *User templates*).
3. **Fill in the fields:**
   - **Metra API key**: your key (the field is masked). Leave it empty to run schedule-only.
   - **Home station / Work station / Commute switch time / Workdays**: optional; you can set these in the app instead (⚙ Settings → Edit commute). Stations can be an id (`NAPERVILLE`, `CUS`) or a name.
   - **Web UI port**: 8080, unless that's taken on your server.
   - **Appdata**: `/mnt/user/appdata/next-stop` (default).
   - More options are under **Show more settings**.
4. Click **Apply**. Unraid pulls the image and starts the container.
5. Open `http://<your-server-ip>:8080`, or click the container icon → **WebUI**. On first start it downloads Metra's schedule, which takes a few seconds.
6. **Check:** the status pill shows **Live**, and the container's **Logs** start with a settings summary. Fix anything the log warns about.

**Changing settings later:** Docker tab → container icon → **Edit**, change a field, **Apply**. The schedule cache, history and app settings in appdata are kept.

**Updating:** Docker tab → **Check for Updates**, then **Apply update**.

**Using it away from home:** put the server on a private network such as Tailscale or WireGuard. Don't port-forward the app to the internet: it has no login.

**An https address with Tailscale** (needed for Find my train, for opening with no signal, and for installing the app on a phone): in the Tailscale admin console's DNS page turn on MagicDNS and **HTTPS Certificates** (this publishes the machine's name in public certificate logs). Then, where Tailscale runs on the server:

```sh
tailscale serve --bg --https=8443 8080     # 8080 = the app's port on the server
```

Open the app at `https://<machine>.<tailnet>.ts.net:8443`. No app setting changes are needed: `*.ts.net` names are allowed on any port. The new address has its own browser storage, so each device's display settings start fresh. Your stop-alert topic usually carries over (check ⚙ Settings → Stop alerts). Undo with `tailscale serve --https=8443 off`. Never use `tailscale funnel` for this app: that puts it on the public internet.

### Security

The app has no login of its own: anyone who can reach the port can read your home and work stations and change them. Keep it on your home network or a private network (above), or share it through Cloudflare Access (below). Beyond that:

- **`ALLOWED_HOSTS`**: the names you open the app by. Requests for any other name are refused, which stops a web page you visit from reaching the app through a trick called DNS rebinding. If it's empty (the default), the app answers to IP addresses (e.g. `http://192.168.1.20:8080`), `localhost` and Tailscale names (`*.ts.net`) only. **If you open the app by another name** (e.g. `nextstop.lan`), list it, together with any address you use: `ALLOWED_HOSTS=192.168.1.20,nextstop.lan`. A leading `*.` matches any subdomain (`*.home.arpa`), and `*` accepts any name (not recommended: it turns the protection off).
- **`ADMIN_TOKEN`** (optional): set it, and changing settings (home, work, switch time) needs it. The app asks for it once on each device and remembers it there. Reading boards and maps never needs it. Supports `ADMIN_TOKEN_FILE` for Docker secrets.
- **Not root:** the app runs as user `99`, group `100` (Unraid's `nobody:users`), set with `PUID`/`PGID`. On the first start after updating, files in appdata that older versions wrote as root are handed over to that user.
- **Keys** are never written to the log (the settings summary only says whether each is set, and its length).
- **The page** is only allowed to run this server's own scripts, can't be shown inside another site (no framing), and links from alerts are only followed if they're ordinary web links. The schedule cache can only hold schedule data, and downloaded schedules are size-checked before they're opened.
- Settings changes are limited to 64 KB and checked before anything is saved. At most two CSV exports run at once.
- **Spam protection:** each device may make up to `CLIENT_REQUESTS_PER_MINUTE` API requests a minute (600, in bursts of up to 120). The app itself makes about 7 when it opens and 3 every 30 seconds, so this only stops something hitting the server over and over; it gets "429 Too many requests" until it slows down. Map tiles and the app's files don't count. If the app sits behind a reverse proxy, all devices may share the proxy's address and so one allowance: raise the number, or set `0` to turn it off.
- **The image** installs only package files whose hashes match `requirements-lock.txt`. CI checks those packages and the built image for known vulnerabilities before publishing.

### Sign-in with Cloudflare Access (optional: sharing with friends)

To open the app from the internet, put it behind [Cloudflare Access](https://developers.cloudflare.com/cloudflare-one/applications/) (free for up to 50 people) instead of exposing the port. Access does the sign-in (Google, a one-time email code, …) and only lets in the emails you list. The app then gives **every person their own account**: their own home, work, switch time and workdays, and their own stop alerts and commute notifications with their own ntfy topic, which follow them to any phone or computer they sign in on.

1. In Cloudflare Zero Trust, add a sign-in method (e.g. Google) and a **self-hosted application** for the name(s) you'll use, e.g. `trains.example.com`, with a policy that allows your list of emails. Copy the application's **AUD tag**.
2. Point a Cloudflare Tunnel route for that name at the app (`http://<server-ip>:<port>`). Create the Access application **first**, so the name is never reachable without it.
3. Set `ACCESS_HOSTS` (those names), `ACCESS_TEAM` (`yourteam.cloudflareaccess.com`), `ACCESS_AUD` and `OWNER_EMAIL` (your own email).

How it behaves:

- A request for one of `ACCESS_HOSTS` must carry Access's signed token (`Cf-Access-Jwt-Assertion`). The app checks its signature against your team's published keys, its audience, issuer and expiry, and refuses the request (403) otherwise. So a request that somehow reached the app without going through Access gets nothing.
- `OWNER_EMAIL`, and **everyone opening the app by any other name** (its IP address, Tailscale), is the owner: the settings and devices the app had before accounts, and the `HOME_STATION`/`WORK_STATION` fallbacks. Other accounts start empty and never see the owner's stations.
- Each account's settings are kept in `/config/users/<key>/` (the key is a hash of the email; the email isn't in any file name). Its stop alerts are one "device" per account in `stop-alert-devices.json`.
- The spam limit counts per account (through Cloudflare everyone arrives from the same address).
- ⚙ Settings shows **Account**: who you're signed in as, and **Sign out**.

### docker compose

```sh
cp .env.example .env    # then edit .env: API key, stations, port...
docker compose up -d
```

### Build the image yourself

```sh
git clone https://github.com/heyimdownhere/next-stop.git
docker build -t next-stop:latest next-stop
```

Then use `next-stop:latest` as the image (Unraid: the template's **Repository** field; compose: `IMAGE=next-stop:latest`).

### Backing up

`/config/history.db` holds the Metra delay history (about 0.6 GB a year at the default 365 days) and `/config/cta-history.db` the CTA history (about 240 MB at the default 90 days). Unraid's **Appdata Backup** plugin backs up the appdata folder with your other containers. `/config/gtfs/` and `/config/map/` are caches and don't need backing up.

## The map

The map is **self-hosted**. On first start, the server downloads a Chicago-area extract of the OpenStreetMap map from [Protomaps](https://protomaps.com) into `/config/map/` (one file, a few hundred MB at the default detail), plus label fonts and icons, and refreshes it about monthly. The server then serves map tiles itself, so phones never load map data from outside servers. Like any tiled map, zoomed out it loads a few low-detail tiles; zooming in loads sharper tiles only for the area on screen.

Backgrounds (layers button):
- **Map (matches theme)** (default), **Map: light**, **Map: dark**: the self-hosted map.
- **Streets (online, OpenFreeMap)** and **Satellite (online, Esri)**: optional online maps.
- **Simple**: no map, just the Metra lines.

While the map is still downloading, or if the download failed, the map options fall back to the matching free online map (OpenFreeMap), and to **Simple** if that can't load either.

## Phone data use

- Responses are gzip-compressed. Scripts are cached by the phone and only downloaded again after an update (the map library is about 276 KB once). On the https address they're also kept for offline starts, along with the last 40 train answers (a few hundred KB).
- The train list is about 3 KB every 30 s. The app stops refreshing when it's in the background or the phone is locked.
- The **Timetable** tab doesn't load the map or train positions at all.
- Map tiles are cached and only cover what's on screen. 3D buildings add the most; turn them off in the map settings if data matters.

## Configuration

Everything is optional; with nothing set the app runs schedule-only and asks for your stations on first use. Set values as environment variables: Unraid template fields, `.env` for docker compose (copy `.env.example`), or `-e` with `docker run`. The container log starts with a summary of the settings it picked up (API key masked) and warns about any value it couldn't use.

| Variable | Default | Purpose |
|---|---|---|
| `METRA_API_TOKEN` | *(empty)* | Metra GTFS-RT API key. Empty = schedule-only. |
| `METRA_API_TOKEN_FILE` | *(empty)* | Read the key from a file instead (Docker/compose secrets). The variable wins if both are set. |
| `CTA_TRAIN_TRACKER_KEY` | *(empty)* | CTA Train Tracker API key, for live 'L' trains. Empty = CTA boards come from the schedule and the CTA map has no trains. |
| `CTA_TRAIN_TRACKER_KEY_FILE` | *(empty)* | Read the CTA key from a file instead. The variable wins if both are set. |
| `CTA_ENABLED` | `true` | `false` turns the CTA side off and skips downloading CTA's schedule (~50 MB, checked daily, downloaded only when it changes). |
| `CTA_STATIC_CHECK_HOURS` | `24` | Hours between checks for a new CTA schedule (1–720). |
| `CTA_HISTORY_DAYS` | `90` | Days of CTA history to keep (0–3650). `0` turns CTA history off. The L makes about 47,000 rows a day, about 2.6 MB a day. |
| `HOME_STATION` | *(empty)* | Default home station: an id (`NAPERVILLE`) or a name. Ids are at `/api/stations`. |
| `HOME_DESTINATION` | *(empty)* | Default "Going to" for the home board (when no work station is set). |
| `WORK_STATION` | *(empty)* | Work station. On workdays the app opens on home → work before the switch time, work → home after. Can't be the same as home. |
| `COMMUTE_SWITCH_TIME` | `12:00` | When to switch from trains to work to trains home (24-hour `HH:MM`). |
| `WORK_DAYS` | `mon-fri` | Commute days, e.g. `mon-fri`, `mon,tue,thu`. Other days open on the home board. |
| `TZ` | `America/Chicago` | Container time zone (logs). The app always uses Metra's Chicago time. |
| `HISTORY_DAYS` | `365` | Days of Metra delay history to keep (0–3650). `0` disables history. |
| `HISTORY_DETAIL_DAYS` | `90` | Days of per-stop detail to keep (31–3650); older days keep only one summary per train. `/api/history/station` and the CSV export only reach this far back. Train positions are kept this long too. |
| `HISTORY_POSITION_SECONDS` | `120` | Seconds between the train positions saved to history for each moving train (30–3600; Metra's positions change every 30 s). `0` saves none. |
| `REALTIME_INTERVAL` | `30` | Seconds between realtime polls (30–3600). Metra's minimum is 30. |
| `STATIC_CHECK_INTERVAL` | `3600` | Seconds between checks for a new schedule (60–86400). Doesn't affect the 30-second train updates. |
| `STATIC_FULL_REFRESH_DAYS` | `7` | Re-download the whole schedule this often even if Metra says it hasn't changed (0 turns it off). |
| `PORT` | `8080` | Port the app listens on **inside** the container. To change the port you open in the browser, change the host side of the port mapping instead (Unraid "Web UI port", compose `WEB_PORT`). |
| `HOST` | `0.0.0.0` | Address the app listens on inside the container. |
| `ALLOWED_HOSTS` | *(empty)* | Host names the app answers to, comma-separated (see "Security"). Empty = IP addresses, `localhost` and `*.ts.net` names only; `*` = any name. |
| `CLIENT_REQUESTS_PER_MINUTE` | `600` | Spam protection: API requests a minute per device (see "Security"). `0` turns it off. |
| `ADMIN_TOKEN` | *(empty)* | If set, changing settings needs this token (see "Security"). Or `ADMIN_TOKEN_FILE`. |
| `STOP_ALERTS` | `true` | Stop alerts through ntfy (see "Stop alerts"). `false` turns them off. |
| `NTFY_URL` | `https://ntfy.sh` | Your own ntfy server, if you run one. |
| `NTFY_TOKEN` | *(empty)* | ntfy access token, for a server or topic that needs one. Or `NTFY_TOKEN_FILE`. |
| `HOME_ASSISTANT_URL` | *(empty)* | Send stop alerts through Home Assistant instead of ntfy, e.g. `http://192.168.1.10:8123` (needs the token too). See "Stop alerts". |
| `HOME_ASSISTANT_TOKEN` | *(empty)* | A Home Assistant long-lived access token (your profile → Security). Or `HOME_ASSISTANT_TOKEN_FILE`. |
| `ACCESS_HOSTS` | *(empty)* | Names reached through Cloudflare Access, comma-separated: each signed-in email gets its own account (see "Sign-in with Cloudflare Access"). Requests for them need a valid Access token. |
| `ACCESS_TEAM` | *(empty)* | Your Zero Trust team domain, e.g. `yourteam.cloudflareaccess.com`. |
| `ACCESS_AUD` | *(empty)* | The Access application's AUD tag. |
| `OWNER_EMAIL` | *(empty)* | Your own email: signed in with it, you are the owner (the original settings and devices). |
| `PUID` / `PGID` | `99` / `100` | User and group the app runs as inside the container (see "Security"). |
| `EXPORT_MAX_ROWS` | `250000` | Most rows one CSV export returns (1,000–5,000,000). See "Exports". |
| `MAP_DOWNLOAD` | `true` | Download the self-hosted map (see "The map"). `false` skips it. |
| `MAP_MAX_ZOOM` | `15` | Most detailed map level to download (8–15). `14` is roughly a quarter of the size. |
| `MAP_REFRESH_DAYS` | `30` | Re-download the map after this many days (`0` = never). |
| `MAP_SOURCE` | *(latest Protomaps build)* | Advanced: extract from this `.pmtiles` URL instead. |
| `MAP_BBOX` | Metra area | Advanced: `min_lon,min_lat,max_lon,max_lat` to download. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. |
| `CONFIG_DIR` | `/config` | Where the schedule cache, history, map and settings live (mount your appdata here). |

**Home, work, switch time and workdays can also be set in the app** (⚙ Settings → Edit commute, or "Set as home" / "Set as work" next to the station field). Values saved in the app win over the environment; anything left unset in the app falls back to the environment.

## Home Assistant: morning train notification

`GET /api/commute?limit=3` (no stations) gives your commute leg of the moment (home → work in the morning on workdays, work → home after the switch time), so nothing is hard-coded in Home Assistant; `GET /api/commute?from=<station>&to=<station>&limit=3` gives a specific trip. (`GET /api/now` picks the leg the same way but returns the app's board, a different shape.) Both include departure and arrival times, minutes until, status (`on time`, `5 min late`, `about 3 min late` for GPS estimates, `cancelled`, `scheduled`), delay reason, and a ready-to-send `message`, for example:

> Naperville → Chicago Union Station: 7:12 AM (on time), 7:30 AM (8 min late: Weather), 7:45 AM (scheduled)

[`docs/home-assistant.yaml`](docs/home-assistant.yaml) is a ready-to-use Home Assistant package (2024.10 or newer): two REST sensors (next train, and its status), a weekday 6:45 AM push notification with the next three trains, and an optional alert when your train turns late or is cancelled (once per change, not every minute it gets later). Change the server address, the time and `notify.mobile_app_YOUR_PHONE`; the steps to add it as a package are at the top of the file. For late-train, time-to-leave and service-alert automations and a from/to trip picker card, see the [Home Assistant alerts guide](docs/home-assistant-alerts.md).

## API

Each transit system has its API under `/api/<system>/`: `/api/metra/...` and `/api/cta/...` (`GET /api/systems` lists them). Metra's endpoints are also at `/api/...` as before, so existing Home Assistant sensors keep working; the tables below use those shorter paths.

All Metra endpoints read the server's in-memory copy of Metra's data. **No request to this app ever triggers a request to Metra.** A single background job polls Metra's realtime feeds, and the poll function itself refuses to run more than once every 30 seconds, whatever calls it.

Which way a train is going (`inbound`/`outbound`) is decided by geography: a train is inbound if its last stop is closer to the Loop than your station.

### Next X trains

`GET /api/next` gives the next `limit` trains at a station (1–20, default 5) in one of two ways. Stations can be ids (`PETERSON`) or names, any case: a full name, the start of one (`peterson`), or part of one (`union station`). Old names Metra has since changed work too (`ogilvie` is Chicago OTC). A name that fits more than one station returns 400 with the ids to choose from.

| Ask for | Example |
|---|---|
| Trains from one station **to** another (only trains that stop at both, with arrival times) | `/api/next?station=peterson&to=otc&limit=3` |
| Trains **toward or away from downtown** (`direction=inbound`/`to`/`downtown`, or `outbound`/`from`) | `/api/next?station=peterson&direction=inbound&limit=3` |

Times are live: `departure` (and `arrival`) is Metra's latest prediction when it has one, and `departure_scheduled` the timetable time. Each train says where its time comes from:

| `source` | `live` | Meaning |
|---|---|---|
| `live` | `true` | Metra's own prediction for this train. |
| `tracking` | `false` | Metra has the train's GPS position but no prediction; the delay is estimated from where it is. |
| `scheduled` | `false` | No live data yet (usually trains not running yet); this is the timetable time. |

Example: `curl "http://<your-server-ip>:8080/api/next?station=peterson&to=otc&limit=2"`

```json
{
  "station": {"id": "PETERSON", "name": "Peterson/Ridge"},
  "to": {"id": "OTC", "name": "Chicago OTC"},
  "direction": "inbound",
  "next_departure": "2026-11-23T09:38:12-06:00",
  "next_minutes": 4,
  "message": "Peterson/Ridge → Chicago OTC: 9:38 AM (3 min late), 10:28 AM (scheduled)",
  "realtime": true,
  "trains": [
    {"departure": "2026-11-23T09:38:12-06:00", "departure_scheduled": "2026-11-23T09:35:00-06:00",
     "minutes_until": 4, "status": "3 min late", "delay_min": 3, "live": true, "source": "live",
     "line": "UP-N", "train": "324", "destination": "Chicago OTC",
     "arrival": "2026-11-23T09:59:40-06:00", "duration_min": 21, "...": "..."},
    {"departure": "2026-11-23T10:28:00-06:00", "departure_scheduled": "2026-11-23T10:28:00-06:00",
     "minutes_until": 54, "status": "scheduled", "delay_min": null, "live": false, "source": "scheduled",
     "line": "UP-N", "train": null, "destination": "Chicago OTC",
     "arrival": "2026-11-23T10:50:00-06:00", "duration_min": 22, "...": "..."}
  ]
}
```

With `to`, `direction` in the answer says which way the trip goes, and adding a `direction` that points the other way returns 400 rather than an empty list. `train` (the train number) is only known once a train is running. With `direction` instead of `to`, there's no `to` or `arrival`, and `message` names each train's destination: "Peterson/Ridge toward downtown: 9:38 AM to Chicago OTC (3 min late), …".

### Everything else

| Endpoint | Description |
|---|---|
| `GET /healthz` | Health check. Returns 200 once any system's schedule is loaded (so CTA keeps working if Metra's site is down), otherwise 503. `systems` lists each one. |
| `GET /api/systems` | The transit systems and where their API is. |
| `GET /api/status` | Mode, feed health, schedule version, map status, history stats. |
| `GET /api/stations` | Stations with the lines that serve them. Sent with an ETag: unchanged lists cost an empty 304. |
| `GET /api/next?station=NAME&to=NAME&limit=X` | **Next X trains** from one station to another (see [Next X trains](#next-x-trains)). |
| `GET /api/next?station=NAME&direction=inbound&limit=X` | **Next X trains** toward (`inbound`) or away from (`outbound`) downtown; omit `direction` for both. |
| `GET /api/departures?station=ID&limit=5[&to=ID][&direction=inbound][&skipped=1]` | Departure board (`limit` 1–50); with `to`, only trains that later stop there. With `skipped=1`, trains that now skip the station are listed too (`skipped: true`, `skips`), not counted in `limit`; the web board shows them crossed out. |
| `GET /api/line?route=ID[&direction=inbound]` | Every train on a line still to run today (running first): where it starts and ends, next stop and delay for running trains. Used by the Map tab's line panel. |
| `GET /api/timetable?station=ID[&to=ID]` | Every train still to come today (until 3 AM, the end of Metra's service day), with live times where available. |
| `GET /api/destinations?station=ID` | Stations reachable on a direct train, in line order, with the shortest ride time and direction. |
| `GET /api/trains[?to=ID[&from=ID]]` | Train positions (live, or estimated from the schedule). With `to`, only trains that will still stop there; with `from` too, only those running from `from` toward `to`. |
| `GET /api/alerts` | Active service alerts (`schedule_change` marks ones that change the timetable). |
| `GET /api/settings` / `PUT /api/settings` | Commute profile shared by all devices: `home_station`, `home_dest`, `work_station`, `switch_time`, `work_days` (Monday = 0), plus `leg` (which trip applies now). |
| `GET /api/now?limit=5` | The board for right now (see Home Assistant above). |
| `GET /api/home?limit=5` / `GET /api/work?limit=5` | Home and work boards. |
| `GET /api/commute?from=NAME&to=NAME&limit=3` | Commute summary for Home Assistant (ids or names, `limit` 1–20). |
| `GET /api/lines` | GeoJSON of every line. |
| `GET /api/history/station?station=ID&days=30` | On-time %, average and worst delay, and cancellations per scheduled departure. |
| `GET /api/history/days?days=90[&routes=BNSF,UP-N]` | On-time %, late and cancelled trains day by day, the worst days, and totals (from the daily summaries). |
| `GET /api/history/train?route=BNSF&train=1200&days=90` | One train day by day: minutes late at its last stop, worst delay, cancelled. |
| `GET /api/history/alerts?days=30` | Every alert seen. |
| `GET /api/history/export.csv?days=30[&end=YYYY-MM-DD]` | Raw history as CSV (see "Exports"). |
| `GET /api/history/positions.csv?days=1[&end=YYYY-MM-DD]` | Saved train positions as CSV: service date, trip, train number, time, latitude, longitude, Metra's vehicle number (see "Exports"). |
| `GET /api/locate?lat=&lon=[&accuracy=&heading=&speed=]` | Which running train is at this location: up to 4 `candidates` and `confidence` `high`, `low` or `none` (see "Find my train"). Metres and metres a second; `heading` in degrees from north. Not stored or logged. |
| `GET /api/stop-alerts` | This device's stop alerts, its timing settings and its own ntfy topic (`subscribe`). All stop-alert calls need the device's id in an `X-Device-Id` header; a new id gets a new topic. |
| `POST /api/stop-alerts` | `{"trip_id": ..., "stop_index": N}`: alert before stop number `N` of that train (as listed by `/api/trip`; not the first). For a running CTA train: `{"trip_id": "cta:<run>", "station_id": ...}`. A train can have alerts at several stops; asking again for a stop that has one replaces it. Sends a confirmation to the device's topic; `confirmation` is `"sent"` or why it wasn't. |
| `PUT /api/stop-alerts/{id}` | Settings for that one alert only (same fields as `/settings`); `{"reset": true}` goes back to the device's. |
| `DELETE /api/stop-alerts/{id}` | Cancel one. |
| `PUT /api/stop-alerts/settings` | `{"alerts": ["previous", "stops", "minutes", "arrived"], "stops": 1-10, "minutes": 1-30, "delays": true}` for this device: any of the four alerts, and delay updates. (The first version's `"when"` is still accepted.) |
| `PUT /api/stop-alerts/commute` | `{"leave_morning": "07:10", "leave_evening": "17:05", "walk_home": 1-90, "walk_work": 1-90, "line_news": true}` for this device; `null` turns a leave-now time off. |
| `POST /api/stop-alerts/new-topic` | Give this device a new topic. |
| `POST /api/stop-alerts/test` | Send a test notification. |
| `GET /api/docs` | Interactive API docs (served by this server). |

### CTA (`/api/cta/...`)

The CTA 'L' side is kept apart from Metra: CTA station ids (e.g. `40380` Clark/Lake, listed at `/api/cta/stations`), its own home/work in `/config/cta-settings.json`, and its schedule cache in `/config/cta`. Unlike Metra, Train Tracker is only asked when someone is looking, each answer is reused for 30 s, and the server stops at 80,000 requests a day (CTA's limit is 100,000), falling back to the schedule. 4,000 of those are kept for the history recorder, and the day's count survives a restart. If CTA doesn't answer within 8 seconds, boards show the schedule, and CTA isn't asked again for 30 seconds. The key goes in the request address, as CTA requires; it is blanked out of the logs.

| Endpoint | What it returns |
|---|---|
| `/api/cta/arrivals?station=40380[&to=41320][&limit=4]` | Next trains, one group per line and direction (southbound Green trains to Ashland/63rd and Cottage Grove share a group). Live, or from the schedule. With `to`: only trains going there, with an estimated arrival. |
| `/api/cta/timetable?station=40380` | How often trains come today (AM rush, midday, PM rush, evening, late night), first and last train. |
| `/api/cta/trains` | Every L train's position, heading and next stop. |
| `/api/cta/follow?run=409` | One train's remaining stops. Only runs in the latest positions are looked up; others get 404 without asking CTA. |
| `/api/cta/alerts` | CTA alerts for L lines and stations (bus-only alerts left out). |
| `/api/cta/lines`, `/api/cta/stations` | Lines with colours and track shapes; stations. |
| `/api/cta/settings` (GET/PUT), `/api/cta/now` | CTA home/work and the board for right now. |
| `/api/cta/follow?run=409` → `passed` | Stations the train already left, with the time it was seen there (`tracked`) or estimated from the schedule (`estimated`), and its delays today. |
| `/api/cta/history/station?station=40380[&days=30]` | How regular each line/direction has been, per day type and hour. |
| `/api/cta/history/delays[?days=7&route=G]` | Trains CTA flagged as delayed: totals per line and each delay (where, when, how long). |
| `/api/cta/history/export.csv[?days=30][&end=YYYY-MM-DD][&station=40380]` | Recorded departures as CSV (see "Exports"). |
| `/api/cta/status` | Schedule version, last live data, requests used today. |

**CTA history** (`/config/cta-history.db`, kept for `CTA_HISTORY_DAYS`, default 90, needs the CTA key). CTA doesn't say how many minutes late an L train is, and L trains aren't tied to timetable trips, so "on time" for the L means *trains came as often as scheduled*. Every 30 s the server checks train positions (about 2,900 requests a day); when a train moves on from a station, that's a departure, saved with the gap since the previous train in the same line and direction and the scheduled gap at that time. A gap more than twice the scheduled one and at least 5 minutes longer is a **long wait**. Each board group then gets, once there are 5+ days of data, "92% on time · every 7 min (scheduled 6) · longest wait 18 min · 2 delays this week" for that time of day and kind of day. Trains CTA flags as delayed (stopped moving) are logged with where and how long.

### Exports

The CSV exports are streamed a chunk at a time, oldest row first, and one download holds at most `EXPORT_MAX_ROWS` rows (250,000 by default: about 5 days of CTA history, or several weeks of Metra's). If more rows match, you get the **newest** ones, and the response says so in its headers:

| Header | Meaning |
|---|---|
| `X-Export-Total-Rows` | Rows that matched. |
| `X-Export-Rows` | Rows in this download. |
| `X-Export-Truncated` | `true` if rows were left out. |

To get the rest, ask again with an earlier `end` (the last day to include), a smaller `days`, or for CTA one `station`. For example, a month of CTA history a week at a time: `...export.csv?days=7&end=2026-11-07`, then `&end=2026-10-31`, and so on.

CTA data is used under CTA's Developer License Agreement: "Data provided by CTA. Not affiliated with or endorsed by CTA."

## Development

```sh
pip install --require-hashes -r requirements-lock.txt && pip install -r requirements-dev.txt
CONFIG_DIR=./config ALLOWED_HOSTS=localhost uvicorn app.main:app --reload --port 8080
ruff check . && mypy            # lint and type checks (CI runs them too)
pytest                          # unit tests (synthetic GTFS + GTFS-RT)
METRA_LIVE_TESTS=1 pytest       # also parse Metra's real static feed
```

`requirements-lock.txt` pins every package (direct and indirect) with its file hashes. After changing `requirements.txt`, regenerate it with [pip-tools](https://pip-tools.readthedocs.io/):

```sh
pip-compile --generate-hashes --allow-unsafe --strip-extras --no-emit-index-url --output-file=requirements-lock.txt requirements.txt
```

**Branches and builds:** work happens on `feature/…` branches, which don't run GitHub Actions; run the tests locally before pushing. Merging into `main` runs the tests once and publishes the Docker image the server pulls. Pull requests run the tests only, and docs-only changes don't run anything.

## Credits

Schedule and realtime data are provided by Metra. This project is not affiliated with Metra. The map uses [MapLibre GL JS](https://maplibre.org/) (BSD-3) and [Protomaps](https://protomaps.com) basemaps (© OpenStreetMap contributors), both vendored. Optional online backgrounds come from [OpenFreeMap](https://openfreemap.org) / OpenMapTiles (© OpenStreetMap contributors) and Esri World Imagery, and the rail overlay from OpenRailwayMap (CC-BY-SA).
