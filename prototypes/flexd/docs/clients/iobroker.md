# ioBroker

flexd's MQTT topics are the same regardless of consumer, so the ioBroker path is mostly
configuration: point the `mqtt` adapter at the same broker flexd uses, and read/write the
`flexd/` topic tree from there.

**Dishwasher, washing machine or dryer?** They are not switched. Announce them and read their start time with
the addresses of the [Loxone guide](loxone.md#machines-with-a-program), which work the same from a script, or use
[flexd's page](../page.md). This guide is about loads that may be switched at any time.

## 1. `mqtt` adapter instance

Create (or reuse) an `mqtt` client adapter instance pointed at the broker configured in
`flexd.yaml`'s `mqtt:` block (the bundled Mosquitto, or your own):

- **Host / Port** — the broker's address, e.g. `mosquitto` / `1883` if you're on the same
  docker-compose network, or the broker's LAN IP/port otherwise.
- **User / Password** — for the bundled broker `client` and `FLEXD_MQTT_CLIENT_PASSWORD`.
- **Subscribe** to `flexd/#` (or narrow it to `flexd/plan/#` and `flexd/availability` if you
  don't need to inspect flexd's raw plan or error events).

Once connected, the same topics documented for [Home Assistant](home-assistant.md#1-mqtt-sensors)
appear as ioBroker states under the adapter's namespace, e.g.:

```
mqtt.0.flexd.plan.demands.water-heater.setpoint
mqtt.0.flexd.plan.demands.water-heater.on
mqtt.0.flexd.plan.demands.water-heater.valid_until
mqtt.0.flexd.plan.state
mqtt.0.flexd.availability
```

Wire these into a VIS view, a script, or a Blockly rule exactly like any other ioBroker state.
`flexd.plan.state` carries the result of the last cycle, for display and alarms. A script that drives a
pump follows `on`, and switches off when `valid_until` has passed or `flexd.availability` is `offline`:

```javascript
const P = "mqtt.0.flexd.plan.demands.pool.";
const value = (id) => (existsState(id) ? getState(id).val : null); // no state yet: off
function drive() {
  const alive = value("mqtt.0.flexd.availability") === "online";
  const until = Date.parse(value(P + "valid_until") || ""); // NaN compares as false
  setState("<your-pump-switch>", alive && value(P + "on") == 1 && until > Date.now());
}
on({ id: [P + "on", P + "valid_until", "mqtt.0.flexd.availability"], change: "any" }, drive);
schedule("*/10 * * * * *", drive); // notices that valid_until has passed
```

## 2. Register a demand via REST — javascript adapter

For registering, updating, or withdrawing demands, call flexd's Simple-API directly from a
`javascript` adapter script rather than going through MQTT (simpler request/response semantics
for a one-shot action):

```javascript
// Register a water heater: 1400 Wh at up to 2000 W, done within 8 hours.
const url =
  "http://<flexd-host>:8321/simple/demands/register" +
  "?source=iobroker&id=water-heater&power_w=2000&energy_wh=1400&deadline_in_h=8";

request.post(url, (err, response, body) => {
  if (err || response.statusCode >= 300) {
    log(`flexd register failed: ${err || body}`, "error");
    return;
  }
  log(`flexd register ok: ${body}`); // "1" on success
});
```

Withdraw the same way against `POST /simple/demands/water-heater/done?source=iobroker` when the
water is hot. See the [Loxone guide](loxone.md#1-register-a-demand--virtual-output-http)
for the full parameter reference (`power_w`, `energy_wh` vs `hours`, `deadline_in_h`) — the
Simple-API itself is identical across every client.

If your ioBroker instance's `javascript` adapter doesn't have the `request` module available,
use `fetch` (Node.js 18+ runtimes) or the adapter's built-in `httpGet`/`httpPost` sendTo pattern
instead — the URL and query parameters are unchanged.

## Fail-safe contract

- **Follow `on` (or `setpoint`), and only until its `valid_until`.** flexd puts every rule into this one
  value: it is off when the demand is not in a usable plan, its window is closed or its deadline has
  passed. After a failed cycle the plan before it stays in force for a while
  ([why](../../README.md#what-a-setpoint-promises)). You need no check of the state word.
- **Switch off by yourself** when `valid_until` has passed without a newer value, when `flexd.availability` says
  `offline`, or when the adapter loses the broker.
  Then flexd, the broker or the network is gone, and nobody will send the OFF. For an EV charger
  "off" can also mean its own mode, such as evcc's `pv`.
- The state word is for people and alarms: `ok`, `skipped` (nothing to solve), `rejected` (EMHASS found
  no plan or refused the request), `down` (EMHASS unreachable), `stale_inputs` (the forecast document
  was unusable), `stale` (no plan young enough), `no-run` (none yet).
- Everybody who reaches flexd's port can use it unless you set `FLEXD_API_TOKEN`; `source` is a name and no
  proof. Never open flexd, EMHASS or the broker to the internet.
  [Who can reach what](../exposure.md) has the settings.
- Simple-API poll endpoints (`setpoint`, `on`, `status`) never return a 404 or other HTTP error —
  they always return a value. Mutating endpoints (`register`, `done`, `refresh`,
  `templates/.../start`) fail loudly with a non-2xx status instead of failing silently.
