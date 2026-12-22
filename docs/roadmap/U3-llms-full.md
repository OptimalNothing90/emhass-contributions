# U3: `llms-full.txt` carries the machine-readable contracts

Branch `docs/ac-5-llms-full-manifest` in the fork (exists, commit `794df0b4`, based on v0.18.6). Needs
U1 merged, because one PR of ours is open at a time. Card AC-5. Size S. Gate `post` (PR).

## Why

The branch is finished and was held back until PR #1230 had landed, which it has. It puts
`AGENTS.md`, the two parameter files and `openapi.json` into `llms-full.txt` and gives `llms.txt` a
written summary.

## Steps

1. Rebase onto `upstream/master`. Eight releases have landed in the meantime:
   check that the inlined files still have the same paths and that the summary names dry-run,
   authentication and multi-inverter.
2. Build the docs and count warnings against a build of `upstream/master`.
3. Check the size of the generated file. State it in the PR; when the inlined files make it more
   than twice as large, say what a reader gets for that.

## Done when

- The docs build adds no warnings.
- The generated `llms-full.txt` contains the current `EMHASS_API_TOKEN` text and the current
  `openapi.json`.
- The PR text is in `.tmp/U3-post.md` and has been shown to the owner.
