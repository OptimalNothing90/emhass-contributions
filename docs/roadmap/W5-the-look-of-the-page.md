# W5: the look of the page

Branch `feat/page-look` in this repo. Needs Q2. Runs beside B3. Card FLEXD-1. Size M. flexd 0.9.0.

## Why

The owner on 2026-12-30, translated: make the interface pretty too, but take care that it does not look like these typical AI designs. Modern, but practical and clear.

The page works and is understood; nobody has designed it. It is what people see first when flexd is published, and what a family looks at every day, on a phone in the kitchen and on a tablet on the wall.

## What good looks like

- **Somebody in a hurry gets the answer at one glance**: what do I have to do now, and when is it ready. Everything else steps back.
- **It has a character of its own that comes from the subject**: times, machines, a day with cheap and dear hours, sun and battery. Think of a good timetable, a kitchen timer, a well made appliance, and not of a dashboard kit.
- **Not this**: purple or blue gradients, glass, glow, big rounded cards in cards, a grid of equal tiles with an icon each, emoji as icons, pills everywhere, centred marketing words, text in light grey on grey, animation for its own sake.
- One family of type, few sizes, real hierarchy by size, weight and space. Few colours, each with a meaning that is the same everywhere. Numbers and times line up.
- Light and dark, both designed. 320 px to a wall tablet read from three metres. Keyboard, screen reader, contrast AA, reduced motion.

## Limits

- No framework, no build step, no fonts, icons or files from elsewhere: flexd's page works without the internet. Own small SVGs are fine.
- What the page can do, its words, addresses and ids stay. When a view is hard to understand because of its order, change the order.
- **Not more code than now**: CSS and page scripts together do not grow by more than a tenth. Remove what the new look makes needless.
- Colours, sizes and distances stand in one place as variables.

## How

Look at every view with real content first, in German: a machine that waits, one that has a time, one that runs, one to empty, a late one, nothing to do, three machines and a car, a fault, the wall, the house with its curves. Try more
than one direction before choosing; throw away. Ask `gpt-6.3-astra` for its opinion on the pictures, with the brief above and without steering it.

## Done when

- Pictures before and after of all views above, light and dark, phone and wall, looked at one by one. Those for the guides are made anew, by the script that makes them.
- Somebody who does not know flexd says from three pictures what to do now. An agent may stand in; say which it was.
- The tests of the page pass, with 320 px and the Linux font of the CI. Lines before and after.
- `simplify`, then one round with `gpt-6.3-astra` on the code.

## Outcome (2026-12-30)

**The direction: a timetable.** Ruled rows with a heavy top line instead of boxes, times as large bold tabular figures, one yellow that only means *your turn*, ink buttons (full width on a phone), what ends a run as an
underlined link. On the day ahead the price stands on top and the dearer hours are shaded behind everything below. No new file but the icon's two colours; all colours, sizes and distances are variables at the top of `page.css`.

**Decisions.**

- Yellow stands on the name and the one sentence, not on the whole card: whole yellow cards, with the forms for the next load on them, were loud and hard to read.
- Yellow: something to take out, a timer to set, a start by hand that is due (the rule of the wall), a load whose turn has come, a run flexd cannot account for, a load that is too late. A machine with a timer set starts by
  itself and stays white. The question which program a measured run was stays white too: nothing has to be done now.
- Order on *Today*: yellow first, then a time or running, then nothing to do.
- After a press the card stays in sight, as it may have moved.
- Rejected: a dark "appliance panel" with monospace displays. It needs a second typeface and looks like a developer tool.
- The logo is yellow although nobody has to do anything: it is the mark, not a state.

**Astra's opinion on the pictures** (before the design, not steered): also a timetable, ordered by urgency. Taken: that. Not taken: a warm white, a green accent and an ochre sun, as more colours with more meanings.

**Somebody who does not know flexd** (an agent, `general-purpose` with `sonnet`, three phone and wall pictures): named the right jobs in all three, "empty the dryer" and "set the dishwasher's timer to 09:30". Unsure about: the word
"jetzt" alone under a noted start (wording as before), two yellow cards look equally urgent, and the wall shows no clock.

**Checked.** After the merge of 0.8.1: suite `2188 passed, 1 skipped, 1 failed`, the failure being the version bumped while it ran; then `tests/test_docs.py` 165 passed, and the page tests with 0.9.0 `348 passed`. 320 px: no view wider
than the screen. Guide pictures made anew with `python -m tests.screenshots`. Lines of CSS and page scripts: 1,570 before (0.8.1), 1,654 now, +5 %. CI on `main` at 21fcd9b, Linux: `2189 passed, 1 skipped`. Tagged `flexd-v0.9.0`;
the image workflow skipped, nothing was uploaded.

`simplify` with four reviewers: the turn is decided in the card instead of twice, dead rules and variables removed. `gpt-6.3-astra` on the code: 6 findings. Fixed: `toSorted` is missing in Safari before 16; a timer's machine turned
yellow at its start; a load whose turn had come without a time stayed white; a long name made the page wider than a phone; the focus on *Undo* was as dark as its ground. Not fixed: the yellow logo (above).

**Open.**

- Keyboard focus is lost when the pressed button is gone after the press. It was so before; the new order does not change it.
- The yellow on the phone and on the wall are two rules, in `page.js` and in the server. They agree today.
- Not checked: a real iPhone, Safari, a real tablet on a wall.

### After the acceptance (0.9.2)

- *Today* was too long on a phone. A machine with nothing to do, and the next load under a full one, is one line and one
  button; the rest, and the other ways of a waiting machine, are behind **Something else**.
- A shut fold sends nothing of its own, so a press always means what the line says. No code forgets or resets a choice.
- The keyboard stays at its card when the pressed button is gone; `draw()` does that for every redraw.
- CSS plus page scripts: 1,654 lines before, 1,682 after. The owner asked for fewer if possible; the fold did not allow it.
