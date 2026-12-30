// The page of flexd. It only calls the public API, so whatever it shows or does, every
// other client can do too. Text reaches the document as text nodes, never as HTML.
import { carsView } from "./cars.js";
import { byHour, fixedLoads, flowTable, flowTracks, isMore, loadName, moment } from "./house.js";
import { forgetLink, links } from "./links.js";
import { addMachine, isEditing, machines } from "./machines.js";
import { wall } from "./wall.js";

// Every word of the page, in both languages. flexd reads the same file for its messages.
const TEXT = await texts();
async function texts() {
  for (;;) {
    try {
      const answer = await fetch(new URL("text.json", import.meta.url));
      if (answer.ok) return await answer.json();
    } catch { /* the same as a bad answer */ }
    document.getElementById("message").textContent = "flexd does not answer. / flexd antwortet nicht.";
    await new Promise((again) => setTimeout(again, 5000));
  }
}
document.getElementById("message").textContent = "";

// -- words and times ---------------------------------------------------------------------
export const stored = (key) => localStorage.getItem(key) ?? sessionStorage.getItem(key);
let language = stored("flexd-language") ?? (navigator.language.startsWith("de") ? "de" : "en");

export const t = (key, ...values) =>
  (TEXT[language][key] ?? key).replace(/\{(\d)\}/g, (_, i) => values[i]);
export const number = (value, digits = 1) =>
  new Intl.NumberFormat(language, { maximumFractionDigits: digits }).format(value);
// in the currency of the prices, and without a sign when nobody has told flexd which one it is
export const money = (value, digits = 2) => {
  const { currency } = state.status ?? {};
  return new Intl.NumberFormat(language, { ...(currency && { style: "currency", currency }), minimumFractionDigits: 2, maximumFractionDigits: digits }).format(value);
};
export const perKwh = (value) => t("per_kwh", money(value, 3));
const difference = (value) => (Math.abs(value) < 0.005 ? t("as_much") : t(value > 0 ? "more" : "less", money(Math.abs(value))));
export const kwh = (wh) => t("kwh", number(wh / 1000, 2));
export const power = (w) => (Math.abs(w) < 1000 ? t("watts", number(w, 0)) : t("kw", number(w / 1000)));

// a program as a person would say it: the typical ones in their language, and those only a
// meter has seen by what they are
export function called(program) {
  const [, min, wh, , nth] = /^(\d+)min-(\d+)wh(--(\d+))?$/.exec(program) ?? [];
  if (min) return t("nameless", span(+min), kwh(+wh)) + (nth ? ` (${nth})` : "");
  return TEXT[language][`program_${program}`] ?? program;
}

let ahead = 0; // flexd's clock minus this device's
const realNow = () => Date.now() + ahead;
// Without a connection the page is a picture of the last moment: an old suggestion never
// turns into "now".
const now = () => (gone ? new Date(state.now).getTime() : realNow());

export function span(minutes) {
  minutes = Math.round(minutes);
  if (minutes < 60) return t("minutes", minutes);
  if (minutes < 48 * 60)
    return t(minutes % 60 ? "hours" : "full_hours", Math.floor(minutes / 60), minutes % 60);
  return t("days", Math.round(minutes / 1440));
}

// Times arrive with the offset of the house, so their digits are its clock, wherever this
// device believes to be.
export const clock = (iso) => iso.slice(11, 16);
const day = (iso, plus = 0) => {
  const date = new Date(`${iso.slice(0, 10)}T12:00Z`);
  date.setUTCDate(date.getUTCDate() + plus);
  return date;
};
export function when(iso) {
  const today = state.now;
  if (+day(iso) === +day(today)) return t("at", clock(iso));
  if (+day(iso) === +day(today, 1)) return t("tomorrow", clock(iso));
  return t("on_day", clock(iso), dayName(day(iso)));
}
const dayName = (date) => new Intl.DateTimeFormat(language, { weekday: "short", day: "numeric", month: "numeric", timeZone: "UTC" }).format(date);
// the last day of something that goes on until midnight
const through = (iso) => (clock(iso) !== "00:00" ? when(iso) : dayName(day(iso, -1)));
export const period = ({ start, end }) =>
  `${when(start)} - ${+day(start) === +day(end) ? t("at", clock(end)) : when(end)}`;
const minutesTo = (iso) => (new Date(iso) - now()) / 60000;
const distance = (iso) => {
  const left = minutesTo(iso);
  if (Math.abs(left) < 1) return t("now");
  return left > 0 ? t("in", span(left)) : t("ago", span(-left));
};
const isDue = (iso) => minutesTo(iso) < 1;
// flexd only guesses what has become of it, somebody can look
const isGuess = (need) => ["probably-done", "unconfirmed"].includes(need?.state);
const isLive = (need) => ["open", "set", "running"].includes(need?.state);

