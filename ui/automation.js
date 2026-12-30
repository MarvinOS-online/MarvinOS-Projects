"use strict";
/* Drafting workflows from a description, and triggers. */

const listWorkflows = MP.views.workflows;
MP.views.workflows = async (p, arg) => (arg && arg.startsWith("~") ? draftView(p, arg.slice(1)) : listWorkflows(p, arg));

async function draftDialog(p, previous = "") {
  const { options } = await get("/drafts", { project_id: p.id, options: 1 });
  if (!options.available) return dialog("Describe a workflow", h("p", {}, `Drafting needs the language model. ${options.reason}`));
  const t = area(previous, { rows: 6, required: true, maxlength: 4000,
    placeholder: "Take a topic, research it on the web, write a one-page summary, let me check it, and save it as a document." });
  const deep = h("input", { type: "checkbox" });
  const d = await dialog("Describe a workflow", [
    field("What should happen, step by step?", t, "You will review the draft before anything is saved or run."),
    options.deep_thinking.available ? h("label", { class: "check" }, deep, "Use deep thinking for this draft. It can take many minutes and keeps the GPU busy.") : null],
  () => post(item(p.id, "/drafts"), { description: t.value, deep_thinking: deep.checked }), { ok: "Write draft" });
  if (d) go(p.id, "workflows", "~" + d.id);
}
MP.draftButton = (p) => btn("Describe it", () => draftDialog(p));

async function draftView(p, did) {
  const d = await get(`/drafts/${did}`);
  if (d.state === "ready") return MP.editor(p, null, d);
  const back = h("a", { href: `#/p/${p.id}/workflows` }, "← All workflows");
  if (d.state === "failed") return [back, empty("No draft this time", d.error,
    btn("Try again", () => draftDialog(p, d.description), "primary"),
    btn("Dismiss", async () => { await api("DELETE", `/drafts/${did}`); go(p.id, "workflows"); }))];
  const status = h("p", { class: "muted" }, d.deep_thinking ? "Deep thinking can take many minutes." : "This usually takes under a minute.");
  const gen = S.gen;
  (async () => {
    while (gen === S.gen) {
      await new Promise((r) => setTimeout(r, 1200));
      if (gen !== S.gen) return;
      let cur;
      try { cur = await get(`/drafts/${did}`); } catch (e) { continue; }
      if (cur.state !== "drafting") return render();
      if (cur.attempts) status.textContent = "Fixing a few problems in the draft…";
    }
  })();
  return [back, h("div", { class: "empty" }, h("h3", {}, "Writing a draft…"), status,
    btn("Stop", async () => { await api("DELETE", `/drafts/${did}`); go(p.id, "workflows"); }))];
}

/* ---------- triggers ---------- */
const WEEK = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

