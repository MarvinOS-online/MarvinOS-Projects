"use strict";

const S = { tree: [], flat: [], active: null, problems: [], status: null, actions: null, route: {}, onEvent: null, gen: 0 };
const main = document.getElementById("main");
const TABS = [["overview", "Overview"], ["files", "Files"], ["create", "Create"], ["settings", "Settings"]];

function go(pid, tab = "overview", arg = "") {
  const hash = pid ? `#/p/${pid}/${tab}${arg ? "/" + encodeURIComponent(arg) : ""}` : "#/";
  if (location.hash === hash) render(); else location.hash = hash;
}
function parseRoute() {
  const m = location.hash.match(/^#\/p\/(p_[0-9a-f]+)\/(\w+)(?:\/(.*))?$/);
  if (!m) return {};
  let arg = "";
  try { arg = m[3] ? decodeURIComponent(m[3]) : ""; } catch (e) { arg = ""; }
  return { pid: m[1], tab: m[2], arg };
}
const find = (pid) => S.flat.find((p) => p.id === pid);

async function loadTree() {
  const d = await get("/tree", { archived: document.getElementById("show-archived").checked ? "true" : "" });
  S.tree = d.tree; S.active = d.active; S.problems = d.problems;
  S.flat = [];
  const walk = (n) => { S.flat.push(n); n.children.forEach(walk); };
  S.tree.forEach(walk);
  drawTree();
}
function drawTree() {
  const sw = document.getElementById("switcher");
  fill(sw, h("option", { value: "" }, "No project"),
    S.flat.filter((p) => !p.archived).map((p) => h("option", { value: p.id }, crumb(p))));
  sw.value = S.active || "";
  const node = (p) => h("li", {},
    h("a", { href: `#/p/${p.id}/overview`, class: (S.route.pid === p.id ? "current " : "") + (p.archived ? "archived" : "") },
      h("span", {}, p.name), p.id === S.active ? h("span", { class: "dot" }, "● active") : null),
    p.children.length ? h("ul", {}, p.children.map(node)) : null);
  fill(document.getElementById("tree"), S.tree.length ? h("ul", {}, S.tree.map(node)) : h("p", { class: "muted pad" }, "No projects yet."));
}
async function setActive(pid) {
  await api("PUT", "/active", { project_id: pid || null });
  await loadTree();
  render();
}

async function newProject(parent) {
  const { templates } = await get("/templates");
  const name = text("", { required: true, maxlength: 80, placeholder: "Summer Launch" });
  const desc = text("", { maxlength: 500 });
  const tpl = select(templates.map((t) => [t.id, t.name]), "blank");
  const hint = h("span", { class: "hint" }, templates[0].description);
  tpl.onchange = () => { hint.textContent = templates.find((t) => t.id === tpl.value).description; };
  const act = h("input", { type: "checkbox", checked: !S.active });
  const p = await dialog(parent ? `New sub-project in ${parent.name}` : "New project",
    [field("Name", name), field("Description", desc), h("label", { class: "field" }, h("span", { class: "label" }, "Template"), tpl, hint),
      h("label", { class: "check" }, act, "Make this my active project")],
    () => post("/items", { name: name.value, description: desc.value, template: tpl.value, parent_id: parent ? parent.id : null, activate: act.checked }),
    { ok: "Create" });
  if (p) { await loadTree(); go(p.id); }
}
async function adopt() {
  const path = text("~/Projects/", { required: true });
  const p = await dialog("Add an existing folder",
    field("Folder", path, "The folder stays where it is. Nothing inside is moved or renamed."),
    () => post("/adopt", { path: path.value }), { ok: "Add" });
  if (p) { await loadTree(); go(p.id); }
}

function problems() {
  return S.problems.map((pr) => h("div", { class: "note warn" }, h("strong", {}, pr.detail), h("div", {}, pr.path),
    pr.kind === "duplicate" ? btn("Give this copy its own identity", async () => {
      const p = await post("/duplicates/resolve", { path: pr.path }); await loadTree(); go(p.id);
    }, "small") : null,
    pr.kind === "missing" ? btn("Look for it again", async () => { await post("/rescan", { deep: true }); await loadTree(); render(); }, "small") : null));
}

async function openChat(p) {
  if (MP.desktop) { const r = await hostCall({ op: "open-chat", project_id: p.id }); if (r.error) throw new Error(r.error); return; }
  if (S.status && S.status.features.includes("chat")) {
    if (window.parent !== window) window.parent.postMessage({ type: "marvinos-projects:open-chat", project_id: p.id }, location.origin);
    else location.href = `${MP.config.console_url || "/"}?view=chat&project_id=${encodeURIComponent(p.id)}`;
    return;
  }
  await dialog("Open in Chat", h("p", {}, "Chat in the Web Console cannot open a project yet. This needs an update to MarvinOS. You can still use Create here to ask about this project's files."));
}
async function openFolder(p, path = "") {
  if (MP.desktop) { const r = await hostCall({ op: "open-folder", project_id: p.id, path }); if (r.error) throw new Error(r.error); return; }
  go(p.id, "files", path);
}

async function render() {
  const gen = ++S.gen;
  S.route = parseRoute();
  S.onEvent = null;
  MP.blobs.splice(0).forEach((u) => URL.revokeObjectURL(u));
  drawTree();
  const { pid, tab, arg } = S.route;
  if (!pid) {
    if (S.active) return location.replace(`#/p/${S.active}/overview`);
    return fill(main, problems(), S.flat.length
      ? empty("Choose a project", "Pick a project on the left, or start a new one.", btn("New project", () => newProject(), "primary"))
      : empty("Start your first project", "A project keeps the documents, images, audio, and notes for one piece of work in a single folder.",
        btn("New project", () => newProject(), "primary"), btn("Add existing folder", adopt)));
  }
  if (!main.dataset.pid || main.dataset.pid !== pid) fill(main, loading());
  main.dataset.pid = pid;
  let p;
  try { p = await get(item(pid)); }
  catch (e) {
    if (gen !== S.gen) return;
    if (e.status === 404) return fill(main, empty("Project not found", "It may have been moved or removed.", h("a", { class: "button", href: "#/" }, "Back")));
    return offline(e);
  }
  if (gen !== S.gen) return;
  const body = h("div", {}, loading());
  const tabs = TABS.filter(([t]) => MP.views[t]);
  fill(main, problems(),
    h("div", { class: "hint" }, p.breadcrumb.slice(0, -1).map((b) => [h("a", { href: `#/p/${b.id}/overview` }, b.name), " / "])),
    h("div", { class: "row between" }, h("h1", {}, p.name),
      h("div", { class: "row" },
        p.archived ? btn("Restore", async () => { await post(item(pid, "/restore")); await loadTree(); render(); }, "primary")
          : S.active === pid ? btn("Stop working here", () => setActive(null), "", { title: "Clear the active project" })
            : btn("Make active", () => setActive(pid), "primary"),
        p.archived ? null : btn("Open in Chat", () => openChat(p)),
        btn("Open folder", () => openFolder(p)))),
    p.description ? h("p", { class: "muted" }, p.description) : null,
    p.archived ? h("div", { class: "note warn" }, "This project is archived. Restore it to make changes.") : null,
    h("nav", { class: "tabs", "aria-label": "Project sections" }, tabs.map(([t, l]) => h("a", { href: `#/p/${pid}/${t}`, class: t === tab ? "current" : "" }, l))),
    body);
  try {
    const view = await (MP.views[tab] || MP.views.overview)(p, arg);
    if (gen === S.gen) fill(body, view);
  } catch (e) {
    if (gen === S.gen) fill(body, h("div", { class: "note bad" }, e.message, " ", btn("Try again", render, "small")));
  }
}

function fileRow(p, f, onPick) {
  return h("li", {}, h("span", { class: "kind" }, f.kind),
    h("div", { class: "main" }, h("button", { class: "link", onclick: () => (onPick ? onPick(f) : go(p.id, "files", f.path)) }, onPick ? f.name : f.path)),
    h("span", { class: "hint" }, f.type === "folder" ? "" : `${bytes(f.size)} · ${when(f.modified)}`));
}

MP.views.overview = async (p) => {
  const [brief, recent] = await Promise.all([get(item(p.id, "/brief")), get(item(p.id, "/files/recent"), { limit: 8 })]);
  const box = h("section", { class: "card" });
  let cur = brief;
  const show = () => fill(box,
    h("div", { class: "row between" }, h("h2", {}, "Brief"), p.archived ? null : h("div", { class: "row" }, btn("Add decision", decide, "small"), btn("Edit", edit, "small"))),
    cur.text ? h("div", { class: "pre" }, cur.text) : h("p", { class: "muted" }, "Describe the goals, audience, and style. Chat and every tool follow this brief."),
    cur.truncated ? h("p", { class: "hint" }, "The brief is long, so tools see a shortened version.") : null,
    p.parent_id && cur.effective ? h("details", {}, h("summary", {}, "What tools see, including parent projects"), h("div", { class: "pre" }, cur.effective)) : null);
  const edit = () => {
    const t = area(cur.text, { rows: 14, "aria-label": "Brief" });
    fill(box, h("h2", {}, "Brief"), t, h("div", { class: "row end" }, btn("Cancel", show),
      btn("Save brief", async () => { cur = await api("PUT", item(p.id, "/brief"), { text: t.value, hash: cur.hash }); show(); toast("Brief saved"); }, "primary")));
    t.focus();
  };
  const decide = async () => {
    const t = area("", { rows: 3, maxlength: 1000, required: true });
    const r = await dialog("Add a decision to the brief", field("Decision", t, "This exact text is added under Decisions."),
      () => post(item(p.id, "/brief/decisions"), { text: t.value, approved: true }), { ok: "Add to brief" });
    if (r) { cur = r; show(); }
  };
  show();
  const files = h("div");
  const drawFiles = (d) => fill(files, d.files.length ? h("ul", { class: "list" }, d.files.map((f) => fileRow(p, f)))
    : h("p", { class: "muted" }, "Nothing here yet. Files you add or create will appear here."));
  drawFiles(recent);
  S.onEvent = (evs) => { if (evs.some((e) => e.type === "asset.added")) get(item(p.id, "/files/recent"), { limit: 8 }).then(drawFiles, () => {}); };
  const kids = p.children.map(find).filter(Boolean);
  const max = (S.status && S.status.limits.max_depth) || 4;
  return h("div", { class: "grid" }, box, h("div", { class: "stack" },
    h("section", { class: "card" }, h("h2", {}, "Recent files"), files),
    h("section", { class: "card spaced" }, h("div", { class: "row between" }, h("h2", {}, "Sub-projects"),
      !p.archived && p.depth < max ? btn("New sub-project", () => newProject(p), "small") : null),
      kids.length ? h("ul", { class: "list" }, kids.map((k) => h("li", {}, h("a", { href: `#/p/${k.id}/overview` }, k.name))))
        : h("p", { class: "muted" }, p.depth < max ? "Sub-projects inherit this project's settings and brief." : "Projects cannot be nested any deeper."))));
};

/* ---------- files ---------- */
const parentOf = (path) => {
  const parts = path.split("/");
  if (path.startsWith("@shared/") && parts.length <= 3) return "";
  return parts.slice(0, -1).join("/");
};
function readB64(file) {
  return new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(r.result.split(",")[1] || ""); r.onerror = () => rej(new Error("Could not read that file")); r.readAsDataURL(file); });
}

