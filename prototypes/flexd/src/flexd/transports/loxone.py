"""What Loxone Config imports for one machine: a template that reads its values and one with its
buttons, both for the plain addresses of flexd.transports.simple_api.

The format is the one of templates that Loxone Config itself has exported, as they stand in
Loxone's public library; read on 2026-12-26 in the copy github.com/eisber/lox-cli
(docs/library/plugins): voltoplus-control and fronius-symo-gen24 for inputs, sensibo-sky,
bluesound, ulanzi and tedee-smartlock for outputs. Only attributes that occur there are used.
An input asks one address and looks for each value in the answer.
"""

import ipaddress
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from urllib.parse import quote, urlencode, urlsplit

from flexd.access import is_local, split_host
from flexd.actions import Actions
from flexd.errors import Invalid
from flexd.localtime import minutes_left
from flexd.transports.ha_discovery import buttons_of, program_labels
from flexd.words import Words

SOURCE = "loxone"  # as which it reports
POLL_S = 30
WEEK_MIN = 7 * 24 * 60
# name in the answer: (words, unit, what it is until flexd has answered, most)
VALUES = {
    "start_now": ("phone_start_now", "", 0, 1),
    "start_now_for_s": ("lx_holds", " s", 0, 60 * WEEK_MIN),
    "start_at_in_min": ("lx_start_in", " min", -1, WEEK_MIN),
    "latest_start_in_min": ("lx_latest_in", " min", -1, WEEK_MIN),
    "ready_at_in_min": ("lx_ready_in", " min", -1, WEEK_MIN),
    "program": ("lx_program", "", 0, 10**7),
    "waiting": ("lx_waits", "", 0, 1),
    "running": ("running", "", 0, 1),
    "to_empty": ("lx_to_empty", "", 0, 1),
}
OF_A_WATCHED_ONE = ("ready_at_in_min", "program", "running", "to_empty")
# what a button of ha_discovery sends along here
QUERIES = {
    "loaded": {"source": SOURCE, "loaded": "true"},
    "set": {"start": "suggested"},
    "running": {"source": SOURCE},
}


def values(need: dict, number: int, to_empty: bool, now: datetime) -> dict[str, int]:
    """Whatever is not known is 0, and -1 for minutes."""
    state, held = need.get("state"), 0
    waits, runs = state in ("open", "set"), state == "running"
    if until := need.get("start_now_until"):
        held = max(0, int((datetime.fromisoformat(until) - now).total_seconds()))

    def minutes(name: str, counts: bool) -> int:
        return minutes_left(need.get(name), now) if counts else -1

    return {
        "start_now": int(held > 0),
        "start_now_for_s": held,
        "start_at_in_min": start_in_min(need, now) if waits else -1,
        "latest_start_in_min": minutes("latest_start", waits),
        "ready_at_in_min": minutes("ready_at", waits or runs),
        "program": number,
        "waiting": int(waits),
        "running": int(runs),
        "to_empty": int(to_empty),
    }


def template(
    actions: Actions, device: str, kind: str, address: str, token: str | None
) -> bytes:
    """`read` or `press`, for the flexd at this address."""
    words = actions.catalog.words
    with actions.devices.held():
        about = actions.catalog.describe_device(device)
        numbered = actions.catalog.numbered(device)
    labels = program_labels(about, words)
    said = ((n, labels.get(p) or words.program(p)) for n, p in numbered.items())
    numbers = ", ".join(f"{n} = {name}" for n, name in said)
    build = inputs if kind == "read" else outputs
    return build(about, numbers, address_of(address, token), words)


def address_of(given: str, token: str | None) -> str:
    """http://192.168.1.5:8321, with the token in it when there is one."""
    try:
        parts = urlsplit(given.strip())
        split_host(parts.netloc)  # no name and password, and a port that can be one
        if parts.scheme not in ("http", "https") or parts.query or parts.fragment:
            raise ValueError(given)
    except ValueError:
        raise Invalid(
            "address: the one of flexd, for example http://192.168.1.5:8321"
        ) from None
    signed_in = f"flexd:{quote(token, safe='')}@" if token else ""
    return f"{parts.scheme}://{signed_in}{parts.netloc}{parts.path.rstrip('/')}"


