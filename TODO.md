# Still to do

## Check in real use

Map:

- [ ] Labels, icons and light/dark look right on the self-hosted map, and the file size is reasonable.
- [ ] 3D buildings: heights look right, there's no hard edge when the map is tilted, the 40% default isn't too see-through, and the phone keeps up.
- [ ] The online backgrounds (OpenFreeMap streets, Esri satellite) and the OpenRailwayMap tracks load.
- [ ] Trains sit on their line, and so do the estimated positions in schedule-only mode, especially on the ME and RI branches.

Boards and alerts:

- [ ] The app opens on the right trip morning and evening, and flips by itself if it's open at the switch time.
- [ ] A late train's prediction matches Metra's own app.
- [ ] The "90% on time" lines look sensible after a week of data.
- [ ] The **Schedule change** tag. It goes by the wording of the alert, so note any it gets wrong.
- [ ] An elevator alert at your own station. It only works if Metra names the station, not just the line.
- [ ] After a week, the log shows "Weekly schedule check", then "Schedule unchanged" or "Now using schedule …".
- [ ] `history.db` stays at a sensible size now that it also holds train positions (expect about 1.5 MB a weekday).

Notifications:

- [ ] Stop alerts on a real ride: do "Stop before" and "Minutes" match when the train gets there?
- [ ] A delay update, **Change** on one alert, a CTA alert, Leave now on a workday, and Line news.
- [ ] Home Assistant instead of ntfy: make a long-lived token, set both variables, pick the phone, send a test.

Phone and tablet:

- [ ] Find my train, both out on the line and standing in Union Station or OTC.
- [ ] Install the app from the https address; check the icon and the launch colours in light mode.
- [ ] Open it in flight mode after opening it once on https.
- [ ] The wall display on the real tablet.
- [ ] Cloudflare Access: Settings shows your email and Sign out, a friend starts with an empty commute and their own topic, and the installed app keeps its icon and name.

## Server and Home Assistant

- [ ] If the Unraid template still has `STATIC_CHECK_INTERVAL=300`, change it to `3600` or clear it.
- [ ] Add `docs/home-assistant.yaml` as a package, with the phone's notify service, time and weekdays, and run it once by hand.

## Ideas

- [ ] CTA buses. They need a separate Bus Tracker key (ctabustracker.com → My Account → Developer API).

## Known limit

On the Brown, Orange, Pink, Purple and Yellow lines, the stops an L train has already passed only go back to where its sign last changed. A Kimball train shows its stops since the Loop.
