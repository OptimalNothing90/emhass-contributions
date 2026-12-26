# Home Assistant

## Machines by themselves

flexd names the best time, and the machine or you start it. **Home Assistant and flexd never switch the machine, and nobody should cut its power.**

Every machine in flexd is a device in Home Assistant, with its name and its programs. Made, renamed or removed in flexd means the same there. It needs Home Assistant
2024.11 or newer and an MQTT broker that both reach, with `mqtt.enabled: true` in flexd ([settings](../settings.md)).

1. **Add the broker** in Home Assistant: Settings, Devices & services, Add integration, *MQTT*. With the broker of the bundle the user is `client` and the password
   `FLEXD_MQTT_CLIENT_PASSWORD`. The machines appear at once.
2. **Import one blueprint**, [`flexd_messages.yaml`](home-assistant/flexd_messages.yaml) (Settings, Automations & scenes, Blueprints, Import blueprint; paste the address of the file on
   GitHub), and make one automation of it.
3. **Choose your phone** in it, or a notify group with the phones of everybody.

That is all, for any number of machines. Press *Loaded*, and the phone says when it is time.

| Entity | |
|---|---|
| *Loaded*, *I set it*, *It runs already, I started it*, *Cancel this load* | to press, as on [the page](../page.md#today). *Taken out* for machines whose load must not lie in the drum |
| *Program* | for the load that waits, and for the next ones that are announced without a program. *flexd chooses the program* does what it says ([which ones](../devices.md#any-program)) |
| *State*, *Recommended program*, *Best start*, *Latest start*, *Ready* | to read; "unknown" when there is nothing to say |
| *Start now* | on when the best time has come, see below |

- The entity ids come from the machine's id in flexd, for example `button.flexd_dishwasher_loaded`. A new name leaves them and their history alone.
- Names are in the language of flexd ([`language`](../settings.md)). A dishwasher without a name is "Dishwasher" there only with `language: de`; else it shows its id.
- When flexd is away, everything is "unavailable".
- **Switch it off** with `mqtt.discovery_prefix: ""`. If you have changed the prefix in Home Assistant, enter yours. A broker with rules of its own has to let flexd write
  `homeassistant/device/+/config`, and Home Assistant the topics of [`mosquitto/acl`](../../mosquitto/acl).

### The messages

"Please start it now (eco)" when the best start of a loaded machine has come (you can switch that off), "Washing is done since 17:10. Next: Dryer", and faults to whoever looks after flexd
([when, and how often](../devices.md#messages)). The first answer counts for everybody, and the message disappears on the other phones.

### Start now: a recommendation for a remote start

*Start now* is on from the best start on, while the machine is loaded and flexd would start it now. It is off after the latest start, as soon as the machine runs, while the washing it waits
for is not done, at the hours in which it must not run, and when the plan behind it is too old. When nobody has started it and a later hour has become better, it goes off until then.

flexd sends nothing to a machine. If yours has a remote start, of whatever make, an automation of your own can follow the signal:

```yaml
triggers:
  - {trigger: state, entity_id: binary_sensor.flexd_dishwasher_start_now, to: "on"}
conditions:
  - {condition: state, entity_id: binary_sensor.my_dishwasher_remote_start, state: "on"}
actions:
  - {action: button.press, target: {entity_id: button.my_dishwasher_start}}
```

- Use the machine's own remote start, never a socket.
- "unavailable" is not "on": do not start anything on it.
- **A dryer** with a remote start may then run with nobody at home. Read [the warning](#the-dryer-at-night-and-when-nobody-is-home) first, and add a condition that somebody is there.
- For Home Connect there is a file that gives the machine its own timer instead, which goes on when Home Assistant is off: [below](#home-connect-bosch-siemens-neff-gaggenau).

**Washer and dryer, or a second load:** press *Loaded* at the machine when the load is in it. That the washing was taken out is not enough, it may hang on a line. Until then *Start now* stays off.

### Started at the machine

People press the button on the machine. [`flexd_started.yaml`](home-assistant/flexd_started.yaml) tells flexd, from anything Home Assistant knows about it: a **power sensor** in W or kW, or a
**state** such as `run` and `finished` (Home Connect, Miele, SmartThings, a plug). One automation per machine. The run counts as if it had been announced, with its
program when there is a sensor for that. Not needed when flexd gets the [readings of the meter](../devices.md#let-a-power-meter-find-the-programs) already.

## Machines without MQTT

The way over REST is for houses without a broker, and for Home Connect.

Tell flexd about the machine, for example on [its page](../page.md). Then add this to `configuration.yaml`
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

**In German:** the first, third and fourth blueprint here ask for the language of their messages. What the second one passes on comes from flexd, with
[`language: de`](../settings.md) there. Imported before 0.4.1? Import the blueprint again (its menu, *Re-import*); your automations stay, in English until you choose.

### Any machine: a message with three answers

[`flexd_tell_me.yaml`](home-assistant/flexd_tell_me.yaml). You need the companion app and something that says
"loaded": a button on the dashboard (helper of the type Button), a real one, or a sensor.

> **Dryer.** Best start 13:15. Set the delay to 3 h. Latest start 16:40.
> *I set it* · *I start it now* · *Cancel this load*

- **I set it**: flexd plans the other machines around it. The delay counts from the moment you answer, as it does in the machine.
- **Start now** asks you to start the machine, and flexd hears that it runs when you confirm it.
- With `any` as the program flexd picks that too, and the message begins with "Choose the program eco."
  ([which ones](../devices.md#any-program)).
- The delay is rounded to the steps of your machine's button, but never to an hour at which the machine must not run. When no
  step fits, the message has the best start alone.
- The buttons belong to one message. After a restart of Home Assistant press "loaded" again.

### What the household has to do

[`flexd_household.yaml`](home-assistant/flexd_household.yaml), one automation for all machines: the same as `flexd_messages.yaml` above, over REST. It looks once a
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
part uses manual YAML; only machines appear by themselves.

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
