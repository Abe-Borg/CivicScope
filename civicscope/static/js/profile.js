import { api, ask, day, dot, h, link, mark, plural, svg, toast, when } from "./lib.js";

const FORECAST = {
  open: "Planned. Not confirmed as having happened.",
  overdue: "This date has passed. No confirmation was found.",
  met: "Confirmed as done. See the record below.",
  passed: "Overtaken: a later stage is already confirmed.",
  void: "No longer expected. The project was cancelled.",
};

export async function showProfile(page, slug, ctx) {
  const p = await api(`/api/projects/${encodeURIComponent(slug)}`);
  document.title = `${p.title} | CivicScope`;
  const reload = async () => { await showProfile(page, p.slug, ctx); };
  const openIds = new Set([...page.querySelectorAll("details[open]")].map((d) => d.dataset.id));
  const facts = [
    ["Owner", p.owner || "Not stated in the records checked"], ["Type", p.type_label], ["Address", p.address], ["Area", p.area],
    ["Floor area", p.floor_area && `${p.floor_area.toLocaleString("en-US")} sq ft`],
    ["Value on record", p.valuation && `$${p.valuation.toLocaleString("en-US")}`],
    ["Official numbers", p.identifiers.map((i) => i.value).join(", ")], ["Also known as", p.aliases.join("; ")],
  ].filter(([, v]) => v);

  page.replaceChildren(h("div", { class: "wrap" },
    h("a", { class: "back", href: "#/" }, "Back to the map"),
    h("div", { class: "head" },
      h("div", {}, h("h1", {}, p.title), p.facility && !p.title.includes(p.facility)
        ? h("p", { class: "place" }, p.facility, p.facility_source_url ? [" (", link(p.facility_source_url, "name source"), ")"] : null) : null),
      h("div", { class: "head-tools" }, followButton(p, ctx, reload), h("a", { href: `/projects/${p.slug}/feed.xml` }, "Feed")),
      verdict(p)),
    notes(p), watching(p), stageStrip(p),
    h("div", { class: "cols" },
      h("div", {},
        p.forecasts.length ? h("section", {}, h("h2", {}, "What is planned"),
          h("p", { class: "lede" }, "Dates people have announced. They never change the status above."),
          h("ul", { class: "plans" }, p.forecasts.map(forecast))) : null,
        h("section", {}, h("h2", {}, "What the record shows"),
          h("ul", { class: "marks-key" }, h("li", {}, mark("confirmed"), "Confirmed by a source with authority"), h("li", {}, mark("reported"), "Reported, not confirmed")),
          p.events.length ? h("ol", { class: "timeline" }, p.events.map((e) => event(e, p, ctx, reload, openIds)))
            : h("p", { class: "empty" }, "No evidence yet.")),
        ctx.meta.editor ? editing(p, ctx, reload) : null),
      h("aside", {},
        p.scope ? h("section", {}, h("h2", {}, "Scope"), h("p", {}, p.scope)) : null,
        h("section", {}, h("h2", {}, "Details"), h("dl", { class: "facts" }, facts.map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd", {}, v))))),
        p.participants.length ? h("section", {}, h("h2", {}, "Participants"), h("dl", { class: "facts" }, p.participants.map((t) =>
          h("div", {}, h("dt", {}, t.role), h("dd", {}, t.name, t.url ? [" (", link(t.url, t.publisher), ")"] : null))))) : null,
        photos(p),
        p.siblings.length ? h("section", {}, h("h2", {}, "Other projects at this facility"), h("ul", { class: "list" }, p.siblings.map((s) =>
          h("li", {}, dot(s.group), h("span", {}, h("a", { href: `#/project/${s.slug}` }, s.title), h("br"), s.status))))) : null,
        checks(p),
        p.history.length ? h("section", {}, h("h2", {}, "Recent updates"), h("ul", { class: "list" }, p.history.map((c) =>
          h("li", {}, h("span", {}, c.summary, h("br"), h("span", { class: "detail" }, `Recorded ${day(c.created_at)}`)))))) : null))));
}

function followButton(p, ctx, reload) {
  return h("button", { type: "button", class: p.follow_id ? "quiet" : "", "aria-pressed": String(!!p.follow_id), onclick: async () => {
    if (p.follow_id) await api(`/api/follows/${p.follow_id}`, { method: "DELETE" });
    else await api("/api/follows", { method: "POST", body: { project_id: p.id } });
    toast(p.follow_id ? "Unfollowed." : "Following. You will be alerted only when something meaningful changes.");
    ctx.onFollow();
    reload();
  } }, p.follow_id ? "Following" : "Follow");
}

function verdict(p) {
  const b = p.basis;
  return h("div", { class: `verdict g-${p.group}` }, h("strong", {}, p.status), h("p", {}, b
    ? `${b.label}, ${when(b)}. ${b.human ? "Confirmed by an editor. " : ""}Source: ${b.source}.`
    : "No source with authority has confirmed a milestone yet."));
}

function notes(p) {
  const out = [];
  if (p.reported_ahead.length) {
    const r = p.reported_ahead.at(-1);
    out.push(`A source without authority over this milestone reports: ${r.label.toLowerCase()}, ${when(r)}. That has not been confirmed, so the status is unchanged.`);
  }
  const late = p.forecasts.filter((f) => f.state === "overdue");
  for (const f of late) out.push(`${f.label} was planned for ${f.date}. That date has passed and no confirmation was found.`);
  if (p.activity?.quiet) out.push(`Nothing new has been recorded since ${p.activity.date}. Work may have paused, or finished without a close-out record.`);
  if (p.freshness.state === "failing") out.push(`The last check of ${p.freshness.failing.join(", ")} failed. Newer developments may be missing. This says nothing about progress on site.`);
  if (p.freshness.state === "stale") out.push(`Sources were last read on ${day(p.freshness.last_checked)}. This page may be out of date.`);
  return out.length ? h("div", { class: "notes" }, out.map((t) => h("p", { class: "note" }, t))) : null;
}

function watching(p) {
  if (p.freshness.state === "never") return h("p", { class: "watch" }, "No source is checked automatically for this project. Its evidence was added by hand.");
  return h("p", { class: "watch" }, `Last checked ${day(p.freshness.last_checked)}, across ${plural(p.freshness.checks.length, "source")}.`,
    p.activity ? ` Latest recorded activity: ${p.activity.date}, ${p.activity.label.toLowerCase()}.` : "");
}

function stageStrip(p) {
  const text = { none: "No record yet", gap: "No record found" };
  const say = (s) => text[s.state] || (s.state === "confirmed" ? when(s) : s.state === "reported" ? `Reported ${when(s)}`
    : s.state === "overdue" ? `Planned ${s.date}, not confirmed` : `Planned ${s.date}`);
  return h("ol", { class: "stages", "aria-label": "Stages" }, p.stages.map((s) =>
    h("li", { class: `${s.state} g-${p.group}${s.current ? " current" : ""}`, "aria-current": s.current ? "step" : null }, mark(s.state), h("b", {}, s.label), h("span", {}, say(s)))));
}

function forecast(f) {
  const n = f.revisions.length;
  return h("li", { class: f.state }, mark(f.state), h("div", {},
    h("h3", {}, `${f.label}: ${f.date}`), h("p", { class: "why" }, FORECAST[f.state], f.detail ? ` ${f.detail}.` : ""),
    n > 1 ? h("ol", { class: "revs", "aria-label": "How this date changed" }, f.revisions.map((r, i) =>
      h("li", { class: i < n - 1 ? "old" : "" }, h("span", { class: "tri", title: `Revision ${i + 1}` }, svg('<path d="M12 1.5 23 20H1z"/>', "0 0 24 21"), String(i + 1)),
        h("b", {}, r.date), h("span", {}, `${said(r)}${shift(r)}`)))) :
      h("p", { class: "why" }, `${said(f.revisions[0])}.`),
    h("details", { "data-id": f.id }, h("summary", { class: "why" }, h("u", {}, plural(f.evidence.length, "source"))), h("div", { class: "evidence" }, f.evidence.map((c) => cite(c, f))))));
}

// A page with no date of its own is only known to have said this on the day it was read.
const said = (r) => (r.undated ? `On an undated page from ${r.publisher}, read ${day(r.stated_on)}` : `Stated ${day(r.stated_on)} by ${r.publisher}`);

function shift(r) {
  const d = r.shift_days;
  if (!d || Math.abs(d) < 14) return "";
  const m = Math.round(Math.abs(d) / 30.4);
  return `, ${m ? `about ${plural(m, "month")}` : plural(Math.abs(d), "day")} ${d > 0 ? "later" : "earlier"}`;
}

function event(e, p, ctx, reload, openIds) {
  const first = e.evidence.find((c) => c.confirms) || e.evidence[0];
  const more = e.evidence.length - 1;
  return h("li", {}, h("time", {}, when(e)), mark(e.state), h("details", { "data-id": e.id, open: openIds.has(String(e.id)) },
    h("summary", {}, h("h3", {}, e.label, e.state === "reported" ? " (reported, not confirmed)" : ""), e.detail ? h("span", { class: "detail" }, ` ${e.detail}`) : null,
      h("span", { class: "cite" }, h("u", {}, first?.publisher || "Evidence"), more > 0 ? ` and ${plural(more, "other source")}` : "")),
    h("div", { class: "evidence" },
      e.note ? h("p", { class: "caveat" }, e.note) : null,
      e.date_kind === "by" ? h("p", { class: "caveat" }, "The exact date is not on record. It happened no later than this.") : null,
      e.state === "reported" ? h("p", { class: "caveat" }, `Only the ${e.confirmers.join(" or the ")} can confirm this milestone.`) : null,
      e.date_conflict ? h("p", { class: "note" }, "Sources disagree about this date.") : null,
      e.human ? h("p", { class: "note" }, `An editor marked this as ${e.human}. The reason is in the corrections log.`) : null,
      e.evidence.map((c) => cite(c, e, p, ctx, reload)),
      ctx.meta.editor ? h("div", { class: "edit-row" },
        e.human ? judge(e, null, "Clear the decision", reload) : [e.state !== "confirmed" ? judge(e, "confirmed", "Mark as confirmed", reload) : null, judge(e, "rejected", "Reject this event", reload)]) : null)));
}

function cite(c, e, p, ctx, reload) {
  const standing = e.track === "planned" ? null : c.confirms
    ? h("span", { class: "can" }, "Can confirm this milestone") : h("span", { class: "cannot" }, "Cannot confirm it alone");
  return h("div", { class: "cite-card" }, h("blockquote", {}, readable(c.quote)),
    h("div", {}, h("span", { class: "role" }, c.role), `: ${c.publisher}`, standing ? [". ", standing] : ""),
    h("div", {}, c.title, c.published ? `, ${day(c.published)}` : "", `. Read ${day(c.retrieved)}`, c.revision > 1 ? `, version ${c.revision}` : "", c.license ? `. ${c.license}` : "", "."),
    h("div", { class: "links" }, c.url ? link(c.url, "Open the source") : null, c.data_url ? link(c.data_url, "Exact record") : null,
      h("button", { type: "button", class: "link", onclick: () => showDocument(c.document_id) }, "What we stored"),
      ctx?.meta.editor && p ? h("button", { type: "button", class: "link", onclick: () => moveDocument(c, p, reload) }, "Wrong project") : null));
}

// A field of an official record, such as "issue_date": "2024-08-19T00:00:00.000", in words.
// "What we stored" still shows it exactly as it was read.
function readable(quote) {
  const field = /^"(\w+)":\s*"([^"]*)"$/.exec(quote);
  if (!field) return quote;
  const value = field[2].replace(/T00:00:00(\.0+)?$/, "");
  return [h("span", { class: "sub" }, `${field[1].replaceAll("_", " ")}: `), /^\d{4}-\d\d-\d\d$/.test(value) ? day(value) : value];
}

