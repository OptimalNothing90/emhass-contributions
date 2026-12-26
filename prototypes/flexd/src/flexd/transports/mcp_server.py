"""flexd for agents: MCP over HTTP at /mcp, inside flexd (flexd.main), and over stdio with
`flexd-mcp`. Each tool is one call into flexd.actions; what is added here is wording: times
an agent can repeat to a person, and what to do next.

Access is checked in front, by the same guard as for REST (flexd.access).
"""

import asyncio
import functools
import inspect
from contextlib import contextmanager
from datetime import datetime, timedelta
from importlib.resources import files
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.tools import Tool
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import ConfigDict, Field

from flexd import journal
from flexd.actions import Actions
from flexd.cars import BY_HAND
from flexd.device_types import DEVICE_TYPES, DeviceType
from flexd.devices import programs_in_short
from flexd.errors import Conflict, Refused
from flexd.models import MAX_POWER_W
from flexd.needs import MAX_DURATION_MIN

GUIDE = files("flexd").joinpath("guide.md").read_text(encoding="utf-8")
SOURCE = "agent"
NOT_KNOWN = "only for a machine flexd does not know, both of them"
PRESS = "last change of an agent"  # no name that a client over REST can have
WAIT_S = 45.0  # for the plan after an announcement; clients give up after a minute

READS = ToolAnnotations(read_only_hint=True, open_world_hint=False)
CHANGES = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
REMOVES = CHANGES.model_copy(update={"destructive_hint": True})

Device = Annotated[str, Field(description="id of the device, see overview")]
When = Annotated[
    str | None, Field(description="HH:MM (next occurrence) or ISO 8601 with offset")
]

NEXT = {  # by phase, see flexd.devices
    "planning": "flexd is planning; call overview again in a minute.",
    "no-time": "It has no time, see reason. Another program or ready_by may help (cancel, "
    "then announce).",
    "suggested": "Tell the person the program and the start time; if nobody is there then, the machine's "
    "own delay timer can start it. When they decide on a time, take_time.",
    "now": "Now is the time: somebody should start it. Then report running.",
    "set": "When somebody has started it, report running.",
    "unconfirmed": "Nobody has said that it was started. Ask the person to look at the "
    "machine, then report running or done.",
    "queued": "Nothing yet. Its turn comes when the load before it is done; expected_start "
    "is an estimate. go_first puts it in front.",
    "running": "Nothing. It ends by itself; report done if it is ready earlier.",
    "missed": "Too late for ready_by with this program. Announce again with one under "
    "other_programs or a later ready_by, or start it now and report running.",
    "probably-done": "Its time is up, but nobody has said that it is done. Say probably.",
    "done": "Announce the next load when there is one.",
    "cancelled": "Announce it again when it is needed.",
}


