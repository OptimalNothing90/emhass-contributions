"""The flows of docs/clients/home-assistant.md in a real Home Assistant, against two
Home Connect machines and a phone that are stand-ins. About six minutes.

    python tests/e2e/clients/run_home_assistant.py [de]
"""

import shutil
import sys
from pathlib import Path

import httpx
import yaml

sys.path.insert(0, str(Path(__file__).parent))
from stand import DRYER, LANGUAGE, ROOT, Client, block, run, wait_for

PORT = 18123
URL = f"http://127.0.0.1:{PORT}"
HERE = Path(__file__).parent / "home-assistant"


class HomeAssistant(Client):
    silent = "phone_no_answer"
    name, port, inside, volume = "flexd-stand-ha", PORT, 8123, "/config"
    image = "ghcr.io/home-assistant/home-assistant:stable"

    def __init__(self):
        self.http = httpx.Client(base_url=URL, timeout=20)
        self.seen = ""  # when the last message came

    def configure(self, folder: Path, flexd: str) -> None:
        self.folder = folder
        shutil.copytree(HERE, folder, dirs_exist_ok=True)
        commands = yaml.safe_load(block("home-assistant.md", "yaml", "flexd_post:"))
        text = yaml.safe_dump(commands["rest_command"])
        text = text.replace("http://<flexd-host>:8321", flexd)
        (folder / "rest_command.yaml").write_text(text, "utf-8")
        (folder / "automations.yaml").write_text("[]", "utf-8")
        blueprints = folder / "blueprints/automation/flexd"
        shutil.copytree(ROOT / "docs/clients/home-assistant", blueprints)

    def ready(self) -> None:
        self.log_in()
        wait_for("the machines", lambda: self.operation("washer") == "ready", 90)
        # triggers are attached only then
        started = lambda: self.http.get("/api/config").json()["state"] == "RUNNING"  # noqa: E731
        wait_for("Home Assistant has started", started, 120)
        made = yaml.safe_dump(self.automations())
        (self.folder / "automations.yaml").write_text(made, "utf-8")
        self.call("automation.reload")
        loaded = "{{ states.automation | map(attribute='state') | list }}"
        wait_for("five automations", lambda: self.template(loaded).count("on") == 5)

    def log_in(self) -> None:
        """The first user of a fresh installation, a test value."""
        user = {
            "client_id": URL,
            "name": "Test",
            "username": "test",
            "password": "stand-in-only",
            "language": "en",
        }

        def onboard():
            answer = self.http.post("/api/onboarding/users", json=user)
            return answer.status_code == 200 and answer.json()

        code = wait_for("Home Assistant starts", onboard, 180)["auth_code"]
        grant = {"grant_type": "authorization_code", "code": code, "client_id": URL}
        token = self.http.post("/auth/token", data=grant).json()["access_token"]
        self.http.headers["Authorization"] = f"Bearer {token}"

    def automations(self) -> list[dict]:
        def home_connect(machine: str, delay_by: str, **more) -> dict:
            remote = f"binary_sensor.{machine}_remote_start"
            given = {
                "machine": machine,
                "appliance": self.template(f"{{{{ device_id('{remote}') }}}}"),
                "remote_start": remote,
                "operation_state": f"sensor.{machine}_operation_state",
                "door": f"sensor.{machine}_door",
                "delay_by": f"b_s_h_common_option_{delay_by}_in_relative",
                "language": LANGUAGE,
                **more,
            }
            path = "flexd/flexd_home_connect.yaml"
            return {"id": machine, "use_blueprint": {"path": path, "input": given}}

        keys = {"eco": "dishcare_dishwasher_program_eco_50"}
        given = {
            "machine": DRYER,
            "loaded": "input_button.dryer_loaded",
            "delay_step": 1,
            "language": LANGUAGE,
        }
        path = "flexd/flexd_tell_me.yaml"
        return [
            home_connect("dishwasher", "start", program="any", program_keys=keys),
            home_connect("washer", "finish"),
            {"id": "dryer", "use_blueprint": {"path": path, "input": given}},
            {
                "id": "dryer_done",
                "use_blueprint": {
                    "path": "flexd/flexd_is_done.yaml",
                    "input": {"machine": DRYER, "language": LANGUAGE},
                },
            },
            {
                "id": "household",
                "use_blueprint": {"path": "flexd/flexd_household.yaml", "input": {}},
            },
        ]

    def call(self, action: str, **data) -> None:
        domain, name = action.split(".")
        path = f"/api/services/{domain}/{name}"
        self.http.post(path, json=data).raise_for_status()

    def template(self, text: str) -> str:
        return self.http.post("/api/template", json={"template": text}).text

    def hand(self, machine: str, does: str) -> None:
        self.call("home_connect.hand", machine=machine, does=does)

    def operation(self, machine: str) -> str:
        entity = f"sensor.{machine}_operation_state"
        return self.http.get(f"/api/states/{entity}").json()["state"]

    def loaded(self) -> None:
        self.call("input_button.press", entity_id="input_button.dryer_loaded")

    def message(self, containing: str) -> dict:
        def look():
            answer = self.http.get("/api/states/standin.phone").json()
            shown = answer["attributes"]
            if answer["state"] != self.seen and containing in shown["message"]:
                self.seen = answer["state"]
                return shown

        return wait_for(f"a message with {containing!r}", look)

    def is_gone(self, need: str) -> bool:
        cleared = self.http.get("/api/states/standin.cleared").json()
        return cleared["state"] == f"flexd-{need}-empty"

    def tap(self, message: dict, label: str) -> None:
        (action,) = [a["action"] for a in message["actions"] if a["title"] == label]
        event = "/api/events/mobile_app_notification_action"
        self.http.post(event, json={"action": action}).raise_for_status()

    def errors(self, log: str) -> list[str]:
        # the last scenario goes on without flexd
        expected = ("standin", "rest_command", "calling resource")
        return [
            line
            for line in log.splitlines()
            if " ERROR " in line and not any(e in line for e in expected)
        ]


if __name__ == "__main__":
    run(HomeAssistant())
