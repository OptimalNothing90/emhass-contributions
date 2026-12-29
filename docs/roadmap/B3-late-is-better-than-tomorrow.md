# B3: late is better than tomorrow, and the weekend sleeps longer

Branch `fix/late-is-better` in this repo. Needs Q2. Card FLEXD-1. Size S. flexd 0.8.1.

## Why

From the first house, 2026-12-30, version 0.7.1. The owner presses "optimise" for the dishwasher; the rule of the house says ready by 06:00.

1. After 01:00 `eco` (5 h) does not fit any more, and flexd plans it for the **next** day. The owner: dirty dishes in the morning to save 0.3 kWh is annoying; then it has to be a shorter program.
   `program: any` does that until 03:30. After that the same happens again.
2. At the weekend ready by 07:00 is fine. A rule (`deadline_rules`) knows the hour of the day and no weekday.

## The behaviour

1. **When only the rule of the house sets the time, and the nearest one cannot be met by any program that may be used, the load is not put off by a day.** flexd says "start now", with the program that is ready first
   among those allowed, and says when it will be ready and that this is later than usual. It is put off only when that brings it closer to what the rule wants, or when it must not run now.
2. **When the usual program does not fit but another allowed one does**, flexd takes that one, also without `any`, and says so. A program that somebody has named for this load stays; then the answer names the one that
   fits, as today.
3. **What stays**: a `ready_by` that a person gives for this load, quiet hours, a dryer at night, `attended`, power limits. None of them is broken for being on time.
4. **A rule can name days**, in the words `at_home` has already (`sat-sun 07:00`). They mean the day on which it is to be ready. Holidays count as Sunday. Without days a rule holds for every day.
   On the page it is one more choice at the rule and nothing for whoever does not need it.
5. The start signal, Loxone, Home Assistant and `recommendation` follow by themselves.

## Done when

- Tests by the clock, for a dishwasher of 5 h, 2.5 h and 1 h with ready by 06:00, and 07:00 on Saturday and Sunday: pressed at 22:00, 01:30, 03:45, 05:30, on Thursday, Friday and Sunday evening, on a holiday, over both clock changes.
- A dryer at 23:00 still waits for the morning.
- A load that was announced in time and that nobody started by its latest start: "start now" stays on with the next program, and it is not lost.
- The rules of "Keep it small". Reuse the parser of `at_home`.
