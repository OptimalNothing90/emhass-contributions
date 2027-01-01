#!/usr/bin/env python3
"""2026-12-25: roadmap packages F4, F6, A1, F2 and F5, one note each on FLEXD-1.

Usage: python board/2026-12-25-flexd-chain.py F4
FLEXD-1 keeps its column until the chain is done. Idempotent: marker-guarded append.
"""

from __future__ import annotations

import sys

from lib import append_to_body_idempotent, find_item, load_items, save_items

NOTES = {
    "F4": (
        "flexd can share an EMHASS with loads it does not manage. `fixed_loads` keeps a "
        "heat pump or hot water in the first slots, `solve_without_demands` keeps them and "
        "a battery planned while nothing is registered. Off by default. Compose E2E green "
        "against v0.21.0 with a thermal load and a demand."
    ),
    "F6": (
        "flexd adopts a plan only when it is EMHASS's answer to flexd's own request, "
        "begins at the right step and is one the device can follow. REST, simple API, "
        "MQTT and evcc give the same setpoint and state, and every setpoint carries its "
        "end. Behaviour that changes for existing users is in the README's changelog. "
        "Compose E2E green, including a solve without a solution after a good one."
    ),
    "A1": (
        "One registry for every need in the house. Machines with a program (dishwasher, "
        "washer, dryer) are devices in flexd.yaml. The household announces a load, flexd "
        "answers with the last possible start and keeps the state from open to done. "
        "The household starts the machine. Start times planned together are package A4."
    ),
    "F2": (
        "Standing demands reach their full hours: planned one cycle before the window "
        "opens, windows may pass midnight, `interruptible: false` keeps a block that has "
        "begun in one piece. LesIT1's pool case (10 h in a 10 h window, offset 1200 s) "
        "gives 10.0 h in the test. The reply in issue #1 is written and not posted yet."
    ),
    "A4": (
        "All machines are planned together, and each gets a start time from one plan. "
        "Named power limits, calm times, and a reason for the machine that does not fit. "
        "Tested with EMHASS's own solver and in a compose run that takes three machines "
        "through a day against v0.21.0."
    ),
    "Q1": (
        "flexd says everything once: one module of actions behind every way in, one "
        "description per setting with a generated reference, and almost nothing to "
        "set. `type: dishwasher` is enough for a machine; step length and rounding "
        "come from EMHASS. Smaller than before, routes, topics and files unchanged."
    ),
    "M1": (
        "Agents use flexd through MCP at /mcp: eight tools, 1,321 tokens. An agent that "
        "knew only the address added a dryer, announced two machines and explained the "
        "times without help. Devices can be managed over the API and MCP."
    ),
    "M2": (
        "flexd has a page at its own address, in English and German, for a phone or a "
        "wall display: today's machines with their times and buttons, adding a machine, "
        "and whether everything works, with what to do if not. No setup, nothing loaded "
        "from other servers, and only the public API behind it."
    ),
    "M3": (
        "The whole house on flexd's page: every car with its charge, goal, planned times, "
        "cost and whether the goal is reached, sun, battery and grid now and over the "
        "next 24 hours, heating under a name. Cars without evcc can be entered by hand or "
        "by an agent. A house with machines only looks as before."
    ),
    "A7": (
        "A power meter tells flexd which program runs and until when, while it runs, and "
        "how sure that is. Machines people start by hand are only watched: runs since, "
        "ready about, and a message when they are done (Home Assistant, Node-RED, MQTT)."
    ),
    "B1": (
        "What a simulated family week broke: 'done' only when it is known, a dryer keeps "
        "its quiet night, one odd run changes no program, two loads are two runs, a lamp "
        "is no run, and a page without connection says that it is old."
    ),
    "A2": (
        "From a suggested time to a running machine: blueprints for Home Assistant, flows "
        "for Node-RED, addresses for Loxone. A message with the delay to set, or a Home "
        "Connect machine that gets the start as its own timer. Tested in both programs "
        "against stand-in machines. Waits for the owner's first real run."
    ),
    "A3": (
        "flexd learns programs from a power meter: it knows when a machine runs, keeps "
        "the course of each run, and plans with it once somebody has said which program "
        "it was. Readings over MQTT, REST or a plain address, no settings."
    ),
    "F5": (
        "flexd can be opened to the home network: one switch per port, an optional API "
        "token, foreign web pages and unknown host names refused, and a bundled broker "
        "without anonymous access in which only flexd can write a plan."
    ),
    "E4": (
        "flexd as evcc's optimizer is ready for the owner's decision. Forced charging, "
        "goals beside it, the house battery and different tariffs are covered, and five "
        "simulated runs show the charger against EMHASS's plan (sun below the minimum "
        "current, phase switching, two cars, a car that leaves, mode now). Off by "
        "default; the guide for the first evening is prototypes/flexd/docs/evcc.md."
    ),
    "A5": (
        "The dryer waits for the washer, both placed together, and named machines run "
        "one at a time, pauses included. Checked against every possible order on random "
        "days. Machines are on MQTT now, with commands and retained times."
    ),
    "F3": (
        "flexd answers questions without changing anything: what if we charge the car "
        "too, and what does another start cost. Tried out with EMHASS's dry run, over "
        "REST and for agents."
    ),
    "R1": (
        "flexd 0.2.0. One command tries it without settings or a Home Assistant. A day "
        "of a whole house was played through against EMHASS v0.21.0, with a restart, an "
        "outage and the clock change. A test keeps the documents and the code together."
    ),
    "A6": (
        "flexd 0.3.0 suggests the program as well as the time. A machine announced with "
        "`program: any` gets the cheaper of the programs its device allows, and when it "
        "is too late for one, the answer names those that still fit."
    ),
    "W1": (
        "The washing gets done, then flexd saves. Several loads per machine, no waiting "
        "for a few cents, and washing ends when somebody can take it out. In the "
        "simulated week all 55 loads run now, 38 to 42 with 0.2.0. For flexd 0.4.0."
    ),
    "W2": (
        'flexd asks for less. "Loaded, I follow flexd" is one press, flexd says what to '
        "set at the machine, and a task ends when the drum is empty. Messages go to the "
        "household, the first answer counts, one reminder at most. For flexd 0.4.0."
    ),
    "W3": (
        "A page for everybody in the house. The wall says what has to be done now and "
        "can change nothing, the family announces and reports, the house has energy and "
        "settings. Each view is a link that can be taken back, and flexd itself keeps "
        "the rights. Every press can be undone for a minute. For flexd 0.4.0."
    ),
    "W4": (
        "Messages in the household's language: `language: de` for texts and buttons over "
        "REST and MQTT, a choice of language in the files for Home Assistant and Node-RED, "
        "all from the texts of the page. English is unchanged. For flexd 0.4.1."
    ),
    "C1": (
        "Machines are in Home Assistant by themselves over MQTT discovery: buttons, program, "
        'times, state, and a signal "start it now" for whatever can start a machine. One '
        "blueprint for all messages, one for a start at the machine. For flexd 0.5.0."
    ),
    "C4": (
        "Two calls for any automation, over HTTP, plain addresses, MQTT and MCP: ask when it is "
        "best to start a machine, which registers nothing, and report that it runs, also a "
        "machine flexd does not know. One guide whose examples a test runs. For flexd 0.5.0."
    ),
    "C2": (
        "Two templates per machine for Loxone Config, values and buttons, written by flexd; "
        "programs as numbers that stay. The import into a real Loxone Config is left to the "
        "owner. For flexd 0.5.0."
    ),
    "B2": (
        "The page says what flexd knows and no more: it asks where it only guesses, has one pair "
        "of times per card and one end per run, and clear buttons in English and German. After "
        "the review of size and plausibility. For flexd 0.5.1."
    ),
    "C3": (
        "One plan for the whole house by changing one address: the automation that asks EMHASS "
        "asks flexd instead, which puts machines and cars behind its loads and gives EMHASS's "
        "answer back. A simulated day against EMHASS 0.21.0; the first real house is left to "
        "the owner. For flexd 0.6.0."
    ),
    "Q2": (
        "Less to maintain: the old templates and trying out other plans are gone, the rest does "
        "the same with fewer lines (2,320 less, 473 of them source). A file that still has "
        "templates gets a message. For flexd 0.7.0."
    ),
    "B3": (
        "Late is better than tomorrow: when only the rule of the house sets the time and no "
        "program fits any more, flexd starts the quickest one now instead of a day later. When "
        "another allowed program still fits, it takes that one. Rules can name days "
        "(sat-sun 07:00). For flexd 0.8.1."
    ),
    "E5": (
        "evcc may only watch: with its automatic control off, flexd answers although evcc could "
        "command the house battery, and says that evcc only watches. Checked with a real evcc "
        "and a simulated battery. For flexd 0.8.1."
    ),
    "Q3": (
        "Running for months: a broker that comes and goes, a full disk, a clock that is not "
        "set and an EMHASS with other settings cost no plan and need nobody. What is left, and "
        "which parts are dear to maintain, stands in the package. For flexd 0.9.1."
    ),
    "Q4": (
        "devices.py is four files now, by what they answer: which machines there are, when a "
        "load may run, what a report changes, how it is shown. Nothing works differently. The "
        "limit of a power group is checked in every plan, and the page says when the disk is "
        "full. For flexd 0.9.3."
    ),
    "S2": (
        "Limits at the doors: one token is enough, also for the way to EMHASS; limits for times, "
        "sizes, numbers and words; a demand that cannot be met no longer costs the house its "
        "plan; evcc's name and link only from the evcc somebody has named. For flexd 0.10.0."
    ),
    "R4": (
        "What the first reader from outside found: flexd takes method_ts_round from the "
        "request, an automation has its answer in a bounded time, and the guide says what to do "
        "when none comes and who brings the car. For flexd 0.10.1."
    ),
    "C5": (
        "What the plan says for the house in this step, value by value: battery, sun, grid, the "
        "battery's charge and the loads EMHASS plans by itself. Over MQTT, as plain lines over "
        "HTTP, and as a file for Loxone Config. For flexd 0.11.0."
    ),
}


CARDS = {"E4": "EPIC-EVCC", "E5": "EPIC-EVCC"}


def main(package: str) -> int:
    data = load_items()
    card = CARDS.get(package, "FLEXD-1")
    it = find_item(data, card)
    marker = f"## {package} done 2026-12-25"
    changed, body = append_to_body_idempotent(
        it["draft_id"], marker, f"\n\n{marker}\n{NOTES[package]}\n"
    )
    it["body"] = body
    save_items(data)
    print(f"{card} {package}: {'appended' if changed else 'already present'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
