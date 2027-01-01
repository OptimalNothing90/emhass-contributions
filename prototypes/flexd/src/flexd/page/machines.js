// The machines of the house: the list, and one form to add or change one.
import { freeId, openForm, slug } from "./cars.js";
import { addressOf, api, called, change, download, draw, field, h, kwh, nameOf, press, span, state, stored, t } from "./page.js";

let types = {}; // kind -> the definition it brings
let draft = null; // what the form holds; null: the list is shown
export const isEditing = () => draft !== null;

const minutes = (p) => (p.profile_w ? p.profile_w.length * p.step_min : p.duration_min);
const energy = (p) => (p.profile_w ? (p.profile_w.reduce((a, b) => a + b, 0) * p.step_min) / 60 : p.energy_wh);
const isTypical = (programs) => programs.every((p) => p.origin === "typical");
const size = (min, wh) => `${span(min)}, ${kwh(wh)}`;

export function addMachine() {
  location.hash = addressOf("machines");
  if (!draft) return edit(null);
}

export function machines() {
  if (draft) return [form()];
  return [
    h("div.row", {}, h("button.main", { id: "add", onclick: addMachine }, t("add_machine")),
      h("button", { id: "add-a-car", onclick: () => openForm() }, t("add_car"))),
    state.devices.length ? h("div.cards", {}, ...state.devices.map(card)) : h("p", {}, t("no_machines")),
    loxone(),
  ];
}

function card(device) {
  const { definition: d, id } = device;
  const remove = () => {
    if (confirm(t("really_remove", nameOf(id)))) change(() => api("DELETE", `devices/${id}`), t("removed"));
  };
  return h("section.card", { "aria-labelledby": `${id}-title` },
    h("div.head", {}, h("h2", { id: `${id}-title` }, nameOf(id)), d.type && h("span.tag", {}, t(d.type))),
    h("ul", {}, ...d.programs.map((p) =>
      h("li", {}, `${called(p.id)}: ${size(minutes(p), energy(p))}`, p.origin !== "manual" && h("span.quiet", {}, ` (${t(p.origin)})`)))),
    d.any_programs && h("p.quiet", {}, `${t("any_program")}: ${device.any_programs.map(called).join(", ")}`),
    d.watch_only ? h("p", {}, t("watch_only")) : h("p", {}, `${t("ready_by")}: `, d.deadline_rules ? d.deadline_rules.map(ruleText).join("; ") || "-" : t("house_rules")),
    d.quiet.length > 0 && h("p", {}, `${t("quiet_times")}: ${d.quiet.join(", ")}`),
    device.learned.length > 0 && h("h3", {}, t("seen_programs"),
      h("datalist", { id: `${id}-programs` }, ...d.programs.map((p) => h("option", { value: p.id })))),
    ...device.learned.map((g) => seen(device, g)),
    loxone(device),
    device.origin === "file"
      ? h("p.quiet", {}, t("from_file"))
      : h("div.row", {}, h("button", { id: `${id}-edit`, onclick: () => edit(device) }, t("edit"))),
    device.origin !== "file" && h("div.row.apart", {}, h("button", { id: `${id}-remove`, onclick: remove }, t("remove"))));
}

// files for Loxone Config, with the address the Miniserver uses; without a machine the one
// that reads what the plan says for the house
function loxone(device) {
  const whose = device?.id ?? "house";
  const id = device?.id ?? "-house"; // no machine is called that
  const path = device ? `devices/${id}/loxone` : "house/loxone";
  const kinds = device ? ["read", "press"] : ["read"];
  const address = h("input", { id: `${id}-lx-address`, "data-of": id, value: new URL(".", location.href).href.replace(/\/$/, ""), type: "url" });
  const withToken = h("input", { id: `${id}-lx-token`, "data-of": id, type: "checkbox" });
  const get = (kind) => () => {
    const wanted = new URLSearchParams({ address: address.value, ...(withToken.checked && { with_token: true }) });
    change(() => download(`${path}/${kind}.xml?${wanted}`, `${kind === "read" ? "VI" : "VO"}_flexd_${whose}.xml`), t("saved"));
  };
  return h("details", { id: `${id}-loxone`, "data-about": "loxone" }, h("summary", { id: `${id}-loxone-open` }, device ? "Loxone" : t("lx_house")),
    h("p.quiet", {}, t(device ? "lx_why" : "lx_house_why")), field(t("lx_address"), address),
    stored("flexd-token") && h("label.check", {}, withToken, t("lx_token")),
    h("div.row", {}, ...kinds.map((kind) => h("button", { id: `${id}-lx-${kind}`, onclick: get(kind) }, t(`lx_${kind}`)))));
}

