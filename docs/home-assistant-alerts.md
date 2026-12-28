# Home Assistant guide

Start with [`home-assistant.yaml`](home-assistant.yaml). It's a package with two sensors that follow your commute, a weekday morning notification, and one for when your train turns late or is cancelled. The steps are at the top of the file. This page explains the data behind it and adds a few more automations.

Replace `YOUR-SERVER` with your server's address throughout, and `notify.mobile_app_YOUR_PHONE` with your phone's notify action (Developer tools → Actions). The automations need Home Assistant 2024.10 or later.

## The train endpoints

| Endpoint | Trains |
| --- | --- |
| `/api/commute?limit=3` | Your commute of the moment: to work before the switch time, home after it. 404 when there's no commute, such as at the weekend. |
| `/api/commute?from=PETERSON&to=OTC&limit=3` | One fixed trip. |
| `/api/next?station=PETERSON&to=OTC&limit=3` | The same trip, by the other endpoint. |
| `/api/next?station=PETERSON&direction=inbound` | Every train toward downtown (`inbound`) or away from it (`outbound`). |

`limit` goes up to 20. Stations can be ids or names in any case, whole or in part (`peterson`, `union station`), but use ids in Home Assistant, from `/api/stations`. A train counts as inbound if it ends up closer to the Loop than your station.

The server asks Metra for new data every 30 seconds whatever you do, and your requests read its copy, so polling once a minute is plenty.

Both answers have:

| Field | Meaning |
| --- | --- |
| `message` | Ready to send: `Peterson/Ridge → Chicago OTC: 11:30 AM (3 min late), 12:28 PM (scheduled)`. |
| `next_departure`, `next_minutes` | The first train that isn't cancelled. |
| `next_status` | Its `status` (`/api/commute` only). |
| `trips` or `trains` | The trains, soonest first: `trips` in `/api/commute`, `trains` in `/api/next`. |
| `realtime` | `false` when Metra's live feed is down, so every time is the timetable's. |

An error has a `detail` message: 400 if a name fits several stations (`options` lists them) or the direction points away from `to`, 404 for an unknown station, and 503 for the few seconds after a start while the schedule loads.

## What a train looks like

| Field | Example | Meaning |
| --- | --- | --- |
| `departure`, `departure_scheduled` | `2026-11-23T11:30:59-06:00` | When it leaves your station, and when the timetable says. |
| `minutes_until` | `49` | Minutes until `departure`. |
| `status` | `3 min late` | See below. |
| `delay_min` | `3` | Negative when early, `null` with no live data. |
| `source` | `live` | Where the time comes from: Metra's prediction (`live`), an estimate from the train's GPS position (`tracking`), or the timetable (`scheduled`). |
| `live`, `tracking` | `true`, `false` | The same, as yes or no. |
| `cancelled` | `false` | |
| `delay_reason` | `Weather` | From a Metra alert about this train or its line, or `null`. |
| `direction` | `inbound` | |
| `line`, `line_name` | `UP-N`, `Union Pacific North` | |
| `train` | `330` | The train number. Often `null` until the train is running, so name a train by its line and scheduled time. |
| `destination`, `final_stop` | `Chicago OTC` | Where the train ends. |
| `final_arrival`, `final_arrival_scheduled` | | When it gets there. |
| `arrival`, `arrival_scheduled`, `duration_min` | | At the station you're going to, and the ride in minutes. Only when you gave one. |
| `history` | | Its record at your station over 30 days: `on_time_pct`, `avg_delay_min`, `worst_delay_min`, `cancelled`, `observations`, `days`. `null` until there's enough data. |

`status` is always one of `on time`, `N min late`, `N min early`, `about N min late` or `on time (GPS)` for a GPS estimate, `scheduled` with no live data yet, or `cancelled`. Trains usually go from `scheduled` to live once they start their run. Metra counts under 6 minutes late as on time.

`/api/now` picks the same trip as `/api/commute` but returns the app's own board: trains are in `departures`, times are Unix seconds, and `delay` is in seconds.

## Time to leave, and only big delays

These use the package's sensors. Set 15 to your walk in minutes, and the times to your commute.

```yaml
automation:
  # The next train leaves in 15 minutes.
  - id: metra_time_to_leave
    alias: "Metra: time to leave"
    triggers:
      - trigger: template
        value_template: "{{ state_attr('sensor.metra_commute_next_train', 'next_minutes') | int(99) <= 15 }}"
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
            {% set t = state_attr('sensor.metra_commute_next_train', 'trips') | rejectattr('cancelled') | first %}
            {{ t.line }} leaves in {{ t.minutes_until }} min at {{ as_timestamp(t.departure) | timestamp_custom('%-I:%M %p') }}
            ({{ t.status }}{{ ', live' if t.live else ', timetable time' }}).

  # The next train is 6 or more minutes late. The package's own alert comes at 1 minute.
  - id: metra_big_delay
    alias: "Metra: next train 6+ min late"
    triggers:
      - trigger: template
        value_template: >
          {{ ((state_attr('sensor.metra_commute_next_train', 'trips') or [{}])[0].delay_min or 0) >= 6 }}
    conditions:
      - condition: time
        after: "06:00:00"
        before: "09:30:00"
        weekday: [mon, tue, wed, thu, fri]
    actions:
      - action: notify.mobile_app_YOUR_PHONE
        data:
          title: "Metra delay"
          message: "{{ state_attr('sensor.metra_commute_next_train', 'message') }}"
```

"Time to leave" fires again for the train after yours, once that one is 15 minutes out. Narrow the hours if that's too many. The delay alert fires once when a train crosses 6 minutes, not again as it gets later.

## Service alerts for your line

`/api/alerts` lists Metra's active alerts:

| Field | Meaning |
| --- | --- |
| `id` | Tells one alert from another. |
| `header`, `description`, `url` | The summary, the full text and Metra's page. |
| `cause`, `effect` | GTFS codes. Metra often sends `UNKNOWN_CAUSE` and `UNKNOWN_EFFECT`. |
| `schedule_change` | `true` if trains won't match the timetable: extra service, closures, expresses. |
| `routes` | The lines it's about; empty means all of them. |
| `stops`, `station_ids` | The stations it names. |

These sensors count the alerts for one line (here `UP-N`) and join their headlines, cut at 250 characters because Home Assistant limits a sensor's state:

```yaml
rest:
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

And a notification when the count goes up. Alerts that expire don't set it off, and neither does a restart:

```yaml
automation:
  # A new alert for your line (or system-wide).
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

To hear only about timetable changes, add `and a.schedule_change` to the `if` in both templates.

## A trip picker on your dashboard

Two dropdowns choose the stations, and a card shows the next five trains between them. The first is filled from `/api/stations`, the second from `/api/destinations`, which lists the stations with a direct train. Add this to `configuration.yaml`:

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

It looks like this; the second train is cancelled:

| Leaves | In | Status | Arrives |
| :-- | :-- | :-- | :-- |
| 11:30 AM 🟢 | 39 min | 2 min late | 11:49 AM |
| ~~12:28 PM~~ | 1 hr 37 min | cancelled | 12:50 PM |
| 1:28 PM | 2 hr 37 min | scheduled | 1:50 PM |

For a map card, `/api/lines` has each line's track as GeoJSON, and `/api/status` has the lines' official colors.

If a sensor stays unavailable, open its URL in a browser on the same network. The API has no login, so if you see JSON there, Home Assistant can read it too.
