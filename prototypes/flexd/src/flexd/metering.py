"""Runs read from a power meter: when a machine started, when it ended, what it drew.

A meter only sees watts. What it has said since the machine was last at rest is kept, by the
minute, and every question is answered from that again, so that a late reading or a second
look can still change the answer:

- A **stretch** is a time in which the machine draws power, short stops of a drum or a
  pump included. It counts from three minutes or 10 Wh on. A drum that turns for half a
  minute now and then, against creases, does not.
- A **run** is stretches with less than QUIET between them, because programs pause for up
  to ten minutes. Its end is known QUIET late and dated back. Two loads that are closer
  look like one, unless flexd knows better (cut).
- **Standby** is what the machine draws while it does nothing: an hour in which it never
  draws more than STANDBY_W, or three in which it draws little and always the same. It ends
  the run before it, and from then on the machine counts as on only above it. Known once,
  twenty minutes of it are enough.

Pure clock arithmetic, no I/O.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import accumulate, pairwise, takewhile, zip_longest

ON_W = 10.0  # above most standby, below any pump
QUIET = timedelta(minutes=20)
STOP = timedelta(minutes=1)  # shorter ones do not end a stretch
STRETCH = timedelta(minutes=3)
MIN_WH = 10.0
STANDBY_W = 25.0
IDLE_W, IDLE = 100.0, timedelta(hours=3)  # a machine with a display, a lock, a lamp
SAME = 1.3  # so far apart is the same draw
STRONG_W = 50.0  # every program draws more than this at some time
PAUSE = timedelta(minutes=5)  # at rest for so long, it can have been loaded again
HEAT_W = 300.0  # less is a pump or a drum
MINUTE, HOUR = timedelta(minutes=1), timedelta(hours=1)
# a value holds until the next one, because some meters only report changes; for longer
# than this nobody can say what happened
MAX_SILENCE, OF_CHANGES = HOUR, 3 * HOUR
# a meter that was silent for so long while nothing happened only reports changes
ONLY_CHANGES = timedelta(minutes=10)
BIN = timedelta(minutes=5)
BIN_H = BIN / HOUR
MAX_BINS = timedelta(days=1) // BIN  # longer than any program


def apart_wh(course: list[float], other: list[float]) -> float:
    """The measure of likeness for courses: how far two courses (mean watts per BIN) ever are from
    each other in the energy drawn until the same moment. One that has ended draws
    nothing more."""
    apart = accumulate(a - b for a, b in zip_longest(course, other, fillvalue=0.0))
    return max(map(abs, apart), default=0.0) * BIN_H


def may_be_apart_wh(energy_wh: float) -> float:
    """What other laundry and colder water explain, for a program that takes this much."""
    return max(50.0, 0.2 * energy_wh)


@dataclass
class Run:
    start: datetime
    end: datetime
    profile_w: list[float]  # mean power per BIN
    whole: bool  # beginning and end were seen, and nothing in between was guessed
    end_seen: bool = True  # False: the meter fell silent while the machine was on

    @property
    def energy_wh(self) -> float:
        return sum(self.profile_w) * BIN_H


@dataclass
class Piece:
    """Up to a minute in which the machine was on, or was not. The moment it changes is
    always the end of a piece."""

    begin: datetime
    end: datetime
    wh: float
    high: float
    silence: timedelta  # longest time without a reading

    @classmethod
    def held(cls, begin: datetime, end: datetime, w: float) -> "Piece":
        return cls(begin, end, w * ((end - begin) / HOUR), w, end - begin)

    def grow(self, more: "Piece") -> None:
        self.end, self.wh = more.end, self.wh + more.wh
        self.high = max(self.high, more.high)
        self.silence = max(self.silence, more.silence)


@dataclass
class Meter:
    """The readings of one machine. `feed` and `tick` return a run when one has ended."""

    on_w: float = ON_W
    pieces: list[Piece] = field(default_factory=list)
    last: tuple[datetime, float] | None = None  # the last reading holds from then on
    newest: datetime | None = None  # older readings than this come too late
    off_since: datetime | None = None  # end of the last run; None: never seen at rest
    pace: timedelta = timedelta(0)  # longest pause between two readings while at rest
    start: datetime | None = None  # of the run under way
    is_running: bool = False  # it is one for certain
    endless: bool = False  # on for longer than any program
    idle_w: float = 0.0  # what it draws while it does nothing, once that is known
    is_next: bool = False  # it was loaded again after a short rest

    def __post_init__(self) -> None:
        if self.idle_w:
            self.on_w = self._above_idle()

    def _above_idle(self) -> float:
        return max(ON_W, 1.5 * min(self.idle_w, STANDBY_W), SAME * self.idle_w)

    @property
    def is_on(self) -> bool:
        return self.last is not None and self.last[1] > self.on_w

    def feed(self, at: datetime, w: float) -> Run | None:
        if self.newest is not None and at <= self.newest:
            return None  # late or twice
        self.newest = at
        ended = self.tick(at)
        if self.last is not None:
            since, before = self.last
            if self.pieces or self.is_on:
                self._keep(Piece.held(since, at, before))
            else:
                self.pace = max(self.pace, at - since)
        if w <= self.on_w and not self.pieces:
            self.off_since = self.off_since or at
            if w < self.on_w / 2 and self.idle_w <= STANDBY_W:
                self.on_w = ON_W  # its standby is a low one after all
        self.last = at, w
        self._judge(at)
        return ended

    def tick(self, now: datetime) -> Run | None:
        """What time has decided: the last value has held until `now`."""
        if self.last is None or now <= self.last[0] or not (self.pieces or self.is_on):
            return None
        seen = self.last[0]
        regular = timedelta(0) < self.pace < ONLY_CHANGES
        if self.is_on and now - seen > (MAX_SILENCE if regular else OF_CHANGES):
            run = self._end(self._stretches(seen), whole=False)
            if run:
                run.end_seen = False
            self.off_since = None  # nobody has seen it rest
            self.last = None
            return run
        if standby := self._standby(now):
            begin = standby[0].begin
            self.idle_w = min(IDLE_W, max(p.high for p in standby))
            self.on_w = self._above_idle()
            self.pieces = [p for p in self.pieces if p.begin < begin]
            run = self._end(self._stretches(begin))
            self.off_since = self.off_since or begin
            return run
        if not self.is_on:
            found = self._stretches(now)
            rests = found[-1][1] if found else self.pieces[0].begin
            if now - rests >= QUIET and now - self._last_on() >= STOP:
                return self._end(found)
        self._judge(now)
        return None

    @property
    def rested_since(self) -> datetime | None:
        """Since when the machine had been at rest when this run began, if it had."""
        if not (self.off_since and self.start):
            return None
        rested = self.is_next or self.start - self.off_since >= QUIET
        return self.off_since if rested else None

    def rests_for(self, now: datetime) -> timedelta:
        """How long a run under way has drawn nothing."""
        if self.is_on or not self.pieces:
            return timedelta(0)
        return now - self._last_on()

    def cut(self, now: datetime, at: datetime | None = None) -> Run | None:
        """The run is over earlier than its rest alone would tell: the machine has been
        loaded again, or the time of its program is up. `at`: it was over then, and what
        came after its rest is the next one."""
        if not self.pieces or (at is None and self.is_on):
            return None
        at = at or self.last[0]
        later, pace = [p for p in self.pieces if p.begin >= at], self.pace
        self.pieces = [p for p in self.pieces if p.end <= at]
        run = self._end(self._stretches(at))
        self.is_next = run is not None
        if later:
            self.pieces, self.pace = later, pace
            self._judge(now)
        return run

    def next_load(self, now: datetime) -> tuple[Run, datetime] | None:
        """(run, when the next one began): the run up to the last rest after which the machine has begun to heat again, as
        if it had been loaded anew. Pumps and a drum that turns are no sign of that."""
        found, pieces = self._stretches(now), self._until(now)
        for before, after in reversed([*pairwise(found)]):
            if after[0] - before[1] < PAUSE:
                continue
            first = max(p.high for p in pieces if p.end <= before[1])
            second = max(p.high for p in pieces if p.begin >= after[0])
            if second < max(first / 2, HEAT_W):
                return None
            begin = found[0][0]
            profile = self._profile(begin, before[1])
            return Run(begin, before[1], profile, whole=False), after[0]
        return None

    def so_far(self, now: datetime) -> list[float]:
        """Mean power per BIN of the run under way."""
        return self._profile(self.start, now)

    def seen_until_now(self, now: datetime) -> list[float]:
        """so_far, of the BINs that are over; [] when a part of it was not measured."""
        if self.endless or self.start is None or self._is_guessed(self.start, now):
            return []
        if self.pace < ONLY_CHANGES and now - self.last[0] > self._long_silence:
            return []  # what it draws by now is a guess
        return self._profile(self.start, self.start + (now - self.start) // BIN * BIN)

    def blur_wh(self) -> float:
        """How wrong the energy of the run can be because nobody knows when, between two
        readings, the power changed."""
        if self.pace >= ONLY_CHANGES:  # it says so when it does
            return 0.0
        pieces = self._until(self.newest)
        return max((p.high * (p.silence / HOUR) for p in pieces), default=0.0)

    # -- what the readings say -------------------------------------------------------
    def _keep(self, piece: Piece) -> None:
        last = self.pieces[-1] if self.pieces else None
        if (
            last is not None
            and (last.high > self.on_w) == (piece.high > self.on_w)
            and piece.end - last.begin <= MINUTE
        ):
            last.grow(piece)
        else:
            self.pieces.append(piece)

    def _until(self, now: datetime) -> list[Piece]:
        at, w = self.last
        return self.pieces + ([Piece.held(at, now, w)] if now > at else [])

    def _last_on(self) -> datetime:
        on = (p.end for p in reversed(self.pieces) if p.high > self.on_w)
        return next(on, self.pieces[0].begin)

    def _judge(self, now: datetime) -> None:
        if not (self.pieces or self.is_on):
            return
        found = self._stretches(now)
        self.start = found[0][0] if found else None
        self.is_running = self.endless
        if found:
            begin, end = self._span(found)
            self.is_running = self.is_running or self._counts(begin, end, now)
            self.endless = self.endless or now - begin > (MAX_BINS + 1) * BIN
        if self.endless or not found:  # nothing to keep for long
            self.pieces = [p for p in self.pieces if now - p.end < 2 * HOUR]

    def _stretches(self, until: datetime) -> list[tuple[datetime, datetime]]:
        """Those that count. A long time at the beginning in which it drew no more than
        while it does nothing is no part of the program. A meter that has just come does
        not know how much that is."""
        pieces = self._until(until)
        idle = max(SAME * self.idle_w, 0.0 if self.off_since else STANDBY_W)
        lead = list(takewhile(lambda p: p.high <= idle, pieces))
        if len(lead) < len(pieces) and lead and lead[-1].end - lead[0].begin >= 2 * BIN:
            pieces = pieces[len(lead) :]
        found: list[list] = []  # begin, end, Wh
        for p in pieces:
            if p.high <= self.on_w:
                continue
            if found and p.begin - found[-1][1] <= STOP:
                found[-1][1:] = p.end, found[-1][2] + p.wh
            else:
                found.append([p.begin, p.end, p.wh])
        return [(a, b) for a, b, wh in found if b - a >= STRETCH or wh >= MIN_WH]

    def _counts(self, begin: datetime, end: datetime, now: datetime) -> bool:
        """Is that a run of a machine, and no lamp?"""
        strong = any(p.high > STRONG_W for p in self._until(now))
        return strong and self._wh(begin, end, now) >= MIN_WH

    def _wh(self, begin: datetime, end: datetime, now: datetime) -> float:
        return sum(p.wh for p in self._until(now) if p.begin >= begin and p.end <= end)

    def _profile(self, begin: datetime, end: datetime) -> list[float]:
        bins = [0.0] * -(-(end - begin) // BIN)
        for p in self._until(max(end, self.last[0])):
            a, b = max(p.begin, begin), min(p.end, end)
            watts = p.wh / ((p.end - p.begin) / HOUR)
            while a < b:
                i = (a - begin) // BIN
                edge = min(b, begin + (i + 1) * BIN)
                bins[i] += watts * ((edge - a) / BIN)
                a = edge
        return [round(w, 1) for w in bins]

    def _standby(self, now: datetime) -> list[Piece] | None:
        """The pieces at the end in which it does nothing, when they are long enough."""
        last_first = self._until(now)[::-1]

        def at_the_end(low: float, high: float) -> list[Piece]:
            return list(takewhile(lambda p: low <= p.high <= high, last_first))[::-1]

        known, level = self.idle_w, last_first[0].high
        kinds = [(0.0, STANDBY_W, HOUR)]
        if level <= IDLE_W:
            kinds.append((level / SAME, level * SAME, IDLE))
        if known:
            kinds.append((known / SAME, known * SAME, QUIET))
        for low, high, long in kinds:
            found = at_the_end(low, high)
            if found and now - found[0].begin >= long:
                return found
        return None

    def _end(self, stretches: list, *, whole: bool = True) -> Run | None:
        run = None
        if stretches:
            begin, end = self._span(stretches)
            if self.is_running or self._counts(begin, end, self.last[0]):
                self.start = begin
                whole = whole and self.rested_since is not None and not self.endless
                whole = whole and not self._is_guessed(begin, end)
                profile = [] if self.endless else self._profile(begin, end)
                run = Run(begin, end, profile, whole)
            self.off_since = end
        self.pieces, self.pace, self.start = [], timedelta(0), None
        self.is_running = self.endless = self.is_next = False
        return run

    def _is_guessed(self, begin: datetime, end: datetime) -> bool:
        """A meter that reports regularly was silent while the machine was on. Five
        minutes are little."""
        return self.pace < ONLY_CHANGES and any(
            p.high > self.on_w
            and p.silence > self._long_silence
            and begin <= p.begin < end
            for p in self.pieces
        )

    @property
    def _long_silence(self) -> timedelta:
        return max(1.2 * BIN, 3 * self.pace)

    @staticmethod
    def _span(stretches: list) -> tuple[datetime, datetime]:
        return stretches[0][0], stretches[-1][1]
