# W3: a page for everybody in the house

Branch `feat/family-view` in this repo. Needs W2. Card FLEXD-1. Size M. Completes flexd 0.4.0.

## Why

A wall tablet in the kitchen is used by a four-year-old, a teenager, a guest and grandparents. Today every button on it can cancel a run, and the
whole page shows when nobody is at home.

## The behaviour

- **Three views, no accounts.** *Wall*: what has to be done now, in large type, "nothing to do" when there is nothing. *Family*: loaded, taken out, one
  more load, exceptions. *House*: machines, energy, settings, problems. The energy timeline and prices live in *House*.
- **Rights are kept by the server**: a link or token per view, made on the page, revocable. The wall link cannot cancel, report or see plans for
  days without people. Hiding buttons is not enough.
- **Undo** for a minute after every press.
- Plain words, no technical reasons and no English texts in the German page.
- Buttons big enough for a phone in one hand; nothing destructive next to something common.

## Done when

- The 15 scenarios in the reviewer's list (`.tmp/2026-12-25-astra-familie.md`, part 5) are in the repo as a checklist, each with a test or, where only
  people can tell, with a sentence how to try it.
- Browser tests: every control of the wall view pressed once changes nothing that runs; a revoked link; undo.
- The review with `gpt-6.3-astra` repeats its walk through the week and compares its verdict with the first one.
- Version 0.4.0, changelog, tag, CI green.