// a program the power meter has seen; the name decides which program it counts for
function seen(device, g) {
  const id = `${device.id}-${g.id}`;
  const path = `devices/${device.id}/learned/${g.id}`;
  const name = h("input", { id, "data-of": id, value: g.needs_name ? "" : g.id, placeholder: g.id, required: true, list: `${device.id}-programs` });
  const call = (event) => {
    event.preventDefault();
    press("PUT", path, { program: slug(name.value) }, t("saved"));
  };
  return h("form.row", { onsubmit: call },
    h("span", {}, `${size(g.duration_min, g.energy_wh)}, ${t("seen_runs", g.runs)}`, !g.needs_name && !g.used && h("span.quiet", {}, ` (${t("own_course_counts")})`)),
    field(t("this_was"), name),
    h("button", { id: `${id}-name`, type: "submit" }, t("save")),
    h("button", { id: `${id}-forget`, type: "button", "aria-label": `${t("remove")}: ${g.id}`, onclick: () => press("DELETE", path, undefined, t("removed")) }, "✕"));
}

// "sat-sun 07:00" -> "sat-sun", "07:00"
const readyBy = (finish) => [finish.slice(0, -6), finish.slice(-5)];
const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
const daysText = (days) => days.toLowerCase().replace(/[a-z]{3}/g, (d) => t("weekdays").split(" ")[DAYS.indexOf(d)] ?? d);
const ruleText = (r) =>
  t("rule", ...r.if_started_between, daysText(r.finish_by)) + (r.not_before ? `, ${t("not_before")} ${r.not_before}` : "");

// -- the form ----------------------------------------------------------------------------
const edit = (device) => change(async () => {
  types = await api("GET", "device-types");
  const d = device?.definition ?? types[Object.keys(types)[0]];
  draft = {
    id: device?.id,
    version: device?.version, // somebody else may change it meanwhile
    type: d.type ?? "",
    name: d.name ?? (device ? "" : t(d.type)),
    typical: Boolean(d.type) && isTypical(d.programs),
    watchOnly: d.watch_only,
    delay: d.delay ?? "",
    step: d.delay_step_min,
    attended: device ? d.attended : undefined, // not in the form, and it stays
    programs: device ? d.programs.map(row) : [],
    ...times(d),
  };
  // the entry itself, as its name may change; undefined: the first one
  draft.usual = listed().find((p) => p.id === d.default_program);
  // the same for those "any program" may use; a learned one is not in the form and stays
  draft.any = d.any_programs ? listed().filter((p) => d.any_programs.includes(p.id)) : null;
  draft.learned = (d.any_programs ?? []).filter((name) => !listed().some((p) => p.id === name));
}).then(() => document.getElementById("name")?.focus());

const listed = () => (draft.typical ? types[draft.type].programs : draft.programs);
const times = (d) => ({
  ownRules: Boolean(d.deadline_rules),
  rules: (d.deadline_rules ?? []).map((r) => ({
    from: r.if_started_between[0], to: r.if_started_between[1], days: readyBy(r.finish_by)[0], by: readyBy(r.finish_by)[1], opens: r.not_before ?? "" })),
  quiet: d.quiet.map((q) => ({ from: q.slice(0, 5), to: q.slice(6) })),
});
// all but the quick one (SMALL_LOADS in device_types.py), as long as nobody has said otherwise
const forAny = (p) => (draft.any ? draft.any.includes(p) : p.id !== "quick");
const row = (p) => ({ kept: p, id: p.id, min: minutes(p), kwh: energy(p) / 1000, peak: p.peak_w ?? "" });

