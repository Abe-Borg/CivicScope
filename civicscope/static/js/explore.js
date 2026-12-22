import { api, ask, dot, h, plural, toast } from "./lib.js";

const KEY = [["planning", "Planning"], ["permitted", "Permitted"], ["construction", "Under construction"],
  ["finished", "Finished"], ["halted", "Halted"], ["unverified", "No verified status"]];
const $ = (id) => document.getElementById(id);
let map, layer, meta, projects = [], request = 0;

export function startExplore(info, onFollow) {
  meta = info;
  $("type").append(...Object.entries(meta.vocabulary.types).map(([v, t]) => h("option", { value: v }, t)));
  $("map-key").append(...KEY.filter(([g]) => meta.counts[g]).map(([g, t]) => h("li", {}, dot(g), t)));

  map = L.map("map", { center: meta.view.center, zoom: meta.view.zoom, zoomControl: false, maxZoom: 19 });
  L.control.zoom({ position: "topright" }).addTo(map);
  L.tileLayer(meta.tiles.url, { attribution: meta.tiles.attribution, maxZoom: 19 }).addTo(map);
  map.attributionControl.setPrefix(false);
  layer = L.layerGroup().addTo(map);
  map.on("zoomend", drawPins);
  map.on("moveend", () => { if ($("in-view").checked) load(false); });

  let timer;
  $("search").addEventListener("submit", (e) => { e.preventDefault(); load(true); });
  $("q").addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => load(true), 220); });
  for (const id of ["type", "group"]) $(id).addEventListener("change", () => load(true));
  $("in-view").addEventListener("change", () => load(false));
  $("follow-view").addEventListener("click", () => followSearch(onFollow));
  $("add-project").addEventListener("click", addProject);
  return load(false);
}

export function showExplore() {
  map?.invalidateSize();
}

export async function load(fit) {
  const mine = ++request;
  const params = new URLSearchParams();
  for (const id of ["q", "type", "group"]) if ($(id).value.trim()) params.set(id, $(id).value.trim());
  if ($("in-view").checked) {
    const b = map.getBounds();
    params.set("bbox", [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()].map((v) => v.toFixed(5)).join(","));
  }
  let found;
  try {
    found = await api(`/api/projects?${params}`);
  } catch (problem) {
    $("count").textContent = problem.message;
    return;
  }
  if (mine !== request) return; // a newer search has overtaken this one
  projects = found;
  drawList(params.size > 0);
  const located = projects.filter((p) => p.lat !== null);
  if (fit && located.length && params.size) {
    map.fitBounds(L.latLngBounds(located.map((p) => [p.lat, p.lon])).pad(0.15), { maxZoom: 15 });
  }
  drawPins();
}

function drawList(filtered) {
  $("count").textContent = plural(projects.length, "project") + (projects.length > 1 && !$("q").value.trim() ? ", newest milestone first" : "");
  $("follow-view").hidden = !projects.length && !filtered;
  $("results").replaceChildren(...(projects.length ? projects.map(row) : [h("li", { class: "empty" }, filtered
    ? "Nothing matches. Try fewer words, or clear the filters."
    : "No projects yet. Choose Refresh to load them from the public sources.")]));
}

function row(p) {
  return h("li", {}, h("a", { href: `#/project/${p.slug}`, "data-id": p.id, onmouseenter: () => heat(p.id, true),
    onmouseleave: () => heat(p.id, false) }, dot(p.group), h("div", {},
    h("strong", {}, p.title),
    p.facility && !p.title.includes(p.facility) ? h("div", { class: "where" }, p.facility) : null,
    h("div", { class: "state" }, p.status),
    p.next ? h("div", { class: "next" }, p.next.state === "overdue"
      ? `${p.next.label} was planned for ${p.next.date}, not confirmed` : `${p.next.label} planned for ${p.next.date}`) : null)));
}

function heat(id, on) {
  document.querySelector(`.pin[data-ids~="${id}"]`)?.classList.toggle("hot", on);
}

