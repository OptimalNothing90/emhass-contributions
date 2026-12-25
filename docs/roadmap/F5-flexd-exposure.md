# F5: flexd is safe to open to the home network

Branch `fix/flexd-exposure` in this repo. Card FLEXD-1. Size S.

## Why

The client guides need flexd reachable from other machines, so users set `FLEXD_BIND_ADDR=0.0.0.0`.
That one variable also opens EMHASS and an MQTT broker that accepts anonymous clients. Anyone on the
network can then publish a retained `on` and start a device. flexd's own API has no authentication,
and the simple API changes state through requests without a body, which a web page opened inside the
network may be able to send.

## Start here

- `prototypes/flexd/docker-compose.yml` (three `ports` lines), `mosquitto/mosquitto.conf`.
- `prototypes/flexd/src/flexd/transports/rest_api.py`, `simple_api.py`, and the evcc route from E2.
- `docs/quickstart.md`, `docs/clients/*`.
- EMHASS solved the same question in 0.18.10 and 0.20.0: `upstream/src/emhass/api_auth.py` and the
  host and origin guards.

## Steps

1. One bind variable per service. `FLEXD_BIND_ADDR` opens flexd only.
2. Broker: password file from `.env` values, no anonymous access. Keep a documented way to use the
   user's own broker.
3. Optional API token for flexd, off by default like EMHASS before 0.18.10, checked on every route
   that changes state. Decide and document how a client that can only call a plain URL (Loxone)
   passes it.
4. Reject state-changing requests that carry an `Origin` header which is not flexd's own.
5. `FLEXD_EMHASS_URL` is fixed in the compose file although the quickstart says it can be set from the
   environment. Make the documented way work, including a start without the bundled EMHASS.
6. Update the guides. State plainly what is open in each setup.

## Done when

- Tests: token missing, wrong and right; foreign, own and absent `Origin`; default configuration
  behaves as before.
- `docker compose config` with only `FLEXD_BIND_ADDR=0.0.0.0` shows EMHASS and the broker on loopback.
- An anonymous publish to the bundled broker is refused (output in `## Outcome`).
- The compose smoke test passes, also with `FLEXD_EMHASS_URL` pointing at a separately started EMHASS.
