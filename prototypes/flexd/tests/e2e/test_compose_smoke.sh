#!/usr/bin/env bash
# Compose E2E against the pinned EMHASS release: bring the bundle up with the offline
# EMHASS config, register one non-modulating and one modulating demand, trigger a cycle
# and assert the solver-level contract (tests/e2e/check_plan.py). EMHASS runs with its API
# token check on; a second phase gives flexd a wrong token and expects the token reason.
# The last phases share EMHASS with a thermal load flexd does not manage (fixed_loads),
# with and without a demand, and with a battery only (tests/e2e/check_fixed.py). In between a
# solve without a solution after a good one: nothing may look planned that is not. Then
# three machines get their times together (tests/e2e/check_machines.py).
# Requires docker compose; not part of pytest CI (manual + release gate).
# It has its own project names, ports and settings: a flexd that runs from the same folder
# is not touched, nor its volumes. KEEP=1 leaves the bundle running for manual inspection.
set -euo pipefail
cd "$(dirname "$0")/../.."
unset ${!FLEXD_@} ${!EMHASS_@} ${!HASS_@} ${!E2E_@} # an exported one would win over none.env
export FLEXD_VERSION=e2e # what is built here never takes the place of a published image
export FLEXD_DEMO_PORT=0 FLEXD_HOST_PORT=0 FLEXD_EMHASS_HOST_PORT=0 FLEXD_MQTT_HOST_PORT=0 # any free port
# test values, no secrets
export FLEXD_MQTT_PASSWORD="flexd-e2e-broker-1" FLEXD_MQTT_CLIENT_PASSWORD="flexd-e2e-broker-2"
API_TOKEN="flexd-e2e-api-5d0b7c1e94aa"
COMPOSE=(docker compose -p flexd-e2e --env-file tests/e2e/none.env --profile mqtt -f docker-compose.yml -f tests/e2e/compose.e2e.yml)
TOKEN="flexd-e2e-only-3f9c1b7a52d84e60"  # same value as in compose.e2e.yml
WRONG_TOKEN="flexd-e2e-wrong-81d20c6f47ab"
# FLEXD_BIND_ADDR opens flexd and nothing else
open="$(FLEXD_BIND_ADDR=0.0.0.0 "${COMPOSE[@]}" config --format json | python -c 'import json, sys
print(*sorted(n for n, s in json.load(sys.stdin)["services"].items() if any(p.get("host_ip") != "127.0.0.1" for p in s["ports"])))')"
echo "open with FLEXD_BIND_ADDR=0.0.0.0: $open"
[ "$open" = "flexd" ] || exit 1
DEMO=(docker compose -p flexd-e2e-demo --env-file tests/e2e/none.env -f docker-compose.demo.yml)
"${COMPOSE[@]}" up -d --build
if [ "${KEEP:-0}" != "1" ]; then
  trap 'docker rm -f flexd-e2e-own-emhass >/dev/null 2>&1; "${DEMO[@]}" down -v; "${COMPOSE[@]}" down -v' EXIT
fi
# host endpoints as compose actually published them (any free port); a wildcard bind is reached via loopback
published() {
  "${COMPOSE[@]}" port "$1" "$2" | sed -e 's/^0\.0\.0\.0:/127.0.0.1:/' -e 's/^\[::\]:/127.0.0.1:/'
}
FLEXD="http://$(published flexd 8321)"
EMHASS="http://$(published emhass 5000)"
wait_for_flexd() {
  for i in $(seq 1 30); do
    curl -fsS "$FLEXD"/healthz >/dev/null 2>&1 && break
    sleep 2
  done
}
# flexd must never log the token it sends; prints the number of log lines that carry it
assert_not_logged() {
  local hits
  hits="$("${COMPOSE[@]}" logs flexd | grep -c -- "$1" || true)"
  echo "flexd log lines with the token: $hits"
  [ "$hits" = "0" ] || {
    echo "FAIL: flexd logged its EMHASS token" >&2
    exit 1
  }
}
wait_for_flexd
# EMHASS answers 503 "degraded" until its first run; wait for the server, not for 200.
for i in $(seq 1 30); do
  code="$(curl -s -o /dev/null -w '%{http_code}' "$EMHASS"/healthz || true)"
  [ "$code" != "000" ] && break
  sleep 2