def in_words(at: str, now: datetime) -> str:
    """ "2026-12-26T02:15:00+01:00 (in 3 h 10 min)"."""
    minutes = round((datetime.fromisoformat(at) - now) / timedelta(minutes=1))
    if minutes == 0:
        return f"{at} (now)"
    days, rest = divmod(abs(minutes), 24 * 60)
    parts = [(days, "d"), (rest // 60, "h"), (rest % 60, "min")]
    text = " ".join(f"{n} {unit}" for n, unit in parts if n)
    return f"{at} (in {text})" if minutes > 0 else f"{at} ({text} ago)"


def _need(need: dict, now: datetime) -> dict:
    """A need as an agent can use it; what does not apply is left out."""
    waits, first = need["state"] in ("open", "missed"), need["waits_for"]
    # until when with this program; the others have their own
    latest = {p["program"]: p["latest_start"] for p in need["programs"]}
    latest = latest.get(need["program"], need["latest_start"])
    times = {
        "start": need["start_at"],
        "ready": need["ready_at"],
        "expected_start": need["expected_start"],
        "latest_start": latest if waits else None,
        "ready_by": need["ready_by"],
    }
    said = {name: in_words(at, now) for name, at in times.items() if at}
    others = [
        {
            k: p[k]
            for k in ("program", "start_at", "latest_start", "extra_cost")
            if p[k] is not None
        }
        for p in need["programs"]
        if p["program"] != need["program"]
    ]
    return {
        "need": need["id"],
        "device": need["device"],
        **({"load": need["load"]} if need["load"] else {}),
        "program": need["program"],
        "state": need["state"],
        **said,
        **({"waiting_saves": need["waiting_saves"]} if need["waiting_saves"] else {}),
        **({"at_the_machine": need["to_set"]} if need["to_set"] else {}),
        **({"reason": need["reason"]} if need["reason"] else {}),
        **({"estimate": True} if need["estimate"] else {}),
        **({"other_programs": others} if others else {}),
        **({"only_after": f"{first} is done and it is loaded"} if first else {}),
        **(_run(need, now) if need["state"] == "running" else {}),
        "next": "Another load waits for the machine: start this one now."
        if need["better_now"]
        else NEXT[need["phase"]],
    }


def _run(need: dict, now: datetime) -> dict:
    """How far it is, and how sure its power meter is of the program."""
    gone = (now - datetime.fromisoformat(need["start_at"])) / timedelta(minutes=1)
    said = {"runs_for_min": round(gone)}
    if need["ready_at"]:
        said["of_min"] = round(need["requirement"]["duration_min"])
    if need["seen"] == "unknown":
        said["program_by_meter"] = (
            "unknown; the end is that of the usual program"
            if need["ready_at"]
            else "flexd is still learning this machine"
        )
    elif need["seen"]:
        said["program_by_meter"] = need["seen"]
    if need["maybe"]:
        said["or_ready"] = {
            m["program"]: in_words(m["ready_at"], now) for m in need["maybe"]
        }
    if need["announced_as"]:
        said["announced_as"] = need["announced_as"]
    return said


CAR = {  # by state, see flexd.cars
    "away": "not plugged in",
    "silent": "evcc has stopped reporting; it is probably away",
    "charging": "charging (measured)",
    "due": "the plan charges it now",
    "planned": "waits for its time",
    "planning": "flexd is planning; call overview again in a minute",
    "later": "its goal lies behind the end of the plan",
    "no_plan": "the plan has nothing for it",
    "no_goal": "no goal with a time; evcc decides",
}


def _car(car: dict, now: datetime) -> dict:
    """A car as an agent can use it. What was measured and what is planned stay apart."""
    reading, goal, plan = car["reading"], car["goal"], car["plan"]
    said = {"id": car["id"], "name": car["name"], "state": CAR[car["state"]]}
    if reading and not reading["old"]:
        if reading["charge_pct"] is not None:
            said["charge_pct"] = reading["charge_pct"]
        if reading["charging"]:
            said["power_w"] = reading["power_w"]
        said["measured"] = in_words(reading["at"], now)
    if goal:
        said["goal"] = {
            "missing_wh": goal["energy_wh"],
            **({"charge_pct": pct} if (pct := goal.get("charge_pct")) else {}),
            "ready_by": in_words(goal["ready_by"], now),
        }
    if plan and plan["blocks"]:
        said["plan"] = {
            "charges": [f"{b['start']} to {b['end']}" for b in plan["blocks"]],
            "energy_wh": plan["energy_wh"],
            **{k: v for k, v in plan["costs"].items() if k != "mean_price"},
        }
    if car["reaches_goal"] is not None:
        said["reaches_goal"] = car["reaches_goal"]
        if car["reached_at"]:
            said["goal_reached_at"] = in_words(car["reached_at"], now)
        if plan["missing_wh"]:
            said["short_by_wh"] = plan["missing_wh"]
    if car["source"] == "evcc":
        said["read_only"] = "goal and mode are set in evcc"
    elif not car["editable"]:
        said["read_only"] = f"from {car['source']}"
    return said


def _house(house: dict, now: datetime) -> dict:
    """The plan for this moment, with words instead of signs."""

    def way(watts: float, gives: str, takes: str) -> str:
        return f"{gives if watts >= 0 else takes} {abs(watts)} W"

    said = {
        k: house[k] for k in ("sun_w", "house_w", "price") if house.get(k) is not None
    }
    if "battery_w" in house:
        said["battery"] = way(house["battery_w"], "gives", "charges with")
        said["battery"] += "".join(
            f", {c['pct']} % at {c['at']}" for c in house["charge"]
        )
    if "grid_w" in house:
        said["grid"] = way(house["grid_w"], "buys", "sells")
    if house["next"]:
        said["next"] = f"{house['next']['name']}: {in_words(house['next']['at'], now)}"
    return said


@contextmanager
def _refusals():
    try:
        yield
    except Refused as exc:
        raise ToolError(str(exc)) from exc


def create_mcp(actions: Actions, *, wait_s: float = WAIT_S) -> MCPServer:
    tools: list[Tool] = []

    def tool(annotations: ToolAnnotations):
        """Adds a tool. A refusal of flexd becomes its answer. A plain function runs in a
        thread of its own, like the REST handlers, because it writes files."""

        def add(action):
            @functools.wraps(action)
            async def waiting_call(*args, **kw):
                with _refusals(), journal.pressing(PRESS):
                    return await action(*args, **kw)

            @functools.wraps(action)
            def call(*args, **kw):
                with _refusals(), journal.pressing(PRESS):
                    return action(*args, **kw)

            made = Tool.from_function(
                waiting_call if inspect.iscoroutinefunction(action) else call,
                description=inspect.getdoc(action),
                annotations=annotations,
                structured_output=False,
            )

            class Strict(made.fn_metadata.arg_model):
                """The SDK drops arguments it does not know. A mistyped not_before must
                not become a run in the night."""

                model_config = ConfigDict(extra="forbid")

            made.fn_metadata.arg_model = Strict
            tools.append(made)
            return action

        return add

    async def settled(need_id: str, *, fresh: bool = False) -> dict:
        """That need, once every machine has a time or a reason."""
        await actions.wait_for_times(wait_s, fresh=fresh)
        return _need(actions.need(need_id), actions.clock())

    def waiting() -> dict[str, str | None]:
        """Machines nobody has decided on yet, and their suggested starts."""
        needs = [d["need"] for d in actions.list_devices() if d["need"]]
        return {n["device"]: n["start_at"] for n in needs if n["state"] == "open"}

    @tool(READS)
    async def overview() -> dict:
        """All devices with their needs and start times, cars, other energy needs, the plan
        for this moment, and whether planning works. Start here."""
        at, found = actions.clock(), actions.list_devices()
        devices = [
            {
                "id": d["id"],
                "name": d["name"],
                "programs": d["programs"],
                "default_program": d["default_program"],
                "any_programs": d["any_programs"],
                **(
                    {"read_only": "from flexd.yaml"}
                    if d["origin"] == "file"
                    else {"version": d["version"]}
                ),
                **({"watch_only": "started by hand"} if d["watch_only"] else {}),
                # runs a power meter has seen; ask the person which program they were
                **(
                    {"unnamed": seen}
                    if (seen := [g["id"] for g in d["learned"] if g["needs_name"]])
                    else {}
                ),
                "need": d["need"]
                and _need(d["need"], at)
                # nobody has to do anything about it
                | ({"next": "Nothing."} if d["watch_only"] else {}),
                **({"queue": [_need(n, at) for n in d["queue"]]} if d["queue"] else {}),
                **(
                    {"full": f"since {d['to_empty']['since']}, not taken out yet"}
                    if d["to_empty"]
                    else {}
                ),
            }
            for d in found
        ]
        energy = [
            {
                "id": n["id"],
                "remaining_wh": round(n["requirement"]["remaining_wh"]),
                "ready_by": in_words(n["ready_by"], at),
            }
            for n in actions.list_energy()
        ]
        health = await actions.overview()
        evcc = health["evcc"]
        state, problem = health["state"], health["problem"]
        planning = {"skipped": "nothing to plan", "no-run": "no plan yet"}.get(
            state, state
        )
        if any(d["need"] and d["need"]["phase"] == "planning" for d in found):
            planning = "a new plan is on its way"
        return {
            "now": actions.devices.iso(at),
            "planning": planning,
            **({"problem": problem} if problem else {}),
            "devices": devices,
            **(
                {"cars": [_car(c, at) for c in cars]}
                if (cars := health["cars"])
                else {}
            ),
            **({"evcc_problem": evcc["problem"]} if evcc and evcc["problem"] else {}),
            **({"exceptions": today} if (today := actions.exceptions()) else {}),
            **({"energy_needs": energy} if energy else {}),
            **(
                {"planned_now": _house(house, at)} if (house := health["house"]) else {}
            ),
            **(
                {}
                if devices
                else {"next": f"Add one: save_device, type {', '.join(DEVICE_TYPES)}."}
            ),
        }

    @tool(READS)
    async def what_if(
        energy_wh: float,
        power_w: Annotated[float, Field(description="the most it can draw")],
        ready_by: str,
        not_before: When = None,
        instead_of: Annotated[
            str | None, Field(description="id of the energy need this would replace")
        ] = None,
    ) -> dict:
        """What the plan would be with this much energy more by that time, for example a
        car: when, at what extra cost, and what would move. Changes nothing."""
        at = actions.clock()
        found = await actions.what_if_energy(
            energy_wh=energy_wh,
            power_w=power_w,
            ready_by=ready_by,
            not_before=not_before,
            instead_of=instead_of,
        )
        for slot in found.get("slots", []):
            slot["start"] = in_words(slot["start"], at)
        return found

    @tool(READS)
    async def recommend(
        device: Device,
        program: str | None = None,
        ready_by: Annotated[
            str | None,
            Field(description="HH:MM or ISO 8601; the house's rule if left out"),
        ] = None,
    ) -> dict:
        """When would be the best start of a machine, without announcing it? For a load that
        is announced, what holds for that one."""
        return await actions.recommend(device, program=program, ready_by=ready_by)

    @tool(READS)
    async def choices(device: Device) -> dict:
        """A few other starts for a machine that waits, now, and one with each other
        program, with what the house pays more than at the suggested one. Use it when that
        time does not suit; the costs in explain are estimates for one run."""
        at, found = actions.clock(), await actions.choices(device)
        for other in found["others"]:
            other["start"] = other["start"] and in_words(other["start"], at)
        return found

    @tool(CHANGES)
    async def announce(
        device: Device,
        ready_by: When = None,
        program: Annotated[
            str | None,
            Field(
                description="default when left out; any: flexd picks program and time"
            ),
        ] = None,
        not_before: When = None,
        after: Annotated[
            str | None,
            Field(
                description="device whose load it takes over, e.g. washer for a dryer"
            ),
        ] = None,
        transfer_min: Annotated[
            float | None, Field(description="minutes to move that load over; 15")
        ] = None,
        load: Annotated[
            str | None, Field(description="what is in it, e.g. sports kit")
        ] = None,
        another: Annotated[
            bool,
            Field(description="one more load: it waits until the machine is free"),
        ] = False,
        then: Annotated[
            str | None, Field(description="dryer that takes this load over")
        ] = None,
        take: Annotated[
            bool, Field(description="the person follows flexd: take the time it finds")
        ] = False,
    ) -> dict:
        """The machine is loaded and shall run, or will be loaded with what comes out of
        `after`. Waits for the plan and answers with the time to start it."""
        times = {"ready_by": ready_by, "not_before": not_before}
        chain = {"after": after, "transfer_min": transfer_min}
        chain |= {"load": load, "another": another, "then": then, "take": take}
        need, new = await asyncio.to_thread(
            actions.announce, device, source=SOURCE, program=program, **times, **chain
        )
        answer = await settled(need["id"])
        how = actions.announced_since(need, actions.need(need["id"]))
        if how == "changed-since":
            answer["note"] = (
                "Somebody else has just announced it differently: like this."
            )
        elif how == "changed":
            answer["note"] = "It was announced before and has been changed to this."
        elif not new:
            answer["note"] = "It was announced before, and nothing was changed."
        elif program is None:
            others = [
                p
                for d in actions.list_devices()
                for p in d["programs"]
                if d["id"] == device and p != answer["program"]
            ]
            if others:
                answer["program"] += f" (default; also: {', '.join(others)})"
        return answer

    @tool(CHANGES)
    async def go_first(
        need: Annotated[str, Field(description="from overview, or a device")],
    ) -> dict:
        """Urgent: this load before the others that wait, and as soon as it can run."""
        run = await asyncio.to_thread(actions.go_first, need)
        return await settled(run["id"])

    @tool(CHANGES)
    def exception(
        kind: Annotated[
            Literal["quiet", "away", "holidays"],
            Field(description="no machine runs; nobody home; every day a Sunday"),
        ],
        until: When = None,
        since: When = None,
    ) -> dict:
        """Once, and it ends by itself. Without `until` it is over now."""
        return actions.set_exception(kind, until=until, since=since)

    @tool(CHANGES)
    async def take_time(
        device: Device,
        start: Annotated[str, Field(description="HH:MM, ISO 8601, or now")],
        program: Annotated[
            str | None, Field(description="if another one than suggested")
        ] = None,
    ) -> dict:
        """The person has decided on this start, suggested or not. Starts nothing. Waits
        until the other machines are planned around it, and tells their times."""
        before = waiting()
        need = await asyncio.to_thread(
            actions.set_start, device, start, program=program
        )
        others = before.keys() - {need["device"]}
        moved = before.get(need["device"]) != need["start_at"]
        answer = await settled(need["id"], fresh=moved and bool(others))
        told = {}
        for name, at in waiting().items():
            was = before.get(name)
            told[name] = at or "no time, see overview"
            if was is not None:
                told[name] += " (unchanged)" if was == at else f" (was {was})"
        return answer | ({"other_starts": told} if told else {})

    @tool(CHANGES)
    def report(
        device: Device,
        state: Literal["loaded", "running", "done", "taken_out", "remind_later"],
        started_at: Annotated[
            str | None, Field(description="ISO 8601 with offset; now when left out")
        ] = None,
        program: Annotated[
            str | None,
            Field(description="when it runs, if another one than flexd knows"),
        ] = None,
        power_w: Annotated[
            float | None, Field(gt=0, le=MAX_POWER_W, description=NOT_KNOWN)
        ] = None,
        duration_min: Annotated[
            float | None, Field(gt=0, le=MAX_DURATION_MIN, description=NOT_KNOWN)
        ] = None,
    ) -> dict:
        """A load that waited is in the machine; it runs (also right without an announcement), has finished, or is empty
        again; or tell the household in 20 minutes that it is full."""
        known = {
            "loaded": functools.partial(actions.loaded, source=SOURCE),
            "done": actions.done,
            "taken_out": actions.taken_out,
            "remind_later": actions.remind,
        }
        if state in known:
            if not (program is power_w is duration_min is None):
                raise Conflict("say program and power with running, then done")
            run = known[state](device)
        else:
            run = actions.running(
                device,
                source=SOURCE,
                started_at=started_at,
                program=program,
                power_w=power_w,
                duration_min=duration_min,
            )
        return _need(run, actions.clock())

    @tool(CHANGES)
    def undo() -> str:
        """Take back the last announce, take_time, go_first, report, cancel, exception or
        name_program of an agent, within a minute."""
        actions.undo(PRESS)
        return "It is as it was before."

    @tool(REMOVES)
    def cancel(device: Device) -> dict:
        """The machine shall not run after all."""
        return _need(actions.cancel(device), actions.clock())

    @tool(READS)
    async def explain(device: Device) -> dict:
        """Why a machine has its time: cost of one run then, now, at the last moment and
        hour by hour, price of a kWh, share of own sun if any, deadline, power limits."""
        await actions.wait_for_times(wait_s, ask=False)
        found = actions.explain(device)
        return _need(found, actions.clock()) | {
            "because": found["because"],
            "costs": found["costs"],
        }

    @tool(CHANGES)
    def save_device(
        id: Annotated[str, Field(description="lower case, digits, hyphens")],
        type: Annotated[
            DeviceType | None,
            Field(description="brings typical programs"),
        ] = None,
        name: str | None = None,
        programs: Annotated[
            list[dict] | None,
            Field(
                description="own programs instead: {id, energy_wh, duration_min, "
                "peak_w?} or {id, profile_w: [mean W per step], step_min}"
            ),
        ] = None,
        default_program: str | None = None,
        any_programs: Annotated[
            list[str] | None,
            Field(description="those `any` may use; all but quick when left out"),
        ] = None,
        deadline_rules: Annotated[
            list[dict] | None,
            Field(
                description="ready by when: {if_started_between: '06:00-12:00', "
                "finish_by: '15:00', not_before?}"
            ),
        ] = None,
        quiet: Annotated[
            list[str] | None, Field(description="must not run, e.g. 22:00-06:00")
        ] = None,
        delay: Annotated[
            Literal["start-in", "ready-in", "clock", "none"] | None,
            Field(description="its own timer: hours to the start or end, or a clock"),
        ] = None,
        delay_step_min: Annotated[float | None, Field(description="60")] = None,
        watch_only: Annotated[
            bool | None,
            Field(
                description="started by hand: no times, only how long it runs, from its "
                "power meter; needs no programs"
            ),
        ] = None,
        version: Annotated[
            str | None, Field(description="from overview, when you change a machine")
        ] = None,
    ) -> dict:
        """Add a machine or change one. What is left out stays as it is. Tell the person a
        warning before you go on."""
        given = {
            "type": type,
            "name": name,
            "programs": programs,
            "default_program": default_program,
            "any_programs": any_programs,
            "deadline_rules": deadline_rules,
            "quiet": quiet,
            "watch_only": watch_only,
            "delay": delay,
            "delay_step_min": delay_step_min,
        }
        wanted = {k: v for k, v in given.items() if v is not None}
        saved, new = actions.save_device(id, wanted, keep=True, version=version)
        safety = saved["safety"]
        warning = {} if safety is None or safety["kept"] else {"warning": safety["why"]}
        return warning | {
            "added" if new else "changed": saved["definition"]
            | {"programs": programs_in_short(saved["definition"])},
            "next": "Its readings go to POST /api/v1/devices/<id>/power."
            if saved["watch_only"]
            else f"When it is loaded, announce {id}.",
        }

    @tool(CHANGES)
    def plan_car(
        car: Annotated[str, Field(description="id; a new one adds a car")],
        energy_wh: Annotated[
            float,
            Field(
                description="still missing, from the socket: a tenth more than the battery takes; 0 withdraws"
            ),
        ],
        max_w: float = 11000,
        ready_by: When = None,
        min_w: float = 0,
        not_before: When = None,
        name: str | None = None,
        reserve_wh: Annotated[
            float | None,
            Field(description="part of it to be charged first, whatever it costs"),
        ] = None,
    ) -> dict:
        """Plan the charging of a car that evcc does not manage, or change it. Give all
        values again. flexd does not see what it has charged."""
        if not energy_wh:
            actions.withdraw(car, BY_HAND)
            return {"withdrawn": car}
        if ready_by is None:
            raise ToolError("ready_by is missing: ask until when")
        found = actions.plan_car(
            car,
            energy_wh=energy_wh,
            max_w=max_w,
            min_w=min_w,
            ready_by=ready_by,
            not_before=not_before,
            name=name,
            reserve_wh=reserve_wh,
        )
        return _car(found, actions.clock())

    @tool(CHANGES)
    def name_program(
        device: Device,
        learned: Annotated[str, Field(description="id under `unnamed`, see overview")],
        program: Annotated[
            str | None,
            Field(
                description="what it was, such as eco; the same as learned: none of "
                "those described; null: forget it"
            ),
        ],
    ) -> dict:
        """Say which program a run was that a power meter has seen. flexd then plans with
        what the machine really drew."""
        if program is None:
            actions.forget_learned(device, learned)
            return {"forgotten": learned}
        saved = actions.name_learned(device, learned, program)
        return {"programs": saved["programs"]}

    @tool(REMOVES)
    def remove_device(device: Device) -> str:
        """Forget a machine. Not possible while it has a need, or from flexd.yaml."""
        actions.remove_device(device)
        return f"{device} is removed."

    server = MCPServer(
        "flexd", title="flexd", instructions=GUIDE, log_level="WARNING", tools=tools
    )

    @server.resource("flexd://guide", mime_type="text/markdown")
    def guide() -> str:
        """Words and rules of flexd."""
        return GUIDE

    return server


def http_parts(actions: Actions) -> dict:
    """What an app needs to answer at /mcp: its `routes` and its `lifespan`; the one of a
    mounted app never runs. Every request stands alone, so a restart of flexd cuts nobody
    off. The guard in front of the app has checked host, origin and token."""
    server = create_mcp(actions)
    inner = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )
    return {
        "routes": inner.routes,
        "lifespan": lambda _: server.session_manager.run(),
    }
