"""MQTT transport: demand intake + retained plan publish. Broker optional; REST never depends on this.

publish_plan/clear_expired are idempotent by construction (retained messages),
which the scheduler's at-least-once on_cycle_end delivery requires.
"""

import asyncio
import json
import logging
from datetime import datetime

from fastapi import HTTPException
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

from flexd.models import Demand, utcnow
from flexd.registry import OwnershipError, RegistryFull
from flexd.start_times import Conflict
from flexd.templates import TemplateRunWithdrawn
from flexd.transports import live_demand_view, reject_standing_squat
from flexd.transports.programs import ACTIONS, REFUSED, error_of, perform

log = logging.getLogger(__name__)


class MqttBridge:
    def __init__(
        self,
        *,
        client,
        base_topic: str,
        registry,
        view,
        scheduler,
        standing=None,
        templates=None,
        message_expiry: bool = False,
        advisor=None,
    ):
        self._client = client
        self._base = base_topic.rstrip("/")
        self._registry = registry
        self._view = view
        self._scheduler = scheduler
        self._standing = standing
        self._templates = templates  # template intake
        self._expiry = message_expiry  # the connection speaks MQTT 5
        self._timer: asyncio.Task | None = None
        self._advisor = advisor  # start_times.StartAdvisor, None when switched off
        self._tasks: set[asyncio.Task] = set()  # keeps running answers alive

    # -- intake ---------------------------------------------------------------
    async def handle_message(self, topic: str, payload: str) -> None:
        # Match by stripping the configured base, then split the remainder: a
        # multi-segment base such as home/flexd must work (#1 Medium 10).
        prefix = self._base + "/"
        if not topic.startswith(prefix):
            log.debug("ignoring non-intake topic %s", topic)
            return
        parts = topic[len(prefix) :].split("/")
        # {base}/templates/{source}/{id}/start
        if len(parts) == 4 and parts[0] == "templates":
            _, source, template_id, action = parts
            if action != "start":
                log.debug("unknown action %r on %s", action, topic)
                return
            try:
                if self._templates is None:
                    raise KeyError(template_id)
                self._templates.start(template_id, source=source, now=utcnow())
                self._scheduler.notify_change()
            except (
                ValueError,
                KeyError,
                OwnershipError,
                RegistryFull,
                TemplateRunWithdrawn,
                HTTPException,
            ) as exc:
                detail = getattr(exc, "detail", None) or str(exc)
                await self._client.publish(
                    f"{self._base}/templates/{source}/{template_id}/error",
                    json.dumps({"error": detail}),
                    retain=False,
                )
            return
        # {base}/programs/{source}/{machine}/{ask|confirm|running|finished|cancel}
        if len(parts) == 4 and parts[0] == "programs" and self._advisor is not None:
            # an answer takes several solves; other messages must not wait for it
            task = asyncio.create_task(self._program_action(*parts[1:], payload))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            return
        # {base}/demands/{source}/{id}/{set|delete|refresh}
        if len(parts) != 4 or parts[0] != "demands":
            log.debug("ignoring non-intake topic %s", topic)
            return
        _, source, demand_id, action = parts
        try:
            if action == "refresh":
                self._registry.refresh(demand_id, source=source)
            elif action == "set":
                data = json.loads(payload)
                if not isinstance(data, dict):
                    raise ValueError("payload must be a JSON object")
                if (
                    self._standing is not None
                    and self._standing.is_standing(demand_id)
                    and source == "config"
                ):
                    energy = data.get("energy_target_wh")
                    power = data.get("nominal_power_w")
                    if (
                        not isinstance(energy, (int, float))
                        or not isinstance(power, (int, float))
                        or power <= 0
                        or energy < 0
                    ):
                        raise ValueError(
                            "correction requires numeric energy_target_wh >= 0 and nominal_power_w > 0"
                        )
                    # energy at the definition's power, not the client's (#1 Lows)
                    self._standing.correct(
                        demand_id,
                        remaining_wh=energy,
                        nominal_power_w=power,
                        now=utcnow(),
                    )
                    self._scheduler.notify_change()
                    return
                reject_standing_squat(self._standing, demand_id, source)
                data.update({"id": demand_id, "source": source})
                self._registry.upsert(Demand(**data))
                self._scheduler.notify_change()
            elif action == "delete":
                if self._standing is not None and self._standing.is_standing(demand_id):
                    if source != "config":
                        raise OwnershipError(
                            f"{demand_id} is a standing demand; only source 'config' may mark it done"
                        )
                    self._standing.mark_done(demand_id, now=utcnow())
                else:
                    try:
                        self._registry.delete(demand_id, source=source)
                    except KeyError:
                        log.debug(
                            "delete for unknown %s ignored (idempotent redelivery)",
                            demand_id,
                        )
                await self.publish_off(demand_id)  # explicit OFF before the clear
                await self._clear_demand_topics(demand_id)
                self._scheduler.notify_change()
            else:
                log.debug("unknown action %r on %s", action, topic)
        except (
            ValueError,
            KeyError,
            OwnershipError,
            RegistryFull,
            HTTPException,
        ) as exc:
            detail = getattr(exc, "detail", None) or str(exc)
            await self._client.publish(
                f"{self._base}/demands/{source}/{demand_id}/error",
                json.dumps({"error": detail}),
                retain=False,
            )

    async def _program_action(
        self, source: str, machine: str, action: str, payload: str
    ) -> None:
        """Replies on .../answer (not retained): the answer, the run, or `error`."""
        if action not in ACTIONS:
            return
        try:
            data = json.loads(payload) if payload.strip() else {}
            if not isinstance(data, dict):
                raise ValueError("payload must be a JSON object")
            reply = await perform(self._advisor, action, machine, source, data)
        except (Conflict, *REFUSED) as exc:
            reply = error_of(exc)
        except Exception as exc:
            log.exception("program action %s for %s failed", action, machine)
            reply = {"error": f"{type(exc).__name__} in flexd; see its log"}
        try:
            await self._client.publish(
                f"{self._base}/programs/{source}/{machine}/answer",
                json.dumps({"action": action, **reply}),
                retain=False,
            )
        except Exception as exc:  # broker gone meanwhile
            log.warning("mqtt answer for %s could not be sent: %s", machine, exc)

    # -- publish ----------------------------------------------------------------
    async def publish_plan(
        self, state: str, now: datetime | None = None, reason: str | None = None
    ) -> None:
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
        await self.publish_demands(now=now)
        raw = self._view.raw_plan
        if raw is not None:
            await self._client.publish(
                f"{self._base}/plan/full", json.dumps(raw), retain=True
            )

    async def publish_demands(self, now: datetime | None = None) -> None:
        """Current values of every demand. Runs again by itself when the first `on`
        value ends, so that a deadline or the end of a plan inside a step reaches
        consumers without waiting for the next cycle."""
        pinned, now = now, now or utcnow()
        ends = []
        active = self._registry.list_active(now=now)
        for demand in active:
            # same gate as the HTTP reads: a demand registered after the adopted
            # plan was solved is pending (0), not the withdrawn run's slot
            dv, _ = live_demand_view(self._registry, self._view, demand.id, now=now)
            if not (dv and dv.on):
                await self.publish_off(demand.id)
                continue
            expiry, until = None, ""
            if dv.valid_until is not None:
                ends.append(dv.valid_until)
                until = dv.valid_until.isoformat()
                expiry = max(1, int((dv.valid_until - now).total_seconds()))
            for leaf, value in (
                ("valid_until", until),  # first: a consumer reads it on `on`
                ("setpoint", str(round(dv.setpoint_w))),
                ("on", "1"),
            ):
                await self._publish_value(demand.id, leaf, value, expiry)
        # ids the adopted plan still maps but the registry no longer holds as active
        # (expired during the solve, or withdrawn before this cycle's cleanup): OFF now
        for stale_id in self._view.mapped_ids() - {d.id for d in active}:
            await self.publish_off(stale_id)
        if self._timer is not None and self._timer is not asyncio.current_task():
            self._timer.cancel()
        self._timer = None
        if ends and pinned is None:
            delay = max(0.0, (min(ends) - now).total_seconds())
            self._timer = asyncio.create_task(self._publish_again(delay))

    async def _publish_again(self, delay: float) -> None:
        await asyncio.sleep(delay + 0.05)  # past the end, not a hair before it
        try:
            await self.publish_demands()
        except Exception as exc:  # broker gone: the reconnect publishes again
            log.warning("mqtt publish at the end of a setpoint failed: %s", exc)

    async def _publish_value(
        self, demand_id: str, leaf: str, value: str, expiry_s: int | None = None
    ) -> None:
        extra = {}
        if self._expiry and expiry_s is not None:
            # MQTT 5: the broker drops the retained value by itself when it is over
            extra["properties"] = Properties(PacketTypes.PUBLISH)
            extra["properties"].MessageExpiryInterval = expiry_s
        topic = f"{self._base}/plan/demands/{demand_id}/{leaf}"
        await self._client.publish(topic, value, retain=True, **extra)

    async def publish_off(self, demand_id: str) -> None:
        """Explicit OFF (retained '0'): a consumer that keeps its last value must stop now.
        Clearing a retained topic (empty payload) is not an OFF command for every
        consumer (plan review finding 1)."""
        await self._publish_value(demand_id, "setpoint", "0")
        await self._publish_value(demand_id, "on", "0")
        await self._publish_value(demand_id, "valid_until", "")

    async def _clear_demand_topics(self, demand_id: str) -> None:
        for leaf in ("setpoint", "on"):
            await self._publish_value(demand_id, leaf, "")

    async def clear_expired(self, expired_ids: list[str]) -> None:
        """OFF first, then clear. An id withdrawn before it was ever mapped gets no
        mapped-but-inactive OFF from publish_plan, and a consumer that keeps its last
        value must still stop (#1 Medium 11 remainder)."""
        for demand_id in expired_ids:
            await self.publish_off(demand_id)
            await self._clear_demand_topics(demand_id)