done

# the token check must be on, or the run below proves nothing about the header
code="$(curl -s -o /dev/null -w '%{http_code}' "$EMHASS"/api/v1/plan)"
[ "$code" = "401" ] || {
  echo "FAIL: EMHASS answered $code without a token, expected 401" >&2
  exit 1
}
echo "EMHASS without a token: HTTP $code"

# healthz: infra truth regardless of EMHASS configuration state.
healthz_body="$(curl -fsS "$FLEXD"/healthz)"
echo "$healthz_body" | grep -q '"status":"ok"' || {
  echo "FAIL: healthz did not report status:ok — $healthz_body" >&2
  exit 1
}

# non-modulating 2000 W / 1200 Wh -> two whole slots; modulating 3000 W / 1800 Wh -> 0.6 h
for q in "id=e2e-dishwasher&power_w=2000&energy_wh=1200&deadline_in_h=4" \
         "id=e2e-heatpump&power_w=3000&energy_wh=1800&deadline_in_h=4&modulating=1"; do
  register_body="$(curl -fsS -X POST "$FLEXD/simple/demands/register?source=e2e&$q")"
  [ "$register_body" = "1" ] || {
    echo "FAIL: register did not return 1 — $register_body" >&2
    exit 1
  }
done

cycle_body="$(curl -fsS -X POST "$FLEXD"/api/v1/cycle)"
echo "$cycle_body" | grep -q '"result":"ok"' || {
  echo "FAIL: cycle did not adopt a plan — $cycle_body" >&2
  "${COMPOSE[@]}" logs --no-log-prefix --tail 40 emhass >&2 || true
  exit 1
}

plan_body="$(curl -fsS "$FLEXD"/api/v1/plan/demands/e2e-dishwasher)"
echo "$plan_body" | grep -q '"pending":false' || {
  echo "FAIL: per-demand plan view still pending — $plan_body" >&2
  exit 1
}

status_body="$(curl -fsS "$FLEXD"/simple/status)"
[ "$status_body" = "ok" ] || {
  echo "FAIL: /simple/status is $status_body, expected ok" >&2
  exit 1
}

in_h() { python -c "from datetime import *; print((datetime.now(UTC)+timedelta(hours=$1)).isoformat())"; }
# a question about a machine nobody has announced: it gets a start and leaves nothing behind
curl -fsS "$FLEXD"/api/v1/devices/washer/recommendation | python -c 'import json, sys
answer = json.load(sys.stdin)
print("recommended:", answer["start_at"], answer["reason"])
assert answer["start_at"] and answer["state"] == "none"'
curl -fsS "$FLEXD"/api/v1/needs | grep -q '"device":"washer"' && { echo "FAIL: the question was announced" >&2; exit 1; }

# a machine beside them; it must not change what the demands get
curl -fsS -X POST "$FLEXD/simple/devices/washer/announce?source=e2e&ready_by=$(date -u -d '+5 hours' +%Y-%m-%dT%H:%M:%SZ)" >/dev/null
curl -fsS -X POST "$FLEXD"/api/v1/cycle >/dev/null
python tests/e2e/check_plan.py "$FLEXD" 30
start="$(curl -fsS "$FLEXD"/simple/devices/washer/start_at_in_min)"
echo "washer: start in $start min, $(curl -fsS "$FLEXD"/simple/devices/washer/reason)"
[ "$start" -ge 0 ] && [ "$start" -le 210 ] || {
  echo "FAIL: the washer should have a start time" >&2
  exit 1
}
assert_not_logged "$TOKEN"
# an agent reads the same time over MCP
mcp() { # tool, arguments
  curl -fsS -X POST "$FLEXD/mcp" -H "Content-Type: application/json" \
    -H "Accept: application/json, text/event-stream" \
    -d "{\"jsonrpc\": \"2.0\", \"id\": 1, \"method\": \"tools/call\", \"params\": {\"name\": \"$1\", \"arguments\": $2}}"
}
explained="$(mcp explain '{"device": "washer"}')"
echo "over MCP: $(echo "$explained" | cut -c1-400)"
echo "$explained" | grep -q 'One run at this time costs about' || {
  echo "FAIL: MCP does not explain the washer's time" >&2
  exit 1
}