async function triggerDialog(p, workflows, t) {
  const usable = workflows.filter((w) => w.approved && !w.error);
  if (!usable.length) return dialog("Add automation", h("p", {}, "Save and approve a workflow first."));
  const which = select(usable.map((w) => [w.id, w.name]), t ? t.workflow_id : usable[0].id);
  const sch = (t && t.schedule) || {};
  const kind = select([["daily", "At a set time"], ["every", "At regular intervals"], ["folder", "When a file is added to a folder"]],
    t ? (t.kind === "folder" ? "folder" : sch.every_minutes ? "every" : "daily") : "daily");
  const at = h("input", { type: "time", value: sch.daily_at || "09:00" });
  const days = WEEK.map((n, i) => h("input", { type: "checkbox", checked: !sch.days || sch.days.includes(i) }));
  const every = h("input", { type: "number", min: 15, max: 43200, value: sch.every_minutes || 60 });
  const missed = select([["skip", "Skip it"], ["once", "Run once when possible"]], t ? t.missed : "skip");
  const folder = text(t ? t.folder : "", { placeholder: "Audio", list: "trigger-folders" });
  const pattern = text(t ? t.pattern : "", { placeholder: "*.wav" });
  const perDay = h("input", { type: "number", min: 1, max: 100, value: t ? t.max_per_day : 10 });
  const gap = h("input", { type: "number", min: 30, max: 86400, value: t ? t.min_interval : 60 });
  const on = h("input", { type: "checkbox", checked: t ? t.enabled : false });
  const listing = await get(item(p.id, "/files"));
  const names = new Set([...listing.entries.filter((e) => e.type === "folder").map((e) => e.name), "Audio", "Documents", "Images", "Notes", "Research"]);
  names.delete("Workflows"); names.delete("Subprojects");
  const dl = h("datalist", { id: "trigger-folders" }, [...names].sort().map((n) => h("option", { value: n })));
  const box = h("div"), inputs = h("div");
  let form, fileInput;
  const draw = () => {
    const w = usable.find((x) => x.id === which.value) || usable[0];
    const k = kind.value;
    fill(box, k === "daily" ? [field("Time", at), h("div", { class: "row field-days" }, days.map((c, i) => h("label", { class: "check" }, c, WEEK[i])))] : null,
      k === "every" ? field("Minutes between runs", every, "At least 15.") : null,
      k === "folder" ? h("div", { class: "cols" }, field("Folder", folder, "Files already there are ignored."), field("Only files like", pattern, "Leave empty for all files."))
        : field("If the computer was off at that time", missed, "A missed run is caught up only within a day, and only once."));
    const files = Object.entries(w.inputs || {}).filter(([, d]) => d.type === "file").map(([n]) => n);
    fileInput = k === "folder" ? (t && files.includes(t.file_input) ? t.file_input : files[0] || "") : "";
    const props = { ...w.input_schema.properties };
    delete props[fileInput];
    const vals = {};
    for (const [n, s] of Object.entries(props)) if (s.default !== undefined) vals[n] = s.default;
    if (t && t.workflow_id === w.id) Object.assign(vals, t.inputs);
    form = schemaForm({ properties: props, required: w.input_schema.required.filter((n) => n in props) }, vals);
    fill(inputs, fileInput ? h("p", { class: "hint" }, `The new file is used as "${w.inputs[fileInput].title || fileInput}".`) : null,
      Object.keys(props).length ? [h("h3", {}, "Inputs"), form.el] : null);
  };
  which.onchange = kind.onchange = draw;
  draw();
  return dialog(t ? "Edit automation" : "Add automation", [dl, field("Workflow", which), field("Run", kind), box, inputs,
    h("details", {}, h("summary", {}, "Limits"), h("div", { class: "cols" }, field("Most runs per day", perDay), field("Seconds between runs", gap))),
    h("p", { class: "hint" }, "Runs never overlap. Steps that need your review or approval still wait for you."),
    h("label", { class: "check" }, on, "Turn on now")],
  () => {
    const k = kind.value;
    const body = { workflow_id: which.value, kind: k === "folder" ? "folder" : "schedule", inputs: form.get(), enabled: on.checked,
      max_per_day: Number(perDay.value), min_interval: Number(gap.value) };
    if (k === "folder") Object.assign(body, { folder: folder.value, pattern: pattern.value, file_input: fileInput });
    else Object.assign(body, { missed: missed.value, schedule: k === "every" ? { every_minutes: Number(every.value) }
      : { daily_at: at.value, days: days.map((c, i) => (c.checked ? i : -1)).filter((i) => i >= 0) } });
    return t ? api("PATCH", `/triggers/${t.id}`, body) : post(item(p.id, "/triggers"), body);
  });
}

MP.workflowExtras = async (p, workflows) => {
  const box = h("div");
  const nameOf = (id) => (workflows.find((w) => w.id === id) || { name: id }).name;
  const draw = async () => {
    const [{ drafts }, { triggers }] = await Promise.all([get("/drafts", { project_id: p.id }), get("/triggers", { project_id: p.id })]);
    const edit = (t) => async () => { if (await triggerDialog(p, workflows, t)) await draw(); };
    fill(box,
      drafts.length ? h("section", { class: "card spaced" }, h("h2", {}, "Drafts"), h("ul", { class: "list" }, drafts.map((d) => h("li", {},
        h("div", { class: "main" }, h("a", { href: `#/p/${p.id}/workflows/~${d.id}` }, d.workflow ? d.workflow.name : d.description.slice(0, 80)),
          h("div", { class: "hint" }, { drafting: "Being written…", ready: "Waiting for your review", failed: d.error }[d.state])),
        btn("Discard", async () => { await api("DELETE", `/drafts/${d.id}`); await draw(); }, "small"))))) : null,
      workflows.length || triggers.length ? h("section", { class: "card spaced" },
        h("div", { class: "row between" }, h("h2", {}, "Automation"), p.archived ? null : btn("Add automation", edit(null), "small")),
        triggers.length ? h("ul", { class: "list" }, triggers.map((t) => h("li", {},
          h("div", { class: "main" }, h("strong", {}, nameOf(t.workflow_id)), " ", h("span", { class: "badge " + (t.enabled ? "s-succeeded" : "") }, t.enabled ? "On" : "Off"),
            h("div", { class: "hint" }, [t.summary, t.next_run ? `next ${when(t.next_run)}` : "", t.last_run ? `last ran ${when(t.last_run)}` : ""].filter(Boolean).join(" · ")),
            t.status ? h("div", { class: "hint" }, t.status) : null),
          h("div", { class: "row" },
            p.archived && !t.enabled ? null : btn(t.enabled ? "Turn off" : "Turn on", async () => { await api("PATCH", `/triggers/${t.id}`, { enabled: !t.enabled }); await draw(); }, "small"),
            p.archived ? null : btn("Edit", edit(t), "small"),
            btn("Remove", async () => { if (await confirmBox("Remove automation", "Remove this automation? The workflow stays.", "Remove", true)) { await api("DELETE", `/triggers/${t.id}`); await draw(); } }, "small")))))
          : h("p", { class: "muted" }, "Run a workflow on a schedule or when a file arrives in a folder.")) : null);
  };
  await draw();
  S.onEvent = (evs) => { if (evs.some((e) => e.type === "trigger.changed" || e.type === "draft.changed")) draw().catch(() => {}); };
  return box;
};
