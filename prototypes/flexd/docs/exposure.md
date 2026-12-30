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

Under `/emhass/` flexd passes requests on to EMHASS ([one address](one-address.md)), so whoever reaches flexd reaches these addresses of EMHASS, too. With EMHASS authentication enabled, EMHASS asks for **its own** token there, and flexd's is not needed; without
the right one it answers `401`. If authentication is disabled on EMHASS, keep flexd local too. EMHASS's pages are not passed on, and nothing that changes its settings; `get-config`, with which its settings are read, is.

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
client that shall not do more than that, and each can be taken back alone. Over MCP, the simple API and for evcc only a link to the house counts. A link says what its bearer may do. It closes nothing for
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

Programs such as Loxone, Home Assistant, Node-RED or `curl` send no `Origin` and notice nothing.

## The broker

A client that switches a pump when `on` arrives makes the broker the lock on the pump: whoever may write
that topic can switch it. The bundled broker knows two users and no anonymous one:

| User | Password in `.env` | May |
|---|---|---|
| `flexd` | `FLEXD_MQTT_PASSWORD` | everything under `flexd/` |
| `client` | `FLEXD_MQTT_CLIENT_PASSWORD` | read `flexd/#`; demands (`flexd/demands/+/+/set`, `delete`, `refresh`), and machines (`flexd/devices/+/+/announce`, `set`, `running`, `done`, `cancel`, `power`) |

**Every client can speak for every machine**: report the washing machine as done, or send readings its programs are learned
from. A client that shall only read gets a user of its own without the `write` lines.

Both passwords are required and must differ, or the broker does not start. More users and finer rules go into
[`mosquitto/acl`](../mosquitto/acl).

**Your own broker:** set `FLEXD_MQTT_HOST`, `FLEXD_MQTT_USERNAME` and `FLEXD_MQTT_PASSWORD`, and leave the `mqtt`
profile out. Give flexd its own user and copy the rules above, so that no other client can write under
`flexd/plan/`. A broker that accepts everybody lets everybody switch what follows the plan.