# what the page shows, and the page itself out of the installed package
look() { # expected problem code or "none"
  curl -fsS "$FLEXD"/api/v1/status | python -c 'import json, sys
s = json.load(sys.stdin)
code = (s["problem"] or {"code": "none"})["code"]
print("status:", s["state"], "EMHASS", s["emhass"], "problem", code)
sys.exit(code != sys.argv[1])' "$1"
}
look none
curl -fsS "$FLEXD"/api/v1/timeline | python -c 'import json, sys
t = json.load(sys.stdin)
on = {r["id"]: len(r["blocks"]) for r in t["rows"]}
print("timeline:", on, len(t["price"]), "prices")
assert on["washer"] == 1 and on["e2e-dishwasher"] and on["e2e-heatpump"] and t["price"]'
curl -fsS "$FLEXD"/ | grep -q page/page.js && curl -fsS "$FLEXD"/page/page.js >/dev/null

# a power meter's recorded readings teach the washer a program; nothing says it runs now
python - "$FLEXD" <<'PY'
import json, sys, urllib.request
from datetime import datetime, timedelta, timezone
begin = datetime.now(timezone.utc) - timedelta(days=1)
for minute in range(120):
    watts = 1 if minute < 30 or minute >= 90 else 2000 if minute < 45 else 150
    at = (begin + timedelta(minutes=minute)).isoformat()
    urllib.request.urlopen(urllib.request.Request(
        sys.argv[1] + "/api/v1/devices/washer/power", method="POST",
        data=json.dumps({"watts": watts, "at": at}).encode(),
        headers={"Content-Type": "application/json"}))
PY
learned() {
  curl -fsS "$FLEXD"/api/v1/devices | python -c 'import json, sys
(w,) = [d for d in json.load(sys.stdin) if d["id"] == "washer"]
print(w["need"]["state"], [(g["duration_min"], g["energy_wh"]) for g in w["learned"]])'
}
echo "learned: $(learned)"
[ "$(learned)" = "open [(60, 612)]" ] || {
  echo "FAIL: the washer should have learned one program and still wait" >&2
  exit 1
}

# wrong token: same stack, flexd recreated; the adopted plan must stay the old one
generated_at() {
  curl -fsS "$FLEXD"/api/v1/plan \
    | python -c 'import json, sys; print(json.load(sys.stdin)["generated_at"])'
}
before="$(generated_at)"
E2E_FLEXD_TOKEN="$WRONG_TOKEN" "${COMPOSE[@]}" up -d --no-deps flexd
FLEXD="http://$(published flexd 8321)"
wait_for_flexd
cycle_body="$(curl -fsS -X POST "$FLEXD"/api/v1/cycle)"
echo "$cycle_body" | grep -q '"result":"rejected"' || {
  echo "FAIL: cycle with a wrong token was not rejected — $cycle_body" >&2
  exit 1
}
# sh -c keeps Git Bash from rewriting the container path
crumb="$("${COMPOSE[@]}" exec -T flexd sh -c 'cat /data/last_cycle.json')"
echo "$crumb" | grep -q 'EMHASS API token problem (HTTP 401)' || {
  echo "FAIL: last_cycle.json does not name the token — $crumb" >&2
  exit 1
}
echo "wrong token: $(echo "$crumb" | grep '"reason"')"
look token
[ "$(generated_at)" = "$before" ] || {
  echo "FAIL: the adopted plan changed although the token was wrong" >&2
  exit 1
}
assert_not_logged "$WRONG_TOKEN"

[ "$(learned)" = "open [(60, 612)]" ] || {
  echo "FAIL: the learned program did not outlive the restart" >&2
  exit 1
}
# the machine's need outlived the restart, and the last start needs no EMHASS
left="$(curl -fsS "$FLEXD"/simple/devices/washer/latest_start_in_min)"
echo "washer after a restart: $(curl -fsS "$FLEXD"/simple/devices/washer/state), $left min left"
[ "$left" -ge 200 ] && [ "$left" -le 210 ] || {
  echo "FAIL: the last start should be about 3.5 h away" >&2
  exit 1
}
curl -fsS -X POST "$FLEXD/simple/devices/washer/running?source=e2e" >/dev/null
curl -fsS -X POST "$FLEXD/simple/devices/washer/done" >/dev/null
[ "$(curl -fsS "$FLEXD"/simple/devices/washer/state)" = "done" ] || {
  echo "FAIL: the washer is not done" >&2
  exit 1
}

