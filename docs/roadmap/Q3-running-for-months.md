# Q3: running for months, and what nobody would like to own

Branch `feat/running-for-months` in this repo. Needs B3 and E5. Card FLEXD-1. Size S. flexd 0.9.1.

## Why

Before the final version the owner wants the whole of 0.8.1 looked at once with two questions: what goes wrong when it runs in a house for months, and which parts would nobody like to maintain for years. With a hint from the first house: its
broker hangs up on its clients around minute 01 and 31, and flexd then logs `mqtt publish at a change of the plan failed: not currently connected`.

## The work

1. Go through restart, clock, disk, broker, EMHASS and evcc, each gone or wrong, and check what comes back by itself. A second reading by Astra with a free hand.
2. Mend what is small and safe. The rest goes into the list below, with a recommendation.
3. No new setting, no new address, no new feature.

## Done when

- After the broker has been away, everything is there again, shown with a real broker that keeps nothing.
- A full disk, a clock that is not set and an EMHASS with other settings cost no plan and need nobody.
- The list is written.

## Outcome (2026-12-30)

**The hint from the house.** Everything was published again after each reconnect before, too: plan, machines, start signals, discovery, and last `online`. The log line came from a timer that the old connection had left behind: it woke at the next
change of the plan and spoke to a client that was gone. It now ends with its connection. Four real gaps beside it are closed:

- A cycle that ended while flexd was reconnecting did not reach `plan/state` and `plan/full` until the next one.
- A publish that failed while the connection stood was not tried again before the next cycle. Now after ten seconds.
- `plan/full` stayed at the broker when there was no plan any more. It is cleared.
- The event that a run has ended was lost when the broker was away at that moment. It is told after the reconnect.

A retained `delete` or `refresh` was followed again at every reconnect. flexd ignores retained commands now, except the two that stay true: `demands/.../set` and `messages/.../news`.

**The disk.** When it is full, flexd starts, plans and publishes. What a restart would forget is refused with the reason (HTTP 507, on every door) and nothing is half saved. Before, one file that is only a memory aid could end flexd, a load
that had ended could stop every plan, and the page got a bare error 500. What nobody waits for, such as a demand that has ended, a refresh or the standing demands, counts at once and is written when there is room.

**The clock.** flexd waits for one that stands before 2026, as on a small computer that has not asked the network yet. After a clock was put back, flexd refused every plan as older than the last one. That check is gone: the one before it, that the plan is of the run
just asked for, says all there is.

**EMHASS.** flexd looked at its step length and rounding once. Now every ten minutes, and starts again with the new ones, when the house can start with them; before, it refused every plan until somebody restarted it.

**One tolerance** for the power of a load instead of two. A car could be planned at 1,350 W and then not be let go.

**Checked** with a real Mosquitto that keeps nothing, restarted three times: all 15 retained topics are the same byte by byte. With EMHASS 0.21.0 and a data volume without a free byte: cycle, restart, cycle, and everything goes on when there
is room again. The tests are in `tests/test_months.py`; those for MQTT fail with 0.8.1, except the one that shows that it published everything again.
Suite, compose run. A reading of the whole by Astra (14 findings) and two rounds on the change (13): what was real and small is mended, the rest stands below.

### Left, for the owner to decide

What can go wrong. None of it has been seen in a house.

| | What happens | Recommendation |
|---|---|---|
| A power group of plain demands only | EMHASS keeps the limit; flexd checks its sum only when a machine is in the plan | Check it always, about 20 lines. Not a fuse either way: that is the job of the fuse box |
| A car entered by hand with a reserve | Its two demands are written one after the other. A crash between them leaves one | One write for both, about 40 lines. Moot when every car comes from evcc |
| A run that begins and ends while the broker is away | Its `event` over MQTT is not told; `phase` says `done` | Leave it. Nobody can act on it any more |
| A clock far ahead at the start | Loads that wait end as missed | Leave it. A server has a clock |
| `demands.json` and its copy both damaged | Until the next plan, a load announced anew with the same id may get the times of the old one | Drop the plan with them, about 5 lines, when the registry is touched anyway |
| The disk is full and nobody presses anything | Only the log says it | One line on the page, with the other problems there |

What nobody would like to own:

| | Why | Recommendation |
|---|---|---|
| `devices.py`, 2,440 lines | Definitions, the rules of a load and how it is described for clients live in one class | Take the description out first, it only reads. No change in what it does, so only with time for it |
| The evcc door, 790 lines | It speaks an interface that evcc gives to its own optimizer and may change with any release | Keep it, name the tested evcc version, and run the evcc stand before raising that |
| Two ways to a plan | flexd by its own clock, and flexd behind the one address of EMHASS | When the first real house runs well behind the one address, make that the only documented way |
| The topics of a machine | Listed once for sending and once for clearing | Leave it. A test fails when they differ |
| 28,000 lines of tests | Five minutes on a PC, and every change of behaviour touches several files | No new file per review any more; merge those of the reviews when they are touched |
