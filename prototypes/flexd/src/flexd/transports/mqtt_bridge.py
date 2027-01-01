"""MQTT transport: demand intake + retained plan publish. Broker optional; REST never depends on this.

publish_plan/clear_expired are idempotent by construction (retained messages),
which the scheduler's at-least-once on_cycle_end delivery requires.
"""

import asyncio
import contextlib
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path

import aiomqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

from flexd.actions import Actions
from flexd.config import MqttConfig, secret
from flexd.errors import Conflict, Invalid, Refused, Unknown
from flexd.household import REMIND_MIN
from flexd.models import CONFIG, Demand, utcnow
from flexd.needs import JUST_NOW
from flexd.storage import read_json, write_json
from flexd.transports import ha_discovery
from flexd.transports.rest_api import (
    Announce,
    Loaded,
    MAX_BODY_BYTES,
    RunningHere,
    SetStart,
)

log = logging.getLogger(__name__)

RETRY_S = 10.0
SETTLE_S = 0.5  # what a broker retains comes right after subscribing
MAX_READERS = 10  # less than flexd.actions remembers
UNDER_WAY = ("running", "unconfirmed", "set")
DEVICE_LEAVES = ("program", "start_at", "latest_start", "waits_for")
OTHER_LEAVES = ("need", "queue", "start_now_until", "start_now", "panel")
QUEUED = ("id", "load", "program", "expected_start")


def _json_object(payload: str) -> dict:
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise Invalid("payload must be a JSON object")
    return data


