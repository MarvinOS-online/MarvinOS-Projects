"use strict";
/* Shared helpers: DOM building, transport, dialogs. Content is always inserted as text. */

const MP = { config: { api_base: "/api/file-api", host: "web", console_url: "/" }, views: {}, listeners: [] };

const bridge = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.marvinos;
const pending = new Map();
let seq = 0;
window.__marvinosReply = (id, reply) => {
  const done = pending.get(id);
  if (done) { pending.delete(id); done(reply); }
};
function hostCall(msg) {
  return new Promise((resolve) => {
    const id = ++seq;
    pending.set(id, resolve);
    bridge.postMessage(JSON.stringify({ ...msg, id }));
  });
}
MP.hostCall = hostCall;
MP.desktop = !!bridge;

class ApiError extends Error {
  constructor(status, body) {
    super((body && typeof body.detail === "string" && body.detail) || `Request failed (${status})`);
    this.status = status;
    this.body = body || {};
    this.errors = Array.isArray(this.body.errors) ? this.body.errors : [];
  }
}

function qs(q) {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(q || {})) if (v !== undefined && v !== null && v !== "") p.set(k, v);
  const s = p.toString();
  return s ? "?" + s : "";
}

async function api(method, path, body, query) {
  const url = "/projects" + path + qs(query);
  const payload = method === "GET" ? undefined : JSON.stringify(body || {});
  let status, text;
  if (bridge) {
    const r = await hostCall({ op: "api", method, path: url, body: payload || "" });
    status = r.status; text = r.body;
  } else {
    try {
      const headers = method === "GET" ? {} : { "X-Projects-Request": "1", "Content-Type": "application/json" };
      const r = await fetch(MP.config.api_base + url, { method, headers, body: payload, credentials: "same-origin" });
      status = r.status; text = await r.text();
    } catch (e) {
      throw new ApiError(0, { detail: "Cannot reach MarvinOS. Check your connection and try again." });
    }
  }
  let data = {};
  try { data = text ? JSON.parse(text) : {}; } catch (e) { data = { detail: "The service sent an unreadable reply." }; }
  if (status === 401) throw new ApiError(401, { detail: "Your session ended. Sign in to the Web Console again." });
  if (status < 200 || status >= 300) throw new ApiError(status, data);
  return data;
}
const get = (p, q) => api("GET", p, undefined, q);
const post = (p, b) => api("POST", p, b);
const item = (pid, rest = "") => `/items/${encodeURIComponent(pid)}${rest}`;

function fileUrl(pid, path, download) {
  const u = "/projects" + item(pid, "/files/content") + qs({ path, download: download ? "1" : "" });
  return (bridge ? "/files" : MP.config.api_base) + u;
}

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "value") el.value = v;
    else if (k === "checked" || k === "disabled" || k === "selected" || k === "open" || k === "hidden") el[k] = !!v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  add(el, kids);
  return el;
}
function add(el, kids) {
  for (const k of kids.flat(Infinity)) {
    if (k === undefined || k === null || k === false) continue;
    el.append(k instanceof Node ? k : document.createTextNode(String(k)));
  }
  return el;
}
function fill(el, ...kids) { el.replaceChildren(); return add(el, kids); }

function toast(msg, kind = "") {
  const t = h("div", { class: "toast " + kind }, msg);
  document.getElementById("toasts").append(t);
  setTimeout(() => t.remove(), kind === "error" ? 7000 : 3500);
}
async function attempt(fn) {
  try { return await fn(); } catch (e) { toast(e.message, "error"); return undefined; }
}
function btn(label, fn, cls = "", attrs = {}) {
  const b = h("button", { type: "button", class: cls, ...attrs, onclick: async (ev) => {
    ev.stopPropagation();
    b.disabled = true;
    try { await attempt(fn); } finally { b.disabled = !!attrs.disabled; }
  } }, label);
  return b;
}
function field(label, input, hint) {
  return h("label", { class: "field" }, h("span", { class: "label" }, label), input, hint ? h("span", { class: "hint" }, hint) : null);
}
function select(options, value, attrs = {}) {
  const s = h("select", attrs, options.map((o) => {
    const [v, l] = Array.isArray(o) ? o : [o, o];
    return h("option", { value: v }, l);
  }));
  if (value !== undefined && value !== null) s.value = value;
  return s;
}
function text(value = "", attrs = {}) { return h("input", { type: "text", value: value ?? "", ...attrs }); }
function area(value = "", attrs = {}) { return h("textarea", { rows: 5, value: value ?? "", ...attrs }); }

/* Modal form. onOk may throw to keep the dialog open. */
function dialog(title, body, onOk, { ok = "Save", danger = false, wide = false } = {}) {
  return new Promise((resolve) => {
    const err = h("p", { class: "error", role: "alert", hidden: true });
    const okb = h("button", { type: "submit", class: danger ? "danger" : "primary" }, ok);
    const form = h("form", { method: "dialog" },
      h("h2", {}, title), h("div", { class: "dialog-body" }, body), err,
      h("div", { class: "row end" }, h("button", { type: "button", onclick: () => d.close() }, onOk ? "Cancel" : "Close"), onOk ? okb : null));
    const d = h("dialog", { class: wide ? "wide" : "", "aria-label": title }, form);
    let result;
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (!onOk) return d.close();
      okb.disabled = true; err.hidden = true;
      try { result = (await onOk()) ?? true; d.close(); }
      catch (e) { err.textContent = e.message; err.hidden = false; }
      finally { okb.disabled = false; }
    });
    d.addEventListener("close", () => { d.remove(); resolve(result); });
    document.body.append(d);
    d.showModal();
  });
}
const confirmBox = (title, msg, ok = "Confirm", danger = false) => dialog(title, h("p", {}, msg), () => true, { ok, danger });

function when(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(d) ? "" : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}
function bytes(n) {
  if (!n) return "0 B";
  const u = ["B", "KB", "MB", "GB"]; let i = 0;
  while (n >= 1024 && i < 3) { n /= 1024; i++; }
  return (i ? n.toFixed(1) : n) + " " + u[i];
}
const crumb = (p) => (p.breadcrumb || [p]).map((b) => b.name).join(" / ");
const empty = (title, msg, ...actions) => h("div", { class: "empty" }, h("h3", {}, title), h("p", { class: "muted" }, msg), actions.length ? h("div", { class: "row center" }, actions) : null);
const loading = () => h("p", { class: "muted pad" }, "Loading…");
const STATES = { queued: "Queued", running: "Running", waiting_gpu: "Waiting for GPU", waiting_review: "Needs review",
  succeeded: "Done", failed: "Failed", cancelled: "Cancelled", interrupted: "Interrupted", pending: "Not started", skipped: "Skipped" };
const badge = (s) => h("span", { class: "badge s-" + s }, STATES[s] || s);