function form() {
  const programs = listed();
  // an input that writes into the draft, so that the form can be drawn again at any time
  const bound = (of, key, attributes) =>
    h("input", { value: String(of[key]), oninput: (e) => (of[key] = e.target.value), required: true, ...attributes });
  const time = (of, key, id, more) => bound(of, key, { id, type: "time", ...more });
  const redrawing = (action) => () => { action(); draw(); };
  const drop = (list, i, id) =>
    h("button", { id, type: "button", "aria-label": t("remove"), onclick: redrawing(() => list.splice(i, 1)) }, "✕");
  const more = (id, list, item) =>
    h("button", { id, type: "button", onclick: redrawing(() => list.push(item)) }, t(id));
  const check = (id, key) => h("label.check", {},
    h("input", { id, type: "checkbox", checked: draft[key], onchange: redrawing(() => (draft[key] = !draft[key])) }), t(id));

  const kind = h("select", { id: "kind", onchange: (e) => {
    if (!draft.name || draft.name === t(draft.type)) draft.name = e.target.value && t(e.target.value);
    const brought = () => times(types[draft.type] ?? { quiet: [] });
    const before = brought();
    draft.type = e.target.value;
    // times somebody has entered stay
    if (Object.keys(before).every((k) => JSON.stringify(draft[k]) === JSON.stringify(before[k]))) Object.assign(draft, brought());
    if (draft.programs.every((p) => p.kept?.origin === "typical")) draft.programs = []; // of the kind before
    draft.typical = Boolean(draft.type) && !draft.programs.length;
    draft.usual = undefined;
    draft.any = null;
    draft.attended = undefined;
    if (!draft.type && !draft.programs.length) draft.programs.push(empty());
    draw();
  } }, ...[...Object.keys(types), ""].map((k) => h("option", { value: k, selected: k === draft.type }, t(k || "other"))));

  const ownProgram = (p, i) => h("div.row", {},
    field(t("program"), bound(p, "id", { id: `p${i}`, oninput: (e) => {
      p.id = e.target.value;
      const listedName = document.getElementById("usual")?.options[i];
      if (listedName) listedName.textContent = p.id;
    } })),
    ...(p.kept?.profile_w
      ? [h("span", {}, `${size(p.min, p.kwh * 1000)}, ${t("with_course")}`)]
      : [field(t("lasts"), bound(p, "min", { id: `p${i}-min`, type: "number", min: 1, max: 1440, step: "any" })),
         field(t("uses"), bound(p, "kwh", { id: `p${i}-kwh`, type: "number", min: 0.01, step: "any" })),
         field(t("peak"), bound(p, "peak", { id: `p${i}-peak`, type: "number", min: 1, step: "any", required: false }))]),
    drop(draft.programs, i, `p${i}-drop`));

  return h("form.card", { onsubmit: save },
    h("h1", {}, t(draft.id ? "edit" : "add_machine")),
    h("div.row", {}, field(t("kind"), kind), field(t("name"), bound(draft, "name", { id: "name", maxlength: 60 }))),
    check("watch_only", "watchOnly"),
    draft.watchOnly ? h("p.quiet", {}, t("watch_why")) : h("div", {}, ...planned(programs, { ownProgram, bound, check, more, time, drop })),
    h("div.row", {}, h("button.main", { id: "save", type: "submit" }, t("save")),
      h("button", { id: "leave", type: "button", onclick: redrawing(() => (draft = null)) }, t("cancel"))));
}

// what flexd needs to suggest a time
const planned = (programs, { ownProgram, bound, check, more, time, drop }) => [
    h("fieldset", {}, h("legend", {}, t("programs")),
      draft.type && check("typical_programs", "typical"),
      draft.typical
        ? h("p.quiet", {}, programs.map((p) => `${p.id} (${size(minutes(p), energy(p))})`).join("; "))
        : [...draft.programs.map(ownProgram), h("div.row", {}, more("add_program", draft.programs, empty()))],
      programs.length > 1 && h("div.row", {}, field(t("usual"), h("select", { id: "usual", onchange: (e) => (draft.usual = programs[e.target.value]) },
        ...programs.map((p, i) => h("option", { value: String(i), selected: p === draft.usual }, p.id || "…"))))),
      programs.length > 1 && h("p.quiet", {}, t("any_why")),
      programs.length > 1 && h("div.row", {}, ...programs.map((p, i) => h("label.check", {},
        h("input", { id: `any${i}`, type: "checkbox", checked: forAny(p), onchange: ({ target }) =>
          (draft.any = programs.filter((q) => (q === p ? target.checked : forAny(q)))) }), p.id || "…")))),
    h("fieldset", {}, h("legend", {}, t("ready_by")),
      check("own_rules", "ownRules"),
      draft.ownRules && [...draft.rules.map((r, i) => h("div.row", {},
        field(t("loaded_from"), time(r, "from", `r${i}-from`)), field(t("loaded_to"), time(r, "to", `r${i}-to`)),
        field(t("ready_by"), time(r, "by", `r${i}-by`)),
        field(t("on_days"), h("select", { id: `r${i}-days`, onchange: (e) => { r.days = e.target.value; } },
          ...[...new Set(["", "mon-fri", "sat-sun", r.days])].map((d) => h("option", { value: d, selected: d === r.days }, d ? daysText(d) : t("every_day"))))),
        field(t("not_before"), time(r, "opens", `r${i}-opens`, { required: false })),
        drop(draft.rules, i, `r${i}-drop`))),
        h("div.row", {}, more("add_rule", draft.rules, { from: "", to: "", days: "", by: "", opens: "" }))]),
    h("fieldset", {}, h("legend", {}, t("timer")), h("p.quiet", {}, t("timer_why")),
      h("div.row", {}, field(t("timer"), h("select", { id: "delay", onchange: (e) => { draft.delay = e.target.value; draw(); } },
        ...["", "start-in", "ready-in", "clock", "none"].map((k) => h("option", { value: k, selected: k === draft.delay }, t(`timer_${k || "unknown"}`))))),
        ["start-in", "ready-in"].includes(draft.delay) && field(t("timer_step"), bound(draft, "step", { id: "step", type: "number", min: 1, max: 180 })))),
    h("fieldset", {}, h("legend", {}, t("quiet_times")), h("p.quiet", {}, t("quiet_why")),
      ...draft.quiet.map((q, i) => h("div.row", {}, field(t("from"), time(q, "from", `q${i}-from`)), field(t("to"), time(q, "to", `q${i}-to`)),
        drop(draft.quiet, i, `q${i}-drop`))),
      h("div.row", {}, more("add_quiet", draft.quiet, { from: "22:00", to: "06:00" }))),
];

