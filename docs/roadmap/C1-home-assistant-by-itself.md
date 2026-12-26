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
