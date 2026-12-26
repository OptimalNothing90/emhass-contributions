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
- **A device without a name of its own** has the translated name of its type on the page, not its id ("Geschirrspüler", not "dishwasher").
- **A learned program that is probably a described one**: seen in the demo of 0.3.0. A washing machine with "eco" (210 min) and "short"
  (90 min, 900 Wh) ran twice unannounced; the card then named "90min-900wh" and, as another possibility with the same end, "short". When exactly
  one described program fits, the page asks "Is this short? Yes / No" instead of naming both.

## Done when

- The 15 scenarios in the reviewer's list (`.tmp/2026-12-25-astra-familie.md`, part 5) are in the repo as a checklist, each with a test or, where only
  people can tell, with a sentence how to try it.
- Browser tests: every control of the wall view pressed once changes nothing that runs; a revoked link; undo.
- Tests for the two findings from the demo: names of types in both languages; one question instead of two names, and what yes and no do.
- The review with `gpt-6.3-astra` repeats its walk through the week and compares its verdict with the first one.
- Version 0.4.0, changelog, tag, CI green.

## Outcome (2026-12-26)

- **Three views.** *Wall* has its own answer, `GET /api/v1/wall`: what somebody has to do now and what runs, nothing about later, and nothing at all while everybody is
  away or flexd does not answer. It has one control, the language. *Family* is Today without prices, reasons and other times. *House* is what the page
  was, with energy, cars and the next 24 hours on a page of their own.
- **Rights** (`links.py`, `access.py`): a link is a key with the rights of its view. What the wall and the family may call is an allow-list; a new
  route is for the house until somebody adds it. Keys are said once, kept as a hash, and end at once when they are taken back. They stand behind the
  `#` of the address. A link limits its bearer; to close the page for those who come without one, `FLEXD_API_TOKEN` and
  `FLEXD_API_TOKEN_FOR_READS` are needed, and the page says so as soon as there is a link.
- **Undo** (`journal.py`): whoever sends a change names the press (`Flexd-Press`), the stores note what changes, and `POST /api/v1/undo/<press>` puts it
  back within a minute, all of it or nothing. Whatever the household says about the same afterwards, through any door, settles it. What flexd does by itself
  is no part of a press, and when the machine has gone on, undo is refused. For machines, exceptions and names of programs. Forms (a machine, a car) ask before they remove something instead.
- **Plain words**: names of types and typical programs in both languages, one general sentence instead of flexd's reason, and what only flexd or EMHASS
  can say folded, in the house view only. Refusals have a sentence for each kind and not for each reason.
- **"Was that short?"**: asked when what the meter saw can have been exactly one described program. "No" keeps it as a program of its own, which "any program" does not use.
- What ends or removes something stands apart at the end of its card; every button is 48 px high.
- **No new setting.** Going back to 0.3.0 leaves `links.json` unused.

**The walk through the week, again** (`gpt-6.3-astra`, reading the code): from "would probably fail" to "I would recommend it to this family for a trial of
four weeks, for dishes and washing". Of its ten weaknesses four are solved and six in part. Of the 15 scenarios, by its first and strict wording, 5 passed, 9 in part and
one failed: at most 30 minutes in the drum, where flexd allows 45. Four tests it found too weak were replaced or added since
([the list](../../prototypes/flexd/docs/family-scenarios.md)), and the wall no longer keeps an old "please start it now" when flexd is away. What would still make the family give up, in its words:

- wet washing that lies there: the time in the drum cannot be set, and a task is gone after a day;
- a message in the office about a machine at home: every message goes to the whole household;
- parents who need the car have to know another view.

Checked: `tests/test_views.py` and `tests/test_family_scenarios.py` (81 cases, 22 of them in a browser); suite 1918 passed and `E2E OK` together with the fix for the drying; before that rebase `flexd-stand-ha OK`,
`flexd-stand-node-red OK`. Compose found what the suite could not: a name that shadowed `list` and kept flexd from starting on the Python of
the image. `simplify` with four reviewers, then `gpt-6.3-astra`: 12 findings, 8 (four severe, hence a third round) and 5. All of the first round are fixed, seven of the
second, three of the third. Source +969/-191.

Left as they are:

- Two `Authorization` headers without a link count as none, as before.
- Whoever knows the name of a press can take it back. The page draws 96 random bits for each; a script that uses `Flexd-Press` should not
  choose a name others can guess.
- When flexd is stopped in the moment between a new load and the end of the run before it, both are there after the start (known since B1).
- Every refusal has the sentence of its kind and not of its reason. A code for each reason would be a package of its own.
- The three fixes of the third round were not reviewed again.

Not checked: real tablets and phones, a real family, a screen reader. Tag and the family week on the joint state are with the flexd chain, after its fix for the drying at
the end of a dishwasher.
