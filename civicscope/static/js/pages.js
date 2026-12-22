import { api, day, h, link, toast, when } from "./lib.js";

const wrap = (...children) => h("div", { class: "wrap stack" }, ...children);
const place = (x) => (x.facility && !x.title.includes(x.facility) ? `, ${x.facility}` : "");

export async function showFollowing(page, ctx) {
  const data = await api("/api/follows");
  page.replaceChildren(wrap(
    h("section", {}, h("h1", {}, "Following"),
      h("p", { class: "lede" }, "You are alerted when a milestone is confirmed or corrected, a planned date moves or passes, or something new is reported. Routine checks and repeated news stay quiet."),
      data.alerts.length ? h("div", { class: "cards" }, data.alerts.map((a) => h("article", { class: `card${a.read_at ? "" : " unread"}` },
        h("h3", {}, h("a", { href: `#/project/${a.slug}` }, `${a.title}${place(a)}`)), h("p", {}, a.headline), a.body.map((line) => h("p", {}, line)), h("time", {}, day(a.created_at)))))
        : h("p", { class: "empty" }, data.follows.length ? "No alerts yet. They will appear here after a refresh finds something meaningful." : "Open a project and choose Follow, or choose Follow this search on the map.")),
    data.follows.length ? h("section", {}, h("h2", {}, "What you follow"), h("ul", { class: "list" }, data.follows.map((f) => h("li", {},
      h("span", {}, f.slug ? h("a", { href: `#/project/${f.slug}` }, f.label) : f.label), h("button", { type: "button", class: "link", onclick: async () => {
        await api(`/api/follows/${f.id}`, { method: "DELETE" }); await showFollowing(page, ctx); ctx.onFollow(); } }, "Unfollow")))),
      h("p", { class: "lede" }, "Follows are kept in this browser, with no account. To get alerts elsewhere, add ", h("a", { href: data.feed }, "your private feed"), " to a feed reader.")) : null));
  if (data.unread) { await api("/api/alerts/read", { method: "POST" }); ctx.onFollow(); }
}

export async function showSources(page) {
  const [sources, changes] = await Promise.all([api("/api/sources"), api("/api/changes")]);
  const outcome = { ok: ["ok", "Read"], failed: ["bad", "Could not be read"], blocked: ["bad", "Publisher refused access"] };
  page.replaceChildren(wrap(
    h("section", {}, h("h1", {}, "Sources"), h("p", { class: "lede" }, "Every status comes from these. A source that could not be read is shown as exactly that, and never counts as a lack of progress."),
      h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, ["Source", "Role", "Last check", "Data as of", "Terms"].map((t) => h("th", { scope: "col" }, t)))),
        h("tbody", {}, sources.map((s) => { const [cls, text] = outcome[s.outcome] || ["", "Not checked automatically"]; return h("tr", {},
          h("td", {}, s.homepage ? link(s.homepage, s.name) : s.name, h("span", { class: "sub" }, s.publisher)), h("td", {}, s.role),
          h("td", {}, h("span", { class: cls }, text), h("span", { class: "sub" }, s.checked_at ? day(s.checked_at) : "", s.outcome && s.outcome !== "ok" ? `. ${s.error || ""}${s.last_ok ? `. Last read ${day(s.last_ok)}` : ""}` : "")),
          h("td", {}, day(s.data_as_of) || "Not stated"), h("td", {}, s.license || "", h("span", { class: "sub" }, s.access_basis || ""))); }))))),
    h("section", {}, h("h2", {}, "Recent developments"), changes.length ? h("ul", { class: "list" }, changes.map((c) => h("li", {}, h("span", {},
      h("a", { href: `#/project/${c.slug}` }, `${c.title}${place(c)}`), h("br"), c.summary, h("br"), h("span", { class: "detail" }, day(c.created_at))))))
      : h("p", { class: "empty" }, "Nothing has changed since the first load."))));
}

export async function showReview(page, ctx) {
  const { items, corrections } = await api("/api/review");
  const answer = async (item, body) => {
    try { await api(`/api/review/${item.id}`, { method: "POST", body }); toast("Recorded."); } catch (problem) { toast(problem.message); }
    await showReview(page, ctx); ctx.onChange();
  };
  const act = (item, text, body, quiet = true) => h("button", { type: "button", class: quiet ? "quiet small" : "small", onclick: () => answer(item, body) }, text);
  page.replaceChildren(wrap(
    h("section", {}, h("h1", {}, "Review"), h("p", { class: "lede" }, "Questions the rules would not settle on their own. Nothing here affects a project until you answer."),
      items.length ? h("div", { class: "cards" }, items.map((i) => h("article", { class: "card" }, h("h3", {}, i.title), h("p", {}, i.reason),
        h("p", { class: "sub" }, i.role ? `${i.role}: ${i.publisher}. ` : "", i.url ? link(i.url, i.document) : i.document || "", i.published ? `, ${day(i.published)}` : "", i.project ? [". About ", h("a", { href: `#/project/${i.slug}` }, i.project)] : ""),
        i.quote ? h("blockquote", {}, i.quote) : null,
        (i.claims || []).map((c) => h("blockquote", {}, c.quote, h("div", { class: "sub" }, `Read as: ${c.label.toLowerCase()}, ${c.modality === "planned" ? "planned for " : ""}${when(c)}`))),
        h("ul", { class: "choices" },
          i.kind === "match" ? [i.candidates.map((c) => h("li", {}, act(i, "It is this project", { answer: "assign", project_id: c.project_id }), h("span", {}, `${c.title}${place(c)}`, h("span", { class: "sub" }, ` (${c.reasons.join(", ")})`)))),
            h("li", {}, i.can_create ? act(i, "Track as a new project", { answer: "create" }) : null, act(i, "Not a tracked project", { answer: "ignore" }))] : null,
          i.is_claim ? h("li", {}, act(i, "Read correctly", { answer: "accept" }), act(i, "Reject", { answer: "reject" })) : null,
          i.kind !== "match" && !i.is_claim ? h("li", {}, act(i, "Noted", { answer: "dismiss" })) : null))))
        : h("p", { class: "empty" }, "Nothing is waiting.")),
    h("section", {}, h("h2", {}, "Corrections log"), corrections.length ? h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, ["When", "What", "About", "Reason"].map((t) => h("th", { scope: "col" }, t)))),
      h("tbody", {}, corrections.map((c) => h("tr", {}, h("td", {}, day(c.created_at)), h("td", {}, c.label), h("td", {}, c.about), h("td", {}, c.note || "")))))) : h("p", { class: "empty" }, "No corrections yet."))));
}
