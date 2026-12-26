// The view for a display that everybody can see and touch: what somebody has to do now. It
// has nothing to press that changes anything, and its link could not change anything either.
import { called, ending, h, isAway, isDone, state, t, title, when } from "./page.js";

export function wall() {
  const { tasks, running } = state.wall;
  // what was to be done some time ago is nothing to do now
  if (isAway()) return [h("p.nothing", {}, t("wall_away"))];
  return [
    tasks.length
      ? h("div", {}, ...tasks.map((task) => h("section.card.task", {}, h("h1", {}, title(task)), ...toDo(task))))
      : h("p.nothing", {}, t("nothing_to_do")),
    running.length > 0 && h("ul.running", {}, ...running.map((run) =>
      h("li", {}, `${title(run)}${run.load ? `, ${run.load}` : ""}: ${ending(run, "end_unknown")}`))),
  ];
}

function toDo(task) {
  const { kind, load, then, program } = task;
  if (kind === "empty") return [h("p", {}, isDone(task, task.type), " ", t("take_out"), then && ` ${t("goes_into", title(then))}`)];
  if (kind === "no-time") return [h("p", {}, task.latest_start ? t("no_time_while_there_latest", when(task.latest_start)) : t("no_time_while_there"))];
  return [h("p", {}, t("start_yourself", [load, called(program)].filter(Boolean).join(", ")))];
}
