# E5: evcc only watches, and flexd answers

Branch `feat/late-is-better`, together with [B3](B3-late-is-better-than-tomorrow.md). Needs E4. Card EPIC-EVCC. Size S. flexd 0.8.1.

## Why

The first run with a real evcc (0.321.1, 2026-12-30, observation only). In evcc *Optimizer* is on and *Automatic control* is off; evcc says about that: "The optimizer only suggests. Nothing is controlled." The house battery has a
`batterymode`, so evcc's state calls it `controllable`, and the request has `charge_from_grid: true`. flexd refuses every request, and evcc logs an error each time. Whoever wants to watch first would have to rebuild the
battery's meter in evcc.

## The behaviour

1. flexd answers although evcc could command the battery, when evcc's `/api/state` says that it does not:
   `optimizerAutomatic` is `off`, `batteryMode` is `unknown` or `normal`, and it charges or discharges the battery through the grid by no rule of its own (`batteryGridChargeActive`, `batteryGridDischargeActive`).
2. `GET /api/v1/evcc` and the page say that evcc only watches.
3. With every other level flexd refuses as before. evcc knows `battery` and `full`, and none for the car alone. A state that cannot be read, or that does not say it, is a refusal.
4. [The guide](../../prototypes/flexd/docs/evcc.md) makes watching the first step, with nothing to change at the battery.

## Done when

- Tests for each line above, and that the refusal comes back with the next request after somebody has switched the level.
- A request of a real evcc with a battery it can control gets an answer in the simulated house.

## Outcome (2026-12-30)

`EvccState.only_watches` reads it from the state that flexd fetches before every answer anyway. No setting, no new request.

**Checked** with a real evcc (nightly 2026-12-22) and a simulated battery it can command, against flexd and EMHASS 0.21.0: `off` is answered, `battery` is refused with the next request, `off` again is answered. `full`, every other
battery mode, evcc's own grid rules and an unreadable state are tests. One round of review by Astra.

**Known and left**

- While evcc watches, its car is in EMHASS's plan at the hours flexd would choose, and evcc charges at its own. [The guide](../../prototypes/flexd/docs/evcc.md) says so: whoever already lets EMHASS control the battery watches with an EMHASS of its own.
- With a fixed `evcc_url` flexd reads that evcc, whoever asks. One flexd serves one evcc.
- `GET /api/v1/evcc` keeps the last answer when evcc has stopped asking; `last_request` says when that was. The page drops it after 21 minutes.
