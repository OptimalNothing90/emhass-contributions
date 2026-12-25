# The page

Open `http://<flexd-host>:8321/` in a browser, on a phone, a computer or a wall display. It is part of flexd, needs no
installation and loads nothing from other servers. It speaks English and German; the button at the top
changes the language.

The page only uses flexd's [REST API](clients/agents.md), so everything on it is open to your own automations as well.

## Today

![Today: a card for each machine and the next 24 hours](images/page-today.png)

1. Load the machine and press **It is loaded**. The program and the time by which it has to be ready can be changed
   first.
2. After some seconds there is a best start, and the delay to set on the machine. **Why then?** compares what a run
   costs then, at once and at the last moment. **Other times** has a few more to choose from, with what each costs more
   and which other machine it moves.
3. Set the machine and press **I set this time**. With another time in the field, that one counts, and flexd plans the
   other machines around it.
4. **It runs** and **It is finished** are optional. They make the plan for the other machines better.

A dryer that waits for the washing says so when it is announced: "Takes over the load of". Its card then shows that the
time holds only when the washing machine is done and its load has been moved over.

**Not today** takes the machine out of the plan. flexd switches nothing; whoever stands in front of the machine
does.

Below are other needs such as a car, and the next 24 hours: machines and needs in blue, the loads that
EMHASS plans by itself in grey, and the price. "As a table" has the same as text.

### On a wall display

Open `http://<flexd-host>:8321/#today` in the display's browser. It refreshes itself. flexd refuses to be shown
inside another page (a frame), because a foreign page could put something over the buttons: link to it from a
dashboard instead of embedding it.

## Machines

![Machines: what flexd knows about each one](images/page-machines.png)

**Add a machine** needs its kind and nothing else. Programs, times and quiet hours can be changed there. A
machine that is described in `flexd.yaml` is shown and only changed in the file.

## Is it working?

![Is it working: EMHASS, the last plan and the settings](images/page-health.png)

When something is wrong, this view and Today say what, and what to do about it. Below are EMHASS, the
last plan and all settings with where each value comes from. Secrets are only shown as "set".
`GET /api/v1/status`, `/api/v1/timeline` and `/api/v1/settings` give the same to a program.

## Who can use it

Everybody who reaches flexd, until you set a token: [who can reach what](exposure.md). With
`FLEXD_API_TOKEN` the page asks for it at the first change, with `FLEXD_API_TOKEN_FOR_READS` before it shows
anything. It keeps the token until the browser is closed, or longer on a device where you tick the box. For a
wall display that everybody can touch, that means everybody can use flexd there.
