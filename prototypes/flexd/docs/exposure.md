# Who can reach what

flexd recommends when devices run, and its plan shows when a house is empty. This page says what is open in
each setup.

| Setup | flexd's API (8321) | EMHASS (5000) | Broker (1883) |
|---|---|---|---|
| `docker compose up -d` | this machine | this machine, token | not started |
| plus `FLEXD_BIND_ADDR=0.0.0.0` | **everybody in the network** may read and change | this machine | not started |
| plus `FLEXD_API_TOKEN` | everybody may read, changing needs the token | this machine | |
| plus `FLEXD_API_TOKEN_FOR_READS=true` | nothing without the token, except `/healthz` and the empty [page](page.md) | this machine | |
| `--profile mqtt` | as above | as above | this machine, user name and password |
| plus `FLEXD_MQTT_BIND_ADDR=0.0.0.0` | as above | as above | the network, user name and password |
| `FLEXD_EMHASS_BIND_ADDR=0.0.0.0` | as above | the network, token | as above |

A container started with `docker run` or from [Unraid](unraid.md) has no such default: with `-p 8321:8321` everybody in the network may read and change, so set both token settings there.

"This machine" means the loopback address. Docker Engine before 28.0 lets other hosts in the same network segment
reach such ports as well; update it. All settings go into the `.env` file next to `docker-compose.yml`. It holds
the passwords in clear text, and `docker compose config` prints them: do not paste its output anywhere. Never open any of these ports to the
internet. For access from outside use a VPN.

## EMHASS behind flexd

Under `/emhass/` flexd passes requests on to EMHASS ([one address](one-address.md)). Who may do that:

| flexd | EMHASS | Needed under `/emhass/` |
|---|---|---|
| has an API token | any | **flexd's token**, for reading too. flexd goes on with its own token of EMHASS (`FLEXD_EMHASS_TOKEN`), so no client needs that one. Whoever has it may use it here as well |
| has none | asks for a token | EMHASS's token. EMHASS checks it |
| has none | asks for none | nothing: **whoever reaches flexd reaches EMHASS**. Set a token at one of the two, or keep both local |

Links do not count here. EMHASS's pages are not passed on, and nothing that changes its settings; `get-config`, with which its settings are read, is. `/emhass/healthz` is open, as at EMHASS.

## The API token

```bash
echo "FLEXD_API_TOKEN=$(openssl rand -hex 32)" >> .env
```

It is off by default. With it, every request that changes something needs one of these:

| Client | How |
|---|---|
| Anything that can set a header | `Authorization: Bearer <token>` |
| Only a URL can be entered (Loxone virtual output) | `http://flexd:<token>@<flexd-host>:8321/...`. The user name does not matter. The client turns it into the header `Authorization: Basic ...` |

MCP (`/mcp`, [agents](clients/agents.md)) goes through the same checks. Its requests are all `POST`, so with a token set
every one of them needs it, reading too.

Without it, whoever reaches flexd can also ask when to start a machine, which makes EMHASS calculate. At most ten
such questions wait at a time, and the plans of the house go in between.

With `FLEXD_API_TOKEN_FOR_READS` the reading calls of every guide need it too. In evcc's `OPTIMIZER_URI` the
token goes into the address in the same way ([guide](evcc.md)).

