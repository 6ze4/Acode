"use strict";
// All model, file and command text is inserted with textContent. innerHTML is used only
// for the constant icon strings below.

const ICONS = {
  sidebar: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>',
  panel: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/>',
  moon: '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>',
  chev: '<path d="m9 6 6 6-6 6"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  file: '<path d="M6 3h8l5 5v13H6z"/><path d="M14 3v5h5"/>',
  archive: '<rect x="3" y="4" width="18" height="5" rx="1"/><path d="M5 9v11h14V9M10 13h4"/>',
};
const TIERS = { architect: "🧠 Architect", builder: "🛠️ Builder", scout: "⚡ Scout" };
const STAGES = [["think", "Think", "architect"], ["search", "Search", "scout"], ["build", "Build", "builder"], ["merge", "Merge", "builder"]];
const STAGE_NAMES = { scout: "search", plan: "think", build: "build", merge: "merge" };

const $ = (id) => document.getElementById(id);
const api = () => window.pywebview.api;
let app = null;       // last state() from Python
let cursor = 0;
let cards = {};       // lane id -> card parts for the current task
let tools = {};       // call id -> dot element
let stageInfo = {};
let approvals = [];

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key in node) node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...children.filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}
function icon(name, cls = "") {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  if (cls) svg.setAttribute("class", cls);
  svg.innerHTML = ICONS[name];
  return svg;
}
let toastTimer;
function toast(message) {
  if (!message) return;
  $("toast").textContent = message;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("toast").hidden = true), 4500);
}

// ---- state ----------------------------------------------------------------
async function refresh(next) {
  const before = app && app.project && app.project.path;
  app = next || (await api().state());
  if (app.error) toast(app.error);
  document.documentElement.dataset.theme = app.theme;
  const p = app.project;
  $("crumb").textContent = p ? p.name : "No project";
  $("archiveBadge").hidden = !(p && p.archive);
  $("archiveBadge").textContent = p ? p.archive : "";
  $("failover").checked = p ? p.failover : true;
  $("failover").disabled = !p || app.busy;
  document.querySelectorAll("#runMode button").forEach((b) => b.classList.toggle("on", b.dataset.mode === app.runMode));
  const recent = $("recent");
  recent.replaceChildren(el("option", { value: "", textContent: "Switch project…" }),
    ...app.recent.map((r) => el("option", { value: r.path, textContent: r.name, title: r.path })));
  for (const id of ["openFolder", "openArchive", "recent", "settingsBtn"]) $(id).disabled = app.busy;
  $("exportArchive").disabled = !p || app.busy;
  $("sendBtn").disabled = !p || app.busy;
  $("stopBtn").hidden = !app.busy;
  $("banner").hidden = !app.resumable;
  if (app.resumable) $("bannerGoal").textContent = `${app.resumable.goal} — ${app.resumable.status}, ${app.resumable.updated}`;
  renderPills();
  if ((p && p.path) !== before) {
    if (before !== undefined) resetStream();
    await renderTree();
  }
}

function renderPills() {
  const pills = app.models.map((m) => el("button", { class: "pill", title: `${m.provider} · ${TIERS[m.tier]}`, onclick: openSettings },
    el("span", { class: `dot ${m.tier}` }), m.model));
  if (!pills.length) pills.push(el("button", { class: "pill", onclick: openSettings }, "Choose models…"));
  else if (app.runMode === "auto" && app.mode === "solo") pills.push(el("span", { class: "muted" }, "one model: runs solo"));
  $("pills").replaceChildren(...pills);
}

