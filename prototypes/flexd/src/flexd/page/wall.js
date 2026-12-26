// The view for a display that everybody can see and touch: what somebody has to do now. It
// has nothing to press that changes anything, and its link could not change anything either.
import { called, h, isAway, state, t, title, when } from "./page.js";

export function wall() {
  const { tasks, running } = state.wall;
  // what was to be done some time ago is nothing to do now
  if (isAway()) return [h("p.nothing", {}, t("wall_away"))];
  return [
    tasks.length
      ? h("div", {}, ...tasks.map((task) => h("section.card.task", {}, h("h1", {}, title(task)), ...toDo(task))))
      : h("p.nothing", {}, t("nothing_to_do")),
    running.length > 0 && h("ul.running", {}, ...running.map((run) =>
      h("li", {}, `${title(run)}${run.load ? `, ${run.load}` : ""}: ${run.ready_at ? t("ready_about", when(run.ready_at)) : t("no_end_yet")}`))),
  ];
}

function toDo({ kind, load, since, is_known, then, program }) {
  if (kind === "empty") return [
    h("p", {}, t(is_known ? "is_full" : "should_be_full", load ?? t("washing"), when(since))),
    then && h("p", {}, t("goes_into", title(then)))];
  return [h("p", {}, t("start_yourself", [load, called(program)].filter(Boolean).join(", ")))];
}
