# flexd

Some things in a house can wait: the dishwasher, the washing, the car, the water heater. flexd finds out what the house
needs and by when, lets [EMHASS](https://github.com/davidusb-geek/emhass) plan it together with the sun, the prices and
the battery, and says when each thing should run. EMHASS is the open energy planner behind it: a program of its own that flexd needs.
The demo brings one along.

**flexd recommends. It switches nothing.** People start their machines, and your automations switch the rest, each with
a rule for the case that flexd falls silent.

![Today: a card for each machine and the next 24 hours](docs/images/page-today.png)

## Will it work in my house?

**Try the [local demo](docs/quickstart.md#1-try-it)** with Docker. It brings a simulated house and a separate EMHASS.
Ask when to start a dishwasher, then compare the cost of waiting with starting now.

For real recommendations you need an EMHASS that knows what your house uses, what the sun will give and what electricity costs. A machine with a timer
is enough to act on a suggestion. Start with one you can check yourself.

| What you have | What it takes |
|---|---|
| EMHASS, asked for plans by an automation of yours | Only one may ask, because EMHASS keeps only the last plan. So your automation [asks through flexd](docs/one-address.md): it changes one address. Do that before you add a machine. |
| Home Assistant without EMHASS | Sensors for solar power and consumption, your prices, and a computer with Docker Compose and Git for flexd. EMHASS runs there too, or as Home Assistant add-on. Begin with [step 2](docs/quickstart.md#2-choose-who-asks-emhass) for the two files, then [step 3](docs/quickstart.md#3-an-emhass-for-your-house). MQTT is optional. |
| Loxone without Home Assistant | You still need EMHASS and [forecasts](docs/forecasts.md). The [templates](docs/clients/loxone.md) connect machines. Import on real hardware is unverified. |
| evcc | The demo car is a daily energy target. The [evcc optimizer](docs/evcc.md) is a separate experiment, disabled by default and tested in simulation. |

## Guides

| You | Read |
|---|---|
| live in the house | [The page](docs/page.md) |
| install and look after it | [Quickstart](docs/quickstart.md), [EMHASS beside flexd](docs/emhass.md), [one plan by one changed address](docs/one-address.md), [who can reach what](docs/exposure.md), [settings](docs/settings.md), [changes and updates](CHANGELOG.md) |
| connect a home automation | [Any automation](docs/clients/any-automation.md): two calls. Or [Home Assistant](docs/clients/home-assistant.md), [Node-RED](docs/clients/node-red.md), [ioBroker](docs/clients/iobroker.md), [Loxone](docs/clients/loxone.md) |
| are an agent, or use one | [Agents](docs/clients/agents.md) |
| have an electric car and evcc | [evcc](docs/evcc.md) |
| want to change flexd | [For developers](docs/developers.md) |

More about: [machines with a program](docs/devices.md), [forecasts from outside](docs/forecasts.md).

## Words

| Word | Meaning |
|---|---|
| **device** | a machine that runs programs, such as a dishwasher |
| **need** | what the house wants done by a time: one run of a device, or a demand |
| **demand** | a need for energy that a client sends: so many Wh, at most so many watts, until then |
| **plan** | EMHASS's answer for all needs together, with a setpoint per demand and a start time per device |
| standing demand | a demand that `flexd.yaml` repeats every day |
| fixed load | a load EMHASS plans without flexd |

## State of things

Version 0.8.0, tested against EMHASS `v0.21.0`. One household is observing it in a pilot.
This gives no field evidence yet for automated starts or charging. Keep your existing fallback. If you run it, tell what
happened: [issues](https://github.com/OptimalNothing90/emhass-contributions/issues).

flexd lives in `emhass-contributions` until its place is decided with EMHASS's maintainer, and the name may change.
Licensed MIT, like EMHASS.
