// The house itself, as EMHASS plans it: this moment, its own loads, and sun, battery and
// grid over the next hours.
import { clock, ending, h, nameOf, perKwh, period, power, state, steps, svg, t, when } from "./page.js";

// A house with machines only needs none of this.
export const isMore = () => {
  const { flows } = state.timeline;
  return Boolean(flows.sun || flows.battery || state.status.cars.length);
};

const HOUR = 3600000;
// up or down in a track: what is bought and what goes into the battery is up
const UP = { sun: 1, house: 1, battery: -1, grid: 1 };
export const loadName = (row) => (row.number ? t("fixed_load", row.number) : nameOf(row.id, row.name));

export function moment() {
  const { house } = state.status;
  if (!house || !isMore()) return null;
  const item = (name, value, more) => h("div", {}, h("dt", {}, t(name)), h("dd", {}, value, more && h("span.quiet", {}, ` ${more}`)));
  const running = state.devices.filter(({ need }) => need?.state === "running");
  const charge = house.charge.map((c) => t("charge_at", c.pct, clock(c.at))).join("; ");
  return h("section.card", { "aria-labelledby": "moment" }, h("h2", { id: "moment" }, t("moment")),
    h("dl.now", {},
      "sun_w" in house && item("flow_sun", power(house.sun_w)),
      "house_w" in house && item("flow_house", power(house.house_w)),
      "battery_w" in house && item("flow_battery", signed("battery", house.battery_w), charge),
      "grid_w" in house && item("flow_grid", signed("grid", house.grid_w)),
      house.price !== null && item("price", perKwh(house.price))),
    running.length > 0 && h("h3", {}, t("reported")),
    ...running.map(({ id, need }) => h("p", {}, t("runs", nameOf(id), when(need.start_at), ending(need, "end_unknown")))),
    house.next && h("p", {}, `${t("next")}: ${when(house.next.at)} ${loadName(house.next)}`));
}

export function fixedLoads() {
  const rows = state.timeline.rows.filter((row) => row.kind === "fixed");
  if (!rows.length) return [];
  return [h("h1", {}, t("fixed_loads")),
    h("section.card", {}, h("p.quiet", {}, t("fixed_why")),
      ...rows.map((row) => h("div", {}, h("h3", {}, loadName(row)), row.blocks.length
        ? h("ul.times", {}, ...row.blocks.map((b) => h("li", {}, `${period(b)}, ${power(b.mean_w)}`)))
        : h("p", {}, t("not_planned")))))];
}

// the mean of a course in each of the hours, null where there is no plan
function means(course, hours) {
  const parts = course.map((p) => [Date.parse(p.start), Date.parse(p.end), p.value]);
  return hours.map(([from, to]) => {
    let sum = 0, length = 0;
    for (const [start, end, value] of parts) {
      const part = Math.min(end, to) - Math.max(start, from);
      if (part > 0) [sum, length] = [sum + value * part, length + part];
    }
    return length ? sum / length : null;
  });
}

const flowsShown = () => Object.keys(UP).filter((name) => state.timeline.flows[name]);
// `hours`: [from, to) of each, the first and the last cut by the picture. The other keys
// are the means of the flows and the price in them.
export function byHour() {
  const { flows, price } = state.timeline;
  const [start, end] = [state.timeline.from, state.timeline.to].map((iso) => new Date(iso).getTime());
  const hours = [];
  for (let at = start; at < end; at = hours.at(-1)[1]) hours.push([at, Math.min((Math.floor(at / HOUR) + 1) * HOUR, end)]);
  const found = { hours, price: means(price, hours) };
  for (const name of flowsShown()) found[name] = means(flows[name], hours);
  return found;
}

// One track for each, to a scale of its own that its name tells: a car would flatten the
// others. `hour(ms)`: the house's clock.
export function flowTracks(hourly, place, hour) {
  if (!isMore()) return [];
  const { flows } = state.timeline;
  const tracks = flowsShown().flatMap((name) => {
    const values = flows[name].map((p) => UP[name] * p.value);
    const low = Math.min(0, ...values), high = Math.max(0, ...values);
    const y = (value) => 96 - (92 * (UP[name] * value - low)) / (high - low || 1);
    const zero = y(0);
    const path = steps(flows[name], place, y);
    const area = `M${place(flows[name][0].start)} ${zero}${path}L${place(flows[name].at(-1).end)} ${zero}Z`;
    const cells = hourly.hours.map(([a, b], i) => {
      const value = hourly[name][i];
      const cell = h("span.hour", { title: value === null ? null : `${hour(a)} - ${hour(b)}: ${signed(name, value)}` });
      cell.style.left = `${place(a)}%`;
      cell.style.width = `${place(b) - place(a)}%`;
      return cell;
    });
    return [
      h("div.name", {}, t(`flow_${name}`), h("div.quiet", {}, low < 0
        ? [high > 0 && `▲ ${t(`${name}_up`, power(high))}`, h("br"), `▼ ${t(`${name}_down`, power(-low))}`]
        : t("up_to", power(high)))),
      h("div.track.flow", {}, svg(area), ...cells),
    ];
  });
  const charge = (flows.charge ?? []).flatMap((points, k, all) => {
    const values = points.map((p) => p.pct);
    const line = points.map((p, i) => `${i ? "L" : "M"}${place(p.at)} ${96 - 0.92 * p.pct}`).join("");
    return [
      h("div.name", {}, t("battery_charge"), all.length > 1 && ` ${k + 1}`,
        h("div.quiet", {}, t("percents", Math.min(...values), Math.max(...values)))),
      h("div.track.price", {}, svg(line)),
    ];
  });
  return [...tracks, ...charge];
}

const signed = (name, value) =>
  ["battery", "grid"].includes(name) && Math.round(value) ? t(`${name}_${value > 0 ? "gives" : "takes"}`, power(Math.abs(value))) : power(value);

// [heads, rows] of the same by the hour, null when there is nothing
export function flowTable(hourly, hour) {
  const names = flowsShown();
  if (!isMore() || !names.length) return null;
  const charge = state.timeline.flows.charge ?? [];
  const pct = (points, until) => points.findLast((p) => Date.parse(p.at) <= until)?.pct;
  const cell = (value, show) => h("td", {}, value === null || value === undefined ? "" : show(value));
  return [
    ["when", ...names.map((name) => `flow_${name}`), ...charge.map((_, k) => t("battery_charge") + (charge.length > 1 ? ` ${k + 1}` : "")), "price"],
    hourly.hours.map(([a, b], i) => h("tr", {}, h("td", {}, `${hour(a)} - ${hour(b)}`),
      ...names.map((name) => cell(hourly[name][i], (watts) => signed(name, watts))),
      ...charge.map((points) => cell(pct(points, b), (value) => `${value} %`)),
      cell(hourly.price[i], perKwh))),
  ];
}
