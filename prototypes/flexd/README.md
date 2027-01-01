# flexd

**A planning proxy in front of EMHASS.** Whatever wants a plan asks flexd: your automation, evcc for the car, the washing
machine, the dishwasher. flexd adds the car and the machines to what is asked, and [EMHASS](https://github.com/davidusb-geek/emhass)
puts them into one plan with the sun, the prices and the house battery. EMHASS is the open energy planner behind it, a
program of its own that flexd needs.

**With evcc, charging the car is part of that plan.** flexd answers evcc's optimizer calls. So far it has watched one real car for
one night (27 requests, all answered) and has steered none.

**flexd switches nothing.** People start their machines, evcc runs the charger, and your automations switch the rest, each with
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
| In the maintainer's house, since 2026-12-30 | the house's automation asks flexd instead of EMHASS, and EMHASS controls the house as before. With flexd stopped, the automation asked EMHASS itself and had its plan |
| In the maintainer's house, since 2026-12-26 | seeing from a power meter that the washing machine or dryer runs; Loxone with the files flexd writes for it, buttons and values; Home Assistant showing what flexd says |
| Watched only | evcc with a real car, one night |
| Only in tests and simulation | a machine or a car in the plan that the real EMHASS works by; starting a machine by its remote start; a car that charges when flexd says so |
| In another house | an older version, beside that household's own control, to compare |

arm64 has run under emulation, not on a board of its own. Keep your existing fallback, and tell what happened: [issues](https://github.com/OptimalNothing90/emhass-contributions/issues).

## Will it work in my house?

**Try the [local demo](docs/install.md#try-it-the-demo)** with Docker. It brings a simulated house and a separate EMHASS. Nothing to clone or build:
[fetch seven files](docs/quickstart.md#1-get-the-files) and [start it](docs/install.md#try-it-the-demo). Ask when to start a dishwasher, then compare the cost of waiting with starting now.

For real recommendations a machine with a timer is enough to act on a suggestion. Start with one you can check yourself.

| What you have | What it takes |
|---|---|
| EMHASS, asked for plans by an automation of yours | Only one may ask, because EMHASS keeps only the last plan. So your automation [asks through flexd](docs/one-address.md): it changes one address. Do that before you add a machine. EMHASS as a Home Assistant add-on stays where it is, and flexd runs [beside it](docs/clients/home-assistant.md#where-flexd-runs). |
| Home Assistant without EMHASS | Sensors for solar power and consumption, your prices, and a computer with Docker for flexd ([add-on?](docs/clients/home-assistant.md#where-flexd-runs)). EMHASS runs there too, or as Home Assistant add-on. The [quickstart](docs/quickstart.md) sets up both with one Compose file. MQTT is optional. |
| Unraid | [One container from the image](docs/unraid.md). |
| Loxone without Home Assistant | You still need EMHASS and [forecasts](docs/forecasts.md). The [files for Loxone Config](docs/clients/loxone.md#the-shortest-way) connect machines. |
| evcc | The demo car is a daily energy target. The [evcc optimizer](docs/evcc.md) is a separate experiment, disabled by default. |

## Guides

| You | Read |
|---|---|
| live in the house | [The page](docs/page.md) |
| install and look after it | [Quickstart](docs/quickstart.md) (EMHASS with flexd in front), [install, update, remove](docs/install.md), [Unraid](docs/unraid.md), [EMHASS beside flexd](docs/emhass.md), [one plan by one changed address](docs/one-address.md), [who can reach what](docs/exposure.md), [settings](docs/settings.md), [changes and updates](CHANGELOG.md) |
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