// ---- tree -----------------------------------------------------------------
const openDirs = new Set();
async function dirNodes(path, depth) {
  const nodes = [];
  for (const entry of await api().list_dir(path)) {
    const row = el("button", { class: "node", title: entry.path });
    row.style.paddingLeft = `${6 + depth * 14}px`;
    const kind = entry.dir ? "folder" : entry.archive ? "archive" : "file";
    const ext = entry.name.includes(".") ? entry.name.split(".").pop().toLowerCase() : "";
    const chev = entry.dir ? icon("chev", "chev") : el("span", {});
    if (!entry.dir) chev.style.width = "12px";
    row.append(chev, icon(kind, `ext-${ext}`), el("span", { class: "name", textContent: entry.name }));
    if (entry.archive) row.append(el("span", { class: "badge", textContent: entry.archive }));
    if (entry.changed) row.append(el("span", { class: "dot", title: "Changed in this task" }));
    const children = el("div", {});
    row.onclick = async () => {
      if (!entry.dir) return preview(entry.path);
      if (openDirs.delete(entry.path)) { children.replaceChildren(); row.classList.remove("open"); return; }
      openDirs.add(entry.path);
      row.classList.add("open");
      children.replaceChildren(...(await dirNodes(entry.path, depth + 1)));
    };
    if (entry.dir && openDirs.has(entry.path)) {
      row.classList.add("open");
      children.append(...(await dirNodes(entry.path, depth + 1)));
    }
    nodes.push(row, children);
  }
  return nodes;
}
let treeRequest = 0;
async function renderTree() {
  const mine = ++treeRequest;
  const nodes = app.project ? await dirNodes("", 0) : [];
  if (mine === treeRequest) $("tree").replaceChildren(...nodes);
}
async function preview(path) {
  const file = await api().read_file(path);
  openModal(el("div", { class: "modal-head" }, el("span", { class: "card-title", textContent: path }),
    el("button", { class: "btn ghost", onclick: closeModal }, "Close")),
    el("pre", { class: "modal-body", textContent: file.text }));
}

// ---- stream ---------------------------------------------------------------
function resetStream() {
  cards = {}; tools = {}; stageInfo = {};
  $("stream").replaceChildren($("empty") || emptyState);
  $("history").replaceChildren(el("p", { class: "muted" }, "No failovers yet."));
  renderStages();
  renderUsage({}, 0, 0);
}
const emptyState = $("empty");

function append(node, parent = $("stream")) {
  const box = $("stream");
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  if (emptyState.isConnected) emptyState.remove();
  parent.append(node);
  if (atBottom) box.scrollTop = box.scrollHeight;
}
function card(lane, title, tier) {
  if (cards[lane]) return cards[lane];
  const dot = el("span", { class: `dot ${tier || "builder"}` });
  const name = el("span", { class: "card-title", textContent: title || lane });
  const model = el("span", { class: "card-model" });
  const chip = el("span", { class: "chip running", textContent: "running" });
  const body = el("div", { class: "card-body" });
  append(el("details", { class: "card", open: true }, el("summary", {}, dot, name, model, chip), body));
  return (cards[lane] = { body, chip, model, dot, terminal: null });
}
function addTo(lane, node) {
  const target = card(lane);
  target.terminal = null;
  append(node, target.body);
}
function diffBlock(path, diff) {
  let plus = 0, minus = 0;
  const lines = diff.split("\n").map((line) => {
    let cls = "";
    if (line.startsWith("+++") || line.startsWith("---") || line.startsWith("@@")) cls = "h";
    else if (line.startsWith("+")) { cls = "a"; plus++; }
    else if (line.startsWith("-")) { cls = "d"; minus++; }
    return el("div", { class: cls, textContent: line || " " });
  });
  return el("details", { class: "diff" },
    el("summary", {}, el("span", { class: "path", textContent: path }),
      el("span", { class: "plus" }, `+${plus}`), el("span", { class: "minus" }, `−${minus}`)),
    el("pre", {}, ...lines));
}
function history(message, kind) {
  const box = $("history");
  if (box.querySelector("p")) box.replaceChildren();
  box.prepend(el("div", { class: `entry ${kind}`, textContent: `${new Date().toLocaleTimeString()}  ${message}` }));
}

// ---- inspector ------------------------------------------------------------
function renderStages() {
  $("stages").replaceChildren(...STAGES.map(([key, label, tier]) => {
    const info = stageInfo[key] || {};
    return el("div", { class: "stage" },
      el("div", { class: "stage-top" }, el("span", { class: `dot ${tier} ${info.status === "running" ? "running" : ""}` }),
        el("strong", {}, label), el("span", { class: `chip ${info.status || ""}`, textContent: info.status || "idle" })),
      el("div", { class: "stage-model", textContent: info.model || "—" }));
  }));
}
function renderUsage(usage, avoided, kept) {
  const row = (dot, label, value) => el("div", { class: "metric" }, el("span", { class: `dot ${dot}` }), el("span", {}, label), el("strong", {}, value));
  const rows = Object.keys(TIERS).map((tier) => {
    const u = usage[tier] || { input: 0, output: 0 };
    return row(tier, TIERS[tier], `${u.input.toLocaleString()} in · ${u.output.toLocaleString()} out`);
  });
  $("usage").replaceChildren(...rows,
    row("", "Compression avoided", `~${avoided.toLocaleString()}`),
    row("", "Kept from Architect", `~${kept.toLocaleString()}`),
    el("p", { class: "hint" }, "“~” values are estimates, not billing figures."));
}

