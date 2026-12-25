# Home Assistant

flexd publishes retained MQTT topics under `flexd/` and accepts commands the same way. This
guide uses manual YAML (`mqtt:` sensors + `rest_command:`) — MQTT Discovery, which would create
these entities automatically, is planned for a later phase but not in the MVP.

Make sure the `mqtt:` block in `flexd.yaml` is enabled and points at the same broker your Home
Assistant `mqtt` integration uses (the bundled Mosquitto, or your own). With the bundled one, Home
Assistant signs in as `client` with `FLEXD_MQTT_CLIENT_PASSWORD`.

## 1. MQTT sensors

```yaml
mqtt:
  sensor:
    - name: "flexd dishwasher setpoint"
      state_topic: "flexd/plan/demands/dishwasher/setpoint"
      unit_of_measurement: "W"
      unique_id: flexd_dishwasher_setpoint

    - name: "flexd plan state"
      state_topic: "flexd/plan/state"
      value_template: "{{ value_json.state }}"
      unique_id: flexd_plan_state

  binary_sensor:
    - name: "flexd dishwasher on"
      state_topic: "flexd/plan/demands/dishwasher/on"
      payload_on: "1"
      payload_off: "0"
      unique_id: flexd_dishwasher_on

    - name: "flexd availability"
      state_topic: "flexd/availability"
      payload_on: "online"
      payload_off: "offline"
      unique_id: flexd_availability
```