async function showDocument(id) {
  const d = await api(`/api/documents/${id}`);
  const dialog = document.getElementById("dialog");
  dialog.replaceChildren(h("h2", { id: "dialog-title" }, d.title), h("p", { class: "lede" }, `${d.doc_type}, ${d.publisher}. ${d.access_basis || ""}.`),
    ...d.revisions.map((r) => h("div", { class: "form" }, h("h3", {}, `Version ${r.rev_no}, read ${day(r.fetched_at)}`), h("pre", {}, r.content))),
    h("div", { class: "form-foot" }, h("button", { type: "button", onclick: () => dialog.close() }, "Close")));
  dialog.showModal();
}

function photos(p) {
  if (!p.photos.length) return null;
  return h("section", {}, h("h2", {}, "Photos"), p.photos.map((f) => f.url.startsWith("/static/")
    ? h("figure", { class: "photo" }, h("img", { src: f.url, alt: `From \u201c${f.title}\u201d`, loading: "lazy" }), h("figcaption", {}, `${f.title}, ${day(f.published)}`))
    : h("p", {}, link(f.url, `Photos: ${f.title}`))));
}

function checks(p) {
  if (!p.freshness.checks.length) return null;
  return h("section", {}, h("h2", {}, "Sources checked"), h("ul", { class: "list" }, p.freshness.checks.map((c) => h("li", {}, h("span", {},
    c.name, h("br"), c.last_outcome === "ok" ? h("span", { class: "ok" }, `Read ${day(c.last_success_at)}`)
      : h("span", { class: "bad" }, `Check failed ${day(c.last_attempt_at)}`),
    c.last_outcome !== "ok" ? h("span", { class: "detail" }, c.last_success_at ? `, last read ${day(c.last_success_at)}` : ", never read") : null,
    c.data_as_of ? h("span", { class: "detail" }, `, data as of ${day(c.data_as_of)}`) : null)))));
}

