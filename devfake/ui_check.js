/* End-to-end exercise of the interface. Run inside the page against devfake/devserver.py.
   Leaves a JSON report in window.__uiCheck. */
(async () => {
  const done = [];
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const all = (sel, root = document) => [...root.querySelectorAll(sel)];
  const visible = (el) => !el.closest("[hidden]");
  async function until(what, fn, ms = 15000) {
    const end = Date.now() + ms;
    for (;;) {
      let v;
      try { v = fn(); } catch (e) { v = null; }
      if (v) return v;
      if (Date.now() > end) {
        const errs = all(".error, .toast.error, .note.bad").filter(visible).map((e) => e.textContent).join(" | ");
        throw new Error(`Timed out waiting for ${what}${errs ? ": " + errs : ""}`);
      }
      await sleep(60);
    }
  }
  const top = () => all("dialog").pop() || document;
  const find = (label, root) => all("button, a", root || top()).find((b) => visible(b) && !b.disabled &&
    (b.getAttribute("aria-label") === label || b.textContent.trim() === label));
  const click = async (label, root) => { (await until(`"${label}"`, () => find(label, root))).click(); await sleep(30); };
  const control = (label, root) => {
    root = root || top();
    const hit = all("[aria-label]", root).find((e) => e.getAttribute("aria-label") === label && /INPUT|SELECT|TEXTAREA/.test(e.tagName));
    if (hit) return hit;
    const f = all(".field", root).find((e) => e.querySelector(".label").textContent.replace(/ \*$/, "") === label);
    return f && f.querySelector("input, select, textarea");
  };
  const set = async (label, value, root) => {
    const el = await until(`field "${label}"`, () => control(label, root));
    if (el.tagName === "SELECT" && ![...el.options].some((o) => o.value === value)) throw new Error(`"${label}" has no option ${value}`);
    el.value = value;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return el;
  };
  const dlg = (title) => until(`dialog "${title}"`, () => all("dialog").find((d) => d.getAttribute("aria-label").startsWith(title)));
  const closed = () => until("dialog to close", () => !document.querySelector("dialog"));
  const text = (s, root = document.getElementById("main")) => until(`text "${s}"`, () => root.textContent.includes(s));
  const heading = (s) => until(`heading "${s}"`, () => (document.querySelector("h1") || {}).textContent === s);
  const tab = (t) => click(t, document.querySelector("nav.tabs"));
  const step = (i) => all("section.step")[i];
  const ok = (name, cond = true) => { if (!cond) throw new Error("Check failed: " + name); done.push(name); };

  try {
    const name = "Launch " + Date.now().toString(36);
    await until("app", () => document.querySelector("#switcher option"));
    document.getElementById("new-project").click();
    let d = await dlg("New project");
    await set("Name", name);
    d.querySelector("input[type=checkbox]").checked = true;
    await click("Create");
    await heading(name);
    const parent = S.route.pid;
    ok("create project", document.getElementById("switcher").value === parent);

    await click("Edit");
    await set("Brief", "A friendly summer launch.");
    await click("Save brief");
    await text("A friendly summer launch.");
    await tab("Settings");
    await set("Web access", "never");
    await text("Set here");
    ok("edit brief and settings");

    await tab("Overview");
    await click("New sub-project");
    await dlg("New sub-project");
    await set("Name", "Trailer");
    await click("Create");
    await heading("Trailer");
    const child = S.route.pid;
    await text("What tools see");
    await tab("Settings");
    await text("Inherited from " + name);
    ok("sub-project inherits", control("Web access").value === "never");

    await tab("Create");
    await until("action picker", () => control("What to do"));
    await set("What to do", "video.generate");
    await text("is not available");
    ok("unavailable action explained");

    await tab("Workflows");
    await click("New workflow");
    await set("Workflow name", "Poster");
    await click("Add input");
    await dlg("Add input");
    await set("Label", "Topic");
    await click("Add");
    await closed();
    await set("Step to add", "llm.generate");
    await click("Add step");
    await set("Instructions", "Describe a poster about", step(0));
    await set("Use a value for Instructions", "${inputs.topic}", step(0));
    await set("Step to add", "review");
    await click("Add step");
    await set("Question", "Use this description?", step(1));
    await set("Use a value for Show this", "${steps.generate.text}", step(1));
    await set("Step to add", "image.generate");
    await click("Add step");
    await set("Use a value for Description", "${steps.review.text}", step(2));
    await set("Step to add", "note");
    await click("Add step");
    await set("Title", "Poster notes", step(3));
    await set("Use a value for Text", "${steps.review.text}", step(3));
    await click("Preview plan");
    await until("plan", () => all("h2").some((x) => x.textContent === "Plan"));
    await click("Save workflow");
    await until("saved", () => find("Run saved version"));
    ok("build workflow");

    await click("Run saved version");
    await dlg("Run Poster");
    await set("Topic", "lemons");
    await click("Run");
    await text("Use this description?");
    await text("lemons");
    ok("run waits for review");
    await click("Approve");
    await text("Files created");
    await until("image", () => { const im = document.querySelector(".preview img"); return im && im.naturalWidth > 0; });
    const link = all("a").find((a) => a.textContent.startsWith("Notes/"));
    link.click();
    await text("About this file");
    await text("workflow");
    ok("output and history shown");
    const inParent = await get(item(parent, "/assets"));
    ok("output stays in the sub-project", inParent.assets.every((a) => a.path.startsWith("Subprojects/")));

    await tab("Runs");
    await until("run list", () => document.querySelector("ul.list .badge.s-succeeded"));
    ok("run list");

    await tab("Workflows");
    await click("From template");
    await dlg("Start from a template");
    await click("Use Narrated script");
    await until("template opened", () => find("Run saved version"));
    ok("template");

    await tab("Overview");
    await click("Make active");
    await until("active", () => document.getElementById("switcher").value === child);
    await tab("Settings");
    await click("Archive");
    await until("archived", () => document.getElementById("switcher").value === "");
    ok("archiving clears the active project");

    go(parent, "workflows");
    await click("Describe it");
    await dlg("Describe a workflow");
    await set("What should happen, step by step?", "Write about a topic and save it");
    await click("Write draft");
    await text("This is a draft written by AI");
    ok("draft is not saved early", (await get(item(parent, "/workflows"))).workflows.length === 0);
    await click("Approve and save");
    await until("draft saved", () => find("Run saved version"));
    await click("← All workflows");
    await click("Add automation");
    d = await dlg("Add automation");
    await set("Time", "07:45");
    await set("Topic", "tides");
    await click("Save");
    await closed();
    await text("Daily at 07:45");
    await click("Turn on");
    await until("trigger on", () => find("Turn off"));
    await click("Turn off");
    await until("trigger off", () => find("Turn on"));
    ok("automation");
    window.__uiCheck = JSON.stringify({ ok: true, done });
  } catch (e) {
    window.__uiCheck = JSON.stringify({ ok: false, done, error: String(e.message || e) });
  }
})();
0;
