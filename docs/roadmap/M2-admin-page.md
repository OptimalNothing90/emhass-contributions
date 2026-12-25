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

## Outcome

2026-12-25, branch `feat/flexd-admin-page`. Guide with the pictures: [docs/page.md](../../prototypes/flexd/docs/page.md).

- `python -m pytest -q`: `957 passed, 1 skipped`.
- `bash tests/e2e/test_compose_smoke.sh` against EMHASS `v0.21.0`: `E2E OK`. The page comes out of the image, `status`
  names a wrong EMHASS token, `timeline` has the three loads and the prices.
- **Browser tests** (`tests/test_page.py`, installed Chrome, 27 cases): add a dishwasher, press "It is loaded", see a time, take it,
  report it running, at 320 and 1200 pixels, with the token on for everything, and with EMHASS down. By
  keyboard from loading to a time taken. Contrast at least 4.5 for text and 3 for marks, light and dark. A name with markup is shown as text.
  No view is wider than the screen.
- **Policy:** `default-src 'none'`, scripts and styles only from flexd, no inline script or style (test).
- `simplify` with four readers: about 25 items taken. Source: 1,135 lines added, 27 removed, of them 832 page
  (JavaScript, styles, texts in two languages); flexd has 7,807 lines of Python.
- Review with `gpt-6.3-astra`: 15 findings, 14 fixed, each with a test where it can be seen in a browser. The worst: "I set this time" on
  a suggestion that meant *now* saved tomorrow's date, over the API as well; two people adding a
  machine at once overwrote each other; an old card cancelled a newer run; changing a name lost typical
  programs. Not changed: a machine's suggestion stays visible after its plan has run out, because A4 keeps it on purpose.

Decisions:

- New in the API, for everybody: `GET /api/v1/status` (what is wrong, and what to do), `GET /api/v1/timeline`,
  `POST /api/v1/check-token`, `If-None-Match: *` on `PUT /api/v1/devices/{id}`. MCP's `overview` names the same problem.
- The files of the page need no token, because the token is typed there. Everything about the house does.
- The token lives in the browser, for the session unless somebody ticks the box. No cookie, so no request of another
  page can carry it.
- The page refuses to be framed. A dashboard has to link to it.
- No new setting.

Not done: MCP has no tool for the timeline or for "plan now"; `overview` has the times, and announcing plans anyway.
Not checked: Safari and Firefox, a screen reader, a real phone or wall tablet.

**Added the same day, after A5 and F3:** a machine's card says when its time depends on another one (`waits_for`), a dryer can be
announced to take over a load (`after`), and "Other times" lists a few more starts with what each costs more and which machine it
moves (`choices`), each with a button. Reviewed with `gpt-6.3-astra`: 6 findings, all fixed, among them an old price for "now" that
could still be taken an hour later.