// the minutes of the day in these windows
const covered = (windows) => {
  const of = (time) => 60 * time.slice(0, 2) + +time.slice(3, 5), found = new Set();
  for (const { from, to } of windows)
    for (let m = of(from); m !== of(to); m = (m + 1) % 1440) found.add(m);
  return found;
};
function opensTheNight() {
  const own = covered(draft.quiet), safe = types[draft.type]?.safety;
  return safe && ![...covered(times(types[draft.type]).quiet)].every((m) => own.has(m));
}

const empty = () => ({ id: "", min: "", kwh: "", peak: "" });

function save(event) {
  event.preventDefault();
  if (opensTheNight() && !confirm(t("night_why"))) return;
  const isKept = (p) => p.kept && (p.kept.profile_w || (+p.min === minutes(p.kept) && +p.kwh * 1000 === energy(p.kept) && +p.peak === (p.kept.peak_w ?? 0)));
  const program = (p) => isKept(p) ? { ...p.kept, id: slug(p.id) }
    : { id: slug(p.id), duration_min: +p.min, energy_wh: +p.kwh * 1000, ...(p.peak ? { peak_w: +p.peak } : {}) };
  const programs = draft.typical ? undefined : draft.programs.map(program);
  const base = { type: draft.type || undefined, name: draft.name, attended: draft.attended, delay: draft.delay || undefined, delay_step_min: +draft.step };
  const definition = draft.watchOnly ? { ...base, watch_only: true, programs: (programs ?? []).filter((p) => p.id) } : {
    ...base,
    programs,
    default_program: draft.usual && listed().includes(draft.usual) ? slug(draft.usual.id) : undefined,
    any_programs: draft.any ? [...draft.any.filter((p) => listed().includes(p)).map((p) => slug(p.id)), ...draft.learned] : undefined,
    deadline_rules: draft.ownRules
      ? draft.rules.map((r) => ({ if_started_between: `${r.from}-${r.to}`, finish_by: `${r.days} ${r.by}`.trim(), ...(r.opens ? { not_before: r.opens } : {}) }))
      : undefined,
    quiet: draft.quiet.map((q) => `${q.from}-${q.to}`),
  };
  change(async () => {
    if (draft.id) await api("PUT", `devices/${draft.id}`, definition, { headers: { "If-Match": draft.version } });
    else {
      state.devices = await api("GET", "devices");
      // somebody else may add one at the same moment
      await api("PUT", `devices/${newId()}`, definition, { headers: { "If-None-Match": "*" } });
    }
    draft = null;
  }, t("saved"));
}

function newId() {
  const taken = state.devices.map((d) => d.id);
  const wish = slug(draft.name) || draft.type || "machine";
  // the plain type name reads best in addresses and automations
  return freeId(draft.type && !taken.includes(draft.type) ? draft.type : wish, taken);
}
