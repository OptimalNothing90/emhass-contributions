# R2: ready to publish

Branch `feat/ready-to-publish` in this repo. Needs Q2. Runs beside B3 and W5; its last step comes after both. Card FLEXD-1. Size M.

## Why

The owner wants to publish flexd soon. Today somebody has to clone a repository and build an image. The [review for strangers](../../prototypes/flexd/CHANGELOG.md) made the first ten minutes easier; the package itself is missing.

## The behaviour

1. **An image to download**, for amd64 and arm64, built by the CI from a tag `flexd-v*` with its tests green, as `ghcr.io/optimalnothing90/flexd`, with version tags and `latest`, small, not as root, with the labels of its source. The compose files use
   it; building by oneself stays possible in one line. **The workflow is written and tried without pushing. The first push waits for the owner.**
2. **Updates**: from the image, and back to the version before. What happens to the data is said in one place.
3. **The front door**: README and quickstart lead from "what is this" to a first recommendation with the image. One honest paragraph each on what it needs (EMHASS), what it does not do (switch), and what has been tried where. No sentence promises
   more than the tests or the first house show.
4. **For Unraid, Home Assistant and Loxone** people: the shortest way for each, checked for order and gaps. A Home Assistant add-on only if it is a thin wrapper around the same image; else write down why not.
5. **For contributors**: licence, how to run the tests, how to report a problem with what flexd can export about itself without private data.
6. **Texts to announce it**, as files in `.tmp/` of the main checkout and never posted: the discussion at EMHASS, the forum of Home Assistant, the Loxforum (German), evcc's discussions. Short, in the voice of its maintainer, no advertising, with what is
   unproven. Use the `humanizer` skill.

## Done when

- The image is built for both architectures and starts on Linux. An installation from nothing with it, an update from 0.8.0, a way back, and a start without internet are tried, each with its output in `## Outcome`.
- After B3 and W5 are merged: the whole way once more on that state, by an agent who has only the README.
- Nothing private in the repository: a search for addresses, names and tokens over the whole history of `prototypes/flexd`, result in `## Outcome`.

## Outcome

### For the owner: how to publish

1. `gh workflow run flexd-image.yml -f publish=true --repo OptimalNothing90/emhass-contributions` (tests, builds, starts both images, uploads them as the version on `main`, at 0.9.3 `0.9.3`, `0.9` and `latest`).
2. The package was public at once (2026-12-30, 0.9.3): an upload by a workflow of a public repository. Were it ever private: on GitHub, package `flexd` → *Package settings* → *Change visibility* → *Public*.
3. Check from a machine that is not signed in to ghcr.io: `docker pull ghcr.io/optimalnothing90/flexd:latest`.
4. From then on, if tags shall upload by themselves: `gh variable set FLEXD_PUBLISH_IMAGE --body true`.
5. Then the texts in `.tmp/R2-post-*.md` (each says at its top what to check first), and `python board/2026-12-30-r2-ready-to-publish.py`.

Steps 1 to 3 are done since 2026-12-30: 0.9.3 (run 52707603496), 0.10.0 (run 52737705912) and, on 2027-01-02, 0.11.0 (run 53219568182) are on ghcr.io, pulled for amd64 without signing in. Steps 4 and 5 are open; the owner asked the first outside user for an opinion before the announcements.

### Decisions

- Compose takes `latest`, `FLEXD_VERSION` in `.env` pins one. `build: .` stays, so one `--build` builds from the folder.
- The files come from `main`, not from a release asset or a tag: nothing to maintain per release. Settings an older image does not know are ignored.
- The switch is a repository variable or a ticked box, not a protected environment: that would be a repository setting only the owner can make.
- The workflow uploads the two images it has started, not a second build.
- Image on `python:3.12-slim`, 65 MB to download. Alpine would save some and add musl as a second thing to test.
- **No Home Assistant add-on.** It would not be a thin wrapper: flexd runs as uid 1000 and an add-on's `/data` belongs to root, and add-on options arrive in a file flexd does not read ([guide](../../prototypes/flexd/docs/clients/home-assistant.md#where-flexd-runs)).
- No Unraid template file: seven fields in [a guide](../../prototypes/flexd/docs/unraid.md), checked against the image, not on a server.
- The board note is a script that has not run: the card is readable by others and nothing was to become public.

