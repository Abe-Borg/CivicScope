import { api, ask, day, h, setEditorKey, toast } from "./lib.js";
import { load, showExplore, startExplore } from "./explore.js";
import { showProfile } from "./profile.js";
import { showFollowing, showReview, showSources } from "./pages.js";

const $ = (id) => document.getElementById(id);
const explore = $("explore"), page = $("page");
const ctx = { meta: null, onFollow: refreshUnread, onChange: async () => { await refreshMeta(); load(false); } };

async function refreshMeta() {
  const meta = ctx.meta = await api("/api/meta");
  $("region").textContent = meta.region || "";
  $("refresh").hidden = !meta.editor && !meta.key_required;
  $("refresh").textContent = meta.editor ? (meta.demo ? "Load next update" : "Refresh") : "Editor sign-in";
  $("add-project").hidden = $("review-link").hidden = !meta.editor;
  badge("reviews", meta.open_reviews);
  $("demo-note").hidden = !meta.demo;
  if (meta.demo) {
    $("demo-note").replaceChildren(h("strong", {}, "Made-up data."),
      `Alta Serena is fictional and drawn on empty land. The story has reached ${day(meta.today)}. Choose \u201cLoad next update\u201d to see new documents arrive.`);
  }
}

async function refreshUnread() {
  badge("unread", (await api("/api/follows")).unread);
}

function badge(id, n) {
  $(id).textContent = n;
  $(id).hidden = !n;
}

async function route() {
  const [name, slug] = location.hash.replace(/^#\/?/, "").split("/");
  const isMap = !name;
  explore.hidden = !isMap;
  page.hidden = isMap;
  const nav = name === "project" ? null : name || "explore";
  document.querySelectorAll("[data-nav]").forEach((a) => (a.dataset.nav === nav ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  if (isMap) { document.title = "CivicScope"; showExplore(); return; }
  const titles = { following: "Following", sources: "Sources", review: "Review" };
  document.title = `${titles[name] || "Project"} | CivicScope`;
  page.replaceChildren();
  try {
    if (name === "project" && slug) await showProfile(page, decodeURIComponent(slug), ctx);
    else if (name === "following") await showFollowing(page, ctx);
    else if (name === "sources") await showSources(page);
    else if (name === "review" && ctx.meta.editor) await showReview(page, ctx);
    else throw new Error("There is no page at that address.");
  } catch (problem) {
    page.replaceChildren(h("div", { class: "wrap" }, h("a", { class: "back", href: "#/" }, "Back to the map"), h("p", {}, problem.message)));
  }
  page.scrollTop = 0;
  $("main").focus({ preventScroll: true });
}

async function runRefresh() {
  if (!ctx.meta.editor) {
    ask({ title: "Editor sign-in", submit: "Sign in", fields: [{ name: "key", label: "Editor key", type: "password", required: true }],
      onSubmit: async ({ key }) => {
        setEditorKey(key);
        try { await api("/api/editor/check", { method: "POST" }); } catch { setEditorKey(""); throw new Error("That key is not right."); }
        await refreshMeta(); await route();
      } });
    return;
  }
  const button = $("refresh"), label = button.textContent;
  button.disabled = true;
  button.textContent = "Checking sources";
  try {
    const before = (await api("/api/refresh"))?.id || 0;
    await api("/api/refresh", { method: "POST" });
    let run;
    do {
      await new Promise((r) => setTimeout(r, ctx.meta.demo ? 300 : 1500));
      run = await api("/api/refresh");
    } while (!run || run.id <= before || run.status === "running");
    const s = run.stats;
    toast(run.status === "failed" ? "The refresh failed. See Sources for details."
      : `${s.changes ? `${s.changes} updates recorded` : "No new developments"}${s.sources_failed ? `. ${s.sources_failed} of ${s.sources_failed + s.sources_ok} sources could not be read` : ""}.`);
    await refreshMeta();
    await Promise.all([load(false), refreshUnread()]);
    if (location.hash.length > 2) await route();
  } catch (problem) {
    toast(problem.message);
  } finally {
    button.disabled = false;
    if (button.textContent === "Checking sources") button.textContent = label;
  }
}

$("refresh").addEventListener("click", runRefresh);
$("dialog").addEventListener("click", (e) => { if (e.target === $("dialog")) $("dialog").close(); });
window.addEventListener("hashchange", () => { $("dialog").close(); route(); });

try {
  await refreshMeta();
  await startExplore(ctx.meta, refreshUnread);
  await route();
  await refreshUnread();
} catch (problem) {
  $("count").textContent = problem.message;
}
