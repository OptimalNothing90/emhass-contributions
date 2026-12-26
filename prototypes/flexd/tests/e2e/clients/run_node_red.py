"""The flows of docs/clients/node-red.md in a real Node-RED, against two Home Connect
machines and an ntfy server that are stand-ins. About six minutes.

    python tests/e2e/clients/run_node_red.py [de]
"""

import json
import shutil
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent))
from stand import LANGUAGE, DRYER, HOST, ROOT, Client, run, wait_for

PORT = 18880
URL = f"http://127.0.0.1:{PORT}"
HERE = Path(__file__).parent / "node-red"
PACKAGE = {
    "name": "stand",
    "version": "0.0.1",
    "dependencies": {"home-connect-stand-in": "*"},
}


class NodeRed(Client):
    name, port, inside, volume = "flexd-stand-node-red", PORT, 1880, "/data"
    image = "nodered/node-red:latest"
    waits, runs, finished = "DelayedStart", "Run", "Finished"

    def __init__(self):
        self.shown: list[dict] = []  # what an ntfy server would show
        client = self

        class Ntfy(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                body = self.rfile.read(int(self.headers["Content-Length"]))
                client.shown.append(json.loads(body))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Ntfy)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.ntfy = f"http://{HOST}:{server.server_port}"

    def configure(self, folder: Path, flexd: str) -> None:
        shutil.copytree(HERE, folder / "node_modules/home-connect-stand-in")
        (folder / "package.json").write_text(json.dumps(PACKAGE), "utf-8")
        (folder / "flows.json").write_text(json.dumps(self.flows(flexd)), "utf-8")

    def flows(self, flexd: str) -> list[dict]:
        """Imported as somebody would, with the variables of the tabs filled in."""
        shared = {"FLEXD": flexd, "NTFY": self.ntfy, "TOPIC": "house"}
        shared["LANGUAGE"] = LANGUAGE

        def load(file: str, **values) -> list[dict]:
            path = ROOT / "docs/clients/node-red" / file
            nodes = json.loads(path.read_text("utf-8"))
            values |= shared
            for variable in nodes[0]["env"]:
                variable["value"] = values.get(variable["name"], variable["value"])
                assert "<" not in variable["value"], variable
            return nodes

        machine = "flexd-home-connect.json"
        keys = json.dumps({"eco": "Dishcare.Dishwasher.Program.Eco50"})
        first = load(
            machine,
            MACHINE="dishwasher",
            HAID="DISHWASHER",
            PROGRAM="any",
            PROGRAM_KEYS=keys,
        )
        second = load(machine, MACHINE="washer", HAID="WASHER")
        # Node-RED gives a second import its own ids
        second = json.loads(json.dumps(second).replace("flexd-hc", "flexd-hc2"))
        tell_me = load("flexd-tell-me.json", NODE_RED=URL, DELAY_STEP="1")
        household = load("flexd-household.json", NODE_RED=URL, KEEPER="keeper")
        return tell_me + load("flexd-is-done.json") + household + first + second

    def ready(self) -> None:
        starts = "Node-RED starts"
        wait_for(starts, lambda: self.operation("washer") == "Ready", 90)

    def hand(self, machine: str, does: str) -> None:
        httpx.post(f"{URL}/hand/{machine.upper()}/{does}").raise_for_status()

    def operation(self, machine: str) -> str:
        return httpx.get(f"{URL}/hand/{machine.upper()}").text

    def loaded(self) -> None:
        httpx.post(f"{URL}/flexd/{DRYER}/loaded").raise_for_status()

    def message(self, containing: str) -> dict:
        found = wait_for(
            f"a message with {containing!r}",
            lambda: [m for m in self.shown if containing in m["message"]],
        )
        self.shown.clear()
        return found[-1]

    def tap(self, message: dict, label: str) -> None:
        (button,) = [a for a in message["actions"] if a["label"] == label]
        assert (button["action"], button["method"]) == ("http", "POST")
        httpx.post(button["url"]).raise_for_status()

    def errors(self, log: str) -> list[str]:
        # the last scenario goes on without flexd
        gone = "[http request:flexd] RequestError"
        return [x for x in log.splitlines() if "[error]" in x and gone not in x]


if __name__ == "__main__":
    run(NodeRed())