MP.views.files = async (p, arg) => {
  let folder = arg || "", picked = null, listing;
  try { listing = await get(item(p.id, "/files"), { path: folder }); }
  catch (e) {
    if (!folder) throw e;
    picked = folder; folder = parentOf(folder);
    listing = await get(item(p.id, "/files"), { path: folder });
  }
  const left = h("section", { class: "card" }), right = h("section", { class: "card sticky preview" });
  const showFile = async (path) => {
    picked = path;
    fill(right, loading());
    try { fill(right, await previewPane(p, path)); } catch (e) { fill(right, h("p", { class: "error" }, e.message)); }
  };
  const open = async (path) => { listing = await get(item(p.id, "/files"), { path }); folder = path; draw(); };
  const writable = () => !p.archived && !folder.startsWith("@shared/") && !/^(Subprojects|Workflows)(\/|$)/.test(folder);
  const upload = async (files) => {
    for (const f of files) {
      if (f.size > 32 * 1024 * 1024) { toast(`${f.name} is larger than 32 MB. Use "Copy from home folder".`, "error"); continue; }
      await post(item(p.id, "/files/upload"), { name: f.name, content_base64: await readB64(f), folder: folder || null });
    }
    toast("Added to the project"); await open(folder);
  };
  const importPath = async () => {
    const src = text("~/", { required: true });
    const r = await dialog("Copy a file from your home folder", field("File", src, "The original stays where it is."),
      () => post(item(p.id, "/files/import"), { source: src.value, folder: folder || null }), { ok: "Copy" });
    if (r) { await open(folder); showFile(r.path); }
  };
  const note = async () => {
    const t = text("", { required: true, maxlength: 200 }), b = area("", { rows: 8, required: true });
    const r = await dialog("New note", [field("Title", t), field("Text", b)], () => post(item(p.id, "/save"), { title: t.value, text: b.value }));
    if (r) { await open("Notes"); showFile(r.path); }
  };
  const history = async () => {
    const q = text("", { placeholder: "Search by name or prompt", "aria-label": "Search history", class: "grow" });
    const out = h("div");
    const load = async () => {
      const d = await get(item(p.id, "/assets"), { q: q.value });
      fill(out, d.assets.length ? h("ul", { class: "list" }, d.assets.map((a) => h("li", {},
        h("div", { class: "main" }, a.status === "missing" || a.status === "replaced" ? a.path : h("button", { class: "link", onclick: () => showFile(a.path) }, a.path),
          h("div", { class: "hint" }, `${a.origin} · ${when(a.created_at)}${a.prompt ? " · " + a.prompt.slice(0, 80) : ""}`)),
        a.status !== "present" ? h("span", { class: "badge warnb" }, a.status) : null))) : h("p", { class: "muted" }, "No matching records."));
    };
    await load();
    fill(left, h("div", { class: "row between" }, h("h2", {}, "History"), btn("Back to files", draw, "small")),
      h("form", { class: "row", onsubmit: (e) => { e.preventDefault(); attempt(load); } }, q, h("button", {}, "Search")), out);
  };
  const draw = () => {
    const picker = h("input", { type: "file", multiple: true, hidden: true, onchange: () => attempt(() => upload([...picker.files])) });
    const shown = folder.replace(/^@shared\/[^/]+\//, "Parent: ");
    fill(left,
      h("div", { class: "row between" }, h("h2", {}, shown || "All files"),
        h("div", { class: "row" }, folder ? btn("Up", () => open(parentOf(folder)), "small") : null, btn("History", history, "small"),
          MP.desktop && !folder.startsWith("@shared/") ? btn("Show in Files", () => openFolder(p, folder), "small") : null)),
      writable() ? h("div", { class: "row" }, picker, btn("Add files", () => picker.click(), "small"), btn("Copy from home folder", importPath, "small"), btn("New note", note, "small")) : null,
      listing.entries.length || listing.shared.length ? h("ul", { class: "list" },
        listing.entries.map((f) => fileRow(p, f, (x) => (x.type === "folder" ? attempt(() => open(x.path)) : showFile(x.path)))),
        listing.shared.map((s) => fileRow(p, { ...s, kind: "shared", type: "folder" }, (x) => attempt(() => open(x.path)))))
        : h("p", { class: "muted" }, "This folder is empty."));
  };
  left.addEventListener("dragover", (e) => e.preventDefault());
  left.addEventListener("drop", (e) => { e.preventDefault(); if (writable() && e.dataTransfer.files.length) attempt(() => upload([...e.dataTransfer.files])); });
  draw();
  fill(right, h("p", { class: "muted" }, "Choose a file to preview it and see where it came from."));
  if (picked) showFile(picked);
  return h("div", { class: "split" }, left, right);
};

function media(pid, path, kind) {
  const src = fileUrl(pid, path);
  if (kind === "image") return h("img", { src, alt: path });
  if (kind !== "audio" && kind !== "video") return null;
  if (!MP.desktop) return h(kind, { src, controls: true, preload: "metadata" });
  // WebKitGTK plays media from a private scheme only through a blob.
  const load = btn(kind === "audio" ? "▶ Load audio" : "▶ Load video", async () => {
    const r = await fetch(src);
    if (!r.ok) throw new Error("Could not load this file.");
    const url = URL.createObjectURL(await r.blob());
    MP.blobs.push(url);
    load.replaceWith(h(kind, { src: url, controls: true, autoplay: true }));
  }, "small");
  return load;
}
MP.blobs = [];
function kindOf(path) {
  const e = (String(path).split(".").pop() || "").toLowerCase();
  if (/^(png|jpe?g|gif|webp|bmp)$/.test(e)) return "image";
  if (/^(wav|mp3|ogg|oga|opus|flac|m4a)$/.test(e)) return "audio";
  if (/^(mp4|webm)$/.test(e)) return "video";
  return "";
}

async function previewPane(p, path) {
  const d = await get(item(p.id, "/files/preview"), { path });
  const a = d.asset;
  const row = (k, v) => (v === null || v === undefined || v === "" ? null : [h("dt", {}, k), h("dd", {}, v)]);
  const own = d.project_id === p.id;
  const link = (x) => (own ? h("button", { class: "link", onclick: () => go(p.id, "files", x) }, x) : x);
  return [
    h("div", { class: "row between" }, h("h2", {}, d.name),
      MP.desktop ? btn("Open", async () => { const r = await hostCall({ op: "open-file", project_id: p.id, path }); if (r.error) throw new Error(r.error); }, "small")
        : h("a", { class: "button", href: fileUrl(p.id, path, true), download: d.name }, "Download")),
    h("p", { class: "hint" }, `${bytes(d.size)} · ${when(d.modified)}`),
    d.inline ? media(p.id, path, d.kind) : d.text !== null ? [h("pre", { class: "code" }, d.text || "(empty)"), d.truncated ? h("p", { class: "hint" }, "Preview shortened.") : null]
      : h("p", { class: "muted" }, "No preview for this kind of file."),
    a ? [h("h3", { class: "spaced" }, "About this file"),
      h("dl", {}, row("Origin", a.origin), row("Action", a.action), row("Created", when(a.created_at)), row("Prompt", a.prompt),
        row("Model", a.model), row("Seed", a.seed), row("Workflow", a.workflow_id && `${a.workflow_id} / ${a.step_id}`),
        row("Status", a.status !== "present" ? a.status : ""), row("Moved from", a.moved_from),
        a.sources && a.sources.length ? row("Made from", a.sources.map((s) => h("div", {}, s.startsWith("~") ? s : link(s)))) : null,
        a.run_id && MP.views.runs ? row("Run", h("a", { href: `#/p/${d.project_id}/runs/${a.run_id}` }, "View run")) : null),
      a.web_sources && a.web_sources.length ? [h("h3", {}, "Web sources"), h("ul", {}, a.web_sources.map((s) => h("li", {},
        /^https?:\/\//i.test(s.url) ? h("a", { href: s.url, target: "_blank", rel: "noopener noreferrer" }, s.title || s.url) : s.url,
        h("span", { class: "hint" }, ` ${[s.source_name, s.source_tier, when(s.retrieved_at)].filter(Boolean).join(" · ")}`))))] : null,
      a.history.length ? [h("h3", {}, "Earlier versions"), h("ul", {}, a.history.map((x) => h("li", {}, link(x.path), h("span", { class: "hint" }, ` ${x.action}`))))] : null,
      a.derived.length ? [h("h3", {}, "Used to make"), h("ul", {}, a.derived.map((x) => h("li", {}, link(x.path))))] : null,
      own && !p.archived && a.action && a.origin !== "import" && !a.action.startsWith("save.") && a.action !== "note"
        ? btn("Make another like this", async () => { MP.prefill = await get(item(p.id, `/assets/${a.id}/again`)); go(p.id, "create"); }) : null]
      : h("p", { class: "hint" }, "No history is recorded for this file."),
  ];
}

/* ---------- schema forms ---------- */
function unwrap(s) {
  s = s || {};
  const u = s.anyOf || s.oneOf;
  if (u) { const o = u.filter((b) => b.type !== "null"); if (o.length === 1) return { ...s, ...o[0], anyOf: undefined, oneOf: undefined }; }
  return s;
}
const isFile = (s) => unwrap(s).format === "project-file";
const labelOf = (k, s) => (s && s.title) || (k[0].toUpperCase() + k.slice(1)).replace(/_/g, " ");

async function loadActions(refresh) {
  if (!S.actions || refresh) S.actions = await get("/actions", { refresh: refresh ? "1" : "" });
  return S.actions;
}

/* One input for a schema. Returns {el, get, set}. */
function control(key, schema, value) {
  const s = unwrap(schema);
  const label = labelOf(key, s);
  const ph = s.default !== undefined && s.default !== null && s.default !== "" ? String(s.default) : "";
  let el, read, write;
  if (s.enum) {
    el = select([["", ph ? `Default (${ph})` : "Choose…"], ...s.enum.map((v) => [String(v), String(v)])], "", { "aria-label": label });
    read = () => (el.value === "" ? undefined : s.enum.find((v) => String(v) === el.value));
    write = (v) => { el.value = v === undefined || v === null ? "" : String(v); };
  } else if (s.type === "boolean") {
    el = select([["", ph ? `Default (${ph})` : "Default"], ["true", "Yes"], ["false", "No"]], "", { "aria-label": label });
    read = () => (el.value === "" ? undefined : el.value === "true");
    write = (v) => { el.value = v === undefined || v === null ? "" : String(v); };
  } else if (s.type === "integer" || s.type === "number") {
    el = h("input", { type: "number", min: s.minimum, max: s.maximum, step: s.type === "integer" ? 1 : "any", placeholder: ph, "aria-label": label });
    read = () => (el.value === "" ? undefined : Number(el.value));
    write = (v) => { el.value = v ?? ""; };
  } else if (s.type === "string") {
    const long = s["x-multiline"] || (s.maxLength || 0) > 2000 && !isFile(s);
    el = long ? area("", { rows: 3, placeholder: ph, "aria-label": label }) : text("", { placeholder: isFile(s) ? "Folder/file.ext" : ph, "aria-label": label, list: isFile(s) ? "known-files" : null });
    read = () => (el.value === "" ? undefined : el.value);
    write = (v) => { el.value = v ?? ""; };
  } else if (s.type === "array" && unwrap(s.items).type === "string") {
    el = area("", { rows: 3, placeholder: "One per line", "aria-label": label });
    read = () => { const v = el.value.split("\n").map((x) => x.trim()).filter(Boolean); return v.length ? v : undefined; };
    write = (v) => { el.value = Array.isArray(v) ? v.join("\n") : ""; };
  } else {
    el = area("", { rows: 4, class: "code", placeholder: "JSON", "aria-label": label });
    read = () => { if (!el.value.trim()) return undefined; try { return JSON.parse(el.value); } catch (e) { throw new Error(`${label} is not valid JSON`); } };
    write = (v) => { el.value = v === undefined ? "" : JSON.stringify(v, null, 2); };
  }
  write(value);
  return { el, get: read, set: write, label, hint: s.description, schema: s };
}

function schemaForm(schema, values = {}, wrap) {
  const props = schema.properties || {}, req = schema.required || [];
  const ctls = {};
  const keys = [...req.filter((k) => k in props), ...Object.keys(props).filter((k) => !req.includes(k))];
  const mk = (k) => {
    let c = control(k, props[k], values[k]);
    if (wrap) c = wrap(k, c, values[k]);
    ctls[k] = c;
    return h("div", { class: "field" }, h("span", { class: "label" }, c.label + (req.includes(k) ? " *" : "")), c.el, c.hint ? h("span", { class: "hint" }, c.hint) : null);
  };
  const main_ = keys.filter((k, i) => req.includes(k) || i < 4 || values[k] !== undefined);
  const more = keys.filter((k) => !main_.includes(k));
  const el = h("div", {}, main_.map(mk), more.length ? h("details", {}, h("summary", {}, "More options"), more.map(mk)) : null);
  return { el, get: () => { const o = {}; for (const k of keys) { const v = ctls[k].get(); if (v !== undefined) o[k] = v; } return o; } };
}

async function knownFiles(p) {
  const d = await get(item(p.id, "/files/recent"), { limit: 100 });
  return h("datalist", { id: "known-files" }, d.files.map((f) => h("option", { value: f.path })));
}

function actionPicker(actions, value, attrs = {}) {
  const groups = {};
  for (const a of actions) (groups[a.id.includes(".") ? a.id.split(".")[0] : "built-in"] ||= []).push(a);
  const s = h("select", attrs, Object.entries(groups).map(([g, list]) => h("optgroup", { label: g },
    list.map((a) => h("option", { value: a.id }, a.title + (a.available ? "" : " (unavailable)"))))));
  if (value) s.value = value;
  return s;
}

function outputView(p, out) {
  if (!out) return null;
  const files = out.files && out.files.length ? out.files : out.file ? [out.file] : [];
  return h("div", { class: "preview" },
    out.text ? h("div", { class: "pre" }, out.text) : null,
    out.summary ? h("p", {}, out.summary) : null,
    out.count === 0 ? h("p", { class: "muted" }, "Nothing found.") : null,
    files.map((f) => h("div", {}, media(p.id, f, kindOf(f)), h("div", {}, h("button", { class: "link", onclick: () => go(p.id, "files", f) }, f)))));
}

async function withConsent(fn) {
  const extra = {};
  for (;;) {
    try { return await fn(extra); } catch (e) {
      if (e.status !== 428) throw e;
      const k = /web/i.test(e.message) && !extra.web_confirmed ? "web_confirmed" : "consent";
      if (extra[k]) throw e;
      if (!(await confirmBox("Approval needed", e.message + ". Continue?", "Allow once"))) return null;
      extra[k] = true;
    }
  }
}

MP.views.create = async (p) => {
  const [reg, dl] = await Promise.all([loadActions(), knownFiles(p)]);
  const actions = reg.actions.filter((a) => a.id.includes("."));
  const pre = MP.prefill; MP.prefill = null;
  const first = (pre && pre.action) || (actions.find((a) => a.id === "files.ask" && a.available) || actions.find((a) => a.available) || actions[0]).id;
  const pick = actionPicker(actions, first);
  const box = h("div"), result = h("section", { class: "card" }, h("h2", {}, "Result"), h("p", { class: "muted" }, "Results appear here and are saved in this project."));
  const draw = (vals) => {
    const a = actions.find((x) => x.id === pick.value);
    if (!a) return fill(box, h("p", { class: "error" }, "That action is not available here."));
    if (!a.available) return fill(box, h("div", { class: "note warn" }, `${a.title} is not available. ${a.reason}`));
    const form = schemaForm(a.input_schema, vals || {});
    fill(box, h("p", { class: "muted" }, a.description), form.el, btn("Run", async () => {
      const params = form.get();
      const r = await withConsent((extra) => post(item(p.id, `/actions/${a.id}`), { params, ...extra }));
      if (r) follow(r);
    }, "primary", { disabled: p.archived }));
  };
  const follow = async (r) => {
    const gen = S.gen;
    for (;;) {
      if (gen !== S.gen) return;
      const st = r.steps[0] || {};
      fill(result, h("div", { class: "row between" }, h("h2", {}, r.name), badge(r.state)),
        r.error ? h("p", { class: "error" }, r.error) : null, outputView(p, st.outputs),
        MP.runControls ? MP.runControls(r, () => attempt(async () => follow(await get(`/runs/${r.id}`)))) : null);
      if (["succeeded", "failed", "cancelled", "interrupted"].includes(r.state)) return;
      await new Promise((res) => setTimeout(res, 800));
      try { r = await get(`/runs/${r.id}`); } catch (e) { return fill(result, h("p", { class: "error" }, e.message)); }
    }
  };
  pick.onchange = () => draw();
  draw(pre && pre.params);
  return [dl, reg.adapter === "none" ? h("div", { class: "note warn" }, "MarvinOS tools are not reachable right now. ", btn("Check again", async () => { await loadActions(true); render(); }, "small")) : null,
    h("div", { class: "split" }, h("section", { class: "card" }, field("What to do", pick), box), result)];
};

/* ---------- settings ---------- */
const SETTINGS = {
  chat_model: ["Chat model", "The model Chat and writing steps use."],
  search_scope: ["Search scope", "Which files search covers. Everywhere applies to Chat only."],
  web_policy: ["Web access", "Whether tools may search the web. Sub-projects can only be stricter."],
  generated_as_sources: ["Use generated files as sources", "Let answers draw on files that tools created."],
  image_size: ["Image size", "Width and height in pixels, such as 1024x1024."],
  music_duration: ["Music length", "Seconds, from 5 to 60."],
  office_format: ["Document format", "Format for new documents, sheets, and slides."],
  voice: ["Voice", "Voice for spoken audio."],
};
const CHOICE = { project: "This project and its sub-projects", own: "Only this project's own files", everywhere: "Everywhere",
  allow: "Allow", ask: "Ask first", never: "Never", odf: "OpenDocument (odt, ods, odp)", ooxml: "Microsoft Office (docx, xlsx, pptx)" };
const showVal = (v) => (v === true ? "Yes" : v === false ? "No" : v === "" ? "System default" : CHOICE[v] || String(v));

MP.views.settings = async (p) => {
  const [status, opts] = await Promise.all([S.status || get("/status"), get("/options").catch(() => ({ chat_models: [], voices: [] }))]);
  let cur = p;
  const box = h("section", { class: "card" });
  const save = async (k, v) => {
    try { cur = await api("PATCH", item(p.id), { settings: { [k]: v }, revision: cur.revision }); toast("Setting saved"); }
    finally { draw(); }
  };
  const draw = () => fill(box, h("h2", {}, "Settings"), Object.entries(SETTINGS).map(([k, [label, hint]]) => {
    const e = cur.effective_settings[k], own = k in cur.settings;
    let input;
    const choices = status.choices[k] || (k === "generated_as_sources" ? [true, false] : null);
    const listed = k === "chat_model" ? opts.chat_models : k === "voice" ? opts.voices : null;
    if (choices || listed) {
      let o = choices ? choices.map((c) => [String(c), showVal(c)]) : [["", "System default"], ...listed.map((c) => [c.id, c.label])];
      if (!o.some(([v]) => v === String(e.value))) o = [...o, [String(e.value), String(e.value)]];
      input = select(o, String(e.value), { "aria-label": label, disabled: cur.archived,
        onchange: () => attempt(() => save(k, k === "generated_as_sources" ? input.value === "true" : input.value)) });
    } else {
      input = h("input", { type: k === "music_duration" ? "number" : "text", min: 5, max: 60, value: e.value, "aria-label": label, disabled: cur.archived,
        onchange: () => attempt(() => save(k, k === "music_duration" ? Number(input.value) : input.value.trim())) });
    }
    const src = own && e.source === cur.id ? "Set here" : e.source === "default" ? "Default" : `Inherited from ${e.source_name}`;
    return h("div", { class: "setting" }, h("div", {}, h("div", { class: "label" }, label), h("div", { class: "hint" }, hint)),
      h("div", {}, input, h("div", { class: "row between hint" }, h("span", {}, src),
        own && !cur.archived ? btn(cur.parent_id ? "Inherit" : "Reset", () => save(k, null), "link") : null)));
  }));
  draw();
  const ask = async (title, label, val, fn, ok) => {
    const t = text(val, { required: true });
    if (await dialog(title, field(label, t), () => fn(t.value), { ok })) { await loadTree(); render(); }
  };
  const inside = new Set([p.id]);
  for (const x of S.flat) if (x.breadcrumb.some((b) => b.id === p.id)) inside.add(x.id);
  const move = async () => {
    const s = select([["", "Top level"], ...S.flat.filter((x) => !inside.has(x.id) && !x.archived).map((x) => [x.id, crumb(x)])], p.parent_id || "");
    if (await dialog("Move project", field("Move into", s, "The folder and everything in it moves."), () => post(item(p.id, "/move"), { parent_id: s.value || null }), { ok: "Move" })) { await loadTree(); render(); }
  };
  const gone = async () => { await loadTree(); go(null); };
  return [box, h("section", { class: "card" }, h("h2", {}, "Manage"), h("p", { class: "hint" }, p.root), h("div", { class: "row" },
    p.archived ? null : [btn("Rename", () => ask("Rename project", "Name", p.name, (name) => post(item(p.id, "/rename"), { name }), "Rename")),
      btn("Edit description", () => ask("Description", "Description", p.description, (description) => api("PATCH", item(p.id), { description }), "Save")),
      btn("Move", move),
      btn("Archive", async () => { await post(item(p.id, "/archive")); toast("Archived. Turn on Show archived to find it."); await gone(); })],
    btn("Remove from list", async () => { if (await confirmBox("Remove from list", `The files stay in ${p.root}. You can add the folder again later.`, "Remove")) { await post(item(p.id, "/remove")); await gone(); } }),
    btn("Move to Trash", async () => {
      const t = text("", { required: true });
      if (await dialog("Move to Trash", field(`Type "${p.name}" to move this folder and everything in it to the Trash`, t),
        () => post(item(p.id, "/trash"), { confirm: t.value }), { ok: "Move to Trash", danger: true })) await gone();
    }, "danger")))];
};

/* ---------- startup ---------- */
function offline(e) {
  main.dataset.pid = "";
  fill(main, empty("MarvinOS Projects is not available",
    e.status === 503 || e.status === 0 || e.status === 502 || e.status === 404
      ? `The Projects service could not be reached. Your files are safe. ${e.status === 404 ? "This version of MarvinOS may not support Projects yet." : e.message}`
      : e.message, btn("Try again", boot, "primary")));
}

let polling = false;
async function poll() {
  if (polling) return;
  polling = true;
  let next;
  for (;;) {
    try {
      const d = await get("/events", next === undefined ? {} : { after: next, wait: 25 });
      next = d.next;
      const evs = d.events || [];
      if (d.reset || evs.some((e) => e.type === "active.changed" || e.type.startsWith("project."))) {
        const before = S.active;
        await loadTree();
        if (d.reset || before !== S.active || evs.some((e) => e.type === "project.removed" || e.type === "project.created")) {
          if (!document.querySelector("dialog") && !(S.route.tab === "workflows" || S.route.tab === "create")) render();
        }
      }
      if (evs.length && S.onEvent) S.onEvent(evs);
    } catch (e) { await new Promise((r) => setTimeout(r, 4000)); }
  }
}

async function boot() {
  try {
    if (bridge) MP.config = { host: "desktop" };
    else {
      try { const r = await fetch("config.json", { credentials: "same-origin" }); if (r.ok) Object.assign(MP.config, await r.json()); } catch (e) { /* defaults */ }
    }
    await loadTree();
    get("/status").then((s) => { S.status = s; }, () => {});
    await render();
    poll();
  } catch (e) { offline(e); }
}
document.getElementById("new-project").onclick = () => attempt(() => newProject());
document.getElementById("adopt").onclick = () => attempt(adopt);
document.getElementById("switcher").onchange = (e) => attempt(async () => { const v = e.target.value; await api("PUT", "/active", { project_id: v || null }); await loadTree(); if (v) go(v); else render(); });
document.getElementById("show-archived").onchange = () => attempt(loadTree);
window.addEventListener("hashchange", render);
window.addEventListener("DOMContentLoaded", boot);
