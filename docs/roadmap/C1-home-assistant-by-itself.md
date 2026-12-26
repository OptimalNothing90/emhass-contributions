# C1: a machine created in flexd is there in Home Assistant

Branch `feat/ha-discovery` in this repo. Needs W4. Card FLEXD-1. Size M. flexd 0.5.0.

## Why

The owner's words on 2026-12-26: flexd receives and recommends. Machines are created and named freely, each with its own modes. A start at the
machine itself is recognised, or flexd recommends the remote start. It has to be simple to use from Home Assistant or Loxone.

flexd can do the first part: machines, names and programs are made on the page or over REST, MCP and MQTT. The way into Home Assistant is by hand. In the first
house one machine took two REST commands, a helper button and an automation in YAML; a fourth machine means the same again. MQTT discovery does not exist
(`docs/clients/home-assistant.md`). The remote start works for Home Connect only (`flexd_home_connect.yaml`).

## Start here

- `src/flexd/transports/mqtt_bridge.py`: topics, intake, clearing what is gone. The commands that Home Assistant needs exist there already.
- `docs/devices.md`: "Announce, start, report", "Which program runs, and until when", "Any program", "MQTT".
- `docs/clients/home-assistant/`: four blueprints. Read the current Home Assistant documentation on MQTT discovery before choosing the format.

## The behaviour

1. **By itself.** With MQTT connected, every machine in flexd appears in Home Assistant as a device with its name. Created, renamed and removed in flexd means
   the same there, without a restart and without YAML. A rename keeps the entity ids and their history.
2. **What a device has.** To press: loaded, I set it, it runs, not today, taken out where it applies. To choose: the program, with `any`, from the programs of that
   machine. To read: state, best start and latest start as timestamps, end of the run, recommended program. Names in the language of `language`.
3. **Start now, as a recommendation.** One signal per machine that is on from the best start until the latest start, while a need waits. Anything with a remote start
   can follow it, whatever its make: the automation is the owner's, flexd sends nothing to a machine. It is off when flexd is offline, when the plan is not
   usable, and as soon as the machine runs.
4. **Started at the machine.** One blueprint that connects any entity of Home Assistant to a machine in flexd: a power sensor, or something that says "runs" and
   "finished" (Home Connect, Miele, SmartThings, a plug). A start that nobody has announced becomes a run, with the program where it can be known. This
   replaces nothing that a meter read by flexd does already; it is one more door to the same action.
5. **Messages** no longer need the REST commands when MQTT is there. The blueprints get along with one automation for all machines.
6. The REST way stays for houses without MQTT.

## Limits

- flexd never switches. It does not cut the power of a machine, and the guide says so next to the signal.
- The dryer: the signal stays off at the hours in which it must not run, and the guide keeps its warning about nobody being home.
- Text from a client (a name, a load) reaches Home Assistant as text and never as a template.
- No new setting unless flexd cannot find the value out. Discovery is on when MQTT is on; say in the changelog what that adds to a broker, and how to switch it off.

## Done when

- A real Home Assistant in Docker with a broker: a machine of a free kind ("Bread maker", two modes of its own) is made over REST, appears, is announced by a press, shows its
  times, is renamed, is removed, and leaves nothing behind. flexd restarted, broker restarted, Home Assistant restarted: the same picture each time.
- The start signal: on and off at the right minutes, off after a start, off when flexd is stopped.
- A start at the machine that nobody announced, once from a power sensor and once from a status entity.
- From an empty Home Assistant to the first message in no more steps than: add the broker, import one blueprint, choose the phone. The guide has them in that order.
- The rules of "Keep it small". The existing stands pass.

## Outcome (2026-12-26)

- **By itself**: one retained message per machine under `homeassistant/device/` (device discovery, Home Assistant 2024.11 or newer). Ids come from the machine's id in flexd, so a new name changes
  no entity. Removed means that nothing is left on the broker, also when it was removed while flexd or the broker was away (`mqtt_devices.json`). `mqtt.discovery_prefix: ""` switches it off and
  takes the machines away; it is the one new setting, because nobody can tell flexd what Home Assistant listens to.
- **What a device has**: as listed above. *Taken out* only where the load must not lie in the drum. A machine that is only watched has its state and its end.
- **The program can be chosen before "Loaded"**: `PUT /api/v1/devices/<id>/program`; it stays until somebody chooses another one. The page and Home Assistant show the same list (`choices`).
- **Start now** (`start_now_until` at a need): computed in one place for MQTT, REST and C2. Off whenever something is not known. **It hangs on one stored statement, "this load
  is in this machine" (`is_in`)**: an announcement says so, but a dryer behind a washer and the next load of a queue need a press of *Loaded* (`"loaded": true`). flexd first concluded it from
  other things, such as "taken out of the washer"; three rounds of review each found a way in which that was wrong. It ends before the hour at which a run would reach into a quiet window,
  by the rules of that moment, and Home Assistant switches it off by its own clock when the time is over.
  **One difference to the text above:** it is not simply on until the latest start. When nobody has started the machine and a later hour has become better, it goes off until then, or it would
  contradict the best start beside it.
- **Off when flexd is offline**: "unavailable" in Home Assistant, and `0` on the broker when flexd is stopped in order.
- **Started at the machine**: `flexd_started.yaml`, from a power sensor in W or kW or from any state, with the program where a sensor tells it.
- **Messages**: `flexd_messages.yaml`, one automation for all machines without REST. The blueprint over REST stays for houses without a broker.
- **Changes are sent at once**, whoever made them; before, a run reported over REST reached the broker with the next plan.

**Found on the way and fixed**

- `announce` with `wait_s` after a failed plan came back at once with the old reason. Reproduced first (`tests/test_waiting.py`); it waits for the next plan now.
- The broker of the bundle did not come back after a restart of its container or of the machine: Mosquitto does not write over its password file.

**Checked**

- `tests/e2e/clients/run_discovery.py`, in English and German: a real Home Assistant, empty, the real broker of the bundle with its rules. Created in flexd, all entities there without YAML;
  loaded by its button; signal on 0 s after the planned start; started, finished, the message on a stand-in phone and its answer; flexd, broker and Home Assistant restarted one after the other;
  renamed; removed, and nothing left; started at the machine by power and by state; an `error` is no end.
- The two stands that existed, the compose run against EMHASS 0.21.0, 2010 tests.
- 845 lines changed in `src/` and the client files, one new module (`transports/ha_discovery.py`), one new setting.

**Not checked**: a real phone, a real machine with a remote start, an installation of Home Assistant older than 2024.11 (it shows nothing).