// --- editing ---------------------------------------------------------------------------

function judge(e, verdictValue, text, reload) {
  return h("button", { type: "button", class: "quiet small", onclick: () => ask({
    title: text, submit: text, intro: `${e.label}, ${when(e)}`,
    fields: [{ name: "note", label: "Reason", hint: "Kept in the corrections log", long: true, required: verdictValue !== null }],
    onSubmit: async (v) => { await api(`/api/events/${e.id}/verdict`, { method: "POST", body: { verdict: verdictValue, note: v.note || "" } }); await reload(); },
  }) }, text);
}

async function choices(except) {
  const all = await api("/api/projects");
  return Object.fromEntries([["", "Choose a project"], ...all.filter((x) => x.id !== except).map((x) =>
    [String(x.id), x.facility && !x.title.includes(x.facility) ? `${x.title}, ${x.facility}` : x.title])]);
}

async function moveDocument(c, p, reload) {
  ask({ title: "Move to another project", submit: "Move", intro: `Everything \u201c${c.title}\u201d says about this project will move, now and when the document is read again.`,
    fields: [{ name: "to", label: "Correct project", required: true, options: await choices(p.id) }, { name: "note", label: "Reason", long: true }],
    onSubmit: async (v) => { await api(`/api/documents/${c.document_id}/move`, { method: "POST", body: { subject: c.subject, from_project: p.id, to_project: Number(v.to), note: v.note || "" } }); toast("Moved."); await reload(); } });
}