// ---- events from Python ---------------------------------------------------
async function handle(e) {
  switch (e.kind) {
    case "started":
      cards = {}; tools = {}; stageInfo = {};
      renderStages();
      append(el("div", { class: "user-msg", textContent: e.goal }));
      break;
    case "lane": {
      const c = card(e.lane, e.title, e.tier);
      c.chip.textContent = e.status;
      c.chip.className = `chip ${e.status}`;
      c.dot.classList.toggle("running", e.status === "running");
      break;
    }
    case "model": {
      card(e.lane).model.textContent = e.model;
      card(e.lane).dot.className = `dot ${e.tier} running`;
      const info = (stageInfo[e.stage] = stageInfo[e.stage] || { status: "running" });
      info.model = `${e.provider} · ${e.model}`;
      renderStages();
      break;
    }
    case "stage": {
      const key = STAGE_NAMES[e.stage];
      stageInfo[key] = { ...stageInfo[key], status: e.status };
      renderStages();
      break;
    }
    case "assistant": addTo(e.lane, el("div", { class: "text", textContent: e.text })); break;
    case "tool": {
      const dot = el("span", { class: "dot builder running" });
      tools[e.id] = dot;
      addTo(e.lane, el("div", { class: "tool" }, dot, el("span", { textContent: e.summary, title: e.summary })));
      break;
    }
    case "tool_done":
      if (tools[e.id]) {
        tools[e.id].className = "dot";
        tools[e.id].style.background = e.ok ? "var(--ok)" : "var(--bad)";
      }
      if (!e.ok) addTo(e.lane, el("pre", { class: "terminal", textContent: e.preview }));
      break;
    case "output": {
      const c = card(e.lane);
      if (!c.terminal) { c.terminal = el("pre", { class: "terminal" }); append(c.terminal, c.body); }
      c.terminal.textContent = (c.terminal.textContent + e.text).slice(-40000);
      c.terminal.scrollTop = c.terminal.scrollHeight;
      break;
    }
    case "diff": addTo(e.lane, diffBlock(e.path, e.diff)); break;
    case "note":
      append(el("details", { class: "card" }, el("summary", {}, el("span", { class: "card-title", textContent: e.title })),
        el("div", { class: "card-body" }, el("div", { class: "text", textContent: e.text }))));
      break;
    case "plan":
      append(el("details", { class: "card", open: true },
        el("summary", {}, el("span", { class: "dot architect" }), el("span", { class: "card-title" }, "Execution plan")),
        el("div", { class: "card-body" }, el("div", { class: "text", textContent: e.summary }),
          ...e.subtasks.map((t) => el("div", { class: "text", textContent:
            `${t.id}  ${t.title}${t.files.length ? "  ·  " + t.files.join(", ") : ""}${t.depends_on.length ? "  (after " + t.depends_on.join(", ") + ")" : ""}` })))));
      break;
    case "usage": renderUsage(e.usage, e.avoided, e.kept); break;
    case "failover": history(e.message, "failover"); break;
    case "compression": history(e.message, "compression"); break;
    case "error": append(el("div", { class: "notice error", textContent: e.message })); break;
    case "files": await renderTree(); break;
    case "approve": approvals.push(e); showApproval(); break;
    case "approve_closed": approvals = approvals.filter((a) => a.id !== e.id); showApproval(); break;
    case "done": {
      for (const info of Object.values(stageInfo)) if (info.status === "running") info.status = e.status;
      renderStages();
      const files = e.files.map((f) => `${f.action}  ${f.path}`).join("\n");
      append(el("div", { class: `notice ${e.status === "completed" ? "ok" : ""}`,
        textContent: [`Task ${e.status}`, e.result, files].filter(Boolean).join("\n\n") }));
      await refresh();
      await renderTree();
      break;
    }
  }
}
async function pump() {
  try {
    const batch = await api().poll(cursor);
    cursor = batch.cursor;
    for (const event of batch.events) await handle(event);
  } catch (error) {
    console.error(error);
  }
  setTimeout(pump, 150);
}
function showApproval() {
  $("approval").hidden = !approvals.length;
  if (approvals.length) {
    $("approvalText").textContent = approvals[0].question;
    $("denyBtn").focus();
  }
}
async function decide(allowed) {
  const current = approvals.shift();
  showApproval();
  if (current) await api().answer(current.id, allowed);
}