// -- building the document ---------------------------------------------------------------
// h("button.main", {onclick}, "text"): strings become text nodes
export function h(what, attributes = {}, ...children) {
  const [tag, ...classes] = what.split(".");
  const node = document.createElement(tag);
  if (classes.length) node.className = classes.join(" ");
  for (const [name, value] of Object.entries(attributes ?? {})) {
    if (value === undefined || value === null || value === false) continue;
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (name in node && typeof value !== "string") node[name] = value;
    else node.setAttribute(name, value);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}
export const field = (label, input) => h("label", {}, label, input);
export const table = (heads, rows) =>
  h("div.scroll", {}, h("table", {}, h("thead", {}, h("tr", {}, ...heads.map((key) => h("th", {}, t(key))))), h("tbody", {}, ...rows.filter(Boolean))));

// the times and percents of a sentence, large; "Uhr" stays on the line of its time
export const loud = (text) =>
  text.replace(/(\d\d:\d\d) /g, "$1\u00a0").split(/(\d\d:\d\d|\d+ %)/).map((part, i) => (i % 2 ? h("b", {}, part) : part));

// -- the API -----------------------------------------------------------------------------
class LoggedOut extends Error {}
class Refusal extends Error {
  constructor(status, detail) {
    super(detail);
    this.status = status;
  }
}
// flexd's own words are English and technical: for whoever looks after it, and folded where
// the page speaks another language
export const technical = (id, said) => h("details", { id, "data-about": said }, h("summary", { id: `${id}-open` }, t("details")), h("span", { lang: "en" }, said));
const plain = (id, text, said) =>
  !isHouse() ? h("p", {}, text) : language === "en" ? h("p", {}, said) : h("div", {}, h("p", {}, text), technical(id, said));
const refusal = (error) => {
  if (!(error instanceof Refusal)) return [error.message];
  if (isHouse() && language === "en") return [t("refused", error.message)];
  const key = `refused_${error.status}`;
  return [t(key in TEXT.en ? key : "refused_422"), isHouse() && technical("refusal", error.message)].filter(Boolean);
};
const PLANNING = 660000; // EMHASS may take five minutes, and another plan may be under way

export async function api(method, path, body, { token = key ?? stored("flexd-token"), headers = {}, patience = 20000, press, file = false } = {}) {
  if (press) headers["Flexd-Press"] = press;
  if (token) headers.Authorization = `Bearer ${token}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  // a network that is gone can also just say nothing
  const signal = AbortSignal.timeout(patience);
  // "omit" keeps the browser from asking for the token with a dialog of its own
  const answer = await fetch(`api/v1/${path}`, {
    method, headers, signal, credentials: "omit", cache: "no-store",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (answer.status === 401) throw new LoggedOut();
  const said = answer.status === 204 ? null : file && answer.ok ? await answer.blob() : await answer.json();
  if (!answer.ok) {
    const why = Array.isArray(said.detail)
      ? said.detail.map((d) => `${d.loc.slice(1).join(".")}: ${d.msg}`).join("; ")
      : said.detail;
    throw new Refusal(answer.status, why);
  }
  return said;
}

// a file of flexd, to keep: a plain link would come without the token
export async function download(path, name) {
  const url = URL.createObjectURL(await api("GET", path, undefined, { file: true }));
  h("a", { href: url, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

// `seconds` 0: until something else is said
export function say(what, seconds = 8) {
  document.getElementById("message").replaceChildren(...[what].flat().filter(Boolean));
  clearTimeout(say.timer);
  if (what && seconds) say.timer = setTimeout(() => (gone ? sayGone() : say("")), 1000 * seconds);
}
let gone = false; // flexd did not answer the last time
export const isAway = () => gone;
const sayGone = () => {
  const last = state.now;
  const age = last && t("ago", span((realNow() - new Date(last)) / 60000));
  say(t("offline", last ? `${when(last)} (${age})` : "-"), 0);
};

// -- what is shown -----------------------------------------------------------------------
// `now`: flexd's clock at the last answer, as text
export const state = { now: null, access: null, status: {}, needs: [], devices: [], timeline: null, settings: null, links: [], wall: null };
let shown = ""; // the data the view was drawn from
let asking = null; // the change that waits for the token

const VIEWS = { today, house, machines, health, wall };
// What each kind of access shows, and asks for; the first answer has the time. The server
// decides what it gets (flexd.access).
const ACCESS = {
  wall: { shows: ["wall"], asks: ["wall"] },
  family: { shows: ["today"], asks: ["access", "devices", "exceptions"] },
  house: { shows: Object.keys(VIEWS), asks: ["status", "devices", "needs", "timeline", "exceptions", "links"] },
};
const mine = () => ACCESS[state.access?.view ?? "house"];
// The key of a link stands behind the "#", which no server and no log gets to see. It stays in
// the address: a page on a phone's home screen has nothing else.
const inAddress = () => new URLSearchParams(location.hash.slice(1));
const key = inAddress().get("key");
export const addressOf = (name) => (key ? `#key=${key}&view=${name}` : `#${name}`);
export const isHouse = () => state.access?.view === "house";
export const view = () => {
  const { shows } = mine();
  const wanted = key ? inAddress().get("view") : location.hash.slice(1);
  return shows.includes(wanted) ? wanted : shows[0];
};

export async function load({ redraw = false } = {}) {
  try {
    return await refresh(redraw);
  } finally {
    watch(60);
  }
}

// The next look: soon while a time is being planned, and then only at the needs, as EMHASS
// is busy. After `looks` of them the usual pace is good enough.
function watch(looks) {
  const planning = () => needs().some((n) => n.phase === "planning" || (n.type === "ev" && n.pending && !state.status.problem));
  const soon = looks > 0 && planning();
  clearTimeout(watch.next);
  watch.next = setTimeout(async () => {
    if (document.hidden) return;
    if (!soon) return load();
    try {
      const asked = newest, what = isHouse() ? "needs" : "devices", found = await api("GET", what);
      if (asked !== newest) return; // a full look came in between and set its own timer
      state[what] = found;
    } catch {
      return load(); // says what is wrong
    }
    if (planning()) watch(looks - 1);
    else load();
  }, soon ? 2000 : 15000);
}

// the family sees those of the machines alone
const needs = () => (isHouse() ? state.needs : state.devices.flatMap((d) => [d.need, ...d.queue].filter(Boolean)));

let newest = 0; // an answer that was overtaken by a later question is out of date
// Answers whether flexd did.
async function refresh(redraw) {
  if (asking) return false; // the form for the token is open
  const asked = ++newest;
  try {
    state.access ??= await api("GET", "access");
    const names = [...(ACCESS[view()] ?? mine()).asks];
    if (view() !== "wall" && isHouse() && !state.settings) names.push("settings"); // they only change with a restart
    const all = await Promise.all(names.map((name) => api("GET", name)));
    if (asked !== newest) return true;
    names.forEach((name, i) => (state[name] = all[i]));
    state.now = all[0].now;
    ahead = new Date(state.now) - Date.now();
    if (gone) say("");
    redraw ||= gone; // whatever could not be used can be used again
    gone = false;
  } catch (error) {
    if (asked !== newest) return true;
    if (error instanceof LoggedOut) {
      if (key) isOver();
      else {
        leave(); // logged out in another tab, or the token is another one
        ask(() => load({ redraw: true }));
      }
      return false;
    }
    gone = true;
    state.settings = null; // it may come back with others
    if (!state.now) state.access = null;
    sayGone();
    if (state.now) draw();
    return false;
  }
  if (redraw || !(asking || isBusy() || (isEditing() && view() === "machines"))) draw(redraw);
  return true;
}

const main = document.getElementById("main");

// What somebody has typed on Today and not sent yet: it outlives drawing, until its machine
// has another need or state.
const typed = {};
let touched = 0;
// an open list or clock would close when the page is drawn
const isBusy = () => main.contains(document.activeElement) && document.activeElement.matches("input, select") && Date.now() - touched < 60000;
main.addEventListener("focusin", () => (touched = Date.now()));
let pressed; // the card of what was clicked last
main.addEventListener("click", ({ target }) => (pressed = target.closest("section")?.getAttribute("aria-labelledby")), true);
main.addEventListener("input", ({ target }) => {
  touched = Date.now();
  if (target.dataset.of) typed[target.id] = { value: target.value, of: target.dataset.of };
});
// Whoever comes next may see less: nothing of the house stays on the screen, and nothing that
// was asked for before comes back to it.
let visit = 0;
export const sameVisit = () => { const now = visit; return () => now === visit; };
function leave() {
  visit++;
  Object.assign(state, { now: null, access: null, status: {}, needs: [], devices: [], timeline: null, settings: null, links: [], wall: null });
  shown = "";
  forgetLink();
  say("");
  document.getElementById("nav").replaceChildren();
  main.replaceChildren();
}
function isOver() {
  leave();
  main.replaceChildren(h("p.card", {}, t("link_over")));
}

function typeAgain() {
  for (const [id, { value, of }] of Object.entries(typed)) {
    const field = document.getElementById(id);
    if (field?.dataset.of === of) field.value = value;
    else if (view() === "today" && of !== "links") delete typed[id];
  }
}

// another view can need what was not asked for yet
const isThere = () => (view() === "wall" ? state.wall : !isHouse() || state.timeline);

export function draw(always = true) {
  if (!state.now || !state.access || !isThere()) return;
  // the minute is part of it: "in 3 h 10 min" has to move on
  const data = JSON.stringify([language, gone, view(), state.now.slice(0, 16), { ...state, timeline: 0 }], (name, value) => (name === "now" ? 0 : value));
  if (!always && data === shown) return;
  shown = data;
  const card = document.activeElement?.closest("section")?.getAttribute("aria-labelledby");
  const focus = document.activeElement?.id;
  const open = [...main.querySelectorAll("details[open]")].map((d) => [d.id, d.dataset.about]);
  document.documentElement.lang = language;
  document.title = `${t(view())} · flexd`;
  document.body.classList.toggle("wall", view() === "wall");
  const tabs = mine().shows.filter((name) => name !== "wall");
  document.getElementById("nav").replaceChildren(
    ...(tabs.length > 1 ? tabs : []).map((name) =>
      h("a", { id: `to-${name}`, href: addressOf(name), "aria-current": name === view() ? "page" : null }, t(name))),
  );
  document.getElementById("corner").replaceChildren(
    ...(stored("flexd-token") && !key ? [h("button", { id: "log-out", onclick: logOut }, t("log_out"))] : []),
    h("button", { id: "language", lang: language === "de" ? "en" : "de", onclick: switchLanguage }, t("other_language")),
  );
  main.replaceChildren(...VIEWS[view()]().filter(Boolean));
  main.classList.toggle("old", gone);
  // nobody would hear of it
  if (gone) for (const control of main.querySelectorAll("button, input, select")) control.disabled = true;
  typeAgain();
  for (const [id, about] of open) {
    const section = document.getElementById(id);
    // one about another time comes back closed: what it says is not about this one
    if (section?.dataset.about === about) section?.setAttribute("open", "");
  }
  if (focus) document.getElementById(focus)?.focus();
  // the button that held it may be gone, or folded away: the keyboard stays at its card
  if (card && document.activeElement === document.body) document.getElementById(card)?.focus({ preventScroll: true });
}

function switchLanguage() {
  language = language === "de" ? "en" : "de";
  localStorage.setItem("flexd-language", language);
  draw();
}

// Run a change; ask for the token when flexd wants it, then run it again. `undo`: `work` gets
// a name for it, and for a minute it can be taken back.
export async function change(work, done, { undo = false } = {}) {
  const press = undo && `page-${[...crypto.getRandomValues(new Uint8Array(12))].map((n) => n.toString(16).padStart(2, "0")).join("")}`;
  const isMine = sameVisit(), from = pressed;
  try {
    await work(press);
    if (!isMine()) return;
    if (press && view() !== "wall") say([done ?? t("noted"), " ", h("button", { id: "undo", onclick: () => change(() => api("POST", `undo/${press}`), t("undone")) }, t("undo"))], 60);
    else say(done ?? "");
    await load({ redraw: true });
    // its card may have moved up or down: it stays in sight
    if (from) main.querySelector(`[aria-labelledby="${from}"]`)?.scrollIntoView({ block: "nearest" });
  } catch (error) {
    if (error instanceof LoggedOut) key ? isOver() : ask(() => change(work, done, { undo }));
    else if (error instanceof TypeError || error.name === "TimeoutError") await load();
    else say(refusal(error), 20);
  }
}
// a press that can be taken back
export const press = (method, path, body, done) => change((name) => api(method, path, body, { press: name }), done, { undo: true });

// -- the token ---------------------------------------------------------------------------
function ask(then) {
  asking = then;
  const token = h("input", { id: "token", type: "password", autocomplete: "current-password", required: true });
  const keep = h("input", { id: "keep", type: "checkbox" });
  const wrong = h("p.bad", { role: "alert" });
  const enter = async (event) => {
    event.preventDefault();
    const given = token.value.trim();
    try {
      await api("POST", "check-token", undefined, { token: given });
    } catch (error) {
      wrong.replaceChildren(...(error instanceof LoggedOut ? [t("token_wrong")] : refusal(error)));
      return token.focus();
    }
    if (asking !== then) return; // cancelled meanwhile
    forget();
    (keep.checked ? localStorage : sessionStorage).setItem("flexd-token", given);
    asking = null;
    leave(); // this one may see something else
    if (await load({ redraw: true })) then();
  };
  main.replaceChildren(
    h("form.card", { onsubmit: enter }, h("h1", {}, t("log_in")), h("p", {}, t("token_why")),
      field(t("token"), token), h("label.check", {}, keep, t("keep_token")), wrong,
      h("div.row", {}, h("button.main", { type: "submit" }, t("log_in")),
        state.now && h("button", { type: "button", onclick: () => { asking = null; draw(); } }, t("cancel")))),
  );
  token.focus();
}

function forget() {
  for (const place of [localStorage, sessionStorage]) place.removeItem("flexd-token");
}

function logOut() {
  forget();
  leave();
  load({ redraw: true });
}

// -- today -------------------------------------------------------------------------------
function today() {
  // what somebody has to do comes first, then what is under way
  const rank = ([device, node]) => (node.classList.contains("due") ? 0 : isLive(device.need) || device.queue.length ? 1 : 2);
  const cards = state.devices.map((device) => [device, card(device)]).sort((a, b) => rank(a) - rank(b));
  return [
    isHouse() && problem(),
    state.devices.length
      ? h("div.cards", {}, ...cards.map(([, node]) => node))
      : h("section.card", {}, h("h2", {}, t("no_machines")),
        isHouse() && h("p", {}, t("first_load")),
        isHouse() && h("button.main", { onclick: addMachine }, t("add_first"))),
    state.devices.length > 0 && differentToday(),
    state.devices.length > 0 && h("p.quiet", {}, t("switches_nothing")),
  ];
}

// -- the house: its energy, its cars, what everything costs --------------------------------
function house() {
  const energy = state.needs.filter((n) => n.requirement.kind === "energy" && n.type !== "ev");
  return [
    problem(),
    moment(),
    ...carsView(),
    ...fixedLoads(),
    energy.length && h("h1", {}, t("energy")),
    energy.length && h("div.cards", {}, ...energy.map((n) =>
      h("section.card", {}, h("div.head", {}, h("h2", {}, n.name ?? n.id), h("span.tag", {}, t(n.pending ? "car_planning" : n.on ? "on_now" : "off_now"))),
        h("p", {}, t("still", kwh(n.requirement.remaining_wh), when(n.ready_by)))))),
    h("h1", {}, t("next_day")),
    timeline(),
  ];
}

// exceptions, each with its end
function differentToday() {
  const active = state.exceptions ?? {};
  const line = (kind, type) => {
    const until = h("input", { id: `until-${kind}`, type, required: true, "data-of": "today" });
    const send = () => {
      if (!until.value) return until.focus();
      delete typed[until.id];
      press("PUT", `exceptions/${kind}`, { until: until.value }, t("saved"));
    };
    if (type === "date") until.min = state.now.slice(0, 10);
    return active[kind]
      ? h("p", {}, t(`is_${kind}`, (type === "date" ? through : when)(active[kind].until)), " ", h("button", { id: `end-${kind}`, onclick: () => press("DELETE", `exceptions/${kind}`) }, t("end_it")))
      : h("div.row", {}, field(t(`until_${kind}`), until), h("button", { id: `set-${kind}`, onclick: send }, t("set_it")));
  };
  return h("details", { id: "different", "data-about": "different", open: Object.keys(active).length > 0 }, h("summary", { id: "different-open" }, t("different_today")),
    line("quiet", "time"), line("away", "date"), line("holidays", "date"));
}

// what somebody says about a need
const post = (id, what, body = {}) => () => press("POST", `needs/${id}/${what}`, body);

// a machine whose load is still in it
const inIt = (type) => t(`load_${type}` in TEXT.en ? `load_${type}` : "washing");
export const isDone = ({ is_known, load, since }, type) =>
  t(is_known ? "done_since" : "should_be_done_since", load ?? inIt(type), when(since));

// When a run ends, the same on every view: "about" where nobody has measured it, and the last
// moment where its meter still sees several programs.
export const ending = ({ ready_at: at, latest_end: last, requirement, is_typical = requirement?.origin === "typical" }, unknown = "no_end_yet") =>
  !at ? t(unknown) : t(is_typical || last ? "ready_about" : "ready_at", when(at)) + (last ? `, ${t("at_the_latest", when(last))}` : "");

// what the meter saw, and the one program that it can have been
function question({ id, asks }) {
  if (!asks) return null;
  const answer = (program) => () => press("PUT", `devices/${id}/learned/${asks.learned}`, { program }, t("saved"));
  return h("div", {}, h("p", {}, t("asks", called(asks.learned), called(asks.program))),
    h("div.row", {}, h("button", { id: `${id}-yes`, onclick: answer(asks.program) }, t("yes")), h("button", { id: `${id}-no`, onclick: answer(asks.learned) }, t("no"))));
}

// reported by something in the house, and described by nobody
const onTrial = ({ id, version, on_trial: is, definition: { on_trial: _, ...definition } }) => is && isHouse() && h("div", {}, h("p", {}, t("on_trial")),
  h("div.row", {}, h("button", { id: `${id}-keep`, onclick: () => change(() => api("PUT", `devices/${id}`, definition, { headers: { "If-Match": version } }), t("saved")) }, t("keep_it"))));

function card(device) {
  const need = device.need;
  const live = isLive(need);
  const id = (part) => `${device.id}-${part}`;
  // the run on this card, and not the one somebody else has announced since
  const report = (what, body) => post(live || isGuess(need) ? need.id : device.id, what, body);
  const of = `${need?.id} ${need?.state}`;
  const button = (part, kind, onclick, said = t(part)) => h(`button${kind}`, { id: id(part), onclick }, said);
  // what is shown here may have changed meanwhile
  const shown = need?.programs.length && need.state === "open" ? { program: need.program } : {};
  const itRuns = (kind = "") => button("it_runs", kind, report("running", { source: "page", ...shown }));
  const announce = (wishes) => press("POST", `devices/${device.id}/announce`, { source: "page", ...wishes });
  // nothing that ends a run stands beside something that is pressed every day
  const apart = (part) => h("div.row.apart", {}, button(part, "", report("cancel")));
  // what is not needed every day waits behind this; for a machine that waits, gathered here
  const other = (open, ...content) => h("details", { id: id("other"), "data-about": of, open },
    h("summary", { id: id("other-open") }, t("otherwise")), ...content);
  const behind = [];
  const named = (p) => (device.programs.includes(p) ? called(p) : t("any_program"));
  const lines = [];
  // The sentence that says what somebody has to do here now: it and the name stand on
  // yellow, and the card comes first. An old picture never says so.
  let isMyTurn = false;
  const turn = (sentence, isNow = true) => {
    if (isNow && !gone) {
      isMyTurn = true;
      sentence.classList.add("turn");
    }
    return sentence;
  };
  // what is loaded, or will be; `another`: into a machine that somebody else needs first
  const form = (another) => {
    const part = (name) => id(another ? `next-${name}` : name);
    const program = h("select", { id: part("program"), "data-of": of }, ...device.choices.map((p) =>
      h("option", { value: p, selected: p === device.next_program }, named(p))));
    const by = h("input", { id: part("ready_by"), type: "time", "data-of": of });
    const what = h("input", { id: part("load"), maxlength: 60, "data-of": of });
    // the dryer waits for the washing
    const dryers = device.definition.type === "washing-machine" ? state.devices.filter((d) => d.definition.type === "dryer" && !d.watch_only) : [];
    const then = h("select", { id: part("then"), "data-of": of }, h("option", { value: "" }, t("no_dryer")), ...dryers.map((d) => h("option", { value: d.id }, nameOf(d.id))));
    const loads = state.devices.filter((d) => d.id !== device.id).flatMap((d) =>
      [(isLive(d.need) || d.need?.state === "queued") && d.need, ...d.queue].filter(Boolean).map((n) => [n.id, n.load ? `${nameOf(d.id)}: ${n.load}` : nameOf(d.id)]));
    const after = h("select", { id: part("after"), "data-of": of }, h("option", { value: "" }, t("nothing")),
      ...loads.map(([value, name]) => h("option", { value }, name)));
    const loaded = (more) => {
      // folded away, nothing chosen there counts: a press sends what the line says
      const fold = program.closest("details"), chosen = (input) => (fold.open && input.value) || null;
      if (!device.usual_ready_by && !chosen(by)) {
        fold.open = true;
        return by.focus();
      }
      const wanted = fold.open && typed[after.id]?.value;
      if (wanted && after.value !== wanted) { // that load is done or has been cancelled meanwhile
        delete typed[after.id];
        after.value = "";
        return say(t("after_gone"));
      }
      for (const input of [program, by, what, after, then]) delete typed[input.id];
      // the usual one, as nobody has changed it: flexd may take a shorter one when it is late
      announce({ program: chosen(program) === device.next_program ? null : chosen(program), ready_by: chosen(by), after: chosen(after), then: chosen(then), ...more,
        ...(another ? { another, load: what.value.trim() || null } : {}) });
    };
    return [program, loaded, h("div.row", {}, field(t("program"), program), another && field(t("load_name"), what),
      field(device.usual_ready_by ? t("ready_by_rule", when(device.usual_ready_by)) : t("ready_by_needed"), by), dryers.length > 0 && field(t("then"), then), (device.definition.type ?? "dryer") === "dryer" && (loads.length > 0 || typed[after.id]) && field(t("after"), after))];
  };

  const full = device.to_empty;
  // what flexd does not know about the last run, and what somebody can say about it
  const isInside = full && !full.is_known;
  const about = isInside ? full : isGuess(need) && { need: need.id, load: need.load, since: need.ended_at, is_started: need.state !== "unconfirmed", planned_for: need.chosen_start };
  const doubt = about && (about.is_started
    ? [t("is_it_finished", when(about.since), about.load ?? inIt(device.definition.type)), button("still_running", "", post(about.need, "running", { source: "page", which: "this" }))]
    : [t("was_it_started", when(about.planned_for)), button("never_ran", "", post(about.need, "cancel"))]);
  if (full) {
    const into = state.devices.find((d) => [d.need, ...d.queue].some((n) => n?.id === full.then));
    const moved = (part, kind, onclick) => button(part, kind, onclick, t(part, into && nameOf(into.id)));
    const main = isInside ? "" : ".main"; // no answer stands out while flexd asks
    // the next one is in the machine, and this one goes on
    const next = [need, ...device.queue].find((n) => ["open", "queued"].includes(n?.state));
    lines.push(turn(h("p.big", {}, loud(isInside ? doubt[0] : `${isDone(full, device.definition.type)} ${t("take_out")}`))),
      h("div.row", {},
        full.then && next && moved("moved_and_next", main, post(next.id, "loaded", { source: "page", moved_over: true })),
        full.then && moved("moved_over", next ? "" : main, post(full.then, "running", { source: "page" })),
        button("taken_out", full.then ? "" : main, post(full.need, "taken-out")),
        ...(isInside ? [button("finished_inside", "", post(full.need, "done")), doubt[1]] : []), button("remind", "", post(full.need, "remind"), t("remind", full.remind_min))),
      full.reminds_at && h("p.quiet", {}, t("reminds_at", when(full.reminds_at))));
  }

  if (live) {
    // a condition for the time below it
    if (need.waits_for) lines.push(h("p", {}, `⏳ ${t("waits_for", nameOf(need.waits_for))}`));
    // start, timer and end belong together: those of the step its own timer can hit
    const { start_at: best, ready_at: bestEnd } = need.state === "open" && need.to_set && need.to_set.minutes !== null ? need.to_set : need;
    const chosen = h("input", { id: id("my_time"), type: "time", required: true, value: best ? clock(best) : "", "data-of": of });
    // the suggestion carries its date, a time that was typed means its next occurrence
    const take = () => {
      if (!chosen.value) return chosen.focus();
      const same = best && chosen.value === clock(best);
      const suggested = same && minutesTo(best) > 0 ? best : "now";
      // the program as it is shown here, whatever flexd has found since
      report("set", { start: same ? suggested : chosen.value, ...shown })();
    };
    const takeIt = h("div.row", {}, field(t("my_time"), chosen), button("take_time", best && need.state === "open" && !need.just_turned ? ".main" : "", take, t(device.definition.delay === "none" ? "note_time" : "take_time")));
    if (need.state === "open") {
      const at = best;
      const latest = (need.programs[0] ?? need).latest_start; // of the program shown
      const soon = !gone && (need.phase === "now" || (at && isDue(at)));
      const next = state.devices.find((d) => d.need?.after === need.id && isLive(d.need));
      // its own timer can be set now
      const isToSet = at && need.to_set && (need.to_set.how === "clock" || need.to_set.minutes !== null);
      lines.push(
        // a load whose turn has come is to be put in, with a time or without one
        turn(h("p.big", {}, at ? loud(need.programs.length ? t("best_program", called(need.program), soon ? t("now") : when(at))
          : soon ? t("best_now") : `${t("best_start")} ${when(at)}`) : t(need.phase === "planning" ? "looking" : "no_time")),
          need.just_turned || (!need.waits_for && Boolean(soon || isToSet))),
        ...need.programs.slice(at ? 1 : 0).filter((p) => p.latest_start).map((p) => h("p.quiet", {}, alternative(p))),
        at && !gone && (need.to_set ? h("p", {}, atMachine(need.to_set)) : !soon && h("p", {}, t("delay", span(minutesTo(at))))),
        at && gone && h("p", {}, t("old_suggestion", when(state.now))),
        // later than the house usually wants it: at once, and it says so
        need.misses_ready_by && at && h("p.bad", {}, loud(t("late", when(bestEnd), when(need.ready_by)))),
        at && !need.misses_ready_by && h("p", {}, loud(ending({ ...need, ready_at: bestEnd })), isHouse() && need.waiting_saves ? `. ${t("waiting_saves", money(need.waiting_saves))}` : ""),
        !at && reason(need),
        latest && h("p.quiet", {}, `${need.programs.length ? t("latest_of", called(need.program), when(latest)) : t("latest_start", when(latest))} (${distance(latest)})`,
          need.ready_by && `, ${t("to_be_ready", when(need.ready_by))}`, next && need.latest_for_next && `, ${t("latest_chain", nameOf(next.id))}`),
        need.just_turned && h("div.row", {}, button("is_in", ".main", report("loaded", { source: "page" }))),
        takeIt,
      );
      behind.push(h("div.row", {}, itRuns(), !need.urgent && at && !soon && button("urgent", "", report("first"))));
    } else if (need.state === "set") {
      const isNow = isDue(need.start_at) || need.execution_unknown; // then "it runs" is what is to say
      lines.push(
        // a timer starts the machine by itself; by hand somebody has to, as the wall says
        turn(h("p.big", {}, loud(t("starts", when(need.start_at)))), device.definition.delay === "none" && isDue(need.start_at) && !need.waits_for),
        // whoever has set the time has set the machine
        h("p", {}, need.execution_unknown ? t("probably") : need.take && need.to_set && !gone ? atMachine(need.to_set) : distance(need.start_at)),
        need.better_now && h("p", {}, h("strong", {}, t("better_now"))),
        ready(need), isNow && h("div.row", {}, itRuns(".main")),
      );
      behind.push(h("div.row", {}, !isNow && itRuns(), need.take && !need.urgent && minutesTo(need.start_at) > 1 && button("urgent", "", report("first"))),
        !need.execution_unknown && h("details", { id: id("another_time"), "data-about": of }, h("summary", { id: id("another_time-open") }, t("another_time")), takeIt));
    } else {
      lines.push(...running(need, device.asks));
      if (!device.watch_only) lines.push(ready(need), h("div.row", {}, button("finished", ".main", report("done"))));
    }
    if (!device.watch_only) lines.push(
      h("p.quiet", {}, `${t("program")}: ${called(need.requirement.program)}, ${span(need.requirement.duration_min)}`,
        need.requirement.origin === "typical" && !need.seen && `. ${t("is_typical")}`),
    );
  } else if (device.watch_only) {
    lines.push(h("p", {}, need?.ended_at ? need.state === "done" ? t("was_ready", when(need.ended_at)) : ending({ ready_at: need.ended_at, is_typical: true }) : t("watching")));
  } else {
    if (doubt && !isInside) lines.push(turn(h("p.big", {}, loud(doubt[0]))), h("div.row", {}, button("yes_finished", "", report("done")), doubt[1]));
    const [program, loaded, fields] = form(false), isMissed = need?.state === "missed", usual = device.usual_ready_by;
    lines.push(
      (doubt || full) && h("h3", {}, t("next_load")),
      isMissed && turn(h("p", {}, t("missed_text", when(need.ready_by), when(need.latest_start), called(need.program)))),
      need?.programs.length > 0 && h("div.row", {}, h("span", {}, t("still_fits")), ...need.programs.map((p) =>
        h("button", { id: id(`with-${p.program}`),
          onclick: () => announce({ program: p.program, ready_by: need.ready_by, not_before: need.not_before, after: need.after }) },
          t("with_program", called(p.program), when(p.latest_start))))),
      // the usual load is one line and one press
      usual && h("p", {}, loud(`${t("program")}: ${named(device.next_program)} · ${t("ready_by")} ${when(usual)}`)),
      h("div.row.load", {},
        // under a full machine, taking out comes first
        button("loaded_take", doubt || full ? "" : ".main", () => loaded({ take: true }), t(isMissed ? "again_take" : "loaded_take")),
        // without a usual time somebody has to say one
        other(!usual, fields,
          h("div.row", {}, button("loaded", "", () => loaded(), t(isMissed ? "again_loaded" : "loaded")),
            // another load than the one before, which flexd only guesses about
            button("it_runs", "", () => (doubt ? post(device.id, "running", { source: "page", which: "new", program: program.value === "any" ? device.next_program : program.value })
              : report("running", { source: "page", program: program.value === "any" ? null : program.value }))())))),
      // it is in the way of the next one until somebody decides
      isMissed && h("div.row.apart", {}, button("cancel_load", "", post(need.id, "cancel"))),
    );
  }
  const queued = need?.state === "queued" ? [need, ...device.queue] : device.queue;
  let another = null;
  if (!device.watch_only && (live || queued.length || need?.state === "missed")) {
    const [, add, fields] = form(true);
    another = h("details", { id: id("another"), "data-about": "another" }, h("summary", { id: id("another-open") }, t("another")),
      fields, h("div.row", {}, button("add_load", ".main", () => add())));
  }
  const isWaiting = live && need.state !== "running" && !device.watch_only;
  if (isWaiting) lines.push(other(false, ...behind, isHouse() && need.start_at && why(device, need), another));
  lines.push(question(device), onTrial(device));
  if (queued.length) lines.push(h("h3", {}, t("queue")), h("ol.queue", {}, ...queued.map((n, i) => waiting(n, live || i > 0, need?.state === "running"))));
  if (!isWaiting) lines.push(another);
  if (live && !device.watch_only) lines.push(apart(need.state === "running" ? "wrong_report" : "cancel_load"));
  return h(isMyTurn ? "section.card.due" : "section.card", { "aria-labelledby": id("name") },
    h("div.head", {}, h("h2", { id: id("name"), tabindex: -1 }, nameOf(device.id), need?.load && live ? `: ${need.load}` : ""),
      h("span.tag", {}, t(need?.state ?? "none"))), ...lines);
}

// what to do with its own timer
function atMachine({ how, minutes, start_at: start, ready_at: ready }) {
  if (minutes === 0) return t("start_it_now");
  if (how === "none") return t("by_hand", when(start));
  if (how === "clock") return t("set_clock", when(start));
  if (minutes === null) return t("no_step", when(start));
  return how === "ready-in" ? t("set_ready_in", span(minutes), when(ready)) : t("set_start_in", span(minutes), when(start));
}

// a load that waits for its machine
function waiting(need, canGoFirst, isBusy) {
  const button = (name, onclick) => h("button", { id: `${need.id}-${name}`, onclick }, t(name));
  return h("li", {}, h("p", {}, need.load ? `${need.load} (${called(need.program)})` : called(need.program),
      need.expected_start ? `, ${t("about", when(need.expected_start))}` : "",
      need.ready_by && `, ${t("ready_by")} ${when(need.ready_by)}`),
    need.waits_for && h("p.quiet", {}, t("waits_for", nameOf(need.waits_for))),
    h("div.row", {}, canGoFirst && button("go_first", post(need.id, "first")), button(isBusy ? "runs_instead" : "it_runs", post(need.id, "running", { source: "page" })),
      ), h("div.row.apart", {}, button("cancel_load", post(need.id, "cancel"))));
}

// another program than the suggested one, in a line
const alternative = (p) =>
  `${called(p.program)}: ${t("latest_start", when(p.latest_start))}` +
  (p.start_at && isHouse() ? `; ${t("would_cost", when(p.start_at), difference(p.extra_cost))}` : "");

// How far it is, by its program or by what its power meter has made of it.
// `asks`: a question that names both, so that they are not two possibilities.
function running(need, asks) {
  const { start_at: start, ready_at: end, seen, announced_as: named } = need;
  const same = [asks?.learned, asks?.program];
  const isAsked = same.includes(need.program);
  const maybe = need.maybe.filter((m) => !isAsked || !same.includes(m.program));
  const { program } = need.requirement;
  const sofar = -minutesTo(start), whole = end && need.requirement.duration_min;
  return [
    h("p.big", {}, loud(ending(need))),
    end && h("progress", { max: whole, value: Math.min(sofar, whole), "aria-label": t("so_far") }),
    h("p", {}, t("runs_since", when(start)), ", ", end ? t("of_minutes", span(sofar), span(whole)) : span(sofar)),
    seen && seen !== "unknown" && !isAsked && h("p", {}, t("seems", called(program))),
    maybe.length > 0 && h("p.quiet", {}, t("or_until", maybe.map((m) => `${when(m.ready_at)} (${called(m.program)})`).join(", "))),
    seen === "unknown" && h("p", {}, t(end ? "seen_unknown" : "still_learning")),
    named && h("p", {}, t("not_the_announced", called(named))),
  ];
}

// What the run costs at its time and at others: asked for when somebody opens it, for the need
// and the time it is about.
const asked = {};
function why(device, need) {
  const id = `${device.id}-why`;
  // "now" is another second at every look
  const key = `${need.id} ${need.program} ${need.phase === "now" ? "now" : need.start_at}`;
  const ask = async () => {
    asked[key] = null;
    try {
      const answer = await api("GET", `devices/${need.id}/explain`, undefined, { patience: PLANNING });
      if (answer.program !== need.program || (need.phase !== "now" && answer.start_at !== need.start_at)) {
        delete asked[key]; // flexd has planned again; the card is older than the answer
        return load({ redraw: true });
      }
      asked[key] = answer;
    } catch (error) {
      asked[key] = { failed: error };
    }
    draw();
  };
  const opened = ({ target }) => target.open && !(key in asked) && ask();
  const retry = () => { ask(); draw(); };
  const show = ({ costs, because }) => {
    const same = costs.same_cost;
    if (!costs.planned) return plain(`${device.id}-because`, t("no_costs"), because.join(" "));
    return h("div", {}, costTable("start", costs, [["planned", "start_planned", when(need.start_at)], ["now", "start_now", t("now")],
      ["latest", "start_latest", when((need.programs[0] ?? need).latest_start ?? need.start_at)]]),
      same && h("p", {}, t("same_cost", when(same.from), when(same.until))));
  };
  const answer = asked[key];
  return h("details", { id, "data-about": key, ontoggle: opened }, h("summary", { id: `${id}-open` }, t("why")),
    !answer ? h("p", {}, t("calculating"))
      : answer.failed ? h("div", {}, ...refusal(answer.failed), " ", h("button", { id: `${id}-again`, onclick: retry }, t("again")))
        : show(answer));
}

// `rows`: [name in costs, its text, the cell under `head`]
export function costTable(head, costs, rows) {
  const there = rows.filter(([name]) => costs[name]);
  // a house without sun of its own needs no column for it
  const sun = there.some(([name]) => costs[name].sun_share);
  return table(["what", head, "cost", ...(sun ? ["sun"] : [])], there.map(([name, text, cell]) =>
    h("tr", {}, h("th", { scope: "row" }, t(text)), h("td", {}, cell), h("td", {}, money(costs[name].cost)),
      sun && h("td", {}, `${number(100 * (costs[name].sun_share ?? 0), 0)} %`))));
}

// What a machine or a car is called. Without a name of its own it is what it is, and has its id
// only when there are several of the kind.
export function nameOf(id, otherwise = id) {
  const { cars = [] } = state.status, isNameless = (c) => c.name === c.id;
  const car = cars.find((c) => c.id === id);
  if (car) return title({ id, name: isNameless(car) ? null : car.name, type: "car", twin: cars.filter(isNameless).length > 1 });
  const device = state.devices.find((d) => d.id === id);
  if (!device) return otherwise;
  const { name, type } = device.definition;
  return title({ id, name, type, twin: state.devices.filter((d) => d.definition.type === type && !d.definition.name).length > 1 });
}
export const title = ({ id, name, type, twin }) => name ?? (!type ? id : twin ? `${t(type)} (${id})` : t(type));

const reason = (need) =>
  need.phase === "planning" ? h("p", {}, t("planning")) : need.reason && plain(`${need.id}-reason`,
    // then it is not for lack of time, and the reason stands in the card of the problem
    t(isHouse() && state.status.problem && state.status.problem.code !== "car" ? "see_problem" : "no_time_why"), need.reason);
const ready = (need) =>
  need.misses_ready_by
    ? h("p.bad", {}, t("late", when(need.latest_end ?? need.ready_at), when(need.ready_by)))
    : need.state === "set" && h("p", {}, loud(ending(need)));

// -- the next 24 hours -------------------------------------------------------------------
const SVG = "http://www.w3.org/2000/svg";
export function svg(d) {
  const path = document.createElementNS(SVG, "path");
  path.setAttribute("d", d);
  const image = document.createElementNS(SVG, "svg");
  image.setAttribute("viewBox", "0 0 100 100");
  image.setAttribute("preserveAspectRatio", "none");
  image.setAttribute("aria-hidden", "true");
  image.append(path);
  return image;
}

// the path of a value over time, beginning with "L"
export const steps = (course, place, y) =>
  course.map((p) => `L${place(p.start)} ${y(p.value)}L${place(p.end)} ${y(p.value)}`).join("");

// what flexd plans with is no end that anybody knows
const lasting = (row, block) => (row.no_end ? `${t("runs_since", when(row.since))}, ${t("end_unknown")}`
  : period(block) + (row.latest_end ? `, ${t("at_the_latest", when(row.latest_end))}` : ""));

function timeline() {
  const { from, to, rows, price } = state.timeline;
  const start = new Date(from), length = new Date(to) - start;
  const place = (iso) => (100 * (new Date(iso) - start)) / length;

  const hours = h("div.track.hours", { "aria-hidden": "true" });
  // every third hour on the house's clock, which may change on the way
  const local = new Intl.DateTimeFormat("en-GB", { timeZone: state.status.timezone, hour: "2-digit", minute: "2-digit" });
  const quarter = 900000;
  for (let at = Math.ceil(start / quarter) * quarter; at < +start + length; at += quarter) {
    const [hour, minute] = local.format(at).split(":").map(Number);
    if (hour % 3 || minute) continue;
    const mark = h("span", {}, String(hour));
    mark.style.left = `${(100 * (at - start)) / length}%`;
    hours.append(mark);
  }
  const tracks = rows.flatMap((row) => {
    const track = h("div.track", {});
    for (const b of row.blocks) {
      const block = h(`div.block${row.kind === "fixed" ? ".fixed" : ""}${row.no_end ? ".open" : ""}`, { title: `${loadName(row)}: ${lasting(row, b)}, ${power(b.mean_w)}` });
      block.style.left = `${place(b.start)}%`;
      block.style.width = `calc(${place(b.end) - place(b.start)}% - 2px)`;
      track.append(block);
    }
    return [h("div.name", {}, loadName(row)), track];
  });
  const hour = (at) => local.format(at);
  const values = price.map((p) => p.value);
  const low = Math.min(...values), high = Math.max(...values);
  const hourly = byHour();
  const flows = flowTable(hourly, hour);
  const asTable = h("details", { id: "as-table" }, h("summary", {}, t("as_table")),
    table(["what", "when", "power"], rows.flatMap((row) => row.blocks.map((b) =>
      h("tr", {}, h("td", {}, loadName(row)), h("td", {}, lasting(row, b)), h("td", {}, power(b.mean_w)))))),
    flows && h("div.hourly", {}, table(...flows)));
  const chart = h(isMore() ? "div.timeline.more" : "div.timeline", {},
    ...prices(price, place, low, high), ...tracks, ...flowTracks(hourly, place, hour), h("div.name", {}), hours);
  if (high > low) {
    const shades = price.map((p) => `color-mix(in srgb, var(--ink) ${(12 * (p.value - low)) / (high - low)}%, transparent) ${place(p.start)}% ${place(p.end)}%`);
    chart.style.setProperty("--prices", `linear-gradient(90deg, ${shades})`);
  }
  return h("section.card", {}, !rows.length && !price.length && h("p", {}, t("no_plan")), chart, asTable);
}

function prices(price, place, low, high) {
  if (!price.length) return [];
  const y = (v) => (high === low ? 50 : 92 - (84 * (v - low)) / (high - low));
  const line = `M${steps(price, place, y).slice(1)}`;
  return [
    h("div.name", {}, t("price"), h("div.quiet", {}, t("lowest", perKwh(low), perKwh(high)))),
    h("div.track.price", {}, svg(line)),
  ];
}

// -- is it working -----------------------------------------------------------------------
function problem() {
  const found = state.status.problem;
  if (!found) return null;
  const word = (part) => TEXT[language][`${part}_${found.code}`] ?? found[part];
  return h("section.card", { role: "alert" },
    h("h2.bad", {}, `⚠ ${t("problem")}`), h("p", {}, word("text")),
    h("p", {}, h("strong", {}, `${t("what_to_do")}: `), word("fix")),
    // nothing to open first: whoever reads this wants the reason now
    found.details && h("p.quiet", { lang: "en" }, found.details));
}

function health() {
  const { plan, cycle, emhass, caller } = state.status;
  const settings = state.settings ?? [];
  const secured = settings.some((s) => s.name === "api_token" && s.value);
  const line = (name, ...value) => h("tr", {}, h("th", { scope: "row" }, name), h("td", {}, ...value));
  const solve = () => {
    say(t("solving"));
    change(() => api("POST", "cycle", undefined, { patience: PLANNING }));
  };
  const value = (s) => (s.value === null || s.value?.length === 0 ? t("empty")
    : s.value === "set" ? t("secret_set") : typeof s.value === "object" ? JSON.stringify(s.value) : String(s.value));
  return [
    problem() ?? (!gone && h("section.card", {}, h("h2", {}, `✓ ${t("all_good")}`), !plan && h("p", {}, t("not_planned_yet")))),
    settings.length > 0 && !secured && h("p.card", {}, t("open_to_all")),
    h("table", {}, h("tbody", {},
      line(t("emhass"), t(emhass === "down" ? "silent" : "answers")),
      caller && line(t("asked_by"), t("asks_through", when(caller.last))),
      line(t("last_plan"), plan ? `${when(plan.made_at)} (${distance(plan.made_at)}), ${t("usable_until", when(plan.usable_until))}` : t("never")),
      line(t("last_try"), cycle.at ? `${when(cycle.at)} (${distance(cycle.at)}): ${t(`result_${cycle.result}`)}` : t("never")))),
    h("div.row", {}, h("button", { id: "solve", onclick: solve }, t("solve_now"))),
    caller && h("div.row.apart", {}, h("button", { id: "lead-again", onclick: () => change(() => api("DELETE", "caller"), t("saved")) }, t("lead_again"))),
    h("details", { id: "settings" }, h("summary", {}, t("settings")),
      // what each one is for comes in English, and stands in docs/settings.md
      table(["setting", "value", "origin", ...(language === "en" ? ["what"] : [])], settings.map((s) => h("tr", {}, h("td", {}, h("code", {}, s.name)),
        h("td", {}, value(s), s.unit && s.value !== null ? ` ${s.unit}` : ""), h("td", {}, t(s.origin)), language === "en" && h("td", {}, s.what))))),
    links(),
  ];
}

// -- begin -------------------------------------------------------------------------------
addEventListener("hashchange", () => {
  if (inAddress().get("key") !== key) return location.reload(); // another link
  if (asking) return;
  if (view() === "wall") say(""); // it has nothing to press
  draw();
  load(); // it may show what was not asked for
});
document.addEventListener("visibilitychange", () => document.hidden || load());
load();
