# Next Stop API: Home Assistant alerts guide

Nov 23, 2026

## Overview

For train alerts, poll one endpoint, `GET /api/next`, from a Home Assistant REST sensor about once a minute. Then trigger automations on its `status`, `delay_min`, `cancelled` and `minutes_until` fields.

The API is plain JSON over HTTP on your Next Stop server: `http://YOUR-SERVER:8080` (or whatever port you mapped). It has no login and no API key, so Home Assistant must be on the same network or Tailscale. Every Metra endpoint is also at `/api/metra/...`; the shorter `/api/...` paths below are the same thing.

The data is at most about 30 seconds old. The server polls Metra every 30 seconds in the background, and your requests only read the server's copy. Polling every 60 seconds therefore costs Metra nothing and misses nothing that matters.

| You want | Use |
| --- | --- |
| Next X trains from one station to another | `/api/next?station=peterson&to=otc&limit=3` |
| Next X trains toward or away from downtown | `/api/next?station=peterson&direction=inbound&limit=3` |
| The right trip for the time of day (home → work in the morning, work → home after the switch time) | `/api/now` |
| Same trains as `/api/next?…&to=`, with a `next_status` shortcut | `/api/commute?from=peterson&to=otc` |
| Service alerts (construction, extra service, delays) | `/api/alerts` |
| Station ids | `/api/stations` |
| Every endpoint, tryable in a browser | `/api/docs` |

## Next X trains: /api/next

`/api/next` returns the next `limit` trains at a station, soonest first, either to a given station or toward/away from downtown.

| Parameter | Required | Values | Notes |
| --- | --- | --- | --- |
| `station` | Yes | Id or name: `PETERSON`, `peterson`, `Peterson/Ridge` | Where you board. |
| `to` | No | Id or name: `OTC`, `otc`, `ogilvie`, `union station` | Only trains that stop here later. Adds `arrival` times. |
| `direction` | No | `inbound` / `to` / `downtown`, or `outbound` / `from` | Leave out for both directions. With `to`, it isn't needed. |
| `limit` | No | 1–20, default 5 | How many trains (your X). |

**Station to station:** `/api/next?station=peterson&to=otc&limit=3`. Only trains that stop at both stations are counted, so expresses that skip your stop are left out.

**Toward or away from downtown:** `/api/next?station=peterson&direction=inbound&limit=3`. "Downtown" is decided by geography: a train is inbound if it ends up closer to the Loop than your station.

Names ignore case and punctuation, and can be a full name, its start (`peterson`), part of it (`union station`), or an old name (`ogilvie`). Ids from `/api/stations` never change meaning, so prefer them in Home Assistant.

The top level of the answer:

| Field | Example | Meaning |
| --- | --- | --- |
| `station` | `{"id": "PETERSON", "name": "Peterson/Ridge"}` | The station you asked about. |
| `to` | `{"id": "OTC", "name": "Chicago OTC"}` | Only when you sent `to`. |
| `direction` | `inbound` | The trip's direction, or `both`. |
| `trains` | list | The next `limit` trains (see the next section). |
| `next_departure` | `2026-11-23T11:30:59-06:00` | Live departure of the first train that isn't cancelled. |
| `next_minutes` | `49` | Minutes until it leaves. |
| `message` | `Peterson/Ridge → Chicago OTC: 11:30 AM (3 min late), 12:28 PM (scheduled)` | Ready to send as a notification. |
| `realtime` | `true` | `false` means Metra's live feed is down, so every time is the timetable's. |
| `generated_at` | `2026-11-23T10:41:58-06:00` | When the answer was made. |

Errors come back with a `detail` message:

| Code | When |
| --- | --- |
| 400 | The name matches several stations (`lake forest`). `options` lists the ids to use. |
| 400 | `station` and `to` are the same station. |
| 400 | `direction` points away from `to`. The message says which direction to use. |
| 404 | Unknown station. |
| 503 | The server has just started and is still loading the schedule (a few seconds). |

## What a train looks like

Each entry in `trains` is one departure, and its `departure` is already the live time whenever Metra has one. Check `source` (or `live`) to know whether to trust it as live.

| `source` | `live` | `tracking` | Where the time comes from |
| --- | --- | --- | --- |
| `live` | `true` | `false` | Metra's own prediction for this train. |
| `tracking` | `false` | `true` | Metra has the train's GPS position but sent no prediction; the delay is estimated from where it is. |
| `scheduled` | `false` | `false` | No live data, usually because the train isn't running yet. Timetable time. |