// Projects that would overlap on screen share one pin, so none is hidden under another.
function drawPins() {
  layer.clearLayers();
  const groups = [];
  for (const p of projects) {
    if (p.lat === null) continue;
    const at = map.latLngToLayerPoint([p.lat, p.lon]);
    const near = groups.find((g) => g.at.distanceTo(at) < 22);
    if (near) near.items.push(p); else groups.push({ at, items: [p] });
  }
  for (const { items } of groups) {
    const one = items.length === 1;
    const pin = h("div", { class: `pin ${one ? `g-${items[0].group}` : "many"}`, "data-ids": items.map((p) => p.id).join(" ") },
      one ? "" : String(items.length));
    const size = one ? 18 : 26;
    pin.style.width = pin.style.height = `${size}px`;
    const label = one ? `${items[0].title}, ${items[0].status}` : `${items.length} projects here`;
    const marker = L.marker([items[0].lat, items[0].lon], { title: label, alt: label,
      icon: L.divIcon({ html: pin, className: "", iconSize: [size, size] }) }).addTo(layer);
    if (one) marker.on("click", () => { location.hash = `#/project/${items[0].slug}`; });
    else marker.on("click", () => openGroup(items, marker));
  }
}

function openGroup(items, marker) {
  const bounds = L.latLngBounds(items.map((p) => [p.lat, p.lon]));
  const closer = Math.min(map.getBoundsZoom(bounds.pad(0.2)), 18);
  if (closer > map.getZoom() + 1 && bounds.getNorthEast().distanceTo(bounds.getSouthWest()) > 25) {
    map.fitBounds(bounds.pad(0.2), { maxZoom: 18 });
    return;
  }
  L.popup({ maxHeight: 260 }).setLatLng(marker.getLatLng()).setContent(h("ul", {}, items.map((p) =>
    h("li", {}, h("a", { href: `#/project/${p.slug}` }, p.title), h("br"), p.status)))).openOn(map);
}

function followSearch(onFollow) {
  const b = map.getBounds();
  const type = $("type").value;
  const area = h("input", { type: "checkbox", name: "area" });
  area.checked = $("in-view").checked || !type;
  ask({
    title: "Follow this search", submit: "Follow",
    intro: "You will hear about new projects and confirmed changes that match. Alerts appear under Following, with an optional feed.",
    fields: [
      { name: "type", label: "Project type", value: type, options: { "": "All types", ...meta.vocabulary.types } },
      { name: "stage", label: "Milestone", hint: "Only tell me when a project gets this far", options: {
        "": "Any meaningful change", ...Object.fromEntries(meta.vocabulary.stages.map((s) => [s.key, s.label])) } },
    ],
    extra: h("label", { class: "check" }, area, "Only in the map area shown now"),
    onSubmit: async (values) => {
      const filter = {};
      if (values.type) filter.type = values.type;
      if (values.stage) filter.stage = values.stage;
      if (area.checked) filter.bbox = [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()];
      await api("/api/follows", { method: "POST", body: { filter } });
      toast("Following. New alerts will appear under Following.");
      onFollow();
    },
  });
}

function addProject() {
  const useCentre = (event) => {
    const { lat, lng } = map.getCenter(), form = event.target.form;
    form.elements.lat.value = lat.toFixed(5);
    form.elements.lon.value = lng.toFixed(5);
  };
  ask({
    title: "Add a project", submit: "Add project",
    intro: "A new project has no status until you add evidence for it.",
    fields: [
      { name: "title", label: "Project name", required: true, max: 200 },
      { name: "facility", label: "Facility", hint: "The school, hospital or site it belongs to" },
      { name: "address", label: "Street address" },
      { name: "project_type", label: "Type", required: true, options: { "": "Choose a type", ...meta.vocabulary.types } },
      { name: "owner", label: "Owner" },
      { name: "scope", label: "What is being built", long: true },
      { row: [{ name: "lat", label: "Latitude", type: "number", step: "any" }, { name: "lon", label: "Longitude", type: "number", step: "any" }] },
    ],
    extra: h("p", { class: "lede" }, "Without a position the project is listed but has no pin. ",
      h("button", { type: "button", class: "link", onclick: useCentre }, "Use the centre of the map")),
    onSubmit: async (v) => {
      const body = { ...v, lat: v.lat ? Number(v.lat) : null, lon: v.lon ? Number(v.lon) : null };
      const save = async (force) => {
        const made = await api("/api/projects", { method: "POST", body: { ...body, force } });
        await load(false);
        location.hash = `#/project/${made.slug}`;
      };
      try {
        await save(false);
      } catch (problem) {
        if (problem.status === 409) {
          problem.node = h("span", {}, "This resembles ", problem.data.candidates.map((c) => `\u201c${c.title}\u201d`).join(" and "),
            ", which is already tracked. ", h("button", { type: "button", class: "link", onclick: async () => {
              await save(true); document.getElementById("dialog").close(); } }, "Add it anyway"));
        }
        throw problem;
      }
    },
  });
}
