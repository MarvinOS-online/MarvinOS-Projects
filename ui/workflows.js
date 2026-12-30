"use strict";
/* Workflow list, editor, and run views. */

TABS.splice(3, 0, ["workflows", "Workflows"], ["runs", "Runs"]);

const REF_RE = /\$\{[^{}]+\}/;
const FINAL = ["succeeded", "failed", "cancelled"];
const INPUT_TYPES = [["string", "Short text"], ["text", "Long text"], ["file", "File"], ["integer", "Whole number"],
  ["number", "Number"], ["boolean", "Yes or no"], ["list", "List"]];
const OPS = [["not_empty", "is not empty"], ["empty", "is empty"], ["eq", "equals"], ["ne", "does not equal"],
  ["gt", "is more than"], ["gte", "is at least"], ["lt", "is less than"], ["lte", "is at most"],
  ["contains", "contains"], ["not_contains", "does not contain"]];
const NEEDS = { web: "Asks before using the web", consent: "Asks for approval", review: "Waits for your review" };

const slugId = (s) => (s.toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^[-_]+|-+$/g, "").slice(0, 50) || "workflow");
const keyId = (s) => { let k = s.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 24); return /^[a-z]/.test(k) ? k : "s_" + k; };
const unique = (base, taken) => { let k = base, n = 2; while (taken.includes(k)) k = `${base}_${n++}`; return k; };

function errorList(errors, warnings = []) {
  const li = (e) => h("li", {}, e.path ? h("strong", {}, prettyPath(e.path) + ": ") : null, e.message);
  return [errors.length ? h("div", { class: "note bad", role: "alert" }, "Fix these first:", h("ul", {}, errors.map(li))) : null,
    warnings.length ? h("div", { class: "note warn" }, h("ul", {}, warnings.map(li))) : null];
}
function prettyPath(p) {
  return p.replace(/steps\[(\d+)\]/g, (_, i) => `Step ${+i + 1}`).replace(/\.params\./, ", ").replace(/^inputs\./, "Input ").replace(/\./g, " › ");
}
function planView(d) {
  return [errorList(d.errors, d.warnings), d.plan.length ? h("ol", {}, d.plan.map((s) => h("li", {}, h("strong", {}, s.title),
    h("div", { class: "hint" }, [s.depends_on.length ? `after ${s.depends_on.join(", ")}` : "", s.repeat > 1 ? `up to ${s.repeat} times` : "",
      s.conditional ? "only if the condition holds" : "", NEEDS[s.needs_approval] || "", s.destination ? `saves to ${s.destination}/` : ""].filter(Boolean).join(" · "))))) : null];
}

async function runDialog(p, wid) {
  const e = await get(item(p.id, `/workflows/${wid}`));
  if (!e.approved) return go(p.id, "workflows", wid);
  const vals = {};
  for (const [k, s] of Object.entries(e.input_schema.properties)) if (s.default !== undefined) vals[k] = s.default;
  const form = schemaForm(e.input_schema, vals);
  const plan = h("div");
  const dl = await knownFiles(p);
  const check = async () => fill(plan, planView(await post(item(p.id, "/workflows/validate"), { workflow: e.workflow, inputs: form.get() })));
  const r = await dialog(`Run ${e.workflow.name}`, [dl, e.workflow.description ? h("p", { class: "muted" }, e.workflow.description) : null,
    form.el, btn("Preview plan", check, "small"), plan],
  async () => {
    try { return await post(item(p.id, "/runs"), { workflow_id: wid, inputs: form.get() }); }
    catch (err) { if (err.errors && err.errors.length) { fill(plan, errorList(err.errors)); throw new Error("This workflow cannot start yet."); } throw err; }
  }, { ok: "Run" });
  if (r) go(p.id, "runs", r.id);
}

async function readJsonFile(file) {
  if (file.size > 512 * 1024) throw new Error("That file is too large to be a workflow.");
  try { return JSON.parse(await file.text()); } catch (e) { throw new Error("That file is not valid JSON."); }
}