### Done when

- Both architectures, on GitHub without upload (run 52645970411): `Build and start each architecture: success`, `Upload: skipped`. Locally: `flexd 0.8.0 on x86_64 as user 1000 serves without a network`, the same `on aarch64` (emulated).
- The tags `flexd-v0.8.1`, `flexd-v0.9.0` and `flexd-v0.9.1` uploaded nothing: their `flexd image` runs are `skipped`.
- The final state (`a2c8280`, 0.9.1), on GitHub without upload (run 52660036479): both architectures built and started, sign-in and upload `skipped`.
- The upload steps against a local registry: `latest` has `linux/amd64` and `linux/arm64`.
- Installation from nothing (downloaded files, image from the local registry): `announced: open eco 2026-12-30T02:30:00+01:00`, `status: ok ok None`.
- Update from a 0.8.0 installation with the bundle: `running: 0.9.0`, the waiting washer, the dishwasher's next program and EMHASS's saved file unchanged.
- Backup and restore: a deleted machine is back, `writes after restore: ok`.
- Way back: `FLEXD_VERSION=0.8.1` and from a clone `git checkout flexd-v0.8.0`, both with the same data, and forward again.
- Start without internet: `internet: none`, `cycle: ok | status: ok EMHASS ok`.
- Compose end-to-end test with the new files: `E2E OK` (it now stops the first bundle before the demo).

### The whole way by a stranger

An agent with only the README: the demo worked, update, backup, restore and removal worked, the report command worked.
**A new EMHASS without Home Assistant never made a plan** (HTTP 400, it asked `homeassistant.invalid`). Fixed in `32d071b`
with an empty `SUPERVISOR_TOKEN`: the bundle without `HASS_TOKEN` then answered `"state":"ok","emhass":"ok"`, and with a token
set EMHASS still logs `get HA config from rest api`. The same commit closes what else the agent tripped over in the guides
(the token line for EMHASS, the forecast file, `chown` in Git Bash, the demo's log and buttons, two words).
The pass was not repeated after the fixes.

Left for the page, not changed here: a failure is reported late and vaguely, the token warning speaks of "everybody in the
network" while the port is local, and buttons move when the banner goes away.

### Privacy

`git log --all -p` over `prototypes/flexd`, messages and authors: only example addresses (`192.168.1.x`, `10.0.0.x`), no token, no family name, the recorded evcc bodies are from a simulator.
**One thing to decide:** three merge commits of early November carry the owner's private mail address as author (`git log --all --full-history -- prototypes/flexd` shows it). They are public on `main` already; removing them means rewriting history, which was not done.

### Not checked

- arm64 from ghcr.io on a real machine; the index lists it.
- arm64 only under emulation; no Raspberry Pi, no Unraid server, no Home Assistant OS.
- `down -v --rmi all` only as `--dry-run`, the images are shared on this PC.
- On Windows one test fails, `test_adopt_fsyncs_before_replace` (2092 pass, 122 skipped); on GitHub's Linux the tests of `775a295` passed.
- No source of flexd was changed (0 lines added, 0 removed), so `simplify` was not run. One Codex round (`gpt-6.3-astra`): restore, backup, rollback and workflow findings fixed; the one left is that files and image can be of different versions (see Decisions).
- The repository's own licence is GPL-3.0 while `prototypes/flexd` is MIT; the root README said GPL "matches upstream EMHASS", which is MIT. The sentence now names both; the licence itself is the owner's choice.
