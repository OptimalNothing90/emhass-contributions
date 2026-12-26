# flexd 0.4.1: size and plausibility

Review by `gpt-6.3-astra` on 2026-12-26 at tag `flexd-v0.4.1`, reading only. Findings 1, 6, 7, 8 and 13 were checked in the source by us and hold. **The others are its
word: check each one in the source before acting on it.** Its full report (German, 66 findings with file and line) is not published.

## Size

| | Lines | Same behaviour, cleaned up |
|---|---:|---:|
| Source with page | 16,993 | 16,600 to 16,800 |
| Tests | 26,143 | 25,500 to 25,800 |
| Guides | 2,343 | 2,260 to 2,300 |

**There is no large dead part.** The size comes from tasks beyond the start times: recognising programs from a meter (850 to 1,150 lines of source, 1,600 to 2,200 of tests), the backend for
evcc (800 to 950, 1,350 to 1,650), what-if planning (280 to 350, 430 to 540), undo (220 to 300, 330 to 450), a car entered by hand (170 to 250, 300 to 500), the old templates (80 to 115, 380
to 470). All estimates.

What can shrink without a decision, best first: test set-ups that are repeated (scheduler, REST, MQTT, simple API), one conversion tested in full three times, which programs `any` may take
(server and page each have a rule), the check for the dryer at night (twice), `announce` described four times, MQTT and MCP deciding things that belong to `actions`.

Not superfluous: `probably-done` beside `unconfirmed`, the checks on EMHASS's plan, the two saving thresholds, the guard against late presses.

## Plausibility

The common cause: **the page says more than flexd knows.** Four rules that would prevent most findings:

- A state says what is known.
- A recommendation says what would be sensible.
- A button says what the person tells flexd.
- An instruction for the machine names what to do at the machine.

### Wrong or missing

| # | What | Why | In 0.5.1 |
|---|---|---|---|
| 1 | "It did not run" stands also at a run that somebody has reported | It cancels the load. At `probably-done` the question is whether it is finished; "still running" is missing there | done: "Is that so?" with "Yes, finished" and "Still running"; "It never ran" only where nobody has reported a start |
| 6 | A missed load cannot be removed on the page, and it blocks the queue | `is_taken` counts `missed`, and the button to cancel is there only for `live` | done |
| 7 | "No machine runs until 16:00" | Only what waits gets new times. A time that was taken and a machine that runs stay | done |
| 8 | The wall says "Please start it now" also when flexd found no time | Two tasks with one text | done: two tasks, two texts |
| 4 | Best start 11:00, timer 4 h, which is 11:10, ready 15:00 on one card | The best time and the one the timer can hit are mixed | done: the card has the times of the step the timer can hit; the best one stands under "Why then?" |
| 13, 14 | A running machine ends at different times on *Today*, the wall and *House*; *House* draws an end where *Today* says it is unknown | Likeliest, latest and a stand-in | done: one text for the end on all views |
| 24 | With a full drum nobody can say "finished, still inside" | Only "taken out", which says both | done |
| 15 | "Latest start" means the program shown, any program, or the chain with the dryer | Three values, one word | done: it names the program, the time it has to be ready by, and the dryer. The cost of the latest start was that of another program, fixed too |
| 65 | Messages give 06:30 without the day | The page says today or tomorrow | done, in the files for Home Assistant and Node-RED |

### Says too much, or puzzles

"Loaded, I follow flexd"; "Starts 10:30" where only a plan is known; "Not today" at a running machine and for something that does not come back tomorrow; "It runs" at a load in the queue, which
ends the one before; "Moved over", which reports the dryer as started; money without currency and unit; extra cost that can be negative; "goal reached" for a forecast; "at once" that begins at
noon; "the car is probably away" when only the data is old; "everything is working" before the first plan; "set its clock".

**In 0.5.1** (numbers of the full report). Done: 2, 3, 5, 9, 10, 11, 16, 17, 19 to 23, 25 to 31, 33 to 39, 41 to 51, 52 to 66. Two people who do not know flexd, played by agents without the guide, read the pictures of five
situations; what the first one misread ("It runs" as a command, "Moved over and started" without saying what) was changed before the second one looked.

| # | Left, and why |
|---|---|
| 12 | [Power limits](../prototypes/flexd/docs/devices.md#power-limits) say already that they hold for the average of a step and protect no circuit |
| 18, 40 | "Other times" is removed in Q2 |
| 32 | "Remind" says now "Tell me again in 20 min". The card goes on showing it: whoever stands in front of it shall see it |
| 37 | The bar stays, it is called "time so far" |
| 45 | Which programs flexd may choose from stands at the machine, under *Change* |
| 58, 59 | A better general sentence. The reason itself comes from flexd in English, and folded for whoever looks after it |
| cotton 2 h 30 min | The typical values stay. The card says that they are estimates and to compare the duration |

### The typical programs

Energy and duration are plausible against data sheets of one maker. Two are on the short side: cotton with 2 h 30 min, where one machine needs 3 h 20 min at 40 °C, and the `eco` of a full washing
machine. **They are typical values and are shown as if they were known**, although the answer has `estimate`. The highest value of a profile is a mean over 15 or 30 minutes and no peak, so a power limit built on it
does not protect a fuse.
