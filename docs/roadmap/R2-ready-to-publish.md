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
