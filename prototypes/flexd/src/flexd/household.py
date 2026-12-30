"""What flexd tells the people of the house, and what they tell it once: messages, and
exceptions that end by themselves.

A message goes to the household and not to a person: whoever answers first has answered for
all, and it is gone everywhere. There is one, and one more when nobody has answered; none for
a price, a plan or a run that went as it should. A fault goes to whoever looks after flexd.
"""

import contextlib
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from flexd.errors import Invalid
from flexd.models import parse_generated_at
from flexd.needs import ProgramNeed
from flexd.storage import read_json, write_json
from flexd.words import Words

NOBODY_CAME = timedelta(minutes=45)  # after a program has ended
ONCE_MORE = timedelta(hours=1)  # and this long after the first message
LATE_START = timedelta(minutes=30)  # the same for a machine that somebody has to start
NO_TIME = timedelta(minutes=15)  # so long flexd may look for one
MAY_COME_BACK = timedelta(hours=1)  # a fault that is gone by then is none
REMIND_MIN = 20

# "quiet": no machine runs. "away": no machine runs, and nobody is told anything; car and
# heating go on. "holidays": every day is a Sunday for `at_home`.
KINDS = ("quiet", "away", "holidays")
LONGEST = timedelta(days=60)

Span = tuple[datetime, datetime]


class Exceptions:
    """At most one of each kind, each with its end; over is gone."""

    def __init__(self, path: Path | None):
        self._path = path

        def check(raw: dict) -> dict[str, Span]:
            found = {}
            for kind in raw.keys() & KINDS:
                with contextlib.suppress(TypeError, ValueError):  # the others count
                    begins, ends = map(parse_generated_at, raw[kind])
                    found[kind] = begins, ends
            return found

        self._all: dict[str, Span] = (path and read_json(path, check)) or {}

    def at(self, now: datetime) -> dict[str, Span]:
        return {k: (a, b) for k, (a, b) in self._all.items() if b > now}

    def set(self, kind: str, span: Span | None, now: datetime) -> Span | None:
        """Answers what it was before."""
        if kind not in KINDS:
            raise Invalid(f"there is no exception {kind!r}; known: {', '.join(KINDS)}")
        if span is not None:
            begins, ends = span
            if not now - LONGEST <= begins < ends <= now + LONGEST or ends <= now:
                raise Invalid("an exception ends after it begins, and within 60 days")
        before = self.at(now)
        kept = {k: v for k, v in before.items() if k != kind}
        if span is not None:
            kept[kind] = span
        if self._path is not None:
            content = {k: [t.isoformat() for t in v] for k, v in kept.items()}
            write_json(self._path, content)
        self._all = kept
        return before.get(kind)

    def without_machines(self, now: datetime) -> list[Span]:
        return [span for kind, span in self.at(now).items() if kind != "holidays"]


ANSWERS = {  # what one does -> its words
    "taken-out": ("taken_out",),
    "moved-over": ("moved_over",),  # and into what
    "remind": ("remind_in", REMIND_MIN),
    "running": ("it_runs",),
    "cancel": ("cancel_load",),
}


def ring(message: dict) -> str:
    """The same for a message whose words have changed: nobody has to hear it twice."""
    return message["id"].split("~")[0]


def no_time_since(need: ProgramNeed) -> datetime:
    """So long flexd has looked for one, for somebody who follows it."""
    return need.followed_at + NO_TIME


def reminders(need: ProgramNeed, there: Callable) -> list[datetime]:
    """When it is said that this load has to come out: once and once more, or when somebody
    has asked for it. `there`: as below."""
    if need.remind_at:
        return [there(need.remind_at)]
    first = there(need.ended_at + NOBODY_CAME)
    return [first, there(first + ONCE_MORE)]


def for_the_household(
    full: list[tuple[ProgramNeed, ProgramNeed | None]],
    to_start: list[tuple[ProgramNeed, datetime]],
    without_time: list[ProgramNeed],
    names: dict[str, str],
    kinds: dict[str, str | None],
    there: Callable[[datetime], datetime],
    now: datetime,
    clock: Callable[[datetime], str],
    words: Words,
) -> list[dict]:
    """`full`: machines whose load is still in the drum, each with the need that takes it
    over. `to_start`: those that somebody has to start, and since when. `without_time`: somebody does what flexd says,
    and it had nothing to say while they were there. `there`: the first moment from then on at which
    somebody is at home and awake."""
    out = []

    def is_chosen(need: ProgramNeed) -> bool:
        """Somebody has said this hour, also when it is one at night."""
        return need.chosen_start is not None and not need.take

    def label(do: str, then: ProgramNeed | None) -> str:
        key, *about = ANSWERS[do]
        if do == "moved-over" and then:
            about = [names.get(then.device, then.device)]
        return words(key, *about)

    def add(need, kind, about: datetime | None, times, text, *answers, then=None):
        """`about`: the time that somebody has said or taken; another one makes another
        message. `times`: of the first message, and of the one that takes its place.
        `then`: the need it goes into next."""
        if now < times[0]:
            return
        which = sum(at <= now for at in times)
        of = about.strftime("-%d%H%M") if about else ""
        out.append(
            {
                "id": f"{need.id}-{kind}{of}-{which}" + (then and f"~{then.id}" or ""),
                "to": "household",
                "kind": kind,
                # the same for a message and the one that takes its place
                "tag": f"flexd-{need.id}-{kind}",
                "again": which > 1,
                "at_night": kind == "start" and is_chosen(need),
                "need": need.id,
                "device": need.device,
                "title": names.get(need.device, need.device),
                "text": text,
                "answers": [{"do": do, "label": label(do, then)} for do in answers],
            }
        )

    for need, follower in full:
        times = reminders(need, there)
        done = "done_since" if need.reported_done else "should_be_done_since"
        load = need.load or words.load(kinds.get(need.device))
        text = words(done, load, clock(need.ended_at)) + " "
        if follower is None:
            text += words("take_out")
            add(need, "empty", need.remind_at, times, text, "taken-out", "remind")
            continue
        text += words("goes_into", names.get(follower.device, follower.device))
        answers = "moved-over", "taken-out", "remind"
        add(need, "empty", need.remind_at, times, text, *answers, then=follower)
    for need, since in to_start:
        times = [since, since + LATE_START]
        if not is_chosen(need):
            times = [there(at) for at in times]
        what = [need.load, words.program(need.program.id)]
        text = words("start_yourself", ", ".join(filter(None, what)))
        add(need, "start", since, times, text, "running", "cancel")
    for need in without_time:
        latest = need.last_call
        text = words("no_time_while_there")
        if latest:
            text = words("no_time_while_there_latest", clock(latest))
        times = [there(no_time_since(need))]
        add(need, "no-time", need.followed_at, times, text, "running", "cancel")
    return out


def for_the_keeper(
    problem: dict | None, since: datetime, now: datetime, words: Words
) -> list:
    """One message for a fault that has lasted. `since`: when it was seen first."""
    if problem is None or now < since + MAY_COME_BACK:
        return []
    return [
        {
            "id": f"problem-{problem['code']}-{since:%Y%m%d%H%M}",
            "to": "keeper",
            "kind": "problem",
            "tag": "flexd-problem",
            "again": False,
            "at_night": True,
            "need": None,
            "device": None,
            "title": "flexd",
            "text": words.problem(problem),
            "answers": [],
        }
    ]