async function fromTemplate(p) {
  const { templates } = await get("/library");
  let d;
  const rows = templates.map((t) => h("li", {}, h("div", { class: "main" }, h("strong", {}, t.name), t.approved ? null : [" ", h("span", { class: "badge warnb" }, "Needs review")],
    h("div", { class: "hint" }, t.description)),
  h("div", { class: "row" }, t.builtin ? null : btn("Remove", async () => {
    if (await confirmBox("Remove template", `Remove "${t.name}" from your library?`, "Remove", true)) { await api("DELETE", `/library/${t.id}`); d.close(); }
  }, "small"), btn("Use", async () => { const e = await post(item(p.id, "/workflows"), { template: t.id }); d.close(); go(p.id, "workflows", e.id); }, "small primary", { "aria-label": `Use ${t.name}` }))));
  dialog("Start from a template", h("ul", { class: "list" }, rows), null, { wide: true });
  d = [...document.querySelectorAll("dialog")].pop();
}

MP.views.workflows = async (p, arg) => {
  if (arg) return editor(p, arg);
  const { workflows } = await get(item(p.id, "/workflows"));
  const picker = h("input", { type: "file", accept: ".json,application/json", hidden: true, onchange: () => attempt(async () => {
    const e = await post(item(p.id, "/workflows/import"), { workflow: await readJsonFile(picker.files[0]) });
    go(p.id, "workflows", e.id);
  }) });
  const actions = p.archived ? [] : [btn("New workflow", () => go(p.id, "workflows", "new"), "primary"), btn("From template", () => fromTemplate(p)),
    MP.draftButton ? MP.draftButton(p) : null, btn("Import", () => picker.click()), picker];
  const extra = MP.workflowExtras ? await MP.workflowExtras(p, workflows) : null;
  if (!workflows.length) return [empty("No workflows yet", "A workflow chains steps together, such as researching a topic and writing a brief. Start from a template or build your own.", actions), extra];
  return [h("div", { class: "row" }, actions), h("section", { class: "card spaced" }, h("ul", { class: "list" }, workflows.map((w) => h("li", {},
    h("div", { class: "main" }, h("a", { href: `#/p/${p.id}/workflows/${w.id}` }, w.name), " ",
      w.error ? h("span", { class: "badge s-failed" }, "Invalid") : w.approved ? null : h("span", { class: "badge warnb" }, "Needs review"),
      h("div", { class: "hint" }, w.error || [w.description, `${w.steps} step${w.steps === 1 ? "" : "s"}`, w.inherited ? `from ${w.source_name}` : ""].filter(Boolean).join(" · "))),
    p.archived || w.error ? null : w.approved ? btn("Run", () => runDialog(p, w.id), "", { "aria-label": `Run ${w.name}` })
      : btn("Review", () => go(p.id, "workflows", w.id)))))), extra];
};

/* ---------- editor ---------- */
function typeOfInput(t) {
  return { file: { type: "string", format: "project-file" }, list: { type: "array", items: { type: "string" } },
    integer: { type: "integer" }, number: { type: "number" }, boolean: { type: "boolean" } }[t] || { type: "string" };
}
const isFileList = (s) => { s = unwrap(s); return s.type === "array" && isFile(s.items); };

/* References usable at a given point. */
function refsFor(wf, scope, reg, itemType) {
  const out = Object.entries(wf.inputs || {}).map(([k, d]) => ({ ref: `inputs.${k}`, label: `Input: ${d.title || k}`, s: typeOfInput(d.type) }));
  if (itemType) out.push({ ref: "item", label: "Current item", s: itemType }, { ref: "index", label: "Item number", s: { type: "integer" } });
  for (const st of scope) {
    const a = reg[st.action];
    if (!a) continue;
    let props = { ...a.output_schema.properties };
    if (st.action === "review") {
      const src = st.params && (st.params.choices || st.params.show);
      const hit = out.find((o) => src === `\${${o.ref}}`);
      const f = hit && (st.params.choices ? isFileList(hit.s) : isFile(hit.s));
      if (!f) delete props.file; else props.value = { type: "string", format: "project-file" };
      if (hit && !st.params.choices) props.value = hit.s;
    }
    for (const [k, s] of Object.entries(props)) {
      if (k === "approved" || k === "truncated" || k === "removed_count") continue;
      out.push({ ref: `steps.${st.id}.${k}`, label: `${st.title || st.id}: ${k}`, s });
      if (isFileList(s)) out.push({ ref: `steps.${st.id}.${k} | first`, label: `${st.title || st.id}: first of ${k}`, s: { type: "string", format: "project-file" } });
    }
  }
  out.push({ ref: "project.name", label: "Project name", s: { type: "string" } }, { ref: "project.date", label: "Today's date", s: { type: "string" } });
  return out;
}
function refType(ref, refs) {
  const m = typeof ref === "string" && ref.match(/^\$\{\s*([^}|]+?)\s*\}$/);
  const hit = m && refs.find((r) => r.ref === m[1]);
  return hit ? unwrap(hit.s) : {};
}
function fits(target, s) {
  target = unwrap(target); s = unwrap(s);
  if (isFile(target)) return isFile(s);
  if (isFileList(target)) return isFileList(s);
  if (target.type === "array") return !s.type || s.type === "array";
  if (target.type === "integer" || target.type === "number") return !s.type || s.type === "integer" || s.type === "number";
  if (target.type === "boolean") return !s.type || s.type === "boolean";
  if (target.type === "object") return !s.type || s.type === "object";
  return true;
}