# shared instance: flexd recreated with another config, the registry volume stays
shared_phase() { # config, phase for check_fixed.py
  E2E_FLEXD_CONFIG="$1" "${COMPOSE[@]}" up -d --no-deps flexd
  FLEXD="http://$(published flexd 8321)"
  wait_for_flexd
  solve_and_check "$2"
}
solve_and_check() {
  cycle_body="$(curl -fsS -X POST "$FLEXD"/api/v1/cycle)"
  echo "$cycle_body" | grep -q '"result":"ok"' || {
    echo "FAIL: $1: cycle did not adopt a plan — $cycle_body" >&2
    "${COMPOSE[@]}" logs --no-log-prefix --tail 40 emhass flexd >&2 || true
    exit 1
  }
  python tests/e2e/check_fixed.py "$FLEXD" "$1"
}
AS_CLIENT="-u client -P $FLEXD_MQTT_CLIENT_PASSWORD"
AS_FLEXD="-u flexd -P $FLEXD_MQTT_PASSWORD"
mqtt_read() { # the payload of one topic; the first, as a cycle may publish it again
  "${COMPOSE[@]}" exec -T mosquitto sh -c "mosquitto_sub $AS_CLIENT -t '$1' -C 1 -W 2 || true" 2>/dev/null
}
withdraw() { curl -fsS -X DELETE "$FLEXD/api/v1/demands/$1?source=e2e"; }

withdraw e2e-heatpump
shared_phase flexd.fixed.yaml thermal+demand
# setpoint topics exist for the demand only, never for the heater's slot
for i in $(seq 1 10); do # the cycle may have run before flexd reached the broker
  mqtt_setpoint="$(mqtt_read 'flexd/plan/demands/e2e-dishwasher/setpoint')"
  [ -n "$mqtt_setpoint" ] && break
  solve_and_check thermal+demand
done
rest_setpoint="$(curl -fsS "$FLEXD"/simple/demands/e2e-dishwasher/setpoint)"
[ "$mqtt_setpoint" = "$rest_setpoint" ] || {
  echo "FAIL: MQTT publishes $mqtt_setpoint W for the demand, REST says $rest_setpoint W" >&2
  exit 1
}
topics="$("${COMPOSE[@]}" exec -T mosquitto \
  sh -c "mosquitto_sub $AS_CLIENT -t 'flexd/plan/demands/#' -W 3 -F '%t=%p' || true" | sort)"
echo "published: $(echo $topics)"
[ "$(echo "$topics" | grep -v '=$' | cut -d= -f1 | cut -d/ -f4 | sort -u)" = "e2e-dishwasher" ] || {
  echo "FAIL: setpoints for something else than the demand" >&2
  exit 1
}

# no solution after a good plan: EMHASS keeps the old plan, flexd says so and plans nothing new
before="$(generated_at)"
E2E_FLEXD_CONFIG=flexd.infeasible.yaml "${COMPOSE[@]}" up -d --no-deps flexd
FLEXD="http://$(published flexd 8321)"
wait_for_flexd
curl -fsS -X POST "$FLEXD/simple/demands/register?source=e2e&id=e2e-late&power_w=1000&energy_wh=500&deadline_in_h=4" >/dev/null
cycle_body="$(curl -fsS -X POST "$FLEXD"/api/v1/cycle)"
late="$(curl -fsS "$FLEXD"/api/v1/plan/demands/e2e-late)"
status_body="$(curl -fsS "$FLEXD"/simple/status)"
for i in $(seq 1 10); do # flexd may still be connecting to the broker
  mqtt_state="$(mqtt_read flexd/plan/state)"
  echo "$mqtt_state" | grep -q "EMHASS found no plan" && break
