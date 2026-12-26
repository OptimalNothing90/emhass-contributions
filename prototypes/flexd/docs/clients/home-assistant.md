# Home Assistant

## Machines with a program

flexd names the best time, and the machine or you start it.
Home Assistant and flexd never switch the machine, and nobody should cut its power.

First tell flexd about the machine, for example on [its page](../page.md). Then add this to `configuration.yaml`
and restart Home Assistant. With `FLEXD_API_TOKEN` set, uncomment the two lines and put
`flexd_authorization: "Bearer <token>"` into `secrets.yaml`.

```yaml
rest_command:
  flexd_get:
    url: "http://<flexd-host>:8321/api/v1/{{ path }}"
    method: get
    # headers: {Authorization: !secret flexd_authorization}
  flexd_post:
    url: "http://<flexd-host>:8321/api/v1/{{ path }}"
    method: post
    content_type: application/json
    payload: "{{ body | to_json }}"
    timeout: 120
    # headers: {Authorization: !secret flexd_authorization}
```

Then import the blueprint that fits (Settings, Automations & scenes, Blueprints, Import blueprint; paste the address of
the file on GitHub) and make one automation of it per machine.

**In German:** the first, third and fourth blueprint ask for the language of their messages. What the second one passes on comes from flexd, with
[`language: de`](../settings.md) there. Imported before 0.4.1? Import the blueprint again (its menu, *Re-import*); your automations stay, in English until you choose.

### Any machine: a message with three answers

[`flexd_tell_me.yaml`](home-assistant/flexd_tell_me.yaml). You need the companion app and something that says
"loaded": a button on the dashboard (helper of the type Button), a real one, or a sensor.

> **Dryer.** Best start 13:15. Set the delay to 3 h. Latest start 16:40.
> *I set it* · *Start now* · *Not today*

- **I set it**: flexd plans the other machines around it. The delay counts from the moment you answer, as it does in the machine.
- **Start now** asks you to start the machine, and flexd hears that it runs when you confirm it.
- With `any` as the program flexd picks that too, and the message begins with "Choose the program eco."
  ([which ones](../devices.md#any-program)).
- The delay is rounded to the steps of your machine's button, but never to an hour at which the machine must not run. When no
  step fits, the message has the best start alone.
- The buttons belong to one message. After a restart of Home Assistant press "loaded" again.

### What the household has to do

[`flexd_household.yaml`](home-assistant/flexd_household.yaml), one automation for all machines, and the only one most houses need for messages. It looks once a
minute and tells a notify group [what somebody has to do](../devices.md#messages): "Towels is done since 17:10. Next: Dryer", with the answers as buttons. The first
answer counts for everybody, and the message disappears on the other phones. Faults go to whoever looks after flexd.

### A message when it is done

[`flexd_is_done.yaml`](home-assistant/flexd_is_done.yaml), for a machine whose [power meter](../devices.md#let-a-power-meter-find-the-programs)
flexd reads, however it was started. It looks once a minute and says "Finished at 00:01". flexd knows the end after
five to 20 minutes of rest, because programs pause, so the message comes that much later. When only the usual time of the program is
up, or Home Assistant was restarted in the last minutes of the run, there is no message. With MQTT the
same is an event at `flexd/plan/devices/<device>/event`.

### Home Connect (Bosch, Siemens, Neff, Gaggenau)

[`flexd_home_connect.yaml`](home-assistant/flexd_home_connect.yaml). Needs the `home_connect` integration. What you
do: load the machine, choose the program, close the door, press **remote start** on the machine. What happens:

1. flexd gets the need and answers with a time.
2. The machine gets it as its own delay, with `home_connect.start_selected_program`. Dishwashers count to the
   start, washing machines and dryers to the end; choose that in the automation.
3. **From here on the machine keeps the timer.** Home Assistant and flexd may be switched off.
4. flexd hears when it runs and when it has finished.

**With `any` as the program** flexd picks one of its own and the machine gets it with
`home_connect.set_program_and_options`. For that the automation needs the name of each program there, for example
`eco: dishcare_dishwasher_program_eco_50`; you find them in the action's list. For a program without a name your
phone says what to choose, and you start it. Options you have chosen at the machine, such as extra dry, are not taken over then.

When somebody opens the door, or remote start ends (usually after 24 hours), flexd forgets the run and your
phone says so. Close the door and press remote start again.

The delay to the end uses the length of the program flexd knows. If your machine needs longer, it starts earlier and
is ready on time all the same.

### The dryer, at night and when nobody is home

A `type: dryer` in flexd is quiet from 22:00 to 06:00 unless you say otherwise, and it has times of its own that fit
to that. The loss institute of the German insurers has advised against running such machines
at night or with nobody at home, because of the risk of fire
([IFS, 2018](https://www.ifs-ev.org/archiv/pressemitteilungen/1805_PM_IFS_Brandursachen_Elektrogeraete.pdf)). flexd does not know who is
at home. So take the first blueprint for a dryer: a person starts it, and is there. If you use the second one all the
same, add a condition to the automation that somebody is at home, and remember that the machine's timer runs on when they
leave.

**All machines on a wall display:** [flexd's page](../page.md#on-a-wall-display).

### Tested with

Home Assistant 2026.12.3 in Docker, both blueprints, two Home Connect machines and a phone that were stand-ins
([`run_home_assistant.py`](../../tests/e2e/clients/run_home_assistant.py)). Not yet with a real machine.

## Loads that may be switched at any time

A pool pump, a water heater, an EV charger. flexd publishes retained MQTT topics under `flexd/` and accepts commands the same way. This
part uses manual YAML; MQTT discovery does not exist yet.

Make sure the `mqtt:` block in `flexd.yaml` is enabled and points at the same broker your Home
Assistant `mqtt` integration uses (the bundled Mosquitto, or your own). With the bundled one, Home
Assistant signs in as `client` with `FLEXD_MQTT_CLIENT_PASSWORD`.

### 1. MQTT sensors

```yaml
mqtt:
  sensor:
    - name: "flexd water heater setpoint"
      state_topic: "flexd/plan/demands/water-heater/setpoint"
      unit_of_measurement: "W"
      unique_id: flexd_water_heater_setpoint

    - name: "flexd plan state"
      state_topic: "flexd/plan/state"
      value_template: "{{ value_json.state }}"
      unique_id: flexd_plan_state

  binary_sensor:
    - name: "flexd water heater on"
      state_topic: "flexd/plan/demands/water-heater/on"
      payload_on: "1"
      payload_off: "0"
      unique_id: flexd_water_heater_on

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
shows it. On `stale_inputs` it can be text from the provider (a 503 body is whatever that program wrote), bounded to a
few hundred characters: show it, never key an automation on its content.
`flexd/availability` is flexd's MQTT last-will topic — `offline` means flexd itself
(not just EMHASS) is unreachable.

### 2. `rest_command` for register / done / refresh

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
  id: water-heater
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

### 3. Automation: `on` → switch / EV mode

For a device that may be switched on and off at any time, such as a pool pump. For machines with a
program see above.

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

## Fail-safe contract

- **Follow `on` (or `setpoint`), and only until its `valid_until`.** flexd puts every rule into this one
  value: it is off when the demand is not in a usable plan, its window is closed or its deadline has
  passed. After a failed cycle the plan before it stays in force for a while
  ([why](../emhass.md#what-a-setpoint-promises)). You need no check of the state word.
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
