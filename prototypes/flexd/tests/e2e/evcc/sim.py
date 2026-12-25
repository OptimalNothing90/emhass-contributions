"""Simulated house, chargers and cars for the evcc optimizer-backend runs. Stdlib only.

One physical state that both sides read: evcc through its `custom` http devices, flexd
through its runtime params provider. Everything is synthetic.

GET  /state                       meters, chargers and cars, as evcc.yaml reads them
GET  /set?car=0&enable=1&current=16   charger commands from evcc; also phases, plug
GET  /tariff                      grid prices, a list of {start, end, value}
GET  /params                      flexd runtime params document for the current grid step
POST /record/optimize/charge-schedule   stores the body under /out, answers 500
GET  /healthz

Prices: --cheap names the cheap slots as offsets from the start of the run, so a run sees
charge and stop slots without waiting for the night. --evcc-cheap names slots that only
evcc sees, at an even lower price: its own planner would charge there first, so a charger
that starts in the --cheap slots follows EMHASS. The gaps must cost evcc more than the next
charge slot, or it charges through a gap of one slot (optimizerPlanGap).
Sun: --pv is what everybody forecasts, --pv-real what a slot brings instead.
"""

import argparse
import json
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

SLOT = 900
HORIZON = 48  # as in flexd.yaml
VOLT = 230.0
CAR_WH, CAR_ETA = 60_000.0, 0.9
BATT_WH, BATT_ETA, BATT_W = 10_000.0, 0.95, 5_000.0
LOAD_W = 400.0
EVCC_CHEAP, CHEAP, NORMAL, EXPORT = 0.05, 0.10, 0.35, 0.08

ap = argparse.ArgumentParser()
ap.add_argument(
    "--flexd", default="", help="flexd base url; the battery follows its plan"
)
ap.add_argument(
    "--cheap", default="2,3,6,7,20-40", help="cheap slots, offset from start"
)
ap.add_argument("--evcc-cheap", default="", help="slots only evcc sees as cheapest")
ap.add_argument("--pv", default="", help="watts per slot from the start of the run")
ap.add_argument("--pv-real", default="", help="slot=watts where the forecast is wrong")
ap.add_argument("--cars", type=int, default=1)
ap.add_argument("--battery", type=int, default=1)
args = ap.parse_args()

OUT = Path("/out")
T0 = int(time.time()) // SLOT * SLOT


def slots(text: str) -> set[int]:
    found: set[int] = set()
    for part in filter(None, text.split(",")):
        a, _, b = part.partition("-")
        found |= set(range(int(a), int(b or a) + 1))
    return found


cheap, evcc_cheap = slots(args.cheap), slots(args.evcc_cheap)
pv = dict(enumerate(map(float, filter(None, args.pv.split(",")))))
pv_real = pv | {
    int(k): float(v)
    for k, v in (p.split("=") for p in filter(None, args.pv_real.split(",")))
}

lock = threading.Lock()
cars = [
    {
        "plug": 0,
        "enable": 0,
        "current": 0.0,
        "phases": 3,
        "soc": 40.0,
        "w": 0.0,
    }
    for _ in range(args.cars)
]
house = {"batt_soc": 50.0, "batt_w": 0.0, "scenario": ""}
planned = {"batt_w": 0.0, "state": "-"}


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def price(ts: float) -> float:
    return CHEAP if (int(ts) - T0) // SLOT in cheap else NORMAL


def evcc_price(ts: float) -> float:
    return EVCC_CHEAP if (int(ts) - T0) // SLOT in evcc_cheap else price(ts)