done
echo "infeasible: $cycle_body / $status_body / $late / $mqtt_state"
echo "$cycle_body $mqtt_state" | grep -q '"result":"rejected".*"state": "rejected".*EMHASS found no plan' &&
  [ "$(generated_at)" = "$before" ] &&
  [ "$status_body" = "rejected" ] &&
  echo "$late" | grep -q '"on":false.*"state":"rejected","pending":true' || {
  echo "FAIL: a solve without a solution must not look like a plan" >&2
  exit 1
}
withdraw e2e-late
withdraw e2e-dishwasher
# half a block is left and the device runs: EMHASS has to go on with it now, although two
# hours later it would be cheaper; before it has begun it may take the cheap hours
block_steps() { # current_power_w -> plan steps in which the block runs
  curl -fsS -X POST "$FLEXD"/api/v1/demands -H "Content-Type: application/json" -d "{
    \"id\": \"e2e-block\", \"source\": \"e2e\", \"energy_target_wh\": 2000, \"nominal_power_w\": 2000,
    \"interruptible\": false, \"current_power_w\": $1,
    \"deadline\": \"$(date -u -d '+8 hours' +%Y-%m-%dT%H:%M:%SZ)\",
    \"expires_at\": \"$(date -u -d '+9 hours' +%Y-%m-%dT%H:%M:%SZ)\"}" >/dev/null
  curl -fsS -X POST "$FLEXD"/api/v1/cycle | grep -q '"result":"ok"' || return 1
  curl -fsS "$FLEXD"/api/v1/plan | python -c 'import json, sys
print(*[i for i, r in enumerate(json.load(sys.stdin)["plan"]) if r["P_deferrable0"] > 1])'
}
E2E_FLEXD_CONFIG=flexd.e2e.yaml "${COMPOSE[@]}" up -d --no-deps flexd
FLEXD="http://$(published flexd 8321)"
wait_for_flexd
waiting="$(block_steps 0)"
running="$(block_steps 2000)"
echo "block of two steps: waiting at $waiting, running at $running"
[ "$running" = "0 1" ] && [ "$waiting" != "0 1" ] && [ "$(echo $waiting | wc -w)" = 2 ] || {
  echo "FAIL: a running block must go on, a waiting one may take the cheap hours" >&2
  exit 1
}
withdraw e2e-block
# three machines at once, then through a whole day
python tests/e2e/check_machines.py "$FLEXD" "$EMHASS" "$TOKEN"
shared_phase flexd.fixed.yaml thermal
shared_phase flexd.battery.yaml battery

# -- who may do what (docs/exposure.md) -----------------------------------------------------
in_broker() { "${COMPOSE[@]}" exec -T mosquitto sh -c "$1" 2>&1 || true; }
FAKE="flexd/plan/demands/pump/on"
anonymous="$(in_broker "mosquitto_pub -t $FAKE -r -m 1")"
echo "anonymous publish: $anonymous"
echo "$anonymous" | grep -qi "not authorised" || {
  echo "FAIL: the broker took an anonymous message" >&2
  exit 1
}
# a client cannot write a plan (the broker drops it silently), but it can write a demand
in_broker "mosquitto_pub $AS_CLIENT -t $FAKE -r -m 1" >/dev/null
deadline="$(date -u -d '+4 hours' +%Y-%m-%dT%H:%M:%SZ)"
in_broker "mosquitto_pub $AS_CLIENT -t flexd/demands/ha/e2e-mqtt/set -m '{\"energy_target_wh\": 500, \"nominal_power_w\": 1000, \"deadline\": \"$deadline\", \"expires_at\": \"$deadline\"}'" >/dev/null
sleep 1
# read as flexd, who may see everything; the second topic proves that reading works
seen="$(in_broker "mosquitto_sub $AS_FLEXD -t $FAKE -t flexd/availability -W 2 -F '%t=%p'" | grep = | tr '\n' ' ')"
echo "retained after a client wrote a plan topic: $seen"
curl -fsS "$FLEXD"/api/v1/demands | grep -q e2e-mqtt && [ "$seen" = "flexd/availability=online " ] || {
  echo "FAIL: a client may write demands and nothing else" >&2
  exit 1
}
# stopping flexd says goodbye itself: a clean disconnect drops the last will
"${COMPOSE[@]}" stop flexd >/dev/null 2>&1
echo "after stopping flexd: $(mqtt_read flexd/availability)"
[ "$(mqtt_read flexd/availability)" = "offline" ] || {
  echo "FAIL: flexd still counts as online" >&2
  exit 1
}