**Links for people** ([how to make one](page.md#a-link-for-each-view)) are tokens with fewer rights: one for the wall can only read what has to be
done now, one for the family can also announce and report. They work the same way (`Authorization: Bearer flexd-link-...`), also for a
client that shall not do more than that, and each can be taken back alone. No link makes other links. **Once a token is set, a link to the house counts only when it was made with that token**: before, everybody in the network could make one. So make those anew after setting or changing it; links for the wall and the family go on. Over MCP, the simple API and for evcc only a link to the house counts. A link says what its bearer may do. It closes nothing for
those who come without one: that is what the two settings above are for.

There is no `?token=` in the URL, because addresses end up in logs. The token belongs to the household and not
to one client: `source` says who owns a demand and proves nothing.

**The token crosses the network readable for everybody who can listen**, and so do the broker's
passwords. In a network with guests put TLS in front, for example with Caddy:

```
flexd.home.arpa {
    tls internal
    reverse_proxy 127.0.0.1:8321
}
```

Leave `FLEXD_BIND_ADDR` at its default then, so that nobody can go around it.

## Web pages

A page you open at home can make your browser send requests to devices in your network. flexd therefore
refuses, with or without a token:

- a change that carries the `Origin` of another page;
- a request to a name it does not know. Addresses, names without a dot and names under `.local`, `.lan`, `.home`,
  `.home.arpa`, `.internal`, `.localdomain` and `.localhost` are known. Every other name, such as
  `flexd.fritz.box` or one of your own domain, goes into `FLEXD_ALLOWED_HOSTS` (separated by commas, without a
  port). Pages under a listed name on its default port may change things as well. `*` switches both checks off.

Programs such as Loxone, Home Assistant, Node-RED or `curl` send no `Origin` and notice nothing. `GET /api/v1/messages/news` gives each message once and is for programs only; a browser gets `403` there and `GET /api/v1/messages` instead.

## What the values of the house tell

The [values of the house](emhass.md#what-the-plan-says-for-the-house) and the plan show when a house is empty. They are for whoever may read the plan: with `FLEXD_API_TOKEN_FOR_READS=true` only with the token, never with a link for the wall or the family.
At the broker everybody who may read `flexd/#` has them.

## Limits

flexd takes what a house needs and refuses the rest, with a token or without:

| What | Most |
|---|---|
| A request | 64 kB, under `/emhass/` 1 MB; it has to say its length |
| A time | between 2000 and 2100, and for a demand at most a year ahead |
| Demands at a time | `max_demands` less 8 (less a quarter when it is below 32), which stay for machines; standing demands do not count |
| Programs, rules or quiet hours of one machine | 30 of each |
| Machines that only a report has named | 5 |
| A request of evcc | 1,000 slots, 14 days, 20 batteries |
| Clients that hand messages on | 20 together, at most 10 of them over MQTT; one that has not asked for an hour gives its place away |

**A demand that cannot be met** does not cost the house its plan: EMHASS plans without it, the page says so, and `unschedulable` is true for it. Which one it is, flexd finds out with dry runs; with an EMHASS that has none it leaves out the largest. Names and what is in a load are one line without control characters.

These are limits against mistakes and for order. They are no lock: without a token everybody who reaches flexd can still announce, report and cancel.

## evcc

Without `evcc_optimizer.evcc_url` flexd asks back at the address a request came from, and shows neither names nor a link nor the currency of that evcc. With it, names, batteries and the link come from the evcc you named. Who may send its requests is a question of the API token: put it
into `OPTIMIZER_URI` ([guide](evcc.md)). flexd does not go by the address of the sender, because behind Docker's networks that is often the gateway's.

## The broker

A client that switches a pump when `on` arrives makes the broker the lock on the pump: whoever may write
that topic can switch it. The bundled broker knows two users and no anonymous one:

| User | Password in `.env` | May |
|---|---|---|
| `flexd` | `FLEXD_MQTT_PASSWORD` | everything under `flexd/` |
| `client` | `FLEXD_MQTT_CLIENT_PASSWORD` | read `flexd/#`; demands (`flexd/demands/+/+/set`, `delete`, `refresh`); machines (`flexd/devices/+/+/announce`, `set`, `running`, `done`, `cancel`, `power`, `first`, `loaded`, `taken-out`, `remind`, `program`); messages (`flexd/messages/+/+/answer`, `news`); for Home Assistant itself read `homeassistant/#` and write `homeassistant/status` |

**Every client can speak for every machine**: report the washing machine as done, or send readings its programs are learned
from. The same goes for demands: `source` is a name and no proof, and with the source `config` a client corrects or ends today's standing demands, as [Home Assistant](clients/home-assistant.md) does.

Both passwords are required and must differ, or the broker does not start. It writes its two users anew at every start, so a user added by hand is gone with the next one. For more users, such as one that may only read, run a broker of your own and copy the rules of
[`mosquitto/acl`](../mosquitto/acl).

**Your own broker:** set `FLEXD_MQTT_HOST`, `FLEXD_MQTT_USERNAME` and `FLEXD_MQTT_PASSWORD`, and leave the `mqtt`
profile out. Give flexd its own user and copy the rules above, so that no other client can write under
`flexd/plan/`. A broker that accepts everybody lets everybody switch what follows the plan.
