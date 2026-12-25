# M2: a page to run flexd by hand

Branch `feat/flexd-admin-page` in this repo. Needs M1. Card FLEXD-1. Size M.

## Why

Whoever looks after the house should not need a YAML file, a terminal or an agent to add a machine, see today's times
or find out why something did not happen.

## Steps

1. One page served by flexd at `/`, in English and German, usable on a phone and on a wall display. Plain HTML, CSS
   and a little JavaScript in the package: no build step, no framework, nothing loaded from other servers.
2. Today: every need with its suggested and latest time and state, and the buttons "loaded", "I set this time", "it
   runs", "done", "not today".
3. Machines: add from a device type, name, programs, ready-by rules, quiet times. Entries from `flexd.yaml` are shown
   and marked as coming from the file.
4. Is it working: EMHASS reachable, last plan and its age, last error in plain words with what to do, the
   settings in effect and where each comes from (default, file, environment). No secrets.
5. A timeline of the next 24 hours: machines, car, fixed loads, price.
6. It uses the public API only. What it needs and the API lacks goes into the API, for everybody.
7. Login with the token from F5. With no token set, the page says that anybody in the network can use it.

## Done when

- Browser tests run the path: add a dishwasher, press "loaded", see a time, take it, report it running. Once on a
  narrow screen, once with the token on, once with EMHASS down.
- Usable by keyboard, readable contrast, no text that depends on colour alone.
- Content security policy without inline scripts; device names with markup in them are shown as text (test).
- Screenshots of the three views are in the docs.