Trains typically switch from `scheduled` to `live` once they start their run, so the first train or two are live and later ones are scheduled.

| Field | Example | Meaning |
| --- | --- | --- |
| `departure` | `2026-11-23T11:30:59-06:00` | When it leaves your station: live if available, else scheduled. |
| `departure_scheduled` | `2026-11-23T11:28:00-06:00` | Timetable departure. |
| `minutes_until` | `49` | Minutes until `departure` (never negative). |
| `status` | `3 min late` | Human-readable; see the values below. |
| `delay_min` | `3` | Minutes late (negative = early). `null` when there's no live data. |
| `live` / `source` / `tracking` | `true` / `live` / `false` | See the table above. |
| `cancelled` | `false` | `true` if Metra cancelled it. |
| `delay_reason` | `Weather` | From a Metra alert about this train or its line, else `null`. |
| `direction` | `inbound` | Toward (`inbound`) or away from (`outbound`) downtown. |
| `line` / `line_name` | `UP-N` / `Union Pacific North` | The line. |
| `train` | `330` | Train number. Only known once the train is running, else `null`. |
| `destination` / `final_stop` | `Chicago OTC` | Where the train ends. |
| `final_arrival` / `final_arrival_scheduled` | ISO times | Arrival at the end of the line, live and timetable. |
| `arrival` / `arrival_scheduled` | `2026-11-23T11:49:40-06:00` | Arrival at your `to` station (only with `to`). |
| `duration_min` | `19` | Ride time to `to` (only with `to`). |
| `history` | object or `null` | After 5+ days of data: `on_time_pct`, `avg_delay_min`, `worst_delay_min`, `cancelled`, `observations`, `days` for this train at your station. |

All times are ISO 8601 in Chicago time with the offset, so Home Assistant's `as_datetime` and `device_class: timestamp` read them directly.

`status` is always one of these, so automations can match on it:

| `status` | When |
| --- | --- |
| `on time` | Live, under 1 minute late or early. |
| `N min late` | Live, 1 or more minutes late (`5 min late`). |
| `N min early` | Live, running early. |
| `about N min late` | GPS estimate (`source: tracking`). |
| `on time (GPS)` | GPS estimate, on time. |
| `scheduled` | No live data. |
| `cancelled` | Cancelled. |

Metra counts under 6 minutes late as on time, and the app colors 1–5 minutes amber and 6+ red. A threshold of `delay_min >= 6` matches Metra's own idea of late.

## Other endpoints for alerts

### /api/commute: the same trains, with a status shortcut

`/api/commute?from=peterson&to=otc&limit=3` returns the same trains as `/api/next?station=peterson&to=otc`, under `trips` instead of `trains`. It also has `next_status`: the `status` of the first train that isn't cancelled. That makes a handy sensor state to trigger on. `limit` is 1–20, default 3. Leave out `from` and `to` (`/api/commute?limit=3`) and it follows your commute like `/api/now` does, in this same shape (404 when there's no commute trip, e.g. at the weekend).

### /api/now: the trip for right now

`/api/now?limit=3` picks the trip from your commute settings (⚙ Settings in the app): home → work before the switch time on workdays, work → home after it, otherwise the home board. `leg` says which: `to_work`, `to_home` or `home`.

It returns the app's raw board format, so it differs from `/api/next`:

- Trains are in `departures`, not `trains`.
- Times are Unix seconds, not ISO: `time` (live or scheduled departure), `scheduled`, `arrival`, `final_arrival`.
- `delay` is in seconds; `live`, `tracking`, `cancelled`, `delay_reason`, `train` and `route_short` (the line) are as above.
- There is no `status` or `message`.

In Home Assistant, `as_datetime(x.time)` turns a time into a datetime, and `x.delay // 60` gives minutes. For a single fixed trip, `/api/next` is easier. Use `/api/now` when you want one sensor that follows the commute through the day.

### /api/alerts: Metra service alerts

`/api/alerts` returns a list of Metra's active alerts:

| Field | Example | Meaning |
| --- | --- | --- |
| `id` | `DevAPI-B1DE6EFD-…` | Stable while the alert is active. Use it to notify once per alert. |
| `header` | `UPN - Northwestern Football Weekend Service` | One-line summary. |
| `description` | text | The full alert. |
| `url` | link | Metra's page for it. |
| `cause` / `effect` | `WEATHER` / `SIGNIFICANT_DELAYS` | GTFS codes; Metra often sends `UNKNOWN_CAUSE` / `UNKNOWN_EFFECT`. |
| `schedule_change` | `true` | Trains won't match the timetable: extra service, closures, expresses. The app's **Schedule change** tag. |
| `routes` | `[{"id": "UP-N", …}]` | Lines it's about. Empty = system-wide. |
| `stops` | `["Kedzie"]` | Stations it names, if any. |

To get only your line, filter on `routes`: keep alerts whose `routes` contains `UP-N`, plus system-wide ones with an empty `routes`.

## Home Assistant setup: REST sensors

One `rest:` block gives you sensors for the next train and for your line's alerts. Add it to `configuration.yaml` (or a package file), replace `YOUR-SERVER`, the stations and `UP-N`, then restart Home Assistant.

```yaml
rest:
  # Your trip: the next 3 trains Peterson -> OTC.
  - resource: "http://YOUR-SERVER:8080/api/next?station=PETERSON&to=OTC&limit=3"
    scan_interval: 60
    timeout: 10
    sensor:
      - name: "Metra next train"
        unique_id: metra_next_train
        device_class: timestamp
        value_template: "{{ value_json.next_departure }}"
        json_attributes:
          - trains
          - message
          - next_minutes
          - realtime
      - name: "Metra next train status"
        unique_id: metra_next_train_status
        value_template: "{{ value_json.trains[0].status if value_json.trains else 'none' }}"
      - name: "Metra next train delay"
        unique_id: metra_next_train_delay
        unit_of_measurement: "min"
        value_template: "{{ value_json.trains[0].delay_min or 0 if value_json.trains else 0 }}"
    binary_sensor:
      - name: "Metra next train live"
        unique_id: metra_next_train_live
        value_template: "{{ value_json.trains[0].live if value_json.trains else false }}"

  # Service alerts for your line (UP-N) and system-wide ones, every 5 minutes.
  - resource: "http://YOUR-SERVER:8080/api/alerts"
    scan_interval: 300
    timeout: 10
    sensor:
      - name: "Metra line alerts"
        unique_id: metra_line_alerts
        value_template: >
          {% set ns = namespace(n=0) %}
          {% for a in value_json if not a.routes or 'UP-N' in a.routes | map(attribute='id') | list %}
            {% set ns.n = ns.n + 1 %}
          {% endfor %}
          {{ ns.n }}
      - name: "Metra line alert headlines"
        unique_id: metra_line_alert_headlines
        value_template: >
          {% set ns = namespace(h=[]) %}
          {% for a in value_json if not a.routes or 'UP-N' in a.routes | map(attribute='id') | list %}
            {% set ns.h = ns.h + [a.header] %}
          {% endfor %}
          {{ (ns.h | join(' | '))[:250] if ns.h else 'none' }}
```

What you get, with values from a test run against the live API:

| Entity | Example state | Use it for |
| --- | --- | --- |
| `sensor.metra_next_train` | `2026-11-23T11:31:17-06:00` | Departure time; attributes hold all 3 trains and the `message`. |
| `sensor.metra_next_train_status` | `3 min late` | Triggering on late or cancelled. |
| `sensor.metra_next_train_delay` | `3` (min) | Numeric thresholds and graphs. |
| `binary_sensor.metra_next_train_live` | `on` | Whether the time is Metra's live prediction. |
| `sensor.metra_line_alerts` | `4` | Count of alerts for your line plus system-wide ones. |
| `sensor.metra_line_alert_headlines` | `Metra 2026 Holiday Trains \| …` | Alert titles, joined, up to 250 characters (Home Assistant's state limit). |

A second trip, such as the ride home, is another `- resource:` entry with the stations swapped and different names. For direction instead of a destination, use `?station=PETERSON&direction=inbound&limit=3`; the fields are the same, minus `arrival`.

The status, delay and live sensors look at the first train only, cancelled or not. That's deliberate: a cancelled first train is exactly what you want to hear about.

## Alert automations

Four automations cover the usual alerts, all built on the sensors above:

1. **Morning summary:** at 6:45 on weekdays, the next three trains with live times.
2. **Late or cancelled:** when the next train goes 6+ min late or is cancelled, during your commute window.
3. **Time to leave:** when the next train's live departure is 15 minutes away. Set 15 to your walk time.
4. **New service alert:** when a new alert appears for your line or the whole system.

Replace `notify.mobile_app_YOUR_PHONE` with your phone's notify action (Developer tools → Actions, search "notify"), and adjust the times. This uses Home Assistant's current syntax (`triggers:` / `actions:`, 2024.10 and later).

```yaml
automation:
  # 1. Weekday morning: the next three trains, with live times.
  - id: metra_morning_summary
    alias: "Metra: morning trains"
    triggers:
      - trigger: time
        at: "06:45:00"
    conditions:
      - condition: time
        weekday: [mon, tue, wed, thu, fri]
    actions:
      - action: homeassistant.update_entity
        target:
          entity_id: sensor.metra_next_train
      - delay: "00:00:03"
      - action: notify.mobile_app_YOUR_PHONE
        data:
          title: "Metra to work"
          message: "{{ state_attr('sensor.metra_next_train', 'message') }}"

  # 2. Your next train turns 6+ min late, or is cancelled, during the commute.
  - id: metra_train_problem
    alias: "Metra: next train late or cancelled"
    triggers:
      - trigger: numeric_state
        entity_id: sensor.metra_next_train_delay
        above: 5
      - trigger: state
        entity_id: sensor.metra_next_train_status
        to: "cancelled"
    conditions:
      - condition: time
        after: "06:00:00"
        before: "09:30:00"
        weekday: [mon, tue, wed, thu, fri]
    actions:
      - action: notify.mobile_app_YOUR_PHONE
        data:
          title: "Metra delay"
          message: >
            {% set t = state_attr('sensor.metra_next_train', 'trains')[0] %}
            {{ t.line }} {{ t.train or '' }} ({{ as_timestamp(t.departure_scheduled) | timestamp_custom('%-I:%M %p') }}):
            {{ t.status }}{{ ' - ' ~ t.delay_reason if t.delay_reason else '' }}.
            {% if not t.cancelled %}Now leaving {{ as_timestamp(t.departure) | timestamp_custom('%-I:%M %p') }}.{% endif %}

  # 3. Time to leave: the next train's live departure is 15 minutes away.
  - id: metra_time_to_leave
    alias: "Metra: time to leave"
    triggers:
      - trigger: template
        value_template: "{{ state_attr('sensor.metra_next_train', 'next_minutes') | int(99) <= 15 }}"
    conditions:
      - condition: time
        after: "06:00:00"
        before: "09:30:00"
        weekday: [mon, tue, wed, thu, fri]
    actions:
      - action: notify.mobile_app_YOUR_PHONE
        data:
          title: "Leave for the train"
          message: >
            {% set t = state_attr('sensor.metra_next_train', 'trains') | rejectattr('cancelled') | first %}
            {{ t.line }} leaves in {{ t.minutes_until }} min at {{ as_timestamp(t.departure) | timestamp_custom('%-I:%M %p') }}
            ({{ t.status }}{{ ', live' if t.live else ', timetable time' }}).

  # 4. A new alert for your line (or system-wide).
  - id: metra_new_alert
    alias: "Metra: new service alert"
    triggers:
      - trigger: state
        entity_id: sensor.metra_line_alerts
    conditions:
      - condition: template
        value_template: >
          {{ trigger.from_state.state not in ['unknown', 'unavailable']
             and trigger.to_state.state | int(0) > trigger.from_state.state | int(0) }}
    actions:
      - delay: "00:00:02"
      - action: notify.mobile_app_YOUR_PHONE
        data:
          title: "Metra alert"
          message: "{{ states('sensor.metra_line_alert_headlines') }}"
```

Notifications from a test run against the live API (times in your local time in Home Assistant):

| Automation | Notification |
| --- | --- |
| Morning summary | Peterson/Ridge → Chicago OTC: 11:31 AM (3 min late), 12:28 PM (scheduled), 1:28 PM (scheduled) |
| Late or cancelled | UP-N 330 (11:28 AM): 7 min late - Weather. Now leaving 11:35 AM. |
| Time to leave | UP-N leaves in 15 min at 11:31 AM (3 min late, live). |
| New service alert | Metra 2026 Holiday Trains |

The late/cancelled row shows a 7-minute delay with a reason for illustration; the test train was 3 min late, below the threshold.

How each one behaves:

- **Late or cancelled** fires once when the delay crosses 5 minutes, not again as it grows. To hear about a rising delay, add a second trigger `above: 14`.
- **Time to leave** fires once as the next train comes within 15 minutes. If the train is delayed past that point, it fires again when the new time gets close.
- **New service alert** fires only when the count goes up, not when alerts expire, and not after a Home Assistant restart. For timetable changes only (extra service, closures, expresses), add `and a.schedule_change` to both templates' `if`.

## A trip picker on your dashboard

Yes, the API lists stations, so you can build a dashboard where you pick "from" and "to" and see the live trains. Two endpoints feed the pickers:

| Endpoint | Returns | Example entry |
| --- | --- | --- |
| `/api/stations` | All 239 stations, A–Z by id. Changes only with Metra's schedule. | `{"id": "PETERSON", "name": "Peterson/Ridge", "lat": 41.99, "lon": -87.68, "routes": ["UP-N"]}` |
| `/api/destinations?station=PETERSON` | Stations you can reach on a direct train from that one, with the shortest ride. Takes an id, not a name. | `{"id": "RAVENSWOOD", "minutes": 4, "direction": "inbound"}` |

Station names are unique (the two Lake Forests are "Lake Forest (MD-N)" and "Lake Forest (UP-N)"), and `/api/next` accepts a name exactly as listed. A dropdown can therefore show names and pass the chosen one straight to the API.

How the pieces fit:

1. Two dropdown helpers, **Metra from** and **Metra to**.
2. At startup, an automation fills **from** with every station name.
3. When **from** changes, another fills **to** with only the stations reachable from it: toward downtown first, nearest first. Your previous choice is kept if it's still there.
4. A REST sensor builds its URL from the two dropdowns (`resource_template`), so it always shows the picked trip.
5. A dashboard card shows the dropdowns and a table of the next 5 trains.

This needs Home Assistant 2024.10 or later (`rest_command` responses and the `triggers:` / `actions:` syntax). Add it to `configuration.yaml` and replace `YOUR-SERVER`:

```yaml
input_select:
  metra_from:
    name: "Metra from"
    icon: mdi:train
    options: ["Peterson/Ridge"]  # replaced from the API at startup
  metra_to:
    name: "Metra to"
    icon: mdi:map-marker
    options: ["Chicago OTC"]  # replaced with stations reachable from "from"

rest_command:
  metra_stations:
    url: "http://YOUR-SERVER:8080/api/stations"
  metra_destinations:
    url: "http://YOUR-SERVER:8080/api/destinations?station={{ station }}"

rest:
  - resource_template: >-
      http://YOUR-SERVER:8080/api/next?station={{ states('input_select.metra_from') | urlencode }}&to={{ states('input_select.metra_to') | urlencode }}&limit=5
    scan_interval: 60
    timeout: 10
    sensor:
      - name: "Metra trip"
        unique_id: metra_trip
        device_class: timestamp
        value_template: "{{ value_json.next_departure }}"
        json_attributes:
          - trains
          - message
          - next_minutes
          - realtime

automation:
  # Fill "from" with every station, at startup and once a night.
  - id: metra_load_stations
    alias: "Metra: load stations"
    triggers:
      - trigger: homeassistant
        event: start
      - trigger: time
        at: "03:30:00"
    actions:
      - action: rest_command.metra_stations
        response_variable: resp
      - action: input_select.set_options
        target:
          entity_id: input_select.metra_from
        data:
          options: "{{ resp.content | map(attribute='name') | sort | list }}"
      - action: automation.trigger
        target:
          entity_id: automation.metra_load_destinations

  # When "from" changes, offer only stations with a direct train from it.
  - id: metra_load_destinations
    alias: "Metra: load destinations"
    mode: restart
    triggers:
      - trigger: state
        entity_id: input_select.metra_from
    actions:
      - action: rest_command.metra_stations
        response_variable: stations
      - variables:
          from_id: >
            {{ stations.content | selectattr('name', 'eq', states('input_select.metra_from'))
               | map(attribute='id') | first }}
      - action: rest_command.metra_destinations
        data:
          station: "{{ from_id }}"
        response_variable: dests
      - variables:
          names: >
            {% set ns = namespace(out=[]) %}
            {% for d in (dests.content | selectattr('direction', 'eq', 'inbound') | sort(attribute='minutes') | list)
                      + (dests.content | rejectattr('direction', 'eq', 'inbound') | sort(attribute='minutes') | list) %}
              {% set ns.out = ns.out + (stations.content | selectattr('id', 'eq', d.id) | map(attribute='name') | list) %}
            {% endfor %}
            {{ ns.out }}
          keep: "{{ states('input_select.metra_to') }}"
      - action: input_select.set_options
        target:
          entity_id: input_select.metra_to
        data:
          options: "{{ names }}"
      - if:
          - condition: template
            value_template: "{{ keep in names }}"
        then:
          - action: input_select.select_option
            target:
              entity_id: input_select.metra_to
            data:
              option: "{{ keep }}"

  # Refresh the trains as soon as the trip changes, instead of waiting up to a minute.
  - id: metra_trip_changed
    alias: "Metra: trip changed"
    triggers:
      - trigger: state
        entity_id: [input_select.metra_from, input_select.metra_to]
    actions:
      - delay: "00:00:01"
      - action: homeassistant.update_entity
        target:
          entity_id: sensor.metra_trip
```

Then add this card to a dashboard (Edit dashboard → Add card → Manual):

```yaml
type: vertical-stack
cards:
  - type: entities
    title: Metra
    entities:
      - input_select.metra_from
      - input_select.metra_to
  - type: markdown
    content: |
      {% set trains = state_attr('sensor.metra_trip', 'trains') or [] -%}
      {% if not trains -%}
      No upcoming trains.
      {%- else -%}
      | Leaves | In | Status | Arrives |
      |:--|:--|:--|:--|
      {% for t in trains -%}
      {% set m = t.minutes_until -%}
      | {{ '~~' if t.cancelled }}{{ as_timestamp(t.departure) | timestamp_custom('%-I:%M %p') }}{{ '~~' if t.cancelled }}{{ ' 🟢' if t.live }} | {{ (m // 60 ~ ' hr ' if m >= 60 else '') ~ (m % 60) ~ ' min' }} | {{ t.status }} | {{ as_timestamp(t.arrival) | timestamp_custom('%-I:%M %p') }} |
      {% endfor %}
      🟢 live time from Metra · {{ trains[0].line }}
      {%- endif %}
```

The card's table, rendered against the live API for Peterson/Ridge → Chicago OTC (the second row shows how a cancelled train looks):

| Leaves | In | Status | Arrives |
| :-- | :-- | :-- | :-- |
| 11:30 AM 🟢 | 39 min | 2 min late | 11:49 AM |
| ~~12:28 PM~~ | 1 hr 37 min | cancelled | 12:50 PM |
| 1:28 PM | 2 hr 37 min | scheduled | 1:50 PM |

The card always uses the picked trip, so the alert automations above can stay on their own fixed sensor. If you'd rather have alerts follow the dropdowns, point them at `sensor.metra_trip`.

Other data that can dress up a UI: `/api/status` lists each line with its official `color`, `long_name` and Metra page `url`, and `/api/lines` gives every line's track shape as GeoJSON for a map card.

## Tips and troubleshooting

- **Try every URL in a browser first.** If `http://YOUR-SERVER:8080/api/next?station=PETERSON&to=OTC&limit=3` shows JSON on your phone, Home Assistant can read it too. `/api/docs` lets you try each endpoint with a form.
- **Use ids in Home Assistant.** `PETERSON` and `OTC` always mean the same station; names are for typing by hand. Look ids up at `/api/stations`.
- **Poll every 60 seconds.** Faster gains nothing, since the server refreshes from Metra every 30 seconds. Alerts change slowly, so 300 seconds is enough there.
- **Live data down.** When Metra's feed fails, `realtime` is `false` and every train is `scheduled`. A template binary sensor on `state_attr('sensor.metra_next_train', 'realtime')` can warn you that the times aren't live.
- **Server restarts.** For a few seconds after the server starts, the API answers 503 while the schedule loads. The sensors go `unavailable` and come back on the next poll, and the alert automation's condition ignores that.
- **Time to leave fires once per train.** After your train leaves, the next one becomes "next train" and fires the reminder again when it's 15 minutes out. Narrow the time window to the train you usually take if that's too many.
- **Train numbers.** `train` is `null` until a train is running, because Metra only reports the number then. Use `line` and the scheduled time to name a train instead.
- **Headlines are cut at 250 characters,** Home Assistant's limit for a sensor state. Tap through to Metra's alerts page or the app's 🔔 bell for the full text.
- **No login.** Anyone who can reach the server can read the API, so keep it on your home network or Tailscale; don't port-forward it.