// ---- modals and settings --------------------------------------------------
function openModal(...children) { $("modal").replaceChildren(...children); $("overlay").hidden = false; }
function closeModal() { $("overlay").hidden = true; $("modal").replaceChildren(); }

async function openSettings() {
  if (app.busy) return toast("Stop the running task before changing settings.");
  const draft = await api().get_settings();
  let current = 0;        // index into draft.providers, or -1 for General
  let filter = "";
  const body = el("div", { class: "settings" });
  const error = el("span", { class: "error" });

  const field = (label, object, key, type = "text", extra = {}) =>
    el("label", { class: "field" }, label, el("input", { type, value: object[key], ...extra,
      oninput: (ev) => (object[key] = ev.target.value) }));
  const choice = (label, object, key, options, onchange) => {
    const select = el("select", { onchange: (ev) => { object[key] = ev.target.value; if (onchange) onchange(); } },
      ...options.map((o) => el("option", { value: o[0], textContent: o[1] })));
    select.value = object[key];
    return label ? el("label", { class: "field" }, label, select) : select;
  };
  const tierOptions = Object.entries(TIERS);
  const slotFor = (provider, model) => draft.slots.find((s) => s.provider === provider.name && s.model === model);

  function toggleSlot(provider, model, tier, on) {
    draft.slots = draft.slots.filter((s) => !(s.provider === provider.name && s.model === model));
    if (on) draft.slots.push({ provider: provider.name, model, tier });
    renderSelected();
  }
  const selected = el("div", { class: "selected" });
  function renderSelected() {
    selected.replaceChildren(...draft.slots.map((slot) => el("span", { class: "pill" },
      el("span", { class: `dot ${slot.tier}` }), `${slot.provider} · ${slot.model}`,
      choice(null, slot, "tier", tierOptions, renderList),
      el("button", { title: "Remove", onclick: () => { draft.slots.splice(draft.slots.indexOf(slot), 1); renderList(); } }, "✕"))));
    if (!draft.slots.length) selected.append(el("span", { class: "muted" }, "No models active yet."));
  }

  const groupsBox = el("div", {});
  function renderGroups() {
    const provider = draft.providers[current];
    const openNow = new Set([...groupsBox.querySelectorAll("details[open]")].map((d) => d.dataset.vendor));
    const nodes = [];
    for (const group of provider.groups) {
      const models = group.models.filter((m) => m.id.toLowerCase().includes(filter));
      if (!models.length) continue;
      const count = group.models.filter((m) => slotFor(provider, m.id)).length;
      const counter = el("span", {}, `${models.length} ${models.length === 1 ? "model" : "models"}${count ? ` · ${count} active` : ""}`);
      const details = el("details", { class: "vendor", open: openNow.has(group.vendor) || !!filter || count > 0 },
        el("summary", {}, group.vendor, counter));
      details.dataset.vendor = group.vendor;
      for (const model of models) {
        const slot = slotFor(provider, model.id);
        const pick = { tier: slot ? slot.tier : model.tier };
        const box = el("input", { type: "checkbox", checked: !!slot,
          onchange: (ev) => { toggleSlot(provider, model.id, pick.tier, ev.target.checked); } });
        details.append(el("label", { class: "model-row" }, box, el("span", { class: "name", textContent: model.id }),
          choice(null, pick, "tier", tierOptions, () => { if (box.checked) toggleSlot(provider, model.id, pick.tier, true); })));
      }
      nodes.push(details);
    }
    if (!nodes.length) nodes.push(el("p", { class: "muted" }, provider.groups.length ? "No match." : "Fetch the model list, or add a model id by hand."));
    groupsBox.replaceChildren(...nodes);
  }

  function providerForm(provider) {
    const manual = el("input", { type: "text", placeholder: "Add a model id by hand" });
    const fetchButton = el("button", { class: "btn", onclick: async () => {
      fetchButton.disabled = true;
      fetchButton.textContent = "Fetching…";
      const result = await api().fetch_models(provider);
      fetchButton.disabled = false;
      fetchButton.textContent = "Fetch models";
      error.textContent = result.ok ? "" : result.message;
      if (result.ok) { provider.groups = result.groups; provider.fetched = result.ids; renderGroups(); }
    } }, "Fetch models");
    const name = field("Name", provider, "name");
    name.querySelector("input").addEventListener("change", (ev) => {
      const old = provider.shownName;
      draft.slots.forEach((s) => { if (s.provider === old) s.provider = ev.target.value.trim(); });
      provider.name = provider.shownName = ev.target.value.trim();
      renderList();
    });
    provider.shownName = provider.name;
    return el("div", { class: "form" },
      el("label", { class: "switch" }, el("input", { type: "checkbox", checked: provider.enabled,
        onchange: (ev) => { provider.enabled = ev.target.checked; renderList(); } }), el("span", { class: "track" }), "Provider enabled"),
      el("div", { class: "grid2" }, name,
        choice("API format", provider, "kind", [["openai", "OpenAI-compatible"], ["anthropic", "Anthropic"]]),
        field("Base URL", provider, "base_url"),
        field("API key", provider, "api_key", "password", { placeholder: provider.has_key ? "Saved. Leave blank to keep." : "" }),
        field("…or environment variable", provider, "api_key_env"),
        field("Priority (1 = first)", provider, "priority", "number")),
      el("p", { class: "hint" }, "Changing a base URL forgets the saved key, so it is never sent to another server."),
      el("details", {}, el("summary", { class: "muted" }, "Advanced"),
        el("div", { class: "grid2" }, field("Context window (tokens)", provider, "context_window", "number"),
          field("Max output tokens", provider, "max_output_tokens", "number"),
          field("Timeout (seconds)", provider, "timeout", "number"),
          choice("Token limit field", provider, "max_tokens_param", [["max_tokens", "max_tokens"], ["max_completion_tokens", "max_completion_tokens"]])),
        el("div", { class: "row" },
          el("button", { class: "btn", onclick: () => { provider.clear_key = true; provider.has_key = false; provider.api_key = ""; renderList(); } }, "Forget saved key"),
          el("button", { class: "btn", onclick: () => {
            draft.slots = draft.slots.filter((s) => s.provider !== provider.name);
            draft.providers.splice(current, 1);
            current = draft.providers.length ? 0 : -1;
            renderList();
          } }, "Remove provider"))),
      el("div", { class: "section-title" }, "Active models (all providers)"), selected,
      el("div", { class: "row" }, el("input", { type: "text", placeholder: "Filter models", value: filter,
        oninput: (ev) => { filter = ev.target.value.toLowerCase(); renderGroups(); } }), fetchButton),
      el("div", { class: "row" }, manual, el("button", { class: "btn", onclick: () => {
        const id = manual.value.trim();
        if (id) { toggleSlot(provider, id, "builder", true); manual.value = ""; renderGroups(); }
      } }, "Add")),
      groupsBox);
  }
  function generalForm() {
    return el("div", { class: "form" }, el("div", { class: "grid2" },
      choice("Shell commands", draft, "command_approval", [["ask", "Ask before every command"], ["auto", "Run automatically (risky ones still ask)"]]),
      field("Parallel builders (1-4)", draft, "max_parallel", "number"),
      field("Compress history above (tokens)", draft, "compress_threshold_tokens", "number"),
      field("Step limit in solo mode", draft, "max_steps", "number")),
      el("p", { class: "muted" }, "Keys are stored as plain text in data/config.json. An environment variable avoids that."));
  }
  function renderList() {
    const items = draft.providers.map((p, i) => el("button", { class: `node ${i === current ? "on" : ""}`,
      onclick: () => { current = i; filter = ""; groupsBox.replaceChildren(); renderList(); } },
      el("span", { class: `dot ${p.enabled ? "builder" : ""}` }), el("span", { class: "name", textContent: p.name || "(unnamed)" })));
    const list = el("div", { class: "provider-list" }, ...items,
      el("button", { class: "btn ghost", onclick: () => {
        let n = 1;
        while (draft.providers.some((p) => p.name === `Provider ${n}`)) n++;
        draft.providers.push({ name: `Provider ${n}`, original: "", kind: "openai", base_url: "", api_key: "", api_key_env: "",
          priority: draft.providers.length + 1, context_window: 128000, max_output_tokens: 8192, timeout: 180,
          max_tokens_param: "max_tokens", enabled: true, has_key: false, groups: [] });
        current = draft.providers.length - 1;
        renderList();
      } }, "+ Add provider"),
      el("button", { class: `node ${current === -1 ? "on" : ""}`, onclick: () => { current = -1; renderList(); } }, "General"));
    const scroll = body.querySelector(".form") ? body.querySelector(".form").scrollTop : 0;
    const form = current === -1 ? generalForm() : providerForm(draft.providers[current]);
    body.replaceChildren(list, form);
    if (current !== -1) { renderSelected(); renderGroups(); }
    form.scrollTop = scroll;
  }

  openModal(el("div", { class: "modal-head" }, el("span", { class: "card-title" }, "Settings")), body,
    el("div", { class: "modal-foot" }, error,
      el("button", { class: "btn", onclick: closeModal }, "Cancel"),
      el("button", { class: "btn primary", id: "saveSettings", onclick: async () => {
        const result = await api().save_settings(draft);
        if (!result.ok) { error.textContent = result.message; return; }
        closeModal();
        await refresh(result.state);
        toast("Settings saved.");
      } }, "Save")));
  renderList();
}