def check_is_home(address: str, own: str | None) -> None:
    """The token goes to the flexd that was asked, or to one in the same network."""
    host = urlsplit(address.strip()).hostname or ""
    try:
        is_near = not ipaddress.ip_address(host).is_global
    except ValueError:
        is_near = is_local(host)
    if not is_near and host != own:
        raise Invalid(
            "address: a file with a token is only for this flexd or a local one"
        )


def start_in_min(need: dict, now: datetime) -> int:
    """0 only while flexd recommends the start: a machine may wait for somebody, or be quiet
    by the rules of the house, although the time that was set has come."""
    left = minutes_left(need.get("start_at"), now)
    return left if left > 0 or need.get("start_now_until") else -1


def _file(root: ET.Element) -> bytes:
    ET.indent(root, "\t")
    text = ET.tostring(root, encoding="unicode")
    # what no XML may contain, in a name somebody has typed
    text = re.sub(r"[^\t\n\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", " ", text)
    return f'<?xml version="1.0" encoding="utf-8"?>\n{text}\n'.encode("utf-8-sig")


def inputs(device: dict, numbers: str, address: str, words: Words) -> bytes:
    root = ET.Element("VirtualInHttp")
    root.attrib = {
        "Title": f"{device['name']} (flexd)",
        "Comment": "",
        "Address": f"{address}/simple/devices/{device['id']}/values",
        "PollingTime": str(POLL_S),
    }
    ET.SubElement(root, "Info", templateType="2", minVersion="13030223")
    for name, (said, unit, at_first, most) in VALUES.items():
        if device["watch_only"] and name not in OF_A_WATCHED_ONE:
            continue
        if name == "to_empty" and device["definition"]["attended"] != "end":
            continue
        ET.SubElement(
            root,
            "VirtualInHttpCmd",
            Title=f"{device['name']}: {words(said)}",
            Comment=numbers if name == "program" else "",
            Check=f"{name}=\\v",
            Signed="true",
            Analog="true",
            SourceValLow="0",
            DestValLow="0",
            SourceValHigh="100",
            DestValHigh="100",
            DefVal=str(at_first),
            MinVal="-1",
            MaxVal=str(most),
            Unit=f"<v>{unit}",
        )
    return _file(root)


def outputs(device: dict, numbers: str, address: str, words: Words) -> bytes:
    root = ET.Element("VirtualOut")
    root.attrib = {
        "Title": f"{device['name']} (flexd)",
        "Comment": "",
        "Address": address,
        "CmdInit": "",
        "CloseAfterSend": "true",
        "CmdSep": "",
    }
    ET.SubElement(root, "Info", templateType="3", minVersion="13011117")

    def add(said: str, on: str, off: str = "", comment: str = "") -> None:
        path = f"/simple/devices/{device['id']}/"
        gives_a_number = "<v>" in on
        as_it_is = {"SourceValHigh": "10", "DestValHigh": "10"}
        ET.SubElement(
            root,
            "VirtualOutCmd",
            Title=f"{device['name']}: {words(said)}",
            Comment=comment,
            CmdOnMethod="POST",
            CmdOffMethod="POST" if off else "GET",
            CmdOn=path + on,
            CmdOnHTTP="",
            CmdOnPost="",
            CmdOff=path + off if off else "",
            CmdOffHTTP="",
            CmdOffPost="",
            Analog="true" if gives_a_number else "false",
            Repeat="0",
            RepeatRate="0",
            **(as_it_is if gives_a_number else {}),
        )

    for key, (said, leaf, _) in buttons_of(device).items():
        query = QUERIES.get(key)
        add(said, f"{leaf}?{urlencode(query)}" if query else leaf)
    if not device["watch_only"]:
        add("finished", "done")
        add("program", "program?number=<v>", comment=numbers)
    add("lx_signal", f"running?{urlencode(QUERIES['running'])}", "done?if_running=true")
    add("lx_power", "power?kw=<v>")
    return _file(root)
