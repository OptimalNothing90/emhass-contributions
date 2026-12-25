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

1. EMHASS and the broker publish no port by default; each gets its own variable. `FLEXD_BIND_ADDR` opens
   flexd only.
2. Broker: password file from `.env` values, no anonymous access, and an access list: only flexd
   may write plan topics, clients only write demands. A client that treats a setpoint as a switch command makes
   the broker the real boundary. Keep a documented way to use the user's own broker.
3. Optional API token for flexd, off by default like EMHASS before 0.18.10, checked on every route
   that changes state, and by a second setting on reads too (the plan shows when a house is empty). Decide and document how a client that can only call a plain URL (Loxone)
   passes it.
4. Reject state-changing requests that carry an `Origin` header which is not flexd's own, and unknown `Host`
   names. State that the token crosses the network in clear text and how to put TLS in front.
5. `FLEXD_EMHASS_URL` is fixed in the compose file although the quickstart says it can be set from the
   environment. Make the documented way work, including a start without the bundled EMHASS.
6. Update the guides. State plainly what is open in each setup.

## Done when

- Tests: token missing, wrong and right; foreign, own and absent `Origin`; default configuration
  behaves as before.
- `docker compose config` with only `FLEXD_BIND_ADDR=0.0.0.0` shows EMHASS and the broker on loopback.
- An anonymous publish to the bundled broker is refused (output in `## Outcome`).
- The compose smoke test passes, also with `FLEXD_EMHASS_URL` pointing at a separately started EMHASS.

## Outcome

2026-12-25, branch `fix/flexd-exposure`. For users: `prototypes/flexd/docs/exposure.md`.

- `python -m pytest -q`: `757 passed`. `tests/test_access.py` covers the token (missing, wrong, right, as Bearer and
  Basic), `Origin` (foreign, own, absent, `null`), host names, and that addresses and local names pass as before.
- `bash tests/e2e/test_compose_smoke.sh` against `v0.21.0`: `E2E OK`, with
  - `open with FLEXD_BIND_ADDR=0.0.0.0: flexd`, read from `docker compose config`;
  - `anonymous publish: Connection error: Connection Refused: not authorised`;
  - `retained after a client wrote a plan topic: flexd/availability=online`, so the plan topic never arrived;
  - `token: none 401, wrong 401, foreign page 403, foreign name 403, right 200`;
  - `own EMHASS: {"result":"ok"}` with `FLEXD_EMHASS_URL` at a container started on its own, and the bundled
    EMHASS not started.
- Codex review with `gpt-6.2-sol`: eleven findings, no way around the token among them. Fixed: a listed name let other
  ports of it in, equal broker passwords, a configuration error that could print a token, `online` staying
  after flexd was stopped, spellings of host names, docs and tests. Left: passwords show up in
  `docker compose config`; the docs say so.

Decisions:

- "No port by default" means none on the network: EMHASS and the broker stay on loopback, where the quickstart and
  the EMHASS web page use them. Each has its own variable.
- A client that can only call a URL puts the token into the address (`http://flexd:<token>@host`). It
  arrives as a Basic header. A token in the query string would end up in logs.
- The checks for `Host` and `Origin` are on without a token too. They follow EMHASS's rules for local names, so
  addresses, compose names and `.local` or `.lan` names need no setting. A public name has to be listed.
- One user for all broker clients. Rules per client are possible in `mosquitto/acl` and are left to the user.

Not run: a Loxone Miniserver, evcc and Home Assistant with a token, and TLS in front.
