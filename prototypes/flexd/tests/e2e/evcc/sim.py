"""Simulated house, charger and car for the evcc optimizer-backend run. Stdlib only.

One physical state that both sides read: evcc through its `custom` http devices, flexd
through its runtime params provider. Everything is synthetic.

GET  /state                       meters, charger and car, as evcc.yaml reads them
GET  /set?enable=1&current=16     charger commands from evcc; also plug, soc_known, car_soc
GET  /tariff                      grid prices, a list of {start, end, value}
GET  /params                      flexd runtime params document for the current grid step
POST /record/optimize/charge-schedule   stores the body under /out, answers 500
GET  /healthz

Prices: --cheap names the cheap slots as offsets from the start of the run, so a run sees
charge and stop slots without waiting for the night. --evcc-cheap names slots that only
evcc sees, at an even lower price: its own planner would charge there first, so a charger
that starts in the --cheap slots follows EMHASS. The gaps must cost evcc more than the next
charge slot, or it charges through a gap of one slot (optimizerPlanGap).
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
VOLT_3P = 690.0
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
ap.add_argument("--horizon", type=int, default=48)
ap.add_argument("--out", default="/out")
args = ap.parse_args()

OUT = Path(args.out)
T0 = int(time.time()) // SLOT * SLOT


def slots(text: str) -> set[int]:
    found: set[int] = set()
    for part in filter(None, text.split(",")):
        a, _, b = part.partition("-")
        found |= set(range(int(a), int(b or a) + 1))
    return found


cheap, evcc_cheap = slots(args.cheap), slots(args.evcc_cheap)

lock = threading.Lock()
s = {
    "plug": 0,
    "enable": 0,
    "current": 0.0,
    "car_soc": 40.0,
    "soc_known": 1,
    "charged_wh": 0.0,
    "batt_soc": 50.0,
    "batt_w": 0.0,
    "car_w": 0.0,
    "scenario": "",
}
planned = {"batt_w": 0.0, "car_w": None, "state": "-"}


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def price(ts: float) -> float:
    return CHEAP if (int(ts) - T0) // SLOT in cheap else NORMAL


def evcc_price(ts: float) -> float:
    return EVCC_CHEAP if (int(ts) - T0) // SLOT in evcc_cheap else price(ts)


def physics() -> None:
    last = time.time()
    while True:
        time.sleep(1)
        now = time.time()
        dt_h, last = (now - last) / 3600, now
        with lock:
            charging = (
                s["plug"] and s["enable"] and s["current"] >= 6 and s["car_soc"] < 100
            )
            s["car_w"] = min(s["current"], 16.0) * VOLT_3P if charging else 0.0
            s["car_soc"] += s["car_w"] * dt_h * CAR_ETA / CAR_WH * 100
            s["charged_wh"] += s["car_w"] * dt_h
            # the battery has one controller: the EMHASS plan, never evcc
            w = max(-BATT_W, min(BATT_W, planned["batt_w"]))
            if (w > 0 and s["batt_soc"] <= 10) or (w < 0 and s["batt_soc"] >= 100):
                w = 0.0
            s["batt_w"] = w
            flow = w / BATT_ETA if w > 0 else w * BATT_ETA
            s["batt_soc"] -= flow * dt_h / BATT_WH * 100


def fetch(path: str) -> dict:
    with urllib.request.urlopen(f"{args.flexd}{path}", timeout=5) as r:
        return json.load(r)


def follow_plan() -> None:
    """Every 10 s: read flexd's plan, move the battery along, write one log line."""
    log = OUT / "sim-log.csv"
    log.write_text(
        "time,slot,price,plugged,enabled,current_a,car_w,car_soc,batt_w,batt_soc,"
        "grid_w,plan_car_w,plan_batt_w,plan_state\n",
        encoding="utf-8",
    )
    while True:
        now = time.time()
        car = None
        try:
            plan = fetch("/api/v1/plan")
            recs = plan.get("plan") or []
            past = [
                r
                for r in recs
                if datetime.fromisoformat(r["timestamp"]).timestamp() <= now
            ]
            rec = past[-1] if past else (recs[0] if recs else {})
            planned.update(
                batt_w=float(rec.get("P_batt", 0)), state=plan["flexd_meta"]["state"]
            )
            car = fetch("/api/v1/plan/demands/evcc-0")["setpoint_w"]
        except urllib.error.HTTPError:
            car = None  # no such demand
        except Exception as exc:  # flexd down: the battery idles
            planned.update(batt_w=0.0, state=type(exc).__name__)
        with lock:
            row = dict(s)
        grid = LOAD_W + row["car_w"] - row["batt_w"]
        with log.open("a", encoding="utf-8") as fh:
            fh.write(
                f"{iso(now)[:19]}Z,{(int(now) - T0) // SLOT},{price(now)},{row['plug']},"
                f"{row['enable']},{row['current']:g},{row['car_w']:.0f},{row['car_soc']:.2f},"
                f"{row['batt_w']:.0f},{row['batt_soc']:.1f},{grid:.0f},"
                f"{'' if car is None else round(car)},{planned['batt_w']:.0f},{planned['state']}\n"
            )
        time.sleep(10)


def state() -> dict:
    with lock:
        row = dict(s)
    status = "A" if not row["plug"] else ("C" if row["car_w"] > 0 else "B")
    return {
        "t0": T0,
        "status": status,
        "enabled": bool(row["enable"]),
        "car_w": row["car_w"],
        "charged_kwh": row["charged_wh"] / 1000,
        "car_soc": row["car_soc"] if row["soc_known"] else 0,
        "batt_w": row["batt_w"],
        "batt_soc": row["batt_soc"],
        "grid_w": LOAD_W + row["car_w"] - row["batt_w"],
        "pv_w": 0,
    }


def params() -> dict:
    now = time.time()
    first = round(now / SLOT) * SLOT  # method_ts_round nearest
    steps = [first + i * SLOT for i in range(args.horizon)]
    return {
        "generated_at": iso(now),
        "first_step_start": iso(first),
        "pv_power_forecast": [0.0] * len(steps),
        "load_power_forecast": [LOAD_W] * len(steps),
        "load_cost_forecast": [price(t) for t in steps],
        "prod_price_forecast": [EXPORT] * len(steps),
        "soc_init": s["batt_soc"] / 100,
        "soc_final": 0.5,
    }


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
            with lock:
                for key, value in parse_qsl(url.query):
                    if key == "scenario":
                        s[key] = value
                    elif key == "enable":
                        s[key] = int(value in ("1", "true"))
                    elif key in s:
                        s[key] = float(value)
                    if key == "plug":
                        s["charged_wh"] = 0.0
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
        with lock:  # one body per scenario: a later request may already show the next one
            name, s["scenario"] = s["scenario"], ""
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
