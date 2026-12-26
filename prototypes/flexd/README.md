# flexd

Some things in a house can wait: the dishwasher, the washing, the car, the water heater. flexd finds out what the house
needs and by when, lets [EMHASS](https://github.com/davidusb-geek/emhass) plan it together with the sun, the prices and
the battery, and says when each thing should run.

**flexd recommends. It switches nothing.** People start their machines, and your automations switch the rest, each with
a rule for the case that flexd falls silent.

![Today: a card for each machine and the next 24 hours](docs/images/page-today.png)

## Start here

| You | Read |
|---|---|
| want to try it, 2 minutes | [Quickstart, step 1](docs/quickstart.md#1-try-it): one command, no settings |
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
| template | the way before devices: a demand started by its name |

## State of things

Version 0.6.0, tested against EMHASS `v0.21.0`. It runs in simulations and in a compose bundle against the real EMHASS;
machines, chargers and batteries of a real house have not been tried by its author yet. If you run it, tell what
happened: [issues](https://github.com/OptimalNothing90/emhass-contributions/issues).

flexd lives in `emhass-contributions` until its place is decided with EMHASS's maintainer, and the name may change.
Licensed MIT, like EMHASS.
