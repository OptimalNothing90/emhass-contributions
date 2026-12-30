// The cars: a card for each, and a form for those that evcc does not know.
import { addressOf, api, change, clock, costTable, draw, field, h, kwh, money, nameOf, number, perKwh, period, power, say, state, t, technical, view, when, loud } from "./page.js";

const LOST = 0.1; // of what a car draws, about a tenth does not reach its battery
let draft = null; // what the form holds; null: it is closed

export function carsView() {
  const { cars, evcc } = state.status;
  if (!cars.length && !draft && !evcc?.problem) return [];
  return [
    h("h1", {}, t("cars")),
    evcc?.problem && h("p", {}, h("strong.bad", {}, `⚠ ${t("evcc_refused")} `), technical("evcc-problem", evcc.problem)),
    cars.length > 0 && evcc?.only_watches && !evcc.problem && h("p.quiet", {}, t("evcc_only_watches")),
    draft && form(),
    cars.length > 0 && h("div.cards", {}, ...cars.map(card)),
    !draft && h("div.row", {}, h("button", { id: "add-car", onclick: () => openForm() }, t("add_car"))),
  ];
}

function card(car) {
  const { goal, plan, reading } = car;
  const id = (part) => `${car.id}-${part}`;
  const charge = reading?.charge_pct ?? null;
  const blocks = plan?.blocks ?? [];
  const known = !["away", "silent"].includes(car.state);
  const withdraw = () => confirm(t("really_remove", nameOf(car.id))) && change(() => api("DELETE", `demands/${car.id}?source=${car.source}`), t("removed"));
  const goalText = goal && (goal.charge_pct
    ? t("goal_pct", number(goal.charge_pct, 0), when(goal.ready_by), kwh(goal.energy_wh))
    : t("still", kwh(goal.energy_wh), when(goal.ready_by)) + (goal.reserve_wh ? ` ${t("reserve_now", kwh(goal.reserve_wh))}` : ""));
  return h("section.card", { "aria-labelledby": id("name") },
    h("div.head", {}, h("h2", { id: id("name") }, nameOf(car.id)), h("span.tag", {}, t(`car_${car.state}`))),
    known && charge !== null && h("p.big", {}, loud(t("charged", charge))),
    goalText && h(charge === null ? "p.big" : "p", {}, loud(goalText)),
    !goal && known && h("p", {}, t(blocks.length ? "charges_anyway" : "no_goal")),
    car.state === "silent" && h("p", {}, t("silent_since", when(reading.at))),
    car.state === "planning" && h("p", {}, t("planning")),
    goal && car.state === "no_plan" && h("p.bad", {}, t("car_without_plan")),
    reading?.charging
      ? h("p", {}, t("charges_with", power(reading.power_w), when(reading.at)))
      : plan?.now_w > 0 && h("p", {}, t("plan_charges", power(plan.now_w))),
    blocks.length > 0 && h("div", {}, h("p", {}, `${t("charges")}:`), h("ul.times", {}, ...blocks.map((b) => h("li", {}, period(b))))),
    blocks.length > 0 && h("p", {}, plan.costs.planned
      ? t("energy_cost", kwh(plan.energy_wh), money(plan.costs.planned.cost)) : kwh(plan.energy_wh)),
    goal && plan && enough(car),
    plan?.costs.planned && why(car, plan),
    car.source === "evcc" ? inEvcc() : car.editable
      ? h("div", {}, h("p.quiet", {}, t("not_seen")),
          h("div.row", {}, h("button", { id: id("change"), onclick: () => openForm(car) }, t("edit"))),
          h("div.row.apart", {}, h("button", { id: id("withdraw"), onclick: withdraw }, t("withdraw"))))
      : h("p.quiet", {}, car.source === "config" ? t("from_file") : t("comes_from", car.source)));
}

function enough({ goal, plan, reached_at }) {
  if (plan.missing_wh) return h("p.bad", {}, `⚠ ${t("short_by", kwh(plan.missing_wh), when(goal.ready_by))}`);
  if (goal.later_wh) return h("p", {}, t("later", kwh(goal.later_wh)));
  return reached_at && h("p", {}, `✓ ${t("reached", when(reached_at))}`);
}

const inEvcc = () => {
  const { page } = state.status.evcc ?? {};
  return h("p.quiet", {}, t("goal_in_evcc"), " ", page && h("a", { href: page, target: "_blank", rel: "noopener" }, t("open_evcc")));
};