function editing(p, ctx, reload) {
  const v = ctx.meta.vocabulary;
  const milestones = Object.fromEntries([["", "Choose a milestone"], ...v.milestones.map((m) => [m.key, m.label])]);
  return h("section", {}, h("h2", {}, "Improve this record"), h("div", { class: "edit-row" },
    h("button", { type: "button", class: "quiet", onclick: () => ask({
      title: "Add evidence", submit: "Add evidence", intro: "Record one statement from a public document, in its own words.",
      fields: [
        { name: "milestone", label: "Milestone", options: milestones, required: true },
        { row: [{ name: "modality", label: "The document says it", options: { actual: "Has happened", planned: "Is planned" } }, { name: "date", label: "Date", hint: "2027-05-14, May 2027, fall 2027" }] },
        { name: "date_kind", label: "The date is", options: { on: "When it happened, or is planned for", by: "The latest it could have happened" } },
        { name: "quote", label: "Exact words", long: true, required: true, max: 1200 },
        { row: [{ name: "publisher", label: "Published by", required: true }, { name: "role", label: "Publisher's role", options: v.roles }] },
        { name: "title", label: "Document title", required: true },
        { row: [{ name: "url", label: "Web address", type: "url", required: true }, { name: "published", label: "Publication date", type: "date" }] },
      ],
      onSubmit: async (values) => { await api(`/api/projects/${p.id}/evidence`, { method: "POST", body: values }); toast("Evidence added."); await reload(); ctx.onChange(); },
    }) }, "Add evidence"),
    h("button", { type: "button", class: "quiet", onclick: () => ask({
      title: "Edit details", intro: "Status is not editable. It follows from the evidence.",
      fields: [{ name: "title", label: "Project name", value: p.title, required: true }, { name: "owner", label: "Owner", value: p.owner },
        { name: "project_type", label: "Type", options: v.types, value: p.type }, { name: "address", label: "Address", value: p.address },
        { name: "scope", label: "Scope", value: p.scope, long: true }, { name: "note", label: "Reason for the change" }],
      onSubmit: async (values) => { await api(`/api/projects/${p.id}`, { method: "PATCH", body: values }); toast("Saved."); await reload(); ctx.onChange(); },
    }) }, "Edit details"),
    h("button", { type: "button", class: "quiet", onclick: async () => ask({
      title: "Merge a duplicate", submit: "Merge", intro: `All evidence from \u201c${p.title}\u201d will move to the project you choose.`,
      fields: [{ name: "into", label: "Merge into", required: true, options: await choices(p.id) }, { name: "note", label: "Reason", long: true }],
      onSubmit: async (values) => { await api(`/api/projects/${p.id}/merge`, { method: "POST", body: { into: Number(values.into), note: values.note || "" } }); toast("Merged."); ctx.onChange(); await reload(); },
    }) }, "Merge a duplicate")),
    p.rejected.length ? h("ul", { class: "list" }, h("li", {}, "Rejected statements"), p.rejected.map((c) => h("li", {}, h("span", {}, `${c.label}, ${when(c)}: \u201c${c.quote}\u201d `,
      h("button", { type: "button", class: "link", onclick: async () => { await api(`/api/claims/${c.id}/restore`, { method: "POST" }); await reload(); } }, "Restore"))))) : null);
}
