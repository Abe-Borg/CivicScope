// Small helpers. Text always enters the page as text nodes, never as HTML.

export function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === false || value === null || value === undefined) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "class") node.className = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

export function svg(inner, viewBox) {
  const doc = new DOMParser().parseFromString(
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${viewBox}" aria-hidden="true">${inner}</svg>`, "image/svg+xml");
  return document.importNode(doc.documentElement, true);
}

// Only follow web links from documents; anything else is shown as plain text.
export function link(url, text, attrs = {}) {
  const safe = /^https?:\/\//i.test(url || "");
  return safe ? h("a", { href: url, target: "_blank", rel: "noopener", ...attrs }, text) : h("span", {}, text);
}

let editorKey = sessionStorage.getItem("cs-editor-key") || "";
export function setEditorKey(value) {
  editorKey = value;
  sessionStorage.setItem("cs-editor-key", value);
}

export async function api(path, { method = "GET", body } = {}) {
  const headers = {};
  if (editorKey) headers["X-Editor-Key"] = editorKey;
  if (method !== "GET") headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw new Error("CivicScope is not responding. Check that it is still running, then try again.");
  }
  const data = await response.json().catch(() => null);
  if (response.ok) return data;
  let message = data?.detail;
  if (Array.isArray(message)) message = message.map((e) => `${e.loc?.at(-1)}: ${e.msg}`).join(". ");
  throw Object.assign(new Error(message || "Something went wrong. Try again."), { status: response.status, data });
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export function day(iso) {
  if (!iso) return "";
  if (iso.length === 10) {
    const [y, m, d] = iso.split("-").map(Number);
    return `${MONTHS[m - 1]} ${d}, ${y}`;
  }
  const t = new Date(iso);
  return `${MONTHS[t.getMonth()]} ${t.getDate()}, ${t.getFullYear()}`;
}

export const when = (e) => (e.date ? (e.date_kind === "by" ? `by ${e.date}` : e.date) : "Date not stated");
export const plural = (n, one, many = one + "s") => `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;
export const dot = (group) => h("span", { class: `dot g-${group}`, "aria-hidden": "true" });
export const mark = (state) => h("span", { class: `mark ${state}`, "aria-hidden": "true" });

let toastTimer;
export function toast(message) {
  const box = document.getElementById("toast");
  box.textContent = message;
  box.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.hidden = true; }, 5000);
}

// A dialog with a form. onSubmit gets the values; throwing an Error shows its message.
export function ask({ title, intro, fields = [], submit = "Save", onSubmit, extra }) {
  const dialog = document.getElementById("dialog");
  const error = h("p", { class: "error", role: "alert", hidden: true });
  const button = h("button", { type: "submit" }, submit);
  const form = h("form", { class: "form", method: "dialog" }, fields.map(field), extra || null, error,
    h("div", { class: "form-foot" }, h("button", { type: "button", class: "quiet", onclick: () => dialog.close() }, "Cancel"), button));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    button.disabled = true;
    error.hidden = true;
    try {
      const values = Object.fromEntries([...new FormData(form)].map(([k, v]) => [k, v.trim()]).filter(([, v]) => v !== ""));
      await onSubmit(values);
      dialog.close();
    } catch (problem) {
      error.replaceChildren(problem.node || problem.message);
      error.hidden = false;
    } finally {
      button.disabled = false;
    }
  });
  dialog.replaceChildren(h("h2", { id: "dialog-title" }, title), intro ? h("p", { class: "lede" }, intro) : "", form);
  dialog.showModal();
}

function field(f) {
  if (f.row) return h("div", { class: "pair" }, f.row.map(field));
  let input;
  if (f.options) {
    input = h("select", { name: f.name, required: f.required },
      Object.entries(f.options).map(([value, text]) => h("option", { value, selected: value === f.value }, text)));
  } else if (f.long) {
    input = h("textarea", { name: f.name, required: f.required, maxlength: f.max || 2000 }, f.value || "");
  } else {
    input = h("input", { name: f.name, type: f.type || "text", required: f.required, value: f.value ?? null, step: f.step, maxlength: f.max || 300 });
  }
  return h("label", {}, f.label, f.hint ? h("small", {}, f.hint) : null, input);
}