Add one `sensor`/`binary_sensor` pair per demand id you care about — `<id>` is whatever you
registered the demand under. `flexd/plan/state` carries a JSON payload
(`{"state": "ok", "generated_at": "...", "reason": null}`); the `value_template` above extracts
just the state string: `ok|skipped|stale_inputs|rejected|down`, the result of the last cycle. It
explains and does not gate, see the [contract](#fail-safe-contract). `reason` is
a text on `rejected` (an EMHASS API token problem, an unsupported plan schema, a request EMHASS
refused) and on `stale_inputs` (why flexd did not solve: document age, a `first_step_start` that
is not this solve's step 0, a list of the wrong length, or the HTTP status and body the
provider answered with); a second sensor with `value_template: "{{ value_json.reason }}"`
shows it. On `stale_inputs` it can be text from the provider (a 503 body is whatever the relay wrote), bounded to a
few hundred characters: show it, never key an automation on its content.
`flexd/availability` is flexd's MQTT last-will topic — `offline` means flexd itself
(not just EMHASS) is unreachable.

## 2. `rest_command` for register / done / refresh

With `FLEXD_API_TOKEN` set, add `headers: {Authorization: !secret flexd_authorization}` to each command, with
`flexd_authorization: "Bearer <token>"` in `secrets.yaml`.

```yaml
rest_command:
  flexd_register:
    url: "http://<flexd-host>:8321/simple/demands/register?source=ha&id={{ id }}&power_w={{ power_w }}&energy_wh={{ energy_wh }}&deadline_in_h={{ deadline_in_h }}"
    method: POST

  flexd_done:
    url: "http://<flexd-host>:8321/simple/demands/{{ id }}/done?source=ha"
    method: POST

  flexd_refresh:
    url: "http://<flexd-host>:8321/simple/demands/{{ id }}/refresh?source=ha"
    method: POST
```

Call from an automation or script with, e.g.:

```yaml
action: rest_command.flexd_register
data:
  id: dishwasher
  power_w: 2000
  energy_wh: 1400
  deadline_in_h: 8
```

`energy_wh` wins over an `hours` alternative if you pass both — see the
[Loxone guide](loxone.md#1-register-a-demand--virtual-output-http) for the full parameter list
(identical Simple-API regardless of client).

If `id` names a standing demand (configured under `standing_demands` in `flexd.yaml`), a
`source=config` correction updates today's remaining target instead of registering a new demand
— to zero out a standing demand's remaining for today use `done`/`DELETE`, not a 0-energy
correction (REST rejects `energy_target_wh: 0`).

## 3. Automation: `on` → switch / EV mode

For a device that may be switched on and off at any time, such as a pool pump. For machines with a
program see section 4.

```yaml
mqtt:
  binary_sensor:
    - name: "flexd pool on"
      state_topic: "flexd/plan/demands/pool/on"
      payload_on: "1"
      payload_off: "0"
      unique_id: flexd_pool_on
  sensor:
    - name: "flexd pool valid until"
      state_topic: "flexd/plan/demands/pool/valid_until"
      device_class: timestamp
      value_template: "{{ value or none }}"
      unique_id: flexd_pool_valid_until

automation:
  - alias: "flexd pool pump -> switch"
    mode: queued
    trigger:
      - platform: state
        entity_id:
          - binary_sensor.flexd_pool_on
          - binary_sensor.flexd_availability
          - sensor.flexd_pool_valid_until
      - platform: time_pattern   # notices that valid_until has passed and nothing came
        seconds: "/10"
      - platform: homeassistant
        event: start
    action:
      - variables:
          run: >-
            {{ is_state('binary_sensor.flexd_pool_on', 'on')
               and is_state('binary_sensor.flexd_availability', 'on')
               and as_timestamp(states('sensor.flexd_pool_valid_until'), 0)
                   > as_timestamp(now()) }}
      - service: "switch.turn_{{ 'on' if run else 'off' }}"
        target:
          entity_id: switch.<your-pool-pump-switch>
```

The automation looks at the whole situation every time instead of following one message. A pump
therefore stops when flexd goes `offline`, when the broker is gone (both sensors become
`unavailable`) and when the value's time is over. Not tried on a Home Assistant instance; check the
entity names it creates.

## 4. Home Connect dishwasher walkthrough

> **Do not let flexd control a washing program yet.** flexd plans a one-off demand again every
> cycle without subtracting what already ran, and it may split it
> ([audit](../../../../audits/2026-12-25-appliance-model.md)). Until flexd plans
> start times ([A4](../../../../docs/roadmap/A4-joint-start-times.md)), register the machine as a
> [device](../devices.md) to know its last possible start, or use `on` only
> to *start* a machine, never to stop it, and withdraw the demand as soon as the machine has
> **started**. Never switch the mains of a dishwasher or washing machine.

This is the reference flow for BSH Home Connect appliances (Neff/Bosch/Siemens) using a
[trigger template](../../flexd.yaml.example). It requires **remote start enabled on the
appliance itself** (set on the dishwasher's own control panel or its Home Connect app profile —
Home Assistant's `home_connect` integration cannot start a program unless the appliance has
already armed remote start).

Configure the template once in `flexd.yaml`:

```yaml
templates:
  - id: dishwasher
    type: generic
    nominal_power_w: 2000
    energy_wh: 1400
    interruptible: false
    default_finish_in_h: 8
    deadline_rules:
      - if_started_between: "06:00-12:00"
        finish_by: "15:00"
      - if_started_between: "20:00-06:00"
        not_before: "21:30"
        finish_by: "06:30"
```

`interruptible: false` makes EMHASS plan the run as one block. It does not keep the start in place:
the next cycle may choose another one.

Read as: load the dishwasher and select a program in the morning (06:00–12:00) and flexd targets
"done by 15:00 the same day". Load it in the evening (20:00 through 06:00, the bracket wraps
midnight) and flexd targets "don't start before 21:30, done by 06:30" — letting cheap
overnight power do the work without running the machine in the early evening peak. Any start
time falling in neither bracket uses `default_finish_in_h` (8 hours) with a warning logged at
boot if the gap wasn't intentional. The deadline is computed once, at the first trigger — a
`home_connect` event that fires again for the same run (e.g. on reconnect) is a harmless
refresh, not a new deadline.

**Wiring:**

1. **Program selected / remote start armed** — `home_connect` fires an event when a program is
   selected and the appliance is armed for remote start. An automation on that event publishes
   an empty MQTT message to trigger the template:

   ```yaml
   automation:
     - alias: "Home Connect dishwasher -> flexd trigger"
       trigger:
         - platform: event
           event_type: home_connect_program_selected  # confirm the exact event name/data
             # for your integration version; some setups instead watch a state change on
             # the appliance's "operation state" or "remote control active" entity
       action:
         - service: mqtt.publish
           data:
             topic: "flexd/templates/ha/dishwasher/start"
             payload: ""
   ```

   This publishes to `flexd/templates/{source}/{id}/start` (here `source=ha`) — flexd resolves
   the matching `deadline_rules` bracket against the current local time and registers the
   demand.

2. **Plan says start it** — a second automation watches the resulting `on` topic and starts the
   program once flexd says to:

   ```yaml
   automation:
     - alias: "flexd dishwasher on -> start Home Connect program"
       trigger:
         - platform: mqtt
           topic: "flexd/plan/demands/dishwasher/on"
           payload: "1"
       action:
         - service: home_connect.start_program
           target:
             entity_id: <your-dishwasher-entity>
   ```

3. **Program started** — when Home Connect reports that the program is running, withdraw the demand.
   Waiting for the end would let flexd plan the same run again:

   ```yaml
   automation:
     - alias: "Home Connect dishwasher started -> flexd delete"
       trigger:
         - platform: event
           event_type: home_connect_program_started  # confirm against your integration version
       action:
         - service: mqtt.publish
           data:
             topic: "flexd/demands/ha/dishwasher/delete"
             payload: ""
   ```

The exact `home_connect` event names and payload shapes depend on your Home Assistant and
Home Connect integration version — check **Developer Tools → Events** while operating the
appliance to confirm the event type and attributes before wiring the automations above.

## Fail-safe contract

- **Follow `on` (or `setpoint`), and only until its `valid_until`.** flexd puts every rule into this one
  value: it is off when the demand is not in a usable plan, its window is closed or its deadline has
  passed. After a failed cycle the plan before it stays in force for a while
  ([why](../../README.md#what-a-setpoint-promises)). You need no check of the state word.
- **Switch off by yourself** when `valid_until` has passed without a newer value, when `flexd/availability` says
  `offline`, or when Home Assistant loses the broker.
  Then flexd, the broker or the network is gone, and nobody will send the OFF. For an EV charger
  "off" can also mean its own mode, such as evcc's `pv`.
- The state word is for people and alarms: `ok`, `skipped` (nothing to solve), `rejected` (EMHASS found
  no plan or refused the request), `down` (EMHASS unreachable), `stale_inputs` (the forecast document
  was unusable), `stale` (no plan young enough), `no-run` (none yet).
- Everybody who reaches flexd's port can use it unless you set `FLEXD_API_TOKEN`; `source` is a name and no
  proof. Never open flexd, EMHASS or the broker to the internet.
  [Who can reach what](../exposure.md) has the settings.
- Simple-API poll endpoints (`setpoint`, `on`, `status`) never return a 404 or other HTTP error —
  they always return a value. Mutating endpoints (`register`, `done`, `refresh`,
  `templates/.../start`) fail loudly with a non-2xx status instead of failing silently.
