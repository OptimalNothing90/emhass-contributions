// Two machines behind the nodes of node-red-contrib-homeconnect: the same messages in and
// out, a timer of their own. POST /hand/:machine/:does is what a person does at the machine.
const RUN_S = 60; // how long every program takes
const LATE_S = 8;
const KEY = { DISHWASHER: "Dishcare.Dishwasher.Program.Eco50", WASHER: "LaundryCare.Washer.Program.Cotton" };
// what is chosen at the machine; flexd wants the other one of the dishwasher
const SELECTED = { ...KEY, DISHWASHER: "Dishcare.Dishwasher.Program.Auto2" };
const DELAY = { DISHWASHER: "BSH.Common.Option.StartInRelative", WASHER: "BSH.Common.Option.FinishInRelative" };
const EXTRA = { key: "Dishcare.Dishwasher.Option.ExtraDry", value: true };

const machines = {};
const machine = (haid) => (machines[haid] ??= { haid, listeners: new Set(), armed: false, operation: "Ready" });

function show(m, key, value) {
    console.log(`standin ${m.haid}: ${key.split(".").pop()} ${String(value).split(".").pop()}`);
    for (const node of m.listeners) node.send({ type: "STATUS", payload: { key: `BSH.Common.Status.${key}`, value }, id: m.haid });
}
const operation = (m, value) => { m.operation = value; show(m, "OperationState", `BSH.Common.EnumType.OperationState.${value}`); };
const door = (m, value) => show(m, "DoorState", `BSH.Common.EnumType.DoorState.${value}`);
const arm = (m, value) => { if (m.armed !== value) { m.armed = value; show(m, "RemoteControlStartAllowed", value); } };

function run(m) {
    operation(m, "Run");
    arm(m, false);
    m.timer = setTimeout(() => operation(m, "Finished"), RUN_S * 1000);
}
function start(m, { key, options }) {
    console.log(`standin ${m.haid}: start_program ${key} ${JSON.stringify(options)}`);
    if (!m.armed) throw new Error("SDK.Error.RemoteStartNotActive");
    if (key !== KEY[m.haid]) throw new Error("SDK.Error.UnsupportedProgram");
    const allowed = [DELAY[m.haid], EXTRA.key];
    if (new Set(options.map((o) => o.key)).size !== options.length) throw new Error("an option twice");
    if (options.some((o) => !allowed.includes(o.key))) throw new Error("SDK.Error.UnsupportedOption");
    if (!options.some((o) => o.key === EXTRA.key)) throw new Error("the option chosen at the machine is lost");
    let wait = options.find((o) => o.key === DELAY[m.haid])?.value ?? 0;
    if (wait && m.haid === "WASHER") wait -= RUN_S;
    if (wait < 0) throw new Error("SDK.Error.InvalidOptionValue");
    if (!wait) return run(m);
    if (m.haid === "WASHER") {
        // what a real one may do: the permission goes at once, the state comes later
        arm(m, false);
        m.timer = setTimeout(() => {
            operation(m, "DelayedStart");
            m.timer = setTimeout(() => run(m), (wait - LATE_S) * 1000);
        }, LATE_S * 1000);
        return;
    }
    operation(m, "DelayedStart");
    m.timer = setTimeout(() => run(m), wait * 1000);
}

module.exports = function (RED) {
    RED.nodes.registerType("home-connect-auth", function (config) { RED.nodes.createNode(this, config); });
    RED.nodes.registerType("home-connect-event", function (config) {
        RED.nodes.createNode(this, config);
        const m = machine(config.haid);
        m.listeners.add(this);
        this.on("close", () => m.listeners.delete(this));
    });
    RED.nodes.registerType("home-connect-request", function (config) {
        RED.nodes.createNode(this, config);
        const m = machine(config.haid);
        this.on("input", (msg, send, done) => {
            const what = config.operationId || msg.operationId;
            try {
                if (what === "get_selected_program")
                    msg.payload = { data: { key: SELECTED[m.haid], options: [EXTRA, { key: DELAY[m.haid], value: 7200 }, { key: "Dishcare.Dishwasher.Option.ReadOnly", value: 1 }] } };
                else if (what === "get_available_program" && msg.programkey === KEY[m.haid])
                    msg.payload = { data: { key: msg.programkey, options: [{ key: DELAY[m.haid] }, { key: EXTRA.key }] } };
                else if (what === "start_program") { start(m, msg.body.data); msg.payload = undefined; }
                else throw new Error(`unknown operation ${what}`);
                msg.status = 204;
                send(msg);
                done();
            } catch (error) { done(error); }
        });
    });
    RED.httpNode.post("/hand/:machine/:does", (req, res) => {
        const m = machine(req.params.machine);
        if (req.params.does === "arm") arm(m, true);
        if (req.params.does === "close") door(m, "Closed");
        if (req.params.does === "open") { // ends the timer, as on Bosch dishwashers
            clearTimeout(m.timer);
            door(m, "Open");
            arm(m, false);
            if (m.operation === "DelayedStart") operation(m, "Ready");
        }
        res.send(m.operation);
    });
    RED.httpNode.get("/hand/:machine", (req, res) => res.send(machine(req.params.machine).operation));
};