// two rows of the same energy: when it is planned, and when it would begin now
const why = (car, { costs, energy_wh: wh }) =>
  h("details", { id: `${car.id}-why`, "data-about": car.id }, h("summary", { id: `${car.id}-why-open` }, t("why")),
    costTable("price_kwh", costs, [["planned", "as_planned"], ["at_once", "start_earliest"]].map(([name, text]) =>
      [name, text, costs[name] && perKwh((1000 * costs[name].cost) / wh)])),
    h("p", {}, t("mean_price", money(costs.mean_price, 3))));

// -- the form ----------------------------------------------------------------------------
export function openForm(car) {
  const { goal } = car ?? {};
  draft = {
    car, unit: "kwh", name: car && car.name !== car.id ? car.name : "", energy: goal ? goal.energy_wh / 1000 : "", capacity: "", from: "", to: 80,
    reserve: goal?.reserve_wh ? goal.reserve_wh / 1000 : "", by: goal ? clock(goal.ready_by) : "07:00", most: (goal?.max_w ?? 11000) / 1000, least: (goal?.min_w ?? 4100) / 1000,
  };
  if (view() !== "house") location.hash = addressOf("house");
  draw();
  document.getElementById("car-name")?.focus();
}

const energy = () =>
  draft.unit === "kwh" ? Number(draft.energy) : (draft.capacity * (draft.to - draft.from)) / 100 / (1 - LOST);

function form() {
  const total = h("p", { role: "status" });
  const tell = () => { total.textContent = energy() > 0 && draft.unit === "pct" ? t("from_socket", kwh(1000 * energy())) : ""; };
  const input = (key, label, more) => field(t(label), h("input", { id: `car-${key}`, value: String(draft[key]), required: true,
    oninput: ({ target }) => { draft[key] = target.value; tell(); }, ...more }));
  const amount = (key, label, max) => input(key, label, { type: "number", min: "0", step: "any", max });
  const unit = h("select", { id: "car-unit", onchange: ({ target }) => { draft.unit = target.value; draw(); } },
    ...["kwh", "pct"].map((u) => h("option", { value: u, selected: u === draft.unit }, t(`unit_${u}`))));
  const close = () => { draft = null; draw(); };
  tell();
  return h("form.card", { onsubmit: save },
    h("h2", {}, t(draft.car ? "change_car" : "add_car")),
    h("div.row", {}, input("name", "name", { maxlength: "60" }), field(t("needs_unit"), unit)),
    h("div.row", {}, ...(draft.unit === "kwh"
      ? [amount("energy", "needs_kwh")]
      : [amount("capacity", "capacity"), amount("from", "charge_now", "100"), amount("to", "charge_goal", "100")])), total,
    h("div.row", {}, input("by", "ready_by", { type: "time" }), amount("most", "most_kw"), amount("least", "least_kw")),
    h("div.row", {}, field(t("reserve"), h("input", { id: "car-reserve", type: "number", min: "0", step: "any", value: String(draft.reserve), oninput: ({ target }) => (draft.reserve = target.value) }))),
    h("p.quiet", {}, t("least_why")),
    h("div.row", {}, h("button.main", { id: "save-car", type: "submit" }, t("save")), h("button", { id: "close-car", type: "button", onclick: close }, t("cancel"))));
}

function save(event) {
  event.preventDefault();
  const mine = draft;
  const { car, name, by, most, least } = draft, goal = car?.goal;
  // the time as it was carries its date; another one means its next occurrence
  const ready_by = goal && by === clock(goal.ready_by) ? goal.ready_by : by;
  const body = { name, ready_by, not_before: goal?.not_before ?? null, energy_wh: 1000 * energy(), max_w: 1000 * most, min_w: 1000 * least, reserve_wh: 1000 * draft.reserve || null };
  const headers = { [car ? "If-Match" : "If-None-Match"]: "*" };
  const known = car && state.status.cars.find((c) => c.id === car.id);
  if (car && JSON.stringify(known?.goal) !== JSON.stringify(car.goal)) { // somebody else has changed or withdrawn it
    draft = null;
    draw();
    return say(t("car_changed"));
  }
  change(async () => {
    const taken = [...state.needs, ...state.devices].map((n) => n.id);
    await api("PUT", `cars/${car?.id ?? freeId((slug(name) || "car").replace(/^evcc-/, "car-"), taken)}`, body, { headers });
    if (draft === mine) draft = null;
  }, t("saved"));
}

export function freeId(wish, taken) {
  let id = wish;
  for (let n = 2; taken.includes(id); n++) id = `${wish}-${n}`;
  return id;
}

// ids are lower case letters, digits and hyphens
export const slug = (text) =>
  text.toLowerCase().replaceAll("ß", "ss").replaceAll("ä", "ae").replaceAll("ö", "oe").replaceAll("ü", "ue")
    .replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60);
