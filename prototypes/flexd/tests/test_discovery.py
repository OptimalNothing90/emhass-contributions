"""Machines that appear in Home Assistant by themselves, the signal "start it now", and
messages without REST."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from functools import partial

import pytest

from flexd.errors import Invalid, Unknown
from flexd.transports import ha_discovery
from flexd.transports.mqtt_bridge import MqttBridge
from tests.house import SEVEN, House
from tests.test_mqtt_bridge import FakePublisher

BREAD = {
    "name": "Bread maker",
    "default_program": "white",
    "programs": [
        {"id": "white", "energy_wh": 400, "duration_min": 180},
        {"id": "dough", "energy_wh": 100, "duration_min": 90},
    ],
}
WASHER = {"type": "washing-machine", "id": "washer"}
MARKUP = '{{ states("x") }} "Eco" <1>'


class Broker(FakePublisher):
    """What it retains, and what it has passed on."""

    def __init__(self):
        super().__init__()
        self.kept, self.passed = {}, []

    async def publish(self, topic, payload=None, retain=False, **kw):
        await super().publish(topic, payload, retain, **kw)
        if not retain:
            self.passed.append((topic, payload))
        elif payload:
            self.kept[topic] = payload
        else:
            self.kept.pop(topic, None)


def connected(house, broker=None, **how):
    how = {"discovery_prefix": "homeassistant"} | how
    broker = broker or Broker()
    return broker, MqttBridge(
        client=broker, actions=house.actions, base_topic="flexd", **how
    )


def config(broker, name="bread"):
    return json.loads(broker.kept[f"homeassistant/device/flexd_{name}/config"])


def panel(broker, name="bread"):
    return json.loads(broker.kept[f"flexd/plan/devices/{name}/panel"])


def there(broker, name="bread") -> set:
    return {k for k, c in config(broker, name)["components"].items() if len(c) > 1}


async def press(bridge, broker, button, name="bread", payload=None):
    part = config(broker, name)["components"][button]
    payload = part.get("payload_press") if payload is None else payload
    await bridge.handle_message(part["command_topic"], payload)


# -- a machine from its beginning to its end -------------------------------------------------


async def test_from_a_new_machine_to_nothing_left(tmp_path):
    house = House(tmp_path, [])
    broker, bridge = connected(house)
    await bridge.restore()
    before = dict(broker.kept)
    house.actions.save_device("bread", BREAD)
    await bridge.publish_plan()
    said = config(broker)
    assert said["device"]["name"] == "Bread maker"
    assert said["components"]["program"]["options"] == [
        "white",
        "dough",
        "flexd chooses the program",
    ]
    assert panel(broker)["state"] == "nothing reported"
    await press(bridge, broker, "program", payload="dough")
    assert panel(broker)["next_program"] == "dough"
    await press(bridge, broker, "loaded")
    assert house.view_of("bread")["program"] == "dough"
    house.solver.anchor = house.anchor
    await house.scheduler.run_once()
    await bridge.publish_plan()
    shown = panel(broker)
    assert shown["best_start"] and shown["latest_start"] and shown["ready_at"]
    assert (shown["state"], shown["program"]) == ("waiting", "dough")
    ids = {k: c.get("unique_id") for k, c in said["components"].items()}
    house.actions.save_device("bread", BREAD | {"name": MARKUP})
    await bridge.publish_plan()
    again = config(broker)
    assert again["device"]["name"] == MARKUP  # as text; names are no templates there
    assert {k: c.get("unique_id") for k, c in again["components"].items()} == ids
    entities = [c.get("default_entity_id") for c in again["components"].values()]
    assert "button.flexd_bread_loaded" in entities
    await press(bridge, broker, "cancel")
    house.actions.remove_device("bread")
    await bridge.publish_plan()
    assert broker.kept.keys() - before.keys() <= {"flexd/plan/full"}


async def test_removed_while_the_broker_was_away(tmp_path):
    house = House(tmp_path, [])
    house.actions.save_device("bread", BREAD)
    broker, bridge = connected(house)
    await bridge.restore()
    house.actions.remove_device("bread")
    _, again = connected(house, broker)
    await again.restore()
    assert "homeassistant/device/flexd_bread/config" in broker.kept
    await again._clear_unknown("bread")  # what the broker still has comes on connecting
    assert not [t for t in broker.kept if "bread" in t]


async def test_the_same_after_every_restart(tmp_path):
    house = House(tmp_path, [WASHER])
    house.actions.choose("washer", "quick", source="page")
    house.actions.announce("washer", source="page")
    broker, bridge = connected(house)
    await bridge.restore()
    house.restart()
    for kept in (broker, None):  # the broker knows it still, or has forgotten all
        found, bridge = connected(house, kept)
        await bridge.restore()
        assert config(found, "washer") == config(broker, "washer")
        assert panel(found, "washer") == panel(broker, "washer")
    assert panel(found, "washer")["next_program"] == "quick"


@pytest.mark.parametrize(
    "device, missing",
    [
        ({"type": "washing-machine"}, set()),
        ({"type": "dishwasher"}, {"taken-out"}),
        ({"type": "dryer"}, {"taken-out"}),
        ({"type": "washing-machine", "watch_only": True, "programs": []}, {"loaded", "set", "running", "cancel", "program", "best-start", "latest-start", "start-now"}),
    ],
)  # fmt: skip
async def test_what_a_kind_has(tmp_path, device, missing):
    """One that is left out is named with its platform alone, so that it goes when it was
    there before."""
    house = House(tmp_path, [device | {"id": "m"}])
    broker, bridge = connected(house)
    await bridge.restore()
    every = config(broker, "m")["components"]
    assert every.keys() - there(broker, "m") == missing
    assert all(every[k].keys() == {"platform"} for k in missing)


async def test_in_german(tmp_path):
    house = House(tmp_path, [WASHER], language="de")
    broker, bridge = connected(house)
    await bridge.restore()
    said = config(broker, "washer")
    names = {k: c.get("name") for k, c in said["components"].items()}
    assert said["device"]["name"] == said["device"]["model"] == "Waschmaschine"
    assert (names["loaded"], names["start-now"]) == ("Beladen", "Jetzt starten")
    options = said["components"]["program"]["options"]
    assert options == ["eco", "Baumwolle", "Kurz", "Programm wählt flexd"]
    await press(bridge, broker, "program", "washer", "Kurz")
    await press(bridge, broker, "loaded", "washer")
    assert house.view_of("washer")["program"] == "quick"
    assert panel(broker, "washer")["program"] == "Kurz"
    state = said["components"]["state"]
    assert panel(broker, "washer")["state"] in state["options"]
    assert len({*state["options"]}) == len(state["options"])


async def test_switched_off(tmp_path):
    house = House(tmp_path, [WASHER])
    broker, bridge = connected(house)
    await bridge.restore()
    broker, bridge = connected(house, broker, discovery_prefix="")
    await bridge.restore()
    assert not [t for t in broker.kept if t.startswith("homeassistant/")]
    assert "flexd/plan/devices/washer/start_now" in broker.kept


# -- the program of the next load ----------------------------------------------------------------


def test_a_chosen_program_counts_for_what_is_announced_without_one(tmp_path):
    house = House(tmp_path, [WASHER])
    house.actions.choose("washer", "quick", source="page")
    house.actions.announce("washer", source="page")
    assert house.view_of("washer")["program"] == "quick"
    house.actions.choose("washer", "cotton", source="page")  # it waits still
    assert house.view_of("washer")["program"] == "cotton"
    house.actions.announce("washer", source="page")  # pressed again: nothing new
    assert house.view_of("washer")["program"] == "cotton"
    house.actions.cancel("washer")
    house.actions.announce("washer", source="page", program="eco")
    assert house.view_of("washer")["program"] == "eco"
    with pytest.raises(Unknown):
        house.actions.choose("washer", "silk", source="page")


def test_a_chosen_program_that_is_gone(tmp_path):
    house = House(tmp_path, [])
    house.actions.save_device("bread", BREAD)
    house.actions.choose("bread", "dough", source="page")
    house.actions.save_device("bread", BREAD | {"programs": BREAD["programs"][:1]})
    (bread,) = house.actions.list_devices()
    assert bread["next_program"] == "white"
    house.actions.announce("bread", source="page")
    assert house.view_of("bread")["program"] == "white"


def test_a_choice_counts_for_a_start_by_hand_and_goes_with_the_machine(tmp_path):
    house = House(tmp_path, [])
    house.actions.save_device("bread", BREAD)
    house.actions.choose("bread", "dough", source="page")
    house.actions.running("bread", source="page")
    assert house.view_of("bread")["program"] == "dough"
    house.actions.done("bread")
    house.actions.remove_device("bread")
    house.actions.save_device("bread", BREAD)
    assert house.actions.list_devices()[0]["next_program"] == "white"


def test_what_runs_keeps_its_program(tmp_path):
    house = House(tmp_path, [WASHER])
    house.actions.running("washer", source="page", program="eco")
    house.actions.choose("washer", "quick", source="page")
    assert house.view_of("washer")["program"] == "eco"


# -- start it now ------------------------------------------------------------------------------------


def signal(house, name="washer") -> bool:
    return house.view_of(name)["start_now_until"] is not None


def waiting(path, at=None, **more):
    """A machine whose best start lies some hours ahead."""
    house = House(path, [WASHER | more], now=at or SEVEN - timedelta(hours=1))
    house.actions.announce("washer", source="page", ready_by="18:00")
    with ThreadPoolExecutor() as pool:  # some tests have a loop of their own
        pool.submit(house.cycle).result()
    return house


def test_on_from_the_best_start(tmp_path):
    house = waiting(tmp_path)
    start = house.start("washer")
    assert start > house.now and not signal(house)
    house.now = start - timedelta(seconds=1)
    assert not signal(house)
    house.now = start
    house.cycle()
    assert signal(house)
    house.actions.running("washer", source="page")
    assert not signal(house)


def test_off_after_the_latest_start(tmp_path):
    house = waiting(tmp_path)
    latest = house.view_of("washer")["latest_start"]
    for _ in range(100):
        house.cycle()
        need = house.view_of("washer")
        if need["state"] != "open":
            break
        until = need["start_now_until"]
        assert until is None or until <= latest
        house.now += timedelta(minutes=15)
    assert need["state"] == "missed" and not signal(house)


def test_off_without_a_plan(tmp_path):
    house = waiting(tmp_path)
    house.now = house.start("washer")
    house.cycle()
    assert signal(house)
    until = house.view.usable_until
    house.now = until
    assert not house.view.usable(house.now) and not signal(house)


@pytest.mark.parametrize("delay, on", [(None, False), ("start-in", False), ("none", True)])  # fmt: skip
def test_a_time_that_was_taken(tmp_path, delay, on):
    """With a timer of its own the machine starts by itself."""
    house = waiting(tmp_path, **({"delay": delay} if delay else {}))
    house.actions.set_start("washer", "08:00")
    house.now = SEVEN + timedelta(hours=1)
    house.cycle()
    assert signal(house) == on


def test_the_dryer_not_at_night_and_not_before_the_washing(tmp_path):
    dryer = {"type": "dryer", "id": "dryer"}
    house = House(tmp_path, [WASHER, dryer], now=SEVEN + timedelta(hours=13))
    house.actions.announce("dryer", source="page")
    for _ in range(4 * 14):
        house.cycle()
        clock = house.now.strftime("%H:%M")
        if signal(house, "dryer"):
            assert "06:00" <= clock < "22:00"
        house.now += timedelta(minutes=15)
    house.actions.cancel("dryer")
    house.actions.announce("washer", source="page", then="dryer")
    house.actions.running("washer", source="page", program="quick")
    house.now += timedelta(minutes=70)
    house.cycle()
    assert not signal(house, "dryer")  # nobody has said that the washing is done


async def test_the_signal_on_the_broker(tmp_path):
    house = waiting(tmp_path)
    house.now = house.start("washer")
    await house.scheduler.run_once()
    broker, bridge = connected(house)
    await bridge.restore()
    plan = "flexd/plan/devices/washer"
    assert broker.kept[f"{plan}/start_now"] == "1"
    until = house.view_of("washer")["start_now_until"]
    assert broker.kept[f"{plan}/start_now_until"] == until
    assert panel(broker, "washer")["start_now_until"] == until
    sent = [t for t, *_ in broker.published]
    # whoever reads it on `start_now` finds the new one
    assert sent.index(f"{plan}/start_now_until") < sent.index(f"{plan}/start_now")
    await bridge.goodbye()
    assert broker.kept["flexd/plan/devices/washer/start_now"] == "0"


# -- messages without REST ---------------------------------------------------------------------------


async def test_messages_over_mqtt(tmp_path):
    house = waiting(tmp_path)
    broker, bridge = connected(house)
    await bridge.restore()
    house.now = house.start("washer")
    await house.scheduler.run_once()
    ask = "flexd/messages/home-assistant/all/news"
    await bridge.handle_message(ask, '{"starts": true}')
    ((topic, said),) = broker.passed
    assert topic == "flexd/plan/news/home-assistant"
    (new,) = json.loads(said)["new"]
    assert (new["text"], new["at_night"]) == ("Please start it now (eco).", False)
    house.now += timedelta(minutes=1)
    await bridge.send_messages()
    assert len(broker.passed) == 1  # once
    await bridge.handle_message(f"flexd/messages/home-assistant/{new['id']}/answer", "running")  # fmt: skip
    assert house.view_of("washer")["state"] == "running"
    ((_, gone),) = broker.passed[1:]
    assert json.loads(gone)["gone"] == [{"tag": new["tag"], "to": "household"}]
    await bridge.handle_message(f"flexd/messages/home-assistant/{new['id']}/answer", "running")  # fmt: skip
    topic, refused = broker.passed[-1]
    assert topic.endswith("/error") and "answered already" in refused


async def test_only_who_asks_for_starts_gets_them(tmp_path):
    house = waiting(tmp_path)
    house.now = house.start("washer")
    await house.scheduler.run_once()
    broker, bridge = connected(house)
    await bridge.handle_message("flexd/messages/other/all/news", "")
    assert broker.passed == []
    assert house.actions.messages() == []


def news(house) -> dict:
    return house.actions.news("a", house.actions.messages(starts=True))


def test_a_new_best_start_is_a_new_message(tmp_path):
    house = waiting(tmp_path)
    house.now = house.start("washer")
    house.cycle()
    (first,) = news(house)["new"]
    house.now += timedelta(minutes=5)
    assert news(house) == {"new": [], "changed": [], "gone": []}  # fmt: skip
    house.actions.announce("washer", source="page", not_before="13:00")
    house.cycle()
    assert news(house)["gone"]
    house.now = house.start("washer")
    house.cycle()
    (second,) = news(house)["new"]
    assert second["id"] != first["id"]


def test_a_prefix_is_a_topic(tmp_path):
    House(tmp_path, [], mqtt={"discovery_prefix": ""})
    with pytest.raises((Invalid, ValueError), match="discovery_prefix"):
        House(tmp_path, [], mqtt={"discovery_prefix": "a/#"})


# -- "start it now" is off whenever something is not known ------------------------------------------

DRYER = {"type": "dryer", "id": "dryer"}


def washed_and_dry(path, **dryer):
    """The washing is done since 20 minutes, and the dryer could begin."""
    house = House(path, [WASHER, DRYER | dryer], now=SEVEN + timedelta(hours=1))
    house.actions.announce("washer", source="page", program="quick", then="dryer")
    house.actions.running("washer", source="page")
    house.now += timedelta(minutes=45)
    house.actions.done("washer")
    house.now += timedelta(minutes=20)
    house.cycle()
    assert house.start("dryer") <= house.now
    return house


def test_not_for_a_dryer_that_nobody_has_loaded(tmp_path):
    house = washed_and_dry(tmp_path)
    assert house.view_of("dryer")["waits_for"] is None  # the washing is done
    assert not signal(house, "dryer")
    # neither another program nor the same said again means that it is in there
    house.actions.choose("dryer", "quick", source="page")
    house.actions.announce("dryer", source="page")
    house.cycle()
    assert not signal(house, "dryer")
    house.actions.announce("dryer", source="page", loaded=True)
    house.cycle()
    assert signal(house, "dryer")
    assert house.devices.full(house.now) == {}  # and so the drum is empty
    house.actions.running("dryer", source="page")
    assert not signal(house, "dryer")


def test_not_for_a_dryer_without_a_timer_either(tmp_path):
    house = washed_and_dry(tmp_path, delay="none")
    house.actions.set_start("dryer", "now")
    assert not signal(house, "dryer")
    house.actions.taken_out("washer")  # and on the line in the garden, perhaps
    assert not signal(house, "dryer")
    house.actions.announce("dryer", source="page", loaded=True)
    assert signal(house, "dryer")


async def test_one_that_was_only_reported_is_not_there_until_it_is_kept(tmp_path):
    house = waiting(tmp_path)
    broker, bridge = connected(house)
    # another machine had this id
    broker.kept["homeassistant/device/flexd_pump/config"] = "{}"
    size = {"power_w": 800, "duration_min": 120}
    house.actions.running("pump", source="script", **size)
    await bridge.send_devices()
    assert "homeassistant/device/flexd_pump/config" not in broker.kept
    (pump,) = [d for d in house.actions.list_devices() if d["id"] == "pump"]
    kept = {k: v for k, v in pump["definition"].items() if k != "on_trial"}
    house.actions.save_device("pump", kept)
    await bridge.send_devices()
    assert config(broker, "pump")


def test_nothing_is_in_a_machine_before_its_turn(tmp_path):
    house = House(tmp_path, [WASHER, DRYER], now=SEVEN, worth_waiting=100)
    say = partial(house.actions.announce, source="page", loaded=True)
    say("washer")
    dryer, _ = say("dryer", after="washer")
    house.actions.running("washer", source="page")
    house.now += timedelta(minutes=10)
    second, _ = say("washer", another=True)
    needs = {n.id: n for n in house.registry.program_needs(house.now)}
    assert not needs[dryer["id"]].is_in and not needs[second["id"]].is_in


def test_not_when_the_washing_was_called_off(tmp_path):
    house = House(tmp_path, [WASHER, DRYER], now=SEVEN, worth_waiting=100)
    house.actions.announce("washer", source="page", then="dryer")
    house.actions.cancel("washer")
    house.actions.choose("dryer", "quick", source="page")
    for _ in range(8):
        house.cycle()
        assert not signal(house, "dryer")
        house.now += timedelta(minutes=15)


def test_not_for_the_next_load_with_a_time_and_nobody_there(tmp_path):
    house = House(tmp_path, [WASHER | {"delay": "none"}], worth_waiting=100)
    house.actions.announce("washer", source="page", program="quick")
    house.actions.running("washer", source="page")
    house.now += timedelta(minutes=10)
    house.actions.announce("washer", source="page", another=True)
    house.now += timedelta(minutes=60)
    house.actions.taken_out("washer")
    house.actions.set_start("washer", "now")
    house.cycle()
    assert house.view_of("washer")["state"] == "set" and not signal(house)
    house.actions.announce("washer", source="page", loaded=True)
    assert signal(house)


def test_until_the_quiet_hours_and_no_longer(tmp_path):
    dryer = DRYER | {"programs": [{"id": "p", "energy_wh": 900, "duration_min": 90}]}
    at = SEVEN + timedelta(hours=13, minutes=20)  # 20:20, quiet from 22:00 on
    house = House(tmp_path, [dryer], now=at, worth_waiting=100)
    house.actions.announce("dryer", source="page", ready_by="2026-07-07T12:00:00+02:00")
    house.cycle()
    until = house.view_of("dryer")["start_now_until"]
    assert until == "2026-07-06T20:30:00+02:00"
    house.now = at + timedelta(minutes=10, seconds=1)
    assert not signal(house, "dryer")


@pytest.mark.parametrize("kind", ["quiet", "away"])
def test_what_somebody_forbids_after_a_time_was_taken(tmp_path, kind):
    house = waiting(tmp_path, delay="none")
    house.actions.set_start("washer", "08:00")
    house.now = SEVEN + timedelta(hours=1)
    house.cycle()
    assert signal(house)
    house.actions.set_exception(kind, until="2026-07-06T14:00:00+02:00")
    assert not signal(house)


def test_a_machine_that_is_only_watched_since(tmp_path):
    house = House(tmp_path, [WASHER], worth_waiting=100)
    house.actions.announce("washer", source="page")
    house.cycle()
    assert signal(house)
    house.devices.catalog._from_file["washer"] = house.devices.catalog.definitions[
        "washer"
    ].model_copy(update={"watch_only": True})
    assert not signal(house)


async def test_it_ends_with_the_run_whoever_reports_it(tmp_path):
    """Between reading the values and sending them somebody has started the machine."""
    house = House(tmp_path, [WASHER], worth_waiting=100)
    house.actions.announce("washer", source="page")
    await house.scheduler.run_once()
    broker, bridge = connected(house)
    old = house.actions.list_devices()
    assert old[0]["need"]["start_now_until"]
    house.actions.running("washer", source="page")
    await bridge._send_devices(old)
    assert broker.kept["flexd/plan/devices/washer/start_now"] == "0"


async def test_a_machine_that_went_while_flexd_was_away(tmp_path):
    """Its old "start it now" must be gone before flexd says that it is there."""
    known = tmp_path / "mqtt_devices.json"
    house = House(tmp_path, [WASHER, DRYER])
    broker, bridge = connected(house, published_path=known)
    await bridge.restore()
    broker.kept["flexd/plan/devices/dryer/start_now"] = "1"
    house = House(tmp_path, [WASHER])
    _, bridge = connected(house, broker, published_path=known)
    await bridge.restore()  # `online` comes after this
    assert not [t for t in broker.kept if "dryer" in t]
    assert json.loads(known.read_text("utf-8")) == ["washer"]


def test_two_flexd_on_one_broker():
    pairs = [("haus/a", "d"), ("haus_a", "d"), ("haus", "a-d"), ("haus-a", "d"), ("haus:0", "d"), ("hausΠ", "d"), ("flexd", "d")]  # fmt: skip
    assert len({ha_discovery.id_of(*p) for p in pairs}) == len(pairs)
    assert ha_discovery.id_of("flexd", "bread") == "flexd_bread"


def test_loaded_for_the_load_whose_turn_has_come(tmp_path):
    house = House(tmp_path, [WASHER], worth_waiting=100)
    house.actions.announce("washer", source="page", program="quick")
    house.actions.running("washer", source="page")
    house.now += timedelta(minutes=10)
    house.actions.announce("washer", source="page", another=True, load="towels")
    house.now += timedelta(minutes=40)
    house.actions.done("washer")
    house.now += timedelta(minutes=20)
    house.cycle()
    need = house.view_of("washer")
    assert need["just_turned"] and not signal(house)
    house.actions.announce("washer", source="page")
    assert house.view_of("washer")["just_turned"]
    said, new = house.actions.announce("washer", source="page", loaded=True)
    assert (said["id"], said["announced"], new) == (need["id"], "changed", False)
    assert house.devices.full(house.now) == {}
    house.now = house.start("washer")
    assert signal(house)


async def test_a_reader_that_was_away_gets_what_still_counts(tmp_path):
    house = waiting(tmp_path)
    house.now = house.start("washer")
    await house.scheduler.run_once()
    broker, bridge = connected(house)
    ask = "flexd/messages/home-assistant/all/news", '{"starts": true}'
    await bridge.handle_message(*ask)
    await bridge.handle_message(*ask)  # it has started again
    first, second = (json.loads(said) for _, said in broker.passed)
    assert first["new"] == second["changed"] and second["new"] == []
    for k in range(30):
        await bridge.handle_message(f"flexd/messages/client-{k}/all/news", "")
    assert len(bridge._readers) == 10


def test_what_was_settled_while_a_reader_was_away(tmp_path):
    """It comes back and hears what to take from the phone."""
    house = waiting(tmp_path)
    house.now = house.start("washer")
    house.cycle()
    (first,) = news(house)["new"]
    house.actions.running("washer", source="page")
    gone = [{"tag": first["tag"], "to": "household"}]
    assert news(house)["gone"] == gone and news(house)["gone"] == []
    assert house.actions.news("a", [], again=True)["gone"] == gone


def test_quiet_hours_that_the_machine_got_since(tmp_path):
    lamp = {"programs": [{"id": "p", "energy_wh": 900, "duration_min": 90}]}
    house = House(tmp_path, [], now=SEVEN + timedelta(hours=14), worth_waiting=100)
    house.actions.save_device("m", lamp)
    house.actions.announce("m", source="page", ready_by="2026-07-07T12:00:00+02:00")
    house.cycle()
    assert signal(house, "m")
    house.actions.save_device("m", lamp | {"quiet": ["22:00-06:00"]})
    assert not signal(house, "m")


def test_a_machine_that_rests_ends_only_what_runs(tmp_path):
    house = waiting(tmp_path)
    house.actions.done("washer", if_running=True)
    assert house.view_of("washer")["state"] == "open"
    house.actions.running("washer", source="page")
    house.actions.done("washer", if_running=True)
    assert house.view_of("washer")["state"] == "done"


async def test_a_change_is_sent_at_once_from_any_door(tmp_path):
    house = House(tmp_path, [WASHER])
    told = []
    house.devices.on_shown = lambda: told.append(1)
    house.actions.save_device("bread", BREAD)
    house.actions.announce("washer", source="page")
    house.actions.running("washer", source="page")
    assert len(told) >= 3
