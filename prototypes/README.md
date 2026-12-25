# prototypes/

Feature-flagged Python additions running alongside vanilla EMHASS in production. Off by default. Used to validate proposed features in real conditions before opening upstream PRs.

## Status

`flags.py` (config reader) lives here. No flag-gated module exists at the moment: the two that were planned first, last-run metadata and a health check, are part of EMHASS itself (`GET /api/v1/last-run` and `GET /healthz`). The active prototype is the standalone service `flexd`, see below.

## Flag file

Production reads flags from `/data/contrib-flags.yaml` (the upstream EMHASS runtime data dir, mounted from host). Schema:

```yaml
prototypes:
  <feature_name>:
    enabled: false       # default off — always
    # feature-specific settings here
```

Missing file → all flags off. Parse error → all flags off + log warning.

## Per-flag overview

(populated as features land; initial table empty)

| Flag | Status | Default | Description |
|------|--------|---------|-------------|
| (none yet) | | | |

## Standalone prototypes

Not every prototype is a `flags.py`-gated route module living directly in this
directory. Some are standalone services that run alongside EMHASS in their own
container and are not toggled through `contrib-flags.yaml`.

| Prototype | Status | Description |
|-----------|--------|-------------|
| [`flexd`](flexd/) | pre-placement prototype | Sidecar for flexible-load demand registration (EV chargers, dishwashers, etc.); folds demands into EMHASS's `naive-mpc-optim` each cycle. See `flexd/README.md`. |

## Adding a new prototype

See `../AGENTS.md` § "Adding a new prototype". Brief:

1. Read the RFC in `../rfcs/`.
2. Create `<feature_name>.py` here.
3. Add the flag entry to the example schema above.
4. Test with `compose-dev.yml` (all flags on by default in dev).
