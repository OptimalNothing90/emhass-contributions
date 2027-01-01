# The page

Open `http://<flexd-host>:8321/` in a browser, on a phone, a computer or a wall display. It is part of flexd, needs no
installation and loads nothing from other servers. It speaks English and German; the button at the top
changes the language.

The page only uses flexd's [REST API](clients/agents.md), so everything on it is open to your own automations as well.

There are three views, and nobody needs an account:

| View | For | Shows |
|---|---|---|
| **Wall** | a display in the kitchen that everybody can touch, also a child or a guest | what somebody has to do now, in large letters, and what runs. Nothing on it changes anything |
| **Family** | everybody's phone | Today: loaded, taken out, one more load, exceptions |
| **House** | whoever looks after flexd | Today, the house and its energy, machines, settings, problems |

Opened without a link, the page is the house. [Make a link](#a-link-for-each-view) for the other two.

## Today

![Today: a card for each machine](images/page-today.png)

Where it is **your turn** the name stands on yellow, and that machine comes first: something to take out, a timer to
set, a start by hand that is due, a load whose turn has come, a run flexd cannot account for, a load that is too late. Then come the machines with a time or running,
and last those with nothing to do. Times are the large figures.

A machine with nothing to do shows the program and the time it takes when nobody says another, and one button. Everything
else is behind **Something else**: the program, the time, the dryer afterwards, choosing the start yourself, and **It runs
already, I started it**. A machine that waits keeps one thing to do in sight in the same way.

1. Load the machine. To choose the start yourself, open **Something else**, change the program or the time by which it has to
   be ready if you like, and press **Loaded, I choose the time**.
   With **flexd chooses the program** it picks that as well, among those that suit a full load, and says it first: "Best: classic
   11:00". Choose it at the machine. Which programs may be used is a setting of the machine.
2. After some seconds there is a best start, and the delay to set on the machine. **Why then?**, also under **Something else**, compares what a run
   costs then, at once and at the last moment. When it is too late for a program, the card offers those that still fit.
3. Set the machine and press **I have set the timer**. With another time in the field, that one counts, and flexd plans the
   other machines around it.
4. **It runs already, I started it** (under **Something else** until the start is due) and **It is finished** are optional. They make the plan for the other machines better.

**In one press: "Loaded, use flexd's time".** This is the button in sight. flexd notes the first time it finds, and the card says what to set at the machine, for example "Set its timer now:
ready in 7 h", when you have chosen its kind of timer under Machines. "Then into the dryer" plans the dryer with it.

When washing is done, its card says so until somebody presses **Taken out**, **Moved over, I have started Dryer**, or the same with **and the next load is in**.
**Today is different** at the bottom has quiet for longer, nobody home and holidays, each with an end ([what they do](devices.md#when-today-is-different)).

**One more load**, under **Something else** while the machine waits, adds the next one while the machine is taken, with a name if you like ("sports kit"). The loads that wait stand
below, each with about when it can start. **Move to the front** moves it to the front. While another load waits, flexd does not wait for a
cheap hour, and says so when the machine's timer is set already. Else the card says what waiting saves
([when it is worth it](devices.md#waiting-has-to-be-worth-it)).

A dryer that waits for the washing says so when it is announced: "Loaded with what comes out of". Its card then shows that the
time holds only when the washing machine is done and its load has been moved over.

While a machine runs, the card says since when and about when it is ready, "at the latest" where more than one program is possible. With a
[power meter](devices.md#which-program-runs-and-until-when) flexd finds out by itself that it runs and which program it is, and
names what it can still be instead. A machine that is started by hand and
[only watched](devices.md#a-machine-that-is-only-watched) has nothing but that on its card.

**Cancel this load** takes it out of the plan. At a machine that is reported to run the same button says **It does not run after all**. flexd switches nothing; whoever stands in front of the
machine does.

**When flexd does not know, it asks.** The time of a program is up, and nobody has said that it is finished: "Is that so?", with **Yes, finished** and **Still running**. A start was planned, and nobody has said
that the machine was started: "Did it run?". A load that is too late to be ready in time stays until you give it another program or time, or cancel it, because it is in the way of the next one.

**Times and durations of the typical programs are estimates**, and the card says so. Compare the duration with the one your machine shows.

**Undo** stands at the foot of the screen for a minute after every press that concerns a machine or an exception. It is refused when somebody else has changed the
same since. A message that has gone out to other apps stays there.

**"Does this measured run belong to quick?"** When a [power meter](devices.md#let-a-power-meter-find-the-programs) has seen a program and exactly one that you have described can
have been it, the card asks. *Yes*, and flexd plans with what the machine really draws. *No*, and it stays a program of its own.

A machine without a name of its own is called what it is: "Dishwasher".

## House

![House: the cars, the house now and the next 24 hours](images/page-house.png)

Here are other needs such as a pump, and the next 24 hours: machines, cars and needs in blue, the loads that
EMHASS plans by itself in grey, and the price on top. The dearer an hour, the darker it is behind all of them.
"As a table" has the same as text.

A house with a car, sun or a battery has more here:

- **The plan for now**: sun, house, battery, grid and price as EMHASS's plan has them for this moment, and what begins next.
  These are no measurements. The battery's charge is that at the end of the running step.
- **Heating, hot water and other fixed loads**: what EMHASS plans without flexd, for information. Give them names with
  [`fixed_load_names`](emhass.md#what-the-plan-says-for-the-house). The same numbers go to [other programs](emhass.md#what-the-plan-says-for-the-house), and under *Machines* there is a file for Loxone.
- **The next 24 hours** has sun, house, battery, grid and the battery's charge under the same hours. Each has a scale of
  its own; its highest value stands beside it. Up is what is bought and what goes into the battery.

### Cars

A card says how much a car needs by when, when the plan charges it, what that costs, and whether the goal is
reached by plan. If not, it says how much will be missing. **Why then?** compares the plan with charging at once.

- **Cars in evcc** come by themselves when [flexd plans for evcc](evcc.md), with their name, charge and power as evcc
  measured them at the time shown. evcc asks every five minutes. Goal and mode belong to evcc; the card links there. When
  evcc does not say clearly which car is which, the card is called "evcc 1" and shows no charge.
- **Other cars**: *Add a car*, under Machines, or here when there is one already. Give the energy, or the battery's size and two percentages, the
  time, and what the charger can do. A part of it can be a **reserve** that is charged from the next quarter of an hour on, whatever it costs, for the unexpected. It keeps the power limits of the house: beside a machine that runs it may be less. flexd does not see how much has been charged and goes on planning the whole amount,
  so change the car when it needs less and take it out when it is done. Something of yours has to switch the charger
  by the [setpoint](clients/agents.md#2-read-the-plan-for-that-demand); flexd switches nothing.
- **Cars that a client has registered** (a demand of `type: ev`) are shown and changed there.

## On a wall display

![Wall: the washing is done](images/page-wall.png)

Make a link for the wall and open it in the display's browser. It refreshes itself. It says what somebody has to do now: take the
washing out, start a machine that has no timer. "Nothing to do right now" is the usual picture. It knows nothing about later, and while
[everybody is away](devices.md#when-today-is-different) it shows nothing at all, so nobody can read from it that the house is empty.

flexd refuses to be shown inside another page (a frame), because a foreign page could put something over the buttons: link to
it from a dashboard instead of embedding it.

## Machines

![Machines: what flexd knows about each one](images/page-machines.png)

**Add a machine** needs its kind and nothing else. Programs, times and quiet hours can be changed there. A
machine that is described in `flexd.yaml` is shown and only changed in the file.

## Is it working?

![Is it working: EMHASS, the last plan and the settings](images/page-health.png)

When something is wrong, this view and Today say what, and what to do about it. Below are EMHASS, the
last plan and all settings with where each value comes from. Secrets are only shown as "set".
`GET /api/v1/status`, `/api/v1/timeline` and `/api/v1/settings` give the same to a program.

### A link for each view

Under **Is it working?**, "Links for a tablet and the family": choose the view, give it a name ("tablet in the kitchen") and open the
address on that device, once. It is shown only when it is made. **Take back** ends it at once, also on a screen that is open.

flexd itself checks what a link may do; hiding buttons would not be enough. What each one may call is in
[`access.py`](../src/flexd/access.py), and everything new is for the house until somebody decides otherwise. The key stands behind the `#` of the address, which a browser sends to no
server. Whoever has the address has its rights, so treat the one for the house like the token.

**Without a token a link limits only whoever uses it**: at the tablet somebody can still type the plain address and is in the house. Set
`FLEXD_API_TOKEN` and `FLEXD_API_TOKEN_FOR_READS=true` to close that ([how](exposure.md#the-api-token)). The page says so as long as it is open.

## Who can use it

Everybody who reaches flexd, until you set a token: [who can reach what](exposure.md). With
`FLEXD_API_TOKEN` the page asks for it at the first change, with `FLEXD_API_TOKEN_FOR_READS` before it shows
anything. It keeps the token until the browser is closed, or longer on a device where you tick the box. Never log in with it on
a display that everybody can touch; give that one a [link](#a-link-for-each-view).