def sun(ts: float, course: dict[int, float]) -> float:
    return course.get((int(ts) - T0) // SLOT, 0.0)


def grid_w() -> float:
    used = LOAD_W + sum(c["w"] for c in cars)
    return used - house["batt_w"] - sun(time.time(), pv_real)


def physics() -> None:
    last = time.time()
    while True:
        time.sleep(1)
        now = time.time()
        dt_h, last = (now - last) / 3600, now
        with lock:
            for c in cars:
                on = c["plug"] and c["enable"] and c["current"] >= 6 and c["soc"] < 100
                c["w"] = min(c["current"], 16.0) * VOLT * c["phases"] if on else 0.0
                c["soc"] += c["w"] * dt_h * CAR_ETA / CAR_WH * 100
            if not args.battery:
                continue
            # the battery has one controller: the EMHASS plan, never evcc
            w = max(-BATT_W, min(BATT_W, planned["batt_w"]))
            if (w > 0 and house["batt_soc"] <= 10) or (
                w < 0 and house["batt_soc"] >= 100
            ):
                w = 0.0
            house["batt_w"] = w
            flow = w / BATT_ETA if w > 0 else w * BATT_ETA
            house["batt_soc"] -= flow * dt_h / BATT_WH * 100


def fetch(path: str) -> dict:
    with urllib.request.urlopen(f"{args.flexd}{path}", timeout=5) as r:
        return json.load(r)


def follow_plan() -> None:
    """Every 10 s: read flexd's plan, move the battery along, write one log line."""
    log = OUT / "sim-log.csv"
    names = [
        f"{n}{i}"
        for i in range(args.cars)
        for n in ("plug", "amps", "phases", "w", "soc", "plan_w")
    ]
    head = ["time", "slot", "price", "pv_w", "batt_w", "batt_soc", "grid_w", "state"]
    log.write_text(",".join(head + names) + "\n", encoding="utf-8")
    while True:
        now = time.time()
        setpoints: list[float | None] = [None] * args.cars
        try:
            plan = fetch("/api/v1/plan")
            recs = plan.get("plan") or []
            past = [
                r
                for r in recs
                if datetime.fromisoformat(r["timestamp"]).timestamp() <= now
            ]
            planned["state"] = plan["flexd_meta"]["state"]
            if past:  # until a new plan begins, the battery goes on as before
                planned["batt_w"] = float(past[-1].get("P_batt", 0))
            for i in range(args.cars):
                for demand in (f"evcc-{i}", f"evcc-{i}-forced"):
                    try:
                        found = fetch(f"/api/v1/plan/demands/{demand}")
                    except urllib.error.HTTPError:
                        continue  # no such demand
                    setpoints[i] = (setpoints[i] or 0) + found["setpoint_w"]
        except Exception as exc:  # flexd down: the battery idles
            planned.update(batt_w=0.0, state=type(exc).__name__)
        with lock:
            row = [
                f"{iso(now)[:19]}Z",
                (int(now) - T0) // SLOT,
                price(now),
                round(sun(now, pv_real)),
                round(house["batt_w"]),
                round(house["batt_soc"], 1),
                round(grid_w()),
                planned["state"],
            ]
            for c, setpoint in zip(cars, setpoints):
                row += [
                    int(c["plug"]),
                    c["current"] if c["enable"] else 0,
                    int(c["phases"]),
                    round(c["w"]),
                    round(c["soc"], 2),
                    "" if setpoint is None else round(setpoint),
                ]
        with log.open("a", encoding="utf-8") as fh:
            fh.write(",".join(map(str, row)) + "\n")
        time.sleep(10)


def state() -> dict:
    with lock:
        return {
            "t0": T0,
            "batt_w": house["batt_w"],
            "batt_soc": house["batt_soc"],
            "grid_w": grid_w(),
            "pv_w": sun(time.time(), pv_real),
            "cars": [
                {
                    "status": "A" if not c["plug"] else ("C" if c["w"] > 0 else "B"),
                    "enabled": bool(c["enable"]),
                    "phases": int(c["phases"]),
                    "w": c["w"],
                    "soc": c["soc"],
                }
                for c in cars
            ],
        }


def params() -> dict:
    now = time.time()
    first = round(now / SLOT) * SLOT  # method_ts_round nearest
    steps = [first + i * SLOT for i in range(HORIZON)]
    doc = {
        "generated_at": iso(now),
        "first_step_start": iso(first),
        "pv_power_forecast": [sun(t, pv) for t in steps],
        "load_power_forecast": [LOAD_W] * len(steps),
        "load_cost_forecast": [price(t) for t in steps],
        "prod_price_forecast": [EXPORT] * len(steps),
    }
    if args.battery:
        doc |= {"soc_init": house["batt_soc"] / 100, "soc_final": 0.5}
    return doc


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, body, code=200):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/set":
            query = dict(parse_qsl(url.query))
            car = cars[int(query.pop("car", 0))]
            with lock:
                for key, value in query.items():
                    if key == "scenario":
                        house[key] = value
                    elif key == "enable":
                        car[key] = int(value in ("1", "true"))
                    elif key in car:
                        car[key] = float(value)
            return self.reply(state())
        if url.path == "/tariff":
            start = int(time.time()) // SLOT * SLOT
            return self.reply(
                [
                    {
                        "start": iso(t),
                        "end": iso(t + SLOT),
                        "value": evcc_price(t),
                    }
                    for t in range(start, start + 96 * SLOT, SLOT)
                ]
            )
        routes = {"/state": state, "/params": params, "/healthz": lambda: "ok"}
        if url.path in routes:
            return self.reply(routes[url.path]())
        return self.reply({"message": "not found"}, 404)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path != "/record/optimize/charge-schedule":
            return self.reply({"message": "not found"}, 404)
        received = datetime.now(timezone.utc)
        doc = {"received_at": received.isoformat(), "request": json.loads(body)}
        with (
            lock
        ):  # one body per scenario: a later request may already show the next one
            name, house["scenario"] = house["scenario"], ""
        if name:
            (OUT / f"{name}.json").write_text(json.dumps(doc) + "\n", encoding="utf-8")
            print("recorded", name, len(body), "bytes", flush=True)
        return self.reply({"message": "recorder: no plan"}, 500)


OUT.mkdir(parents=True, exist_ok=True)
threading.Thread(target=physics, daemon=True).start()
if args.flexd:
    threading.Thread(target=follow_plan, daemon=True).start()
print("sim up, slot 0 =", iso(T0), "cheap slots", sorted(cheap), flush=True)
ThreadingHTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
