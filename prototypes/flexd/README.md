# flexd

Some things in a house can wait: the dishwasher, the washing, the car, the water heater. flexd finds out what the house
needs and by when, lets [EMHASS](https://github.com/davidusb-geek/emhass) plan it together with the sun, the prices and
the battery, and says when each thing should run. EMHASS is the open energy planner behind it: a program of its own that flexd needs.
The demo brings one along.

**flexd recommends. It switches nothing.** People start their machines, and your automations switch the rest, each with
a rule for the case that flexd falls silent.

![Today: a card for each machine and the next 24 hours](docs/images/page-today.png)

## What it needs

**EMHASS, and that is the larger part.** flexd does not plan by itself. [EMHASS](https://github.com/davidusb-geek/emhass) has to know what your house uses, what the sun will give and what electricity costs, and if you have no EMHASS yet,
setting up those sensors and forecasts is more work than flexd. For flexd itself: a computer with Docker, 64-bit (amd64 or arm64). No Home Assistant, broker or database is required.

## What it does not do

It does not switch, start or stop anything, and it does not reach into your machines. It tells you, or your automation, when. It has no forecasts of its own, no account and no cloud.
It is meant for your own network, not for the internet.

## What has been tried, and where

| | |
|---|---|
| In the maintainer's house, since 2026-12-26 | seeing from a power meter that the washing machine or dryer runs; Loxone with the files flexd writes for it, buttons and values; Home Assistant showing what flexd says |
| Running beside the real thing, not in charge | one plan for the whole house, fed with a copy of the house's real requests; evcc with a real car, only watched |
| Only in tests and simulation | starting a machine by its remote start; a car that charges when flexd says so |
| In another house | an older version, beside that household's own control, to compare |

arm64 has run under emulation, not on a board of its own. Keep your existing fallback, and tell what happened: [issues](https://github.com/OptimalNothing90/emhass-contributions/issues).

## Will it work in my house?

**Try the [local demo](docs/quickstart.md#1-try-it)** with Docker. It brings a simulated house and a separate EMHASS. Nothing to clone or build:
[fetch seven files](docs/quickstart.md#get-the-files) and start it. Ask when to start a dishwasher, then compare the cost of waiting with starting now.

For real recommendations a machine with a timer is enough to act on a suggestion. Start with one you can check yourself.

| What you have | What it takes |
|---|---|
| EMHASS, asked for plans by an automation of yours | Only one may ask, because EMHASS keeps only the last plan. So your automation [asks through flexd](docs/one-address.md): it changes one address. Do that before you add a machine. |
| Home Assistant without EMHASS | Sensors for solar power and consumption, your prices, and a computer with Docker for flexd ([add-on?](docs/clients/home-assistant.md#where-flexd-runs)). EMHASS runs there too, or as Home Assistant add-on. [Get the files](docs/quickstart.md#get-the-files), then [step 2](docs/quickstart.md#2-choose-who-asks-emhass) and [step 3](docs/quickstart.md#3-an-emhass-for-your-house). MQTT is optional. |
| Unraid | [One container from the image](docs/unraid.md). |
| Loxone without Home Assistant | You still need EMHASS and [forecasts](docs/forecasts.md). The [files for Loxone Config](docs/clients/loxone.md#the-shortest-way) connect machines. |
| evcc | The demo car is a daily energy target. The [evcc optimizer](docs/evcc.md) is a separate experiment, disabled by default. |

## Guides

| You | Read |
|---|---|
| live in the house | [The page](docs/page.md) |
| install and look after it | [Quickstart](docs/quickstart.md) (install, update, remove), [Unraid](docs/unraid.md), [EMHASS beside flexd](docs/emhass.md), [one plan by one changed address](docs/one-address.md), [who can reach what](docs/exposure.md), [settings](docs/settings.md), [changes and updates](CHANGELOG.md) |
| connect a home automation | [Any automation](docs/clients/any-automation.md): two calls. Or [Home Assistant](docs/clients/home-assistant.md), [Node-RED](docs/clients/node-red.md), [ioBroker](docs/clients/iobroker.md), [Loxone](docs/clients/loxone.md) |
| are an agent, or use one | [Agents](docs/clients/agents.md) |
| have an electric car and evcc | [evcc](docs/evcc.md) |
| found a problem, or want to change flexd | [Reporting and contributing](CONTRIBUTING.md), [for developers](docs/developers.md) |

More about: [machines with a program](docs/devices.md), [forecasts from outside](docs/forecasts.md).

## Words

| Word | Meaning |
|---|---|
| **device** | a machine that runs programs, such as a dishwasher |
| **need** | what the house wants done by a time: one run of a device, or a demand |
| **demand** | a need for energy that a client sends: so many Wh, at most so many watts, until then |
| **client** | whatever talks to flexd: a home automation, a script, an agent, evcc |
| **setpoint** | the watts a demand should get now |
| **plan** | EMHASS's answer for all needs together, with a setpoint per demand and a start time per device |
| standing demand | a demand that `flexd.yaml` repeats every day |
| fixed load | a load EMHASS plans without flexd |

## State of things

Young, and tested against EMHASS `v0.21.0`; what changed is in the [changelog](CHANGELOG.md). flexd lives in `emhass-contributions` until its place is decided with EMHASS's maintainer, and the name may change.
Licensed [MIT](LICENSE), like EMHASS.