class MqttBridge:
    def __init__(
        self,
        *,
        client,
        base_topic: str,
        actions: Actions,
        message_expiry: bool = False,
        discovery_prefix: str = "",
        published_path: Path | None = None,
        under_way: dict[str, str] | None = None,
    ):
        self._client = client
        self._base = base_topic.rstrip("/")
        self._actions = actions
        self._registry, self._view = actions.registry, actions.view
        self._expiry = message_expiry  # the connection speaks MQTT 5
        self._sending = asyncio.Lock()
        self._timer: asyncio.Task | None = None
        self._has_ended = False
        self._state: str | None = None  # the state word last sent
        # topic -> what was last sent, and until when it holds
        self._devices: dict[str, tuple[str, str | None]] = {}
        # the same, by leaf; None: it may be there, and nobody knows what it says
        self._house: dict[str, tuple[str, datetime | None] | None] = {}
        self._discovery = discovery_prefix
        # the machines the broker may know, also from before a restart
        self._published_path = published_path
        self._published: set[str] = (
            published_path and read_json(published_path, set)
        ) or set()
        self._readers: dict[
            str, bool
        ] = {}  # who hands messages on -> `starts`, see news
        self._asked: set[str] = set()  # those that have just come
        self._said: str | None = None  # the messages the broker has
        # the runs whose end is news -> device; it outlives the connection
        self._under_way = {} if under_way is None else under_way

    # -- intake ---------------------------------------------------------------
    async def handle_message(self, topic: str, payload: str) -> None:
        """{base}/{demands|devices|messages}/{source}/{id}/{action}. A refusal is
        answered on .../error."""
        prefix = self._base + "/"  # may have segments of its own
        parts = topic.removeprefix(prefix).split("/")
        action = self._INTAKE.get((parts[0], parts[-1]))
        if not topic.startswith(prefix) or len(parts) != 4 or action is None:
            log.debug("ignoring %s", topic)
            return
        kind, source, name, _ = parts
        try:
            await action(self, source, name, payload)
            if kind in ("devices", "messages"):
                async with self._sending:
                    await self._send_devices()
        except (Refused, ValueError) as exc:
            await self._client.publish(
                f"{self._base}/{kind}/{source}/{name}/error",
                json.dumps({"error": str(exc)}),
                retain=False,
            )

    async def subscribe(self) -> None:
        for kind, action in self._INTAKE:
            await self._client.subscribe(f"{self._base}/{kind}/+/+/{action}")
        # what the broker still has of machines that are gone
        for leaf in ("devices/+/phase", "devices/+/start_now", "house/+"):
            await self._client.subscribe(f"{self._base}/plan/{leaf}")

    async def listen(self) -> None:
        async for message in self._client.messages:
            topic = str(message.topic)
            if len(message.payload) > MAX_BODY_BYTES:
                log.warning(
                    "%.200r: %d bytes are too many", topic, len(message.payload)
                )
                continue
            payload = message.payload.decode("utf-8", "replace")
            try:
                if topic.startswith(f"{self._base}/plan/devices/"):
                    if message.retain and payload:
                        await self._clear_unknown(topic.split("/")[-2])
                elif topic.startswith(f"{self._base}/plan/house/"):
                    if message.retain and payload:
                        await self._clear_old_value(topic.split("/")[-1])
                elif message.retain and not self._may_be_kept(topic):
                    # said once, long ago perhaps: it must not start a second run
                    log.warning(
                        "%.200r is retained and ignored; send it without", topic
                    )
                else:
                    await self.handle_message(topic, payload)
            except Exception:
                log.exception("mqtt message handling failed; continuing")

    def _may_be_kept(self, topic: str) -> bool:
        """What is still true at every connect: a demand with its deadline, and who reads."""
        kind, *_, action = topic.removeprefix(f"{self._base}/").split("/")
        return (kind, action) in (("demands", "set"), ("messages", "news"))

    async def _set(self, source: str, demand_id: str, payload: str) -> None:
        data = _json_object(payload)
        energy, power = data.get("energy_target_wh"), data.get("nominal_power_w")
        if source == CONFIG and self._actions.is_standing(demand_id):
            self._actions.correct(demand_id, source, remaining_wh=energy, power_w=power)
            return
        self._actions.register(Demand(**(data | {"id": demand_id, "source": source})))

    async def _refresh(self, source: str, demand_id: str, payload: str) -> None:
        self._actions.refresh(demand_id, source)

    async def _delete(self, source: str, demand_id: str, payload: str) -> None:
        with contextlib.suppress(Unknown):  # the broker may deliver it twice
            self._actions.withdraw(demand_id, source, tell_mqtt=False)
        await self.clear_expired([demand_id])

    # -- machines: the bodies are REST's, `source` comes from the topic
    async def _announce(self, source: str, device: str, payload: str) -> None:
        body = Announce(**(_json_object(payload or "{}") | {"source": source}))
        self._actions.announce(device, **body.model_dump())

    async def _set_start(self, source: str, device: str, payload: str) -> None:
        """The bare time: HH:MM, ISO 8601, `suggested` or `now`. Or the object that REST
        takes, to name another program."""
        given = payload.strip()
        data = _json_object(given) if given.startswith("{") else {"start": given}
        self._actions.set_start(device, **SetStart(**data).model_dump())

    async def _first(self, source: str, need: str, payload: str) -> None:
        self._actions.go_first(need)

    async def _running(self, source: str, device: str, payload: str) -> None:
        body = RunningHere(**(_json_object(payload or "{}") | {"source": source}))
        self._actions.running(device, **body.model_dump())

    async def _done(self, source: str, device: str, payload: str) -> None:
        only = _json_object(payload or "{}").get("if_running") is True
        self._actions.done(device, if_running=only)

    async def _loaded(self, source: str, need: str, payload: str) -> None:
        body = Loaded(**(_json_object(payload or "{}") | {"source": source}))
        self._actions.loaded(need, **body.model_dump())

    async def _taken_out(self, source: str, device: str, payload: str) -> None:
        self._actions.taken_out(device)

    async def _choose(self, source: str, device: str, payload: str) -> None:
        """An id, or as Home Assistant shows it."""
        known = self._actions.catalog.describe_device(device)
        labels = ha_discovery.program_labels(known, self._words)
        ids = {label: program for program, label in labels.items()}
        program = ids.get(payload, payload)
        await asyncio.to_thread(self._actions.choose, device, program, source=source)

    async def _answer(self, source: str, message: str, payload: str) -> None:
        await asyncio.to_thread(self._actions.answer, message, payload.strip())

    async def _news(self, source: str, name: str, payload: str) -> None:
        """From now on this client gets what is new, on .../plan/news/<source>."""
        if source not in self._readers and len(self._readers) >= MAX_READERS:
            raise Conflict(f"{MAX_READERS} clients get messages over MQTT already")
        self._readers[source] = _json_object(payload or "{}").get("starts") is True
        self._asked.add(source)

    async def _remind(self, source: str, device: str, payload: str) -> None:
        self._actions.remind(device, in_min=float(payload or REMIND_MIN))

    async def _cancel(self, source: str, device: str, payload: str) -> None:
        self._actions.cancel(device)

    async def _power(self, source: str, device: str, payload: str) -> None:
        # the end of a run is written to the disk
        await asyncio.to_thread(self._actions.reading, device, float(payload))

    _INTAKE = {
        ("devices", "power"): _power,
        ("demands", "set"): _set,
        ("demands", "refresh"): _refresh,
        ("demands", "delete"): _delete,
        ("devices", "announce"): _announce,
        ("devices", "set"): _set_start,
        ("devices", "running"): _running,
        ("devices", "first"): _first,
        ("devices", "loaded"): _loaded,
        ("devices", "done"): _done,
        ("devices", "cancel"): _cancel,
        ("devices", "taken-out"): _taken_out,
        ("devices", "remind"): _remind,
        ("devices", "program"): _choose,
        ("messages", "answer"): _answer,
        ("messages", "news"): _news,
    }

    # -- publish ----------------------------------------------------------------
    async def publish_plan(
        self,
        state: str | None = None,
        now: datetime | None = None,
        reason: str | None = None,
    ) -> None:
        """State, every demand and the full plan. Without `state` the current one."""
        async with self._sending:
            if now is None:
                self._try_again()
            await self._send_state(state, reason, now or utcnow())
            await self._send_demands(now)
            raw = self._view.raw_plan  # none: what the broker has is no plan any more
            await self._client.publish(
                f"{self._base}/plan/full", json.dumps(raw) if raw else "", retain=True
            )

    async def _send_state(
        self, state: str | None, reason: str | None, now: datetime
    ) -> None:
        if (
            state is None or state == "ok"
        ):  # an `ok` ages, the results of a cycle do not
            state, why = self._actions.status(now)
            reason = reason or why
        await self._client.publish(
            f"{self._base}/plan/state",
            json.dumps(
                {
                    "state": state,
                    "generated_at": self._view.generated_at,
                    "reason": reason,  # stale_inputs and rejected; display only
                }
            ),
            retain=True,
        )
        self._state = state

    async def _send_demands(self, pinned: datetime | None = None) -> None:
        """Current values of every demand, and the machines. The caller holds the lock: the values are read
        and sent in one go, so an older ON can never follow a newer OFF.

        A timer sends them again at the next change the plan itself holds (a slot with
        another power, a deadline, the end of the plan), so that consumers need not wait
        for the next cycle."""
        now = pinned or utcnow()
        if pinned is None:
            self._try_again()
        changes = [self._view.usable_until] if self._view.usable(now) else []
        devices = self._actions.list_devices()
        for device in devices:  # its phase changes by the clock
            times = device["need"] or {}
            known = "start_at", "latest_start", "ready_at", "start_now_until"
            given = (times.get(k) for k in known)
            for at in map(datetime.fromisoformat, filter(None, given)):
                # a start nobody has reported becomes doubtful a little later
                changes += [t for t in (at, at + JUST_NOW) if t > now]
        active = self._registry.list_active(now=now)
        for demand in active:
            # same gate as the HTTP reads: a demand registered after the adopted
            # plan was solved is pending (0), not the withdrawn run's slot
            dv, _ = self._actions.setpoint(demand.id, now)
            planned = self._view.demand_view(demand.id, now=now)
            changes += [
                at
                for at in (
                    planned and planned.changes_at,
                    dv and dv.valid_until,
                    demand.window_start,
                    *(edge for window in demand.quiet for edge in window),
                )
                if at and at > now
            ]
            if not (dv and dv.on):
                await self._send_off(demand.id)
                continue
            expiry, until = None, ""
            if dv.valid_until is not None:
                until = dv.valid_until.isoformat()
                expiry = max(1, int((dv.valid_until - now).total_seconds()))
            for leaf, value in (
                ("valid_until", until),  # first: a consumer reads it on `on`
                ("setpoint", str(round(dv.setpoint_w))),
                ("on", "1"),
            ):
                if pinned is None and dv.valid_until and utcnow() >= dv.valid_until:
                    await self._send_off(demand.id)  # it ran out while being sent
                    break
                await self._publish_value(demand.id, leaf, value, expiry)
        # ids the adopted plan still maps but the registry no longer holds as active
        # (expired during the solve, or withdrawn before this cycle's cleanup): OFF now
        for stale_id in self._view.mapped_ids() - {d.id for d in active}:
            await self._clear_demand(stale_id)
        # by its own clock: the demands may have taken a while
        if next_step := await self._send_house(pinned or utcnow()):
            changes.append(next_step)
        await self._send_devices(devices)
        self._wake_at(min(changes) if changes and pinned is None else None)

    async def _send_house(self, now: datetime) -> datetime | None:
        """What the plan says for the house; when its next step begins. `valid` is the
        first to go and the last to come: whoever reads the others goes by it."""
        values, until, next_step = self._actions.house_values(now)
        left = until and max(1, int((until - now).total_seconds()))

        async def say(leaf: str, value: str) -> None:
            if self._house.get(leaf) == (value, until):
                return
            self._house[leaf] = None
            await self._publish(f"{self._base}/plan/house/{leaf}", value, left)
            self._house[leaf] = value, until
            if not value:
                del self._house[leaf]

        said = {name: str(value) for name, value in values.items()}
        if said:
            said["valid_until"] = until.isoformat()
        else:
            await say("valid", "0")
        for leaf in [*said, *(self._house.keys() - said.keys() - {"valid"})]:
            await say(leaf, said.get(leaf, ""))
        if said:
            await say("valid", "1")
        return next_step

    async def _clear_old_value(self, leaf: str) -> None:
        """Of a plan from before the connection, with a load or a battery more."""
        async with self._sending:
            if leaf not in self._house:
                self._house[leaf] = None  # when it fails, the next values clear it
                await self._publish(f"{self._base}/plan/house/{leaf}", "", None)
                del self._house[leaf]

    def close(self) -> None:
        """The connection has ended."""
        self._wake_at(None)
        self._has_ended = True

    def _try_again(self) -> None:
        """Before something is sent: a little later, unless all of it goes well."""
        self._wake_at(utcnow() + timedelta(seconds=RETRY_S))

    def _wake_at(self, at: datetime | None) -> None:
        if self._has_ended:
            return
        if self._timer is not None and self._timer is not asyncio.current_task():
            self._timer.cancel()  # it can only be asleep: sending needs the lock
        self._timer = at and asyncio.create_task(self._send_again(at))

    async def _send_devices(self, devices: list[dict] | None = None) -> None:
        """The newest need of every machine, as REST describes it, and the values an
        automation needs on their own. Only what is new is sent. The caller holds the
        lock."""
        values: dict[str, tuple[str, str | None]] = {}
        devices = devices or self._actions.list_devices()
        for device in devices:
            need = device["need"]
            leaves = {"phase": need["phase"] if need else "none"}
            leaves |= {k: need and need[k] for k in DEVICE_LEAVES}
            leaves["need"] = need and json.dumps(need)
            leaves["queue"] = json.dumps(
                [{k: n[k] for k in QUEUED} for n in device["queue"]]
            )
            until = need and need["start_now_until"]
            # first: a consumer reads it on `start_now`, like valid_until of a demand
            leaves["start_now_until"] = until
            leaves["start_now"] = "1" if until else "0"
            if self._discovery:
                shown = ha_discovery.panel(device, self._words)
                leaves["panel"] = json.dumps(shown)
                known = ha_discovery.config(device, self._words, self._base)
                # Home Assistant gets what somebody has kept; another machine may have had
                # this id
                known = "" if device["on_trial"] else json.dumps(known)
                values[self._config_topic(device["id"])] = known, None
            for leaf, value in leaves.items():
                holds = until if leaf == "start_now" else None
                values[self._leaf(device["id"], leaf)] = value or "", holds
            if need and need["phase"] in UNDER_WAY:
                self._under_way[need["id"]] = device["id"]
        for run, device in list(self._under_way.items()):
            try:
                need = self._actions.need(run)
            except Unknown:
                need = None
            if need and need["state"] == "done":
                await self._say_done(device, need)
            # its time may be up before somebody says so, and the next one has its turn
            if not need or need["state"] in ("done", "cancelled"):
                del self._under_way[run]
        names = {d["id"] for d in devices}
        if names != self._published:
            if self._published_path is not None:  # first: what is sent must be known
                known = sorted(names | self._published)
                write_json(self._published_path, known, needed=False)
            for name in self._published - names:
                await self._clear(name)
            self._published = names
            if self._published_path is not None:
                write_json(self._published_path, sorted(names), needed=False)
        for topic, sent in values.items():
            if self._devices.get(topic) != sent:
                self._devices.pop(
                    topic, None
                )  # when it fails, nobody knows what is there
                await self._publish_until(topic, *sent)
                self._devices[topic] = sent
        self._devices = values
        await self._send_messages()

    async def send_devices(self) -> None:
        async with self._sending:
            await self._send_demands()

    async def send_messages(self) -> None:
        """Time alone makes one due."""
        async with self._sending:
            await self._send_messages()

    async def _send_messages(self) -> None:
        messages = {False: self._actions.messages()}  # by `starts`
        said = json.dumps(messages[False])
        if said != self._said:
            await self._client.publish(f"{self._base}/plan/messages", said, retain=True)
        self._said = said
        for reader, starts in self._readers.items():
            if starts not in messages:
                messages[starts] = self._actions.messages(starts=starts)
            again = reader in self._asked
            try:
                news = self._actions.news(reader, messages[starts], again=again)
            except Refused as exc:  # it costs the others nothing
                log.warning("no messages for %s: %s", reader, exc)
                continue
            if any(news.values()):  # not retained: each is told once
                topic = f"{self._base}/plan/news/{reader}"
                await self._client.publish(topic, json.dumps(news), retain=False)
        self._asked.clear()

    @property
    def _words(self):
        return self._actions.catalog.words

    def _leaf(self, device: str, leaf: str) -> str:
        return f"{self._base}/plan/devices/{device}/{leaf}"

    def _config_topic(self, device: str) -> str:
        prefix = self._discovery or ha_discovery.PREFIX
        return ha_discovery.config_topic(prefix, self._base, device)

    async def _say_done(self, device: str, need: dict) -> None:
        """Once and not retained: something to act on, not a state."""
        event = {"event": "done", "need": need["id"], "name": need["name"]}
        event |= {"started_at": need["actual_start"], "ended_at": need["ended_at"]}
        topic = f"{self._base}/plan/devices/{device}/event"
        await self._client.publish(topic, json.dumps(event), retain=False)

    async def _clear_unknown(self, name: str) -> None:
        if name not in {d["id"] for d in self._actions.list_devices()}:
            await self._clear(name)

    async def _clear(self, name: str) -> None:
        """The machine itself first, or Home Assistant reads values that are gone."""
        leaves = "phase", *DEVICE_LEAVES, *OTHER_LEAVES
        for topic in (self._config_topic(name), *(self._leaf(name, k) for k in leaves)):
            await self._client.publish(topic, "", retain=True)

    async def _send_again(self, at: datetime) -> None:
        # past the end, not a hair before it
        await asyncio.sleep(max(0.0, (at - utcnow()).total_seconds()) + 0.05)
        try:
            async with self._sending:
                now = utcnow()
                if self._actions.state(now) != self._state:
                    await self._send_state(None, None, now)
                await self._send_demands()
        except Exception as exc:  # broker gone: the reconnect sends everything again
            if self._has_ended:
                return
            log.warning("mqtt publish at a change of the plan failed: %s", exc)
            self._try_again()  # or the connection is still there

    async def _publish_until(self, topic: str, value: str, until: str | None) -> None:
        left = None
        if until is not None:  # "start it now": whatever has happened since it was read
            device = topic.split("/")[-2]
            need = self._actions.newest_need(device)
            until = need and need["start_now_until"]
            left = until and datetime.fromisoformat(until) - self._actions.clock()
            if not left or left <= timedelta(0):
                value, left = "0", None
        await self._publish(topic, value, left and max(1, int(left.total_seconds())))

    async def _publish_value(
        self, demand_id: str, leaf: str, value: str, expiry_s: int | None = None
    ) -> None:
        topic = f"{self._base}/plan/demands/{demand_id}/{leaf}"
        await self._publish(topic, value, expiry_s)

    async def _publish(self, topic: str, value: str, expiry_s: int | None) -> None:
        extra = {}
        if self._expiry and expiry_s is not None:
            # MQTT 5: the broker drops the retained value by itself when it is over
            extra["properties"] = Properties(PacketTypes.PUBLISH)
            extra["properties"].MessageExpiryInterval = expiry_s
        await self._client.publish(topic, value, retain=True, **extra)

    async def publish_off(self, demand_id: str) -> None:
        async with self._sending:
            await self._send_off(demand_id)

    async def _send_off(self, demand_id: str) -> None:
        """Explicit OFF (retained '0'): a consumer that keeps its last value must stop now.
        Clearing a retained topic (empty payload) is not an OFF command for every
        consumer."""
        await self._publish_value(demand_id, "setpoint", "0")
        await self._publish_value(demand_id, "on", "0")
        await self._publish_value(demand_id, "valid_until", "")

    async def clear_expired(self, expired_ids: list[str]) -> None:
        """OFF first, then clear. An id withdrawn before it was ever mapped gets no
        mapped-but-inactive OFF from publish_plan, and a consumer that keeps its last
        value must still stop."""
        async with self._sending:
            for demand_id in expired_ids:
                await self._clear_demand(demand_id)

    async def _clear_demand(self, demand_id: str) -> None:
        await self._send_off(demand_id)
        for leaf in ("valid_until", "setpoint", "on"):
            await self._publish_value(demand_id, leaf, "")

    async def restore(self) -> None:
        """After a (re)connect: what the broker retains may be from before the outage.
        Everything is put right before `online` tells consumers to trust it."""
        gone = self._registry.pending_clear_ids()
        await self.publish_plan()
        if not self._discovery:  # it may have been on before
            for device in self._actions.list_devices():
                await self._client.publish(
                    self._config_topic(device["id"]), "", retain=True
                )
        # an id only the old plan still knows was withdrawn while MQTT was switched off
        live = {d.id for d in self._registry.list_active()}
        await self.clear_expired(sorted({*gone, *self._view.mapped_ids()} - live))
        self._registry.clear_delivered(gone)

    async def goodbye(self) -> None:
        """Nobody can take "start it now" back once flexd is gone."""
        async with self._sending:
            for device in self._actions.list_devices():
                await self._client.publish(
                    self._leaf(device["id"], "start_now"), "0", retain=True
                )


