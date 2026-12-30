"""What Home Assistant needs to show every machine by itself: one retained message per
machine for its MQTT discovery (https://www.home-assistant.io/integrations/mqtt/).

Names, loads and programs go there as values and options, never into a template. Ids come
from the id of the machine, so a new name changes no entity.
"""

import re

from flexd import __version__
from flexd.config import MqttConfig
from flexd.needs import State
from flexd.words import Words

SOURCE = "home-assistant"  # as which it reports, see MqttBridge
# what Home Assistant listens to unless somebody has changed it
PREFIX = MqttConfig.model_fields["discovery_prefix"].default
# see flexd.device_view.said_state
STATES = ("none", *State, "probably-done", "unconfirmed")

# key: (platform, words, what it does or shows). An empty object is a report without details.
BUTTONS = {
    "loaded": ("ha_loaded", "announce", '{"loaded": true}'),
    "set": ("phone_set", "set", "suggested"),
    "running": ("it_runs", "running", "{}"),
    "cancel": ("cancel_load", "cancel", "{}"),
    "taken-out": ("taken_out", "taken-out", "{}"),
}
TIMES = {
    "best-start": ("best_start", "best_start"),
    "latest-start": ("ha_latest_start", "latest_start"),
    "ready": ("ha_ready", "ready_at"),
}


def buttons_of(device: dict) -> dict[str, tuple]:
    """One that is only watched has at most the one that says that it is empty, like every
    machine whose load must not lie in it."""
    there = set() if device["watch_only"] else BUTTONS.keys() - {"taken-out"}
    if device["definition"]["attended"] == "end":
        there |= {"taken-out"}
    return {key: button for key, button in BUTTONS.items() if key in there}


def id_of(base_topic: str, device: str) -> str:
    """No two flexd on one broker have the same: the id of a machine has no "_", and in the
    topic every other sign is written as its number."""
    root = re.sub(r"[^a-zA-Z0-9-]", lambda m: f"_{ord(m[0]):x}_", base_topic)
    return f"{root}_{device}"


def config_topic(prefix: str, base_topic: str, device: str) -> str:
    return f"{prefix}/device/{id_of(base_topic, device)}/config"


def program_labels(device: dict, words: Words) -> dict[str, str]:
    """id -> as people read it; the id itself where two would read alike."""
    ids, own = device["choices"], device["programs"]
    said = {i: words.program(i) if i in own else words("any_program") for i in ids}
    alike = {s for s in said.values() if [*said.values()].count(s) > 1}
    return {i: i if s in alike else s for i, s in said.items()}


def panel(device: dict, words: Words) -> dict:
    """What the sensors show, in words; None is unknown there."""
    need, labels = device["need"], program_labels(device, words)
    state = need["state"] if need else "none"
    waits, lives = state in ("open", "set"), state in ("open", "set", "running")
    program = need["program"] if lives else None
    return {
        "state": words(state),
        "best_start": need["start_at"] if waits else None,
        "latest_start": need["latest_start"] if waits else None,
        "ready_at": need["ready_at"] if lives else None,
        "program": program and labels.get(program, words.program(program)),
        "next_program": labels.get(device["next_program"]),
        "start_now_until": need and need["start_now_until"],
    }


def config(device: dict, words: Words, base: str) -> dict:
    """The message for one machine. A component that it does not have is named with its
    platform alone: that removes one from before."""
    name, own_id = device["id"], id_of(base, device["id"])
    is_watched, definition = device["watch_only"], device["definition"]
    plan, report = f"{base}/plan/devices/{name}", f"{base}/devices/{SOURCE}/{name}"
    parts: dict[str, dict] = {}

    def add(key: str, platform: str, said: str, there: bool = True, **more) -> None:
        part = {"platform": platform}
        if there:
            entity = f"{own_id}_{key}".replace("-", "_").lower()
            part |= {
                "unique_id": f"{own_id}_{key}",
                "default_entity_id": f"{platform}.{entity}",
                "name": words(said),
                **more,
            }
        parts[key] = part

    for key, (said, leaf, payload) in BUTTONS.items():
        there = key in buttons_of(device)
        command = {"command_topic": f"{report}/{leaf}", "payload_press": payload}
        add(key, "button", said, there, **command)

    def shown(value: str) -> dict:
        return {
            "state_topic": f"{plan}/panel",
            "value_template": f"{{{{ value_json.{value} }}}}",
        }

    labels = program_labels(device, words)
    add(
        "program",
        "select",
        "program",
        not is_watched and bool(labels),
        command_topic=f"{report}/program",
        options=[*labels.values()],
        **shown("next_program"),
    )
    states = {"device_class": "enum", "options": [words(s) for s in STATES]}
    add("state", "sensor", "ha_state", **states, **shown("state"))
    add("recommended-program", "sensor", "ha_program", **shown("program"))
    for key, (said, value) in TIMES.items():
        there = key == "ready" or not is_watched
        times = {"device_class": "timestamp", **shown(value)}
        add(key, "sensor", said, there, **times)
    # A broker may give back an old value after both were away; its time says that it is old.
    until = "value_json.start_now_until"
    signal = {
        "state_topic": f"{plan}/panel",
        "value_template": f"{{{{ 'ON' if {until} and as_datetime({until}) > now() else 'OFF' }}}}",
    }
    add("start-now", "binary_sensor", "phone_start_now", not is_watched, **signal)
    kind = definition.get("type")
    return {
        "device": {
            "identifiers": [own_id],
            "name": device["name"],
            "manufacturer": "flexd",
            "serial_number": name,  # its id, for automations
            **({"model": words(kind)} if kind else {}),
        },
        "origin": {"name": "flexd", "sw_version": __version__},
        "availability": [{"topic": f"{base}/availability"}],
        "components": parts,
    }