# API token, and an EMHASS that compose did not start for flexd
"${COMPOSE[@]}" stop emhass >/dev/null 2>&1
"${COMPOSE[@]}" run -d --no-deps --name flexd-e2e-own-emhass emhass >/dev/null
E2E_FLEXD_CONFIG=flexd.battery.yaml FLEXD_API_TOKEN="$API_TOKEN" \
  FLEXD_EMHASS_URL=http://flexd-e2e-own-emhass:5000 "${COMPOSE[@]}" up -d flexd
FLEXD="http://$(published flexd 8321)"
wait_for_flexd
[ -z "$("${COMPOSE[@]}" ps -q emhass)" ] || {
  echo "FAIL: starting flexd alone started the bundled EMHASS" >&2
  exit 1
}
status() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
CHANGE="$FLEXD/simple/demands/e2e-mqtt/done?source=ha"
codes="none $(status -X POST "$CHANGE")"
codes="$codes, wrong $(status -X POST -u "x:$WRONG_TOKEN" "$CHANGE")"
codes="$codes, foreign page $(status -X POST -u "x:$API_TOKEN" -H 'Origin: http://evil.example' "$CHANGE")"
codes="$codes, foreign name $(status -H 'Host: evil.example' "$FLEXD"/api/v1/plan)"
codes="$codes, right $(status -X POST -u "x:$API_TOKEN" "$CHANGE")"
echo "token: $codes"
[ "$codes" = "none 401, wrong 401, foreign page 403, foreign name 403, right 200" ] || {
  echo "FAIL: unexpected answers" >&2
  exit 1
}
for i in $(seq 1 20); do
  cycle_body="$(curl -fsS -X POST -H "Authorization: Bearer $API_TOKEN" "$FLEXD"/api/v1/cycle)"
  echo "$cycle_body" | grep -q '"result":"ok"' && break
  sleep 1
done
echo "own EMHASS: $cycle_body"
echo "$cycle_body" | grep -q '"result":"ok"' || {
  echo "FAIL: no plan from an EMHASS that was started separately" >&2
  exit 1
}
assert_not_logged "$API_TOKEN"

# -- the quickstart's demo: one command, no settings, and the dishwasher gets a time ---------
docker rm -f flexd-e2e-own-emhass >/dev/null
"${COMPOSE[@]}" down -v >/dev/null 2>&1 # one bundle at a time is enough for a small computer
"${DEMO[@]}" up -d --build
FLEXD="http://$("${DEMO[@]}" port flexd 8321)"
wait_for_flexd
curl -fsS -X POST "$FLEXD"/api/v1/devices/dishwasher/announce -H "Content-Type: application/json" \
  -d "{\"source\": \"e2e\", \"program\": \"any\", \"ready_by\": \"$(in_h 14)\"}" >/dev/null
for i in $(seq 1 45); do
  start="$(curl -fsS "$FLEXD"/simple/devices/dishwasher/start_at)"
  [ "$start" != "-" ] && break
  sleep 2
done
program="$(curl -fsS "$FLEXD"/simple/devices/dishwasher/program)"
echo "demo: start the dishwasher at $start with $program"
curl -fsS "$FLEXD"/api/v1/devices/dishwasher/explain | python -c 'import json, sys
need = json.load(sys.stdin)
names = [p["program"] for p in need["programs"]]
print("demo:", *(s for s in need["because"] if "has to start by" in s))
assert sorted(names) == ["auto", "eco"] and names[0] == need["program"], names'
[ "$start" != "-" ] || { curl -fsS "$FLEXD"/api/v1/status >&2; echo "FAIL: the demo gives no time" >&2; exit 1; }
# sun, battery and grid in the columns EMHASS really sends
flows="$(curl -fsS "$FLEXD"/api/v1/timeline | python -c 'import json, sys
print(*sorted(json.load(sys.stdin)["flows"]))')"
echo "demo: the house has $flows"
[ "$flows" = "battery charge grid house sun" ] || { echo "FAIL: the demo's house is not whole" >&2; exit 1; }

echo "E2E OK"