// ---- actions --------------------------------------------------------------
async function send() {
  const goal = $("prompt").value.trim();
  if (!goal || app.busy || !app.project) return;
  let result = await api().send(goal, false);
  if (result.confirm) {
    if (!window.confirm("Discard the unfinished task and start this new one?")) return;
    result = await api().send(goal, true);
  }
  if (!result.ok) return toast(result.message);
  $("prompt").value = "";
  await refresh();
}

function wire() {
  document.querySelectorAll("[data-icon]").forEach((n) => n.append(icon(n.dataset.icon)));
  $("toggleSidebar").onclick = () => $("layout").classList.toggle("no-sidebar");
  $("toggleInspector").onclick = () => $("layout").classList.toggle("no-inspector");
  $("themeBtn").onclick = async () => {
    app.theme = app.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = app.theme;
    await api().set_theme(app.theme);
  };
  document.querySelectorAll("#runMode button").forEach((b) => (b.onclick = async () => refresh(await api().set_run_mode(b.dataset.mode))));
  $("failover").onchange = async (ev) => refresh(await api().set_failover(ev.target.checked));
  $("openFolder").onclick = async () => refresh(await api().choose_folder());
  $("openArchive").onclick = async () => { toast("Choose an archive; large ones take a moment."); refresh(await api().choose_archive()); };
  $("recent").onchange = async (ev) => ev.target.value && refresh(await api().open_recent(ev.target.value));
  $("exportArchive").onclick = async () => toast((await api().export_archive()).message);
  $("settingsBtn").onclick = openSettings;
  $("sendBtn").onclick = send;
  $("stopBtn").onclick = async () => { await api().stop(); toast("Stopping after the current request returns."); };
  $("resumeBtn").onclick = async () => { if ((await api().resume()).ok) await refresh(); };
  $("allowBtn").onclick = () => decide(true);
  $("denyBtn").onclick = () => decide(false);
  $("prompt").addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); send(); }
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.ctrlKey && ev.key.toLowerCase() === "b") { ev.preventDefault(); $("toggleSidebar").click(); }
    if (ev.ctrlKey && ev.key.toLowerCase() === "i") { ev.preventDefault(); $("toggleInspector").click(); }
    if (ev.key === "Escape" && !$("overlay").hidden) closeModal();
  });
}

let started = false;
async function boot() {
  if (started || !(window.pywebview && window.pywebview.api && window.pywebview.api.state)) return;
  started = true;
  wire();
  renderStages();
  renderUsage({}, 0, 0);
  await refresh();
  pump();
}
window.addEventListener("pywebviewready", boot);
boot();
