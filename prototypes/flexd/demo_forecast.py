"""The sun of the demo's made-up house (docker-compose.demo.yml): 4 kW at noon, every day.
A house of your own has a real forecast; docs/forecasts.md says how flexd gets it."""

import json
import math
import os
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from zoneinfo import ZoneInfo

STEP_S, STEPS = 1800, 48  # as EMHASS plans
HOME = ZoneInfo(os.environ.get("FLEXD_TIMEZONE", "Europe/Berlin"))


def document(now: datetime) -> dict:
    first = datetime.fromtimestamp(round(now.timestamp() / STEP_S) * STEP_S, UTC)
    clock = [
        (first + timedelta(seconds=k * STEP_S)).astimezone(HOME) for k in range(STEPS)
    ]
    hours = [t.hour + t.minute / 60 for t in clock]
    sun = [
        max(0, 4000 * math.sin(math.pi * (h - 8) / 9)) if h < 17 else 0 for h in hours
    ]
    return {
        "generated_at": now.isoformat(),
        "first_step_start": first.isoformat(),
        "pv_power_forecast": [round(w) for w in sun],
    }


class Forecast(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps(document(datetime.now(UTC))).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    HTTPServer(("", 8000), Forecast).serve_forever()
