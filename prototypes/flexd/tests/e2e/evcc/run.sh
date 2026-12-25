#!/usr/bin/env bash
# Simulated evcc against a recorder (record) or against flexd and EMHASS (run).
#   tests/e2e/evcc/run.sh record   writes one request per scenario to $SIM_OUT
#   tests/e2e/evcc/run.sh run      about 2.5 h: evcc's slots are 15 minutes of real time.
#                                  flexd is killed at the start of slot KILL_SLOT (4), the run
#                                  ends with slot END_SLOT (10). Writes sim-log.csv and the logs
# Manual, like test_compose_smoke.sh: needs docker compose, not part of pytest CI.
# KEEP=1 leaves the containers up.
set -euo pipefail
cd "$(dirname "$0")"
MODE="${1:-record}"
export SIM_OUT="${SIM_OUT:-./out}"
EVCC=http://127.0.0.1:17070/api
SIM=http://127.0.0.1:19000
FILES=(-p "flexd-evcc-$MODE" -f compose.yml)
if [ "$MODE" = run ]; then
  FILES+=(-f compose.flexd.yml)
  export OPTIMIZER_URI=http://flexd:8321 SIM_FLEXD=http://flexd:8321
  export SIM_CHEAP="${SIM_CHEAP:-1,3,5,7,20-40}" SIM_EVCC_CHEAP="${SIM_EVCC_CHEAP:-8,9}"
fi
dc() { docker compose "${FILES[@]}" "$@"; }
post() { curl -fsS -X "${2:-POST}" "$EVCC/$1" >/dev/null; }
wait_for() { for _ in $(seq 60); do curl -fsS "$1" >/dev/null 2>&1 && return; sleep 1; done; echo "no answer from $1" >&2; exit 1; }
# seconds since the epoch to the RFC 3339 form evcc's plan API reads
rfc() { date -u -d "@$1" +%Y-%m-%dT%H:%M:%SZ; }

[ "${KEEP:-0}" = 1 ] || trap 'dc --profile seed down -v' EXIT
dc up -d --quiet-pull sim evcc
wait_for "$SIM/healthz"; wait_for "$EVCC/state"; sleep 2
# evcc must have created its tables; it must not run while they are filled
dc stop evcc
dc run --rm seed
if [ "$MODE" = run ]; then
  dc up -d --build emhass flexd
  wait_for http://127.0.0.1:18321/healthz
fi
dc start evcc
wait_for "$EVCC/state"; sleep 12
# every battery device on its own; other parts of the state know the same key
dc exec -T sim python - <<'PY' || exit 1
import json, sys, urllib.request
state = json.load(urllib.request.urlopen("http://evcc:7070/api/state", timeout=10))
flags = [d.get("controllable") for d in state["battery"]["devices"]]
print("evcc batteries, controllable:", flags)
if not flags or any(f is not False for f in flags):
    sys.exit("FAIL: evcc could command a battery")
PY

if [ "$MODE" = record ]; then
  post config/experimental/true; post config/optimizer/true
  # changing the automatic level forces a request at once
  record() {
    [ ! -e "$SIM_OUT/$1.json" ] || { echo "FAIL: $SIM_OUT/$1.json exists" >&2; exit 1; }
    for _ in 1 2 3 4 5; do
      # below `full` evcc sends its own planner's schedule instead of the goal
      post config/optimizerautomatic/battery; sleep 2
      curl -fsS "$SIM/set?scenario=$1" >/dev/null
      post config/optimizerautomatic/full; sleep 3
      [ -f "$SIM_OUT/$1.json" ] && { echo "ok $1"; return; }
    done
    echo "FAIL: no request for $1" >&2; exit 1
  }
  record unplugged
  curl -fsS "$SIM/set?plug=1" >/dev/null; sleep 22
  record plugged-no-plan
  seven=$(( $(date -d 'tomorrow 07:00' +%s) ))
  post "vehicles/car/plan/soc/80/$(rfc "$seven")"; sleep 12
  record plan-0700
  post vehicles/car/plan/soc DELETE
  post loadpoints/1/mode/now; sleep 25
  record mode-now
  post loadpoints/1/mode/smart
  post loadpoints/1/vehicle/nosoc; sleep 25
  record soc-unknown
  post "loadpoints/1/plan/energy/20/$(rfc "$seven")"; sleep 12
  record soc-unknown-energy-plan
  exit 0
fi

# --- run: car at 40 %, 56 % due at the end of slot 9, 11.04 kWh AC = four full slots.
# Both see the cheap slots of SIM_CHEAP; evcc alone sees SIM_EVCC_CHEAP as cheaper still.
FLEXD=http://127.0.0.1:18321
t0="$(curl -fsS "$SIM/state" | grep -o '"t0": [0-9]*' | grep -o '[0-9]*$')"
slot() { echo $(( ($(date +%s) - t0) / 900 )); }
KILL_SLOT="${KILL_SLOT:-4}"; END_SLOT="${END_SLOT:-10}"
# written while it runs: a shutdown of the machine must not cost the logs
for name in evcc flexd emhass; do
  dc logs -f --no-log-prefix "$name" > "$SIM_OUT/$name.log" 2>&1 &
done
post config/experimental/true; post config/optimizer/true
post config/optimizerautomatic/full
# another flexible load, so EMHASS has more to plan than the car
curl -fsS -X POST "$FLEXD/simple/demands/register?source=e2e&id=boiler&power_w=2000&energy_wh=2000&deadline_in_h=10" ; echo " boiler registered"
curl -fsS "$SIM/set?plug=1" >/dev/null; sleep 25
post "vehicles/car/plan/soc/56/$(rfc $(( t0 + 10 * 900 )))"
echo "$(date -u +%T) car plugged in, 56 % by $(rfc $(( t0 + 10 * 900 )))"
while [ "$(slot)" -lt "$KILL_SLOT" ]; do sleep 5; done; sleep 60
echo "$(date -u +%T) slot $(slot): killing flexd"
curl -fsS "$FLEXD/api/v1/plan" > "$SIM_OUT/last-plan.json"
dc kill flexd
while [ "$(slot)" -lt "$END_SLOT" ]; do sleep 5; done; sleep 60
echo "$(date -u +%T) done"
dc stop