class MqttLink:
    """The connection to the broker, for as long as flexd runs. Without a broker flexd
    goes on; the link comes back by itself."""

    def __init__(
        self,
        cfg: MqttConfig,
        actions: Actions,
        *,
        published_path: Path | None = None,
        client_factory=aiomqtt.Client,
        sleep=asyncio.sleep,
    ):
        self._cfg, self._actions = cfg, actions
        self._connect, self._sleep = client_factory, sleep
        self.bridge: MqttBridge | None = None  # None while there is no broker
        self._published_path = published_path
        self._loop: asyncio.AbstractEventLoop | None = None
        self._soon: asyncio.Task | None = None
        self._has_changed = False
        self._under_way: dict[str, str] = {}

    async def publish(self, state: str, gone: list[str], reason: str | None) -> None:
        """The end of a cycle. `gone`: ids whose topics have to be cleared."""
        if self.bridge is None:
            if gone:  # failing keeps them queued
                raise RuntimeError("no broker; the ids are kept for later")
            return
        await self.bridge.clear_expired(gone)
        await self.bridge.publish_plan(state=state, reason=reason)

    def soon(self) -> None:
        """Something has changed that is shown there; from any thread. Not at the next cycle:
        "start it now" ends when the machine runs."""
        if self.bridge is not None and self._loop is not None:
            with contextlib.suppress(RuntimeError):  # flexd is being stopped
                self._loop.call_soon_threadsafe(self._send_soon)

    def _send_soon(self) -> None:
        async def send() -> None:
            while self._has_changed:
                await asyncio.sleep(0.1)  # what belongs together goes together
                self._has_changed, bridge = False, self.bridge
                try:
                    if bridge is not None:
                        await bridge.send_devices()
                except Exception as exc:  # broker gone: the reconnect sends everything
                    log.warning("mqtt publish failed: %s", exc)

        self._has_changed = True
        if self._soon is None or self._soon.done():
            self._soon = asyncio.create_task(send())

    async def send_messages(self) -> None:
        if self.bridge is not None:
            await self.bridge.send_messages()

    async def publish_off(self, demand_id: str) -> None:
        if self.bridge is None:
            raise RuntimeError("no broker; the end of the cycle will cover it")
        await self.bridge.publish_off(demand_id)

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        cfg, password = self._cfg, secret(self._cfg.password)
        v5 = cfg.protocol == "5"
        available = f"{cfg.base_topic}/availability"
        options = {
            # the bundled broker's name for flexd (mosquitto/acl)
            "username": cfg.username or ("flexd" if password else None),
            "password": password,
            "will": aiomqtt.Will(available, "offline", retain=True),
        }
        if v5:
            options["protocol"] = aiomqtt.ProtocolVersion.V5
        while True:
            try:
                async with self._connect(cfg.host, cfg.port, **options) as client:
                    await self._serve(client, available)
            except Exception as exc:  # noqa: BLE001 - must outlive any broker fault
                log.warning(
                    "mqtt failed (%s: %s); retrying in %ss",
                    type(exc).__name__,
                    exc,
                    RETRY_S,
                )
                await self._sleep(RETRY_S)

    async def _serve(self, client, available: str) -> None:
        """One connection, until it ends."""
        cfg = self._cfg
        bridge = MqttBridge(
            client=client,
            base_topic=cfg.base_topic,
            actions=self._actions,
            message_expiry=cfg.protocol == "5",
            discovery_prefix=cfg.discovery_prefix,
            published_path=self._published_path,
            under_way=self._under_way,
        )
        listening = None
        try:
            self.bridge = bridge  # a cycle that ends from now on is told, too
            await bridge.restore()
            await bridge.subscribe()
            listening = asyncio.create_task(bridge.listen())
            # "start it now" of a machine that is gone, or runs since, must be taken back
            # before anybody may trust what is there
            await asyncio.sleep(SETTLE_S)
            await bridge.send_devices()
            await client.publish(available, "online", retain=True)
            await listening
        except asyncio.CancelledError:
            # flexd is being stopped: after a clean goodbye the broker drops the last
            # will, so say it ourselves, whatever else is stuck
            self.bridge = None
            for last in (
                bridge.goodbye(),
                client.publish(available, "offline", retain=True),
            ):
                with contextlib.suppress(Exception):
                    async with asyncio.timeout(2):
                        await last
            raise
        finally:
            self.bridge = None
            bridge.close()
            for task in (listening, self._soon):
                if task is not None:
                    task.cancel()
