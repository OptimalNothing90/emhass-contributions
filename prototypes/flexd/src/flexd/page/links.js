// Links for a wall display, the family, or the whole house: made here, and taken back here.
import { addressOf, api, change, draw, field, h, sameVisit, state, t, when } from "./page.js";

let made = null; // the last one, whose key flexd says only once
export const forgetLink = () => (made = null);
const VIEWS = ["wall", "family", "house"];

export function links() {
  const set = (name) => state.settings?.some((s) => s.name === name && s.value);
  const view = h("select", { id: "link-view", "data-of": "links" }, ...VIEWS.map((v) => h("option", { value: v }, t(`link_${v}`))));
  const name = h("input", { id: "link-name", maxlength: 60, "data-of": "links" });
  const make = (event) => {
    event.preventDefault();
    change(async () => {
      const isMine = sameVisit();
      const { key, ...link } = await api("POST", "links", { view: view.value, name: name.value.trim() });
      if (isMine()) made = { ...link, address: `${location.origin}${location.pathname}#key=${key}` };
    });
  };
  const revoke = (link) => () => {
    if (!confirm(t("really_revoke", link.name || t(`link_${link.view}`)))) return;
    if (made?.id === link.id) made = null;
    change(() => api("DELETE", `links/${link.id}`), t("removed"));
  };
  return h("section.card", { "aria-labelledby": "links" }, h("h2", { id: "links" }, t("links")), h("p", {}, t("links_why")),
    (made || state.links.length > 0) && (!set("api_token") ? h("p.bad", {}, t("links_open")) : !set("api_token_for_reads") && h("p.bad", {}, t("links_readable"))),
    h("form.row", { onsubmit: make }, field(t("link_for"), view), field(t("link_name"), name),
      h("button.main", { id: "make-link", type: "submit" }, t("make_link"))),
    made && h("div", {}, h("div.row", {}, field(t("link_once"), h("input", { id: "link", readOnly: true, value: made.address, onfocus: ({ target }) => target.select() }))),
      h("div.row", {}, h("button", { id: "link-noted", onclick: () => { made = null; draw(); } }, t("link_noted")))),
    state.links.length > 0 && h("ul.links", {}, ...state.links.map((link) => h("li", {},
      h("span", {}, `${t(`link_${link.view}`)}${link.name ? `: ${link.name}` : ""} (${when(link.made_at)})`), " ",
      h("button", { id: `revoke-${link.id}`, onclick: revoke(link) }, t("revoke"))))),
    h("p.quiet", {}, h("a", { href: addressOf("wall") }, t("see_wall"))));
}