/* A control that can also take a reference. */
function refControl(c, value, refs, key) {
  const t = c.schema;
  const fixedOnly = t.enum || key === "filename" || key === "voice";
  const opts = refs.filter((r) => fits(t, r.s) && (!fixedOnly || r.ref.startsWith("inputs.")));
  const free = !t.type;
  const inline = t.type === "string" && !isFile(t) && !t.enum && !fixedOnly;
  const isRef = typeof value === "string" && REF_RE.test(value);
  let mode = "value";
  const box = h("div", { class: "ref" });
  const holder = h("div");
  const pick = select([["", inline ? "Insert…" : "Use…"], ...opts.map((o) => [`\${${o.ref}}`, o.label])], "", { class: "pick", "aria-label": `Use a value for ${c.label}` });
  const plain = text("", { "aria-label": c.label, placeholder: free ? "Text or a value from an earlier step" : "" });
  const showValue = () => { mode = "value"; fill(holder, free ? plain : c.el); pick.value = ""; };
  const showRef = (v) => {
    mode = "ref";
    if (![...pick.options].some((o) => o.value === v)) pick.append(h("option", { value: v }, v));
    pick.options[0].textContent = "Type a value";
    pick.value = v;
    fill(holder, h("span", { class: "badge s-running" }, pick.selectedOptions[0].textContent));
  };
  if (free) plain.value = value === undefined ? "" : typeof value === "string" ? value : JSON.stringify(value);
  if (isRef && !inline) showRef(value); else showValue();
  pick.onchange = () => {
    const v = pick.value;
    if (inline) {
      if (!v) return;
      const el = c.el, at = el.selectionStart ?? el.value.length;
      const focused = el.dataset.touched;
      el.value = focused ? el.value.slice(0, at) + v + el.value.slice(el.selectionEnd) : (el.value ? el.value + " " : "") + v;
      pick.value = "";
      return;
    }
    if (v) showRef(v); else { pick.options[0].textContent = "Use…"; showValue(); }
  };
  c.el.addEventListener("focus", () => { c.el.dataset.touched = "1"; });
  add(box, [holder, opts.length || mode === "ref" ? pick : null]);
  return { ...c, el: box, get: () => {
    if (mode === "ref") return pick.value;
    if (free) {
      const v = plain.value;
      if (!v) return undefined;
      if (/^\s*[[{]/.test(v)) { try { return JSON.parse(v); } catch (e) { /* keep as text */ } }
      return v;
    }
    return c.get();
  } };
}

async function editor(p, wid, draft) {
  const [regd, dl] = await Promise.all([loadActions(), knownFiles(p)]);
  const reg = Object.fromEntries(regd.actions.map((a) => [a.id, a]));
  const ordered = [...regd.actions.filter((a) => !a.builtin), ...regd.actions.filter((a) => a.builtin)];
  let entry = null, wf;
  if (draft) wf = draft.workflow;
  else if (wid === "new") wf = { version: 1, id: "", name: "", description: "", inputs: {}, steps: [] };
  else { entry = await get(item(p.id, `/workflows/${wid}`)); wf = entry.workflow; }
  wf.inputs ||= {};
  const open = new Set();
  const root = h("div");
  const report = h("div");
  const stepsBox = h("div");
  const inputsBox = h("div");
  let readers = [];
  let jsonMode = null;

  const collect = () => {
    if (jsonMode) {
      let v;
      try { v = JSON.parse(jsonMode.value); } catch (e) { throw new Error("The JSON is not valid: " + e.message); }
      if (!v || !Array.isArray(v.steps)) throw new Error("A workflow needs a list of steps.");
      wf = v; wf.inputs ||= {};
      return wf;
    }
    for (const r of readers) r();
    if (!wf.id) wf.id = slugId(wf.name);
    return wf;
  };
  const redraw = () => { try { collect(); } catch (e) { toast(e.message, "error"); return; } draw(); };

  const name = text(wf.name, { maxlength: 120, placeholder: "Weekly summary" });
  const desc = text(wf.description || "", { maxlength: 1000 });

  function drawInputs() {
    const rows = Object.entries(wf.inputs).map(([k, d]) => {
      const title = text(d.title || k, { "aria-label": "Input label" });
      const type = select(INPUT_TYPES, d.type, { "aria-label": "Input type", onchange: redraw });
      const req = h("input", { type: "checkbox", checked: d.required !== false });
      const def = control(k, { ...typeOfInput(d.type), title: "Default value" }, d.default);
      readers.push(() => {
        d.title = title.value.trim() || k;
        if (d.type !== type.value) { d.type = type.value; delete d.default; delete d.choices; }
        else { const v = def.get(); if (v === undefined) delete d.default; else d.default = v; }
        if (req.checked) delete d.required; else d.required = false;
      });
      return h("div", { class: "card" }, h("div", { class: "cols" }, field("Label", title), field("Type", type), h("div", { class: "field" }, h("span", { class: "label" }, "Default"), def.el)),
        h("div", { class: "row between" }, h("label", { class: "check" }, req, "Required"), h("code", { class: "hint" }, `\${inputs.${k}}`),
          btn("Remove", () => { collect(); delete wf.inputs[k]; draw(); }, "small")));
    });
    fill(inputsBox, rows.length ? rows : h("p", { class: "muted" }, "Inputs are asked for each time the workflow runs, such as a topic or a file."),
      btn("Add input", async () => {
        collect();
        const t = text("", { required: true, placeholder: "Topic" }), ty = select(INPUT_TYPES, "string");
        if (await dialog("Add input", [field("Label", t), field("Type", ty)], () => true, { ok: "Add" })) {
          wf.inputs[unique(keyId(t.value), Object.keys(wf.inputs))] = { type: ty.value, title: t.value.trim() };
          draw();
        }
      }, "small"));
  }

  function adder(list, inner) {
    const acts = ordered.filter((a) => !inner || (a.id !== "for_each" && a.id !== "review"));
    const s = actionPicker(acts, "llm.generate", { "aria-label": inner ? "Step to add inside" : "Step to add" });
    return h("div", { class: "row" }, s, btn(inner ? "Add inside" : "Add step", () => {
      collect();
      const a = reg[s.value];
      const taken = [...wf.steps, ...wf.steps.flatMap((x) => x.steps || [])].map((x) => x.id);
      const st = { id: unique(keyId(a.id.split(".").pop()), taken), action: a.id, params: {} };
      if (a.id === "for_each") st.steps = [];
      list.push(st); open.add(st); draw();
    }));
  }

  function drawSteps(list, outer, itemType) {
    return list.map((st, i) => {
      const a = reg[st.action];
      const refs = refsFor(wf, [...outer, ...list.slice(0, i)], reg, itemType);
      st.params ||= {};
      const title = text(st.title || "", { placeholder: a ? a.title : st.action, maxlength: 120 });
      const form = a ? schemaForm(a.input_schema, st.params, (k, c, v) => refControl(c, v, refs, k)) : { el: h("p", { class: "error" }, `The action ${st.action} is not available.`), get: () => st.params };
      if (st.action === "for_each" || st.action === "review") form.el.addEventListener("change", (e) => { if (e.target.classList.contains("pick")) redraw(); });
      const c = st.if || {};
      const cond = control("left", { title: "Condition value" }, c.left);
      const left = refControl(cond, c.left, refs, "left");
      const op = select([["", "Always run"], ...OPS], c.op || "", { "aria-label": "Condition" });
      const right = text(c.right ?? "", { "aria-label": "Compare with" });
      const timeout = h("input", { type: "number", min: 1, max: 3600, value: st.timeout ?? "", placeholder: a && a.timeout_seconds ? String(a.timeout_seconds) : "" });
      const tries = h("input", { type: "number", min: 1, max: 5, value: (st.retry && st.retry.attempts) || 1 });
      const fail = select([["stop", "Stop the workflow"], ["continue", "Continue"]], st.on_failure || "stop");
      const oname = text(st.output_name || "", { maxlength: 100 }), osub = text(st.output_subfolder || "", { maxlength: 200 });
      const indep = h("input", { type: "checkbox", checked: Array.isArray(st.depends_on) });
      const builtin = a && a.builtin;
      readers.push(() => {
        st.params = form.get();
        const set = (k, v) => { if (v === undefined || v === "" || v === null) delete st[k]; else st[k] = v; };
        set("title", title.value.trim());
        if (op.value) {
          const l = left.get();
          if (l === undefined) throw new Error(`Step ${i + 1}: choose a value for the condition`);
          st.if = { left: l, op: op.value };
          if (!/empty$/.test(op.value)) st.if.right = /^-?\d+(\.\d+)?$/.test(right.value) ? Number(right.value) : right.value;
        } else delete st.if;
        if (!builtin) {
          set("timeout", timeout.value ? Number(timeout.value) : undefined);
          const n = Number(tries.value) || 1;
          set("retry", n > 1 ? { attempts: n, delay: (st.retry && st.retry.delay) ?? 10 } : undefined);
        }
        set("on_failure", fail.value === "continue" ? "continue" : undefined);
        set("output_name", oname.value.trim()); set("output_subfolder", osub.value.trim());
        if (indep.checked) st.depends_on ||= []; else delete st.depends_on;
      });
      const moveBy = (d) => { collect(); list.splice(i + d, 0, list.splice(i, 1)[0]); draw(); };
      const body = h("div", { hidden: !open.has(st) },
        a && !a.available ? h("div", { class: "note warn" }, `${a.title} is not available here. ${a.reason}`) : null,
        a ? h("p", { class: "muted" }, a.description) : null,
        field("Step name", title), form.el,
        h("details", { open: !!st.if }, h("summary", {}, "Condition and options"),
          h("div", { class: "cols" }, h("div", { class: "field" }, h("span", { class: "label" }, "Run only if"), left.el), field("Condition", op), field("Compared with", right)),
          h("div", { class: "cols" }, field("If it fails", fail), builtin ? null : [field("Attempts", tries), field("Time limit (seconds)", timeout)]),
          a && a.writes ? h("div", { class: "cols" }, field("File name", oname), field("Subfolder", osub)) : null,
          h("label", { class: "check" }, indep, "Run independently of the step before (lets similar steps be grouped)")));
      const toggle = h("button", { class: "link", "aria-expanded": String(open.has(st)), onclick: () => {
        if (open.has(st)) open.delete(st); else open.add(st);
        body.hidden = !open.has(st); toggle.setAttribute("aria-expanded", String(open.has(st)));
      } }, h("strong", {}, `${i + 1}. ${st.title || (a ? a.title : st.action)}`));
      let inner = null;
      if (st.action === "for_each") {
        st.steps ||= [];
        const src = refType(st.params.items, refs);
        const it = src.type === "array" ? unwrap(src.items) : { type: "string" };
        inner = h("div", { class: "spaced" }, drawSteps(st.steps, [...outer, ...list.slice(0, i)], it), adder(st.steps, true));
      }
      return h("section", { class: "card step" + (itemType ? " nested" : "") },
        h("div", { class: "row between" }, h("div", {}, toggle, " ", h("span", { class: "hint" }, a ? a.title : ""),
          a && !a.available ? [" ", h("span", { class: "badge warnb" }, "Unavailable")] : null, st.if ? [" ", h("span", { class: "badge" }, "Conditional")] : null),
        h("div", { class: "row" }, btn("↑", () => moveBy(-1), "small", { disabled: i === 0, "aria-label": "Move up" }),
          btn("↓", () => moveBy(1), "small", { disabled: i === list.length - 1, "aria-label": "Move down" }),
          btn("Remove", () => { collect(); list.splice(i, 1); draw(); }, "small"))), body, inner);
    });
  }

  function draw() {
    readers = [];
    name.value = wf.name || ""; desc.value = wf.description || "";
    readers.push(() => { wf.name = name.value.trim(); if (desc.value.trim()) wf.description = desc.value.trim(); else delete wf.description; });
    drawInputs();
    fill(stepsBox, wf.steps.length ? drawSteps(wf.steps, [], null) : h("p", { class: "muted" }, "Add the first step below."), adder(wf.steps, false));
  }

  const formBox = h("div", {}, h("section", { class: "card" }, field("Workflow name", name), field("Description", desc)),
    h("h2", {}, "Inputs"), h("div", { class: "card" }, inputsBox), h("h2", {}, "Steps"), stepsBox);
  const modeBtn = btn("Edit as JSON", () => {
    collect();
    if (jsonMode) { jsonMode = null; fill(modeBox, formBox); modeBtn.textContent = "Edit as JSON"; draw(); }
    else { jsonMode = area(JSON.stringify(wf, null, 2), { rows: 28, class: "code", "aria-label": "Workflow JSON", spellcheck: "false" }); fill(modeBox, jsonMode); modeBtn.textContent = "Back to form"; }
  });
  const modeBox = h("div", {}, formBox);

  const guard = async (fn) => {
    fill(report);
    try { return await fn(collect()); }
    catch (e) {
      fill(report, e.errors && e.errors.length ? errorList(e.errors) : h("div", { class: "note bad", role: "alert" }, e.message));
      report.scrollIntoView({ block: "nearest" });
      return undefined;
    }
  };
  const save = () => guard(async (w) => {
    if (draft) { const e = await post(`/drafts/${draft.id}/approve`, { workflow: w }); toast("Workflow saved"); return go(p.id, "workflows", e.id); }
    const e = !entry ? await post(item(p.id, "/workflows"), { workflow: w })
      : await api("PUT", item(p.id, `/workflows/${w.id}`), { workflow: w, hash: entry.inherited ? "" : entry.hash });
    toast("Workflow saved");
    go(p.id, "workflows", e.id);
  });
  const preview = () => guard(async (w) => {
    const d = await post(item(p.id, "/workflows/validate"), { workflow: w });
    fill(report, h("section", { class: "card" }, h("h2", {}, d.valid ? "Plan" : "Not ready to run"), planView(d)));
    report.scrollIntoView({ block: "nearest" });
  });
  const toLibrary = () => guard(async (w) => {
    const t = text(w.id, { required: true, pattern: "[a-z0-9][a-z0-9_\\-]{0,63}" });
    if (await dialog("Save to library", field("Template id", t, "Templates in your library are available in every project."),
      () => api("PUT", `/library/${t.value}`, { workflow: { ...w, id: t.value } }))) toast("Saved to your library");
  });
  const exportIt = () => guard(async (w) => {
    const data = JSON.stringify(w, null, 2);
    if (MP.desktop) { const r = await hostCall({ op: "export", name: w.id, workflow: w }); if (r.error) throw new Error(r.error); return toast(`Saved to ${r.path}`); }
    const u = URL.createObjectURL(new Blob([data], { type: "application/json" }));
    const a = h("a", { href: u, download: `${w.id}.json` }); document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(u), 5000);
  });

  if (entry && !entry.approved) wf.steps.forEach((s) => open.add(s));
  if (draft) { wf.steps.forEach((s) => open.add(s)); fill(report, errorList(draft.errors || [])); }
  draw();
  fill(root, dl,
    h("div", { class: "row between" }, h("a", { href: `#/p/${p.id}/workflows` }, "← All workflows"),
      h("div", { class: "row" }, modeBtn, btn("Preview plan", preview),
        entry && entry.approved && !p.archived ? btn("Run saved version", () => runDialog(p, entry.id)) : null,
        p.archived ? null : btn(draft ? "Approve and save" : entry && entry.inherited ? "Save a copy here" : "Save workflow", save, "primary"))),
    h("div", { class: "spaced" },
      draft ? h("div", { class: "note warn" }, "This is a draft written by AI. Check every step. Nothing is saved or run until you approve it.") : null,
      entry && entry.inherited ? h("div", { class: "note" }, `This workflow comes from ${entry.source_name}. Saving creates a separate copy in this project.`) : null,
      entry && !entry.approved ? h("div", { class: "note warn" }, "This workflow was imported or changed outside MarvinOS Projects. Check each step before approving it. ",
        btn("Approve", async () => { await post(item(p.id, `/workflows/${entry.id}/approve`), { hash: entry.hash }); toast("Approved"); render(); }, "small")) : null),
    report, modeBox,
    entry ? h("div", { class: "row spaced" }, btn("Save to library", toLibrary), btn("Export", exportIt),
      entry.inherited || p.archived ? null : btn("Remove workflow", async () => {
        if (await confirmBox("Remove workflow", `Remove "${entry.workflow.name}"? Files it created stay.`, "Remove", true)) {
          await api("DELETE", item(p.id, `/workflows/${entry.id}`)); go(p.id, "workflows");
        }
      }, "danger")) : null,
    draft ? h("div", { class: "row spaced" }, btn("Discard draft", async () => { await api("DELETE", `/drafts/${draft.id}`); go(p.id, "workflows"); }, "danger")) : null);
  return root;
}
MP.editor = editor;

/* ---------- runs ---------- */
function duration(a, b) {
  if (!a || !b) return "";
  const s = Math.max(0, Math.round((new Date(b) - new Date(a)) / 1000));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
}

MP.runControls = (r, after) => {
  const act = (path, body) => async () => { await post(`/runs/${r.id}/${path}`, body); after(); };
  const out = [];
  if (!FINAL.includes(r.state)) out.push(btn("Cancel run", async () => { if (await confirmBox("Cancel run", "Stop this run? Files already made are kept.", "Cancel run", true)) await act("cancel")(); }, "danger"));
  if (r.state === "failed" || r.state === "cancelled" || (r.state === "succeeded" && r.steps.some((s) => s.state === "failed")))
    out.push(btn("Retry from failed step", act("retry"), "primary"));
  if (r.state === "interrupted") {
    const stuck = r.steps.find((s) => s.state === "interrupted" && s.action !== "for_each");
    if (stuck) out.push(btn("Retry that step", act("resume", { step: stuck.id, decision: "retry" }), "primary"), btn("Skip that step", act("resume", { step: stuck.id, decision: "skip" })));
    else out.push(btn("Resume", act("resume"), "primary"));
  }
  return out.length ? h("div", { class: "row spaced" }, out) : null;
};

function reviewBox(p, r, s, after) {
  const rv = s.review;
  let choice = null;
  const send = (decision) => async () => {
    if (decision === "approve" && rv.choices.length && choice === null) throw new Error("Pick one first.");
    await post(`/runs/${r.id}/review`, { step: s.id, decision, ...(choice !== null && decision === "approve" ? { choice } : {}) });
    after();
  };
  const yes = { web: "Allow web search", consent: "Allow", review: rv.choices.length ? "Use this one" : "Approve" }[rv.kind];
  return h("div", { class: "preview" }, h("h3", {}, rv.message),
    rv.show ? (rv.files && kindOf(rv.show) ? media(p.id, rv.show, kindOf(rv.show)) : h("pre", { class: "code" }, rv.show)) : null,
    rv.choices.length ? h("div", { class: "choices" }, rv.choices.map((c, i) => h("label", {},
      h("input", { type: "radio", name: "choice", onchange: () => { choice = i; } }), rv.files ? media(p.id, c, kindOf(c)) : null, h("span", { class: "pre" }, c)))) : null,
    h("div", { class: "row spaced" }, btn(yes, send("approve"), "primary"), btn("Reject", send("reject"), "danger")));
}

function stepOut(p, s) {
  const o = s.outputs || {};
  if (s.action === "review") return o.file ? outputView(p, { file: o.file }) : o.text ? h("div", { class: "pre" }, o.text) : null;
  if (s.action === "for_each") return o.count !== undefined ? h("p", { class: "muted" }, `Repeated ${o.count} time${o.count === 1 ? "" : "s"}.`) : null;
  return outputView(p, o);
}

async function runDetail(p, rid) {
  const root = h("div");
  let last = "";
  const draw = async () => {
    const r = await get(`/runs/${rid}`);
    const sig = JSON.stringify([r.state, r.steps.map((s) => [s.state, s.attempt]), r.logs.length]);
    if (sig === last) return;
    last = sig;
    const opened = new Set([...root.querySelectorAll("details[open]")].map((d) => d.dataset.k));
    const det = (k, label, body) => h("details", { "data-k": k, open: opened.has(k) }, h("summary", {}, label), body);
    const again = () => attempt(draw);
    fill(root, h("a", { href: `#/p/${p.id}/runs` }, "← All runs"),
      h("section", { class: "card spaced" }, h("div", { class: "row between" }, h("h2", {}, r.name), badge(r.state)),
        h("p", { class: "hint" }, [`Started ${when(r.started_at || r.created_at)}`, r.origin, duration(r.started_at, r.finished_at)].filter(Boolean).join(" · ")),
        r.state === "waiting_gpu" ? h("p", {}, "The GPU is busy with other work. This run continues on its own when it is free.") : null,
        r.error ? h("div", { class: "note " + (r.state === "failed" ? "bad" : "warn") }, r.error) : null,
        r.inputs && Object.keys(r.inputs).length ? det("inputs", "Inputs", h("pre", { class: "code" }, JSON.stringify(r.inputs, null, 2))) : null,
        MP.runControls(r, again)),
      r.files.length ? h("section", { class: "card" }, h("h2", {}, r.partial ? "Partial results" : "Files created"),
        r.partial ? h("p", { class: "hint" }, "The run did not finish every step. These files were kept.") : null,
        h("ul", { class: "list" }, r.files.map((f) => h("li", {}, h("a", { href: `#/p/${r.project_id}/files/${encodeURIComponent(f.path)}` }, f.path),
          f.partial ? h("span", { class: "badge warnb" }, "Partial result") : h("span", { class: "hint" }, f.step))))) : null,
      r.steps.map((s) => h("section", { class: `card step s-b-${s.state}` + (s.index !== undefined ? " nested" : "") },
        h("div", { class: "row between" }, h("h3", {}, (s.index !== undefined ? `#${s.index + 1} ` : "") + (s.title || s.id)),
          h("div", { class: "row" }, h("span", { class: "hint" }, [s.attempt > 1 ? `attempt ${s.attempt}` : "", duration(s.started_at, s.finished_at)].filter(Boolean).join(" · ")), badge(s.state))),
        s.error ? h("p", { class: s.state === "skipped" ? "muted" : "error" }, s.error) : null,
        (s.warnings || []).map((w) => h("p", { class: "hint" }, w)),
        s.state === "waiting_review" && s.review ? reviewBox(p, r, s, again) : stepOut(p, s),
        s.inputs && Object.keys(s.inputs).length ? det(s.id, "Inputs", h("pre", { class: "code" }, JSON.stringify(s.inputs, null, 2))) : null)),
      h("section", { class: "card" }, det("log", "Log", h("pre", { class: "code" }, r.logs.map((l) => `${new Date(l.time).toLocaleTimeString()}  ${l.step ? l.step + ": " : ""}${l.message}`).join("\n")))));
  };
  await draw();
  S.onEvent = (evs) => { if (evs.some((e) => e.type === "run.changed" && e.data.run_id === rid)) attempt(draw); };
  return root;
}

MP.views.runs = async (p, arg) => {
  if (arg) return runDetail(p, arg);
  const box = h("div");
  const all = h("input", { type: "checkbox", onchange: () => attempt(draw) });
  const draw = async () => {
    const { runs } = await get("/runs", { project_id: all.checked ? "" : p.id, limit: 100 });
    fill(box, runs.length ? h("section", { class: "card" }, h("ul", { class: "list" }, runs.map((r) => h("li", {},
      h("div", { class: "main" }, h("a", { href: `#/p/${r.project_id}/runs/${r.id}` }, r.name),
        h("div", { class: "hint" }, [all.checked ? r.project_name : "", when(r.created_at), r.origin, `${r.steps_done}/${r.steps_total} steps`, r.partial ? "partial results" : ""].filter(Boolean).join(" · "))),
      badge(r.state))))) : empty("Nothing has run yet", "Runs of workflows and single actions show up here.", h("a", { class: "button", href: `#/p/${p.id}/workflows` }, "Go to workflows")));
  };
  await draw();
  S.onEvent = (evs) => { if (evs.some((e) => e.type === "run.changed")) draw().catch(() => {}); };
  return [h("label", { class: "check" }, all, "Show runs from every project"), h("div", { class: "spaced" }, box)];
};
