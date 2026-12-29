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
