"use strict";
// Every piece of text is set with textContent, never innerHTML: agent output and file
// contents are data and must not be able to add markup or scripts to this page.

let S = null;            // last /api/state
let view = "", viewArg = "", viewTab = "";
let pendingQuestion = "";  // a question picked on an agent's page, put in the composer
let chatAgent = "";      // "" = any agent: the orchestrator picks
let chatItems = [];
let busy = 0;            // jobs started from the chat (asking, sending): polling waits for them
let routineDraft = null; // filled by "Repeat this as a routine"

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "text") el.textContent = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}
const $ = (id) => document.getElementById(id);
const put = (el, ...kids) => { el.append(...kids.flat().filter((k) => k !== null && k !== undefined && k !== false)); return el; };
const fill = (id, ...kids) => { const el = $(id); el.replaceChildren(...kids.flat().filter(Boolean)); return el; };
const agentName = (id) => (S.agents.find((a) => a.id === id) || {}).name || id;
const when = (iso) => iso ? iso.replace("T", " ").slice(0, 16) : "";

async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}

function progress() {
  const bar = h("i");
  const wrap = h("div", { class: "bar indet" }, bar);
  const msg = h("div", { class: "msg" });
  const el = h("div", { class: "progress", role: "status" }, wrap, msg);
  el.update = (m, f) => {
    const parts = String(m || "").split(/(https?:\/\/\S+)/);
    msg.replaceChildren(...parts.map((x, i) => i % 2 ? h("a", { href: x, target: "_blank", rel: "noopener noreferrer", text: "this link" }) : x));
    if (typeof f === "number") { wrap.classList.remove("indet"); bar.style.width = Math.round(f * 100) + "%"; }
    else wrap.classList.add("indet");
  };
  return el;
}

function thinking() {
  // one quiet line while the answer is worked out, like "Sending to Claude Code…"
  const msg = h("span");
  const el = h("div", { class: "thinking", role: "status" }, h("span", { class: "spin", "aria-hidden": "true" }), msg);
  el.update = (m) => { msg.textContent = m || "Working…"; };
  el.update("Answering on this PC…");
  return el;
}

async function runJob(path, body, where, indicator) {
  const p = indicator || progress();
  where.replaceChildren(p);
  const { job } = await api(path, body);
  for (;;) {
    await new Promise((r) => setTimeout(r, 700));
    const j = await api("/api/job/" + job);
    p.update(j.message, j.fraction);
    if (j.status === "done") { p.remove(); return j.result; }
    if (j.status === "error") { p.remove(); throw new Error(j.error); }
  }
}

function error(where, e) { where.append(h("div", { class: "err", text: e.message || String(e) })); }

function tile(k, v, s) { return h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v", text: v }), s ? h("div", { class: "s", text: s }) : null); }

function confirmText(where, text, onYes, box = "Also delete its data") {
  const cb = h("input", { type: "checkbox", id: "confirm-cb" });
  where.replaceChildren(h("div", { class: "warn" }, h("div", { text }),
    box ? h("label", { class: "switch" }, cb, box) : null,
    h("div", { class: "row" }, h("button", { class: "secondary", onclick: () => where.replaceChildren() }, "Cancel"),
      h("button", { class: "primary", onclick: () => onYes(cb.checked) }, "Yes, go ahead"))));
}

// ---- navigation ----------------------------------------------------------------------------
function go(v, arg = "", tab = "") {
  const target = [v, arg, tab].filter(Boolean).map(encodeURIComponent).join("/");
  if (location.hash.slice(1) === target) show(); else location.hash = target;
}

async function show() {
  let [v, a, t] = location.hash.slice(1).split("/");
  a = decodeURIComponent(a || ""); t = decodeURIComponent(t || "");
  S = await api("/api/state");
  closeDrawer();
  const views = ["chat", "agents", "agent", "sources", "routines", "activity", "setup"];
  if (!S.setup_done && v !== "setup") { v = "setup"; a = ""; }
  if (!views.includes(v)) v = "chat";
  view = v; viewArg = a; viewTab = t;
  for (const sec of document.querySelectorAll(".view")) sec.hidden = sec.id !== "v-" + v;
  chrome();
  render();
  if (v !== "chat") window.scrollTo(0, 0);
}

function chrome() {
  document.body.classList.toggle("first-run", !S.setup_done);
  $("ver").textContent = "v" + S.version;
  $("home").textContent = "Data folder: " + S.home;
  fill("status",
    h("span", {}, h("span", { class: "dot" + (S.plan ? " on" : "") }), S.plan ? S.plan.processor.toUpperCase() + " · " + S.models[S.plan.model].name : "Not set up"),
    h("span", {}, h("span", { class: "dot" + (S.running ? " on" : "") }), S.running ? "Model running" : "Model stopped"),
    h("span", {}, h("span", { class: "dot" + (S.large_model.enabled ? " on" : "") }), S.large_model.enabled ? "Large model: " + S.large_model.provider_name : "Large model off"));
  for (const b of document.querySelectorAll("#side button")) b.classList.toggle("active", b.dataset.view === (view === "agent" ? "agents" : view));
  $("n-agents").textContent = S.agents.length ? S.agents.length : "";
  $("n-sources").textContent = S.sources.length ? S.sources.length : "";
  $("n-routines").textContent = S.routines.length ? S.routines.length : "";
}

function render() {
  ({ setup: renderSetup, chat: renderChat, agents: renderAgents, agent: renderAgent, sources: renderSources, routines: renderRoutines, activity: renderActivity })[view]();
}

async function refresh() { S = await api("/api/state"); chrome(); render(); }

// ---- setup ----------------------------------------------------------------------------------
function renderSetup() {
  const step = ["machine", "install", "test"].includes(viewArg) ? viewArg :
    !S.plan ? "machine" : !(S.runtime_installed && S.model_installed) ? "install" : "test";
  const done = { machine: !!S.plan, install: S.runtime_installed && S.model_installed, test: S.setup_done };
  for (const b of document.querySelectorAll("#steps button")) {
    b.classList.toggle("active", b.dataset.step === step);
    b.classList.toggle("done", !!done[b.dataset.step]);
  }
  for (const p of document.querySelectorAll(".step-panel")) p.hidden = p.id !== step;
  ({ machine: renderMachine, install: renderInstall, test: renderTest })[step]();
  renderSettings();
}

function renderMachine() {
  const hw = S.hardware;
  if (!hw) { fill("hw"); fill("plan"); return; }
  const gpu = hw.gpus.length ? hw.gpus.map((g) => `${g.name} (${g.kind === "integrated" ? "integrated, shares system memory" : g.kind + (g.vram_gb ? ", " + g.vram_gb + " GB" : "")})`).join("; ") : "None usable";
  const npu = hw.npus.length ? hw.npus.map((n) => `${n.name}: ${n.runtime ? "supported" : "not supported yet"}`).join("; ") : "None found";
  fill("hw", h("div", { class: "grid" },
    tile("Processor", hw.cpu.name, `${hw.cpu.cores || "?"} cores, ${hw.cpu.threads || "?"} threads`),
    tile("Memory", hw.ram_gb + " GB", "The model needs about 3 GB of it"),
    tile("Graphics", gpu, hw.gpus.length ? "Used through Vulkan" : ""),
    tile("NPU", npu, (hw.npus.find((n) => n.note) || {}).note || ""),
    tile("Power", hw.battery.present ? (hw.battery.on_battery ? "On battery" : "Plugged in") : "Desktop", hw.os)));
  if (!hw.supported) { fill("plan", h("div", { class: "err", text: "This version runs on Windows only." })); return; }
  renderPlan();
}

const PROC_TEXT = {
  gpu: "Fastest for many short questions. Uses more power.",
  npu: "Uses about half the power and reads long documents fastest, but each request has about 2.5 s of fixed delay.",
  cpu: "Works everywhere. Slowest; use it if the others fail the self-test.",
};

function renderPlan() {
  const p = S.plan;
  const box = fill("plan", h("h2", { text: p ? "Your setup" : "Recommended setup" }));
  if (p) {
    box.append(h("div", { class: "why" }, h("strong", { text: `${p.processor.toUpperCase()} · ${S.models[p.model].name} · ${S.runtime_name}` }), h("ul", { class: "reads" }, [].concat(p.why).map((w) => h("li", { text: w })))));
    for (const w of p.warnings || []) box.append(h("div", { class: "warn", text: w }));
  }
  box.append(h("h3", { text: "Run the model on" }));
  const choice = h("div", { class: "choice" });
  for (const o of S.options) {
    const id = "proc-" + o.processor;
    choice.append(h("label", { for: id, class: p && p.processor === o.processor ? "sel" : "" },
      h("input", { type: "radio", name: "proc", id, value: o.processor, checked: p ? p.processor === o.processor : null }),
      h("div", {}, h("strong", { text: `${o.processor.toUpperCase()}: ${o.device_name || ""}` }),
        h("div", { class: "d", text: PROC_TEXT[o.processor] }))));
  }
  box.append(choice);
  const sel = h("select", { id: "model" }, Object.entries(S.models).map(([k, m]) =>
    h("option", { value: k, selected: p && p.model === k ? true : null, disabled: S.hardware.ram_gb < m.min_ram_gb ? true : null },
      `${m.name}${m.tested ? "" : " (not yet tested by us)"}${S.hardware.ram_gb < m.min_ram_gb ? " — needs " + m.min_ram_gb + " GB" : ""}`)));
  box.append(h("label", { for: "model", text: "Model" }), sel);
  box.append(h("div", { class: "row" },
    h("button", { class: "secondary", onclick: () => choose({ prefer: "speed" }) }, "Recommend for speed"),
    h("button", { class: "secondary", onclick: () => choose({ prefer: "battery" }) }, "Recommend for battery"),
    h("button", { class: "primary", onclick: () => {
      const r = document.querySelector("input[name=proc]:checked");
      choose({ processor: r ? r.value : null, model: $("model").value });
    } }, "Use this setup"),
    p ? h("button", { class: "primary", onclick: () => go("setup", "install") }, "Next: install →") : null));
}

async function choose(body) {
  try { await api("/api/plan", body); await refresh(); }
  catch (e) { error($("plan"), e); }
}

function renderInstall() {
  const p = S.plan;
  if (!p) { fill("install-body", h("p", { text: "Check your machine first." }), h("button", { class: "primary", onclick: () => go("setup", "machine") }, "Check this machine")); return; }
  const box = fill("install-body",
    h("table", {}, h("tr", {}, h("th", { text: "Part" }), h("th", { text: "What" }), h("th", { text: "Status" })),
      h("tr", {}, h("td", { text: "Runtime" }), h("td", { text: S.runtime_name }), h("td", { text: S.runtime_installed ? "Installed, checksum verified" : "Not installed" })),
      h("tr", {}, h("td", { text: "Model" }), h("td", { text: S.models[p.model].name + (p.runtime === "flm" ? " (NPU build, fetched by FastFlowLM)" : " (Q4_K_M or Q8_0 GGUF)") }),
        h("td", { text: S.model_installed ? "Installed, checksum verified" : "Not installed" })),
      h("tr", {}, h("td", { text: "Server" }), h("td", { text: "127.0.0.1 only; " + (p.runtime === "flm" ? "FastFlowLM" : "llama-server with a private key") }),
        h("td", { text: S.running ? "Running" : "Stopped" }))));
  const out = h("div");
  const ready = S.runtime_installed && S.model_installed;
  box.append(h("div", { class: "row" },
    !ready ? h("button", { class: "primary", onclick: () => act("/api/install", out) }, "Download and install (about 2–3 GB)") : null,
    ready && !S.running ? h("button", { class: "primary", onclick: () => act("/api/start", out) }, "Start the model") : null,
    S.running ? h("button", { class: "secondary", onclick: async () => { await api("/api/stop", {}); refresh(); } }, "Stop the model") : null,
    S.running ? h("button", { class: "primary", onclick: () => go("setup", "test") }, "Next: self-test →") : null), out);
}

async function act(path, out) {
  try { await runJob(path, {}, out); await refresh(); }
  catch (e) { error(out, e); }
}

function renderTest() {
  const r = S.selftest;
  $("btn-test").disabled = !S.running;
  const box = fill("test-body", !S.running ? h("div", { class: "warn", text: "Start the model first, in step 2." }) : null);
  if (!r) return;
  const same = r.plan && S.plan && r.plan.processor === S.plan.processor && r.plan.model === S.plan.model;
  if (!same) box.append(h("div", { class: "warn", text: "This result is for a different setup from the one you're using now. Run the self-test again." }));
  const untested = S.agents.filter((a) => !a.selftested);
  if (untested.length) box.append(h("div", { class: "warn", text: `Added since this test: ${untested.map((a) => a.name).join(", ")}. Run the self-test again so ${untested.length > 1 ? "they are" : "it is"} tested on this machine.` }));
  const all = [...r.checks, ...Object.values(r.agents || {}).flatMap((a) => a.checks || [])];
  const verdict = { pass: "Everything passed.", warn: "It works, with warnings: read them before relying on it.", fail: "Something failed: try another processor or model in step 1." }[r.verdict];
  box.append(h("div", { class: r.verdict === "fail" ? "err" : r.verdict === "warn" ? "warn" : "why" },
    h("strong", { text: verdict }), h("div", { class: "msg", text: `Tested ${when(r.at)} on ${r.plan ? r.plan.processor.toUpperCase() + " · " + S.models[r.plan.model].name : "?"} in ${r.seconds} s.` })));
  box.append(h("table", {}, h("tr", {}, h("th", { text: "Check" }), h("th", { text: "Result" }), h("th", { text: "Detail" })),
    all.map((c) => h("tr", {}, h("td", { text: c.name }), h("td", {}, h("span", { class: "badge " + c.result, text: c.result })), h("td", { text: c.detail })))));
  if (S.setup_done) box.append(h("div", { class: "row" }, h("button", { class: "primary", onclick: () => go(S.agents.length ? "chat" : "agents") }, S.agents.length ? "Open the chat →" : "Next: add your first agent →")));
}

function renderSettings() {
  const box = $("settings");
  box.hidden = !S.setup_done;
  if (!S.setup_done) return;
  const list = h("div", { class: "choice" }, h("div", { class: "msg", text: "Looking for Claude Code and Codex on this PC…" }));
  const out = h("div");
  box.replaceChildren(h("h2", { text: "Large model for hard questions" }),
    h("p", { class: "msg", text: "Simple questions are answered on this PC. Hard ones are masked here first (names, account numbers and amounts are replaced) and checked for leaks; the provider you choose gets only that masked text. Names are restored here, and every number in its answer is checked. Each answer's Details show exactly what was sent." }),
    h("label", { class: "switch" }, h("input", { type: "checkbox", checked: S.large_model.enabled ? true : null, onchange: async (e) => {
      await api("/api/settings", { large_model_enabled: e.target.checked }); S = await api("/api/state"); chrome(); } }),
      "Send hard questions to the large model. Anything that fails the leak check is never sent."),
    list, out,
    h("p", { class: "msg", text: "Claude Code and Codex can normally read files and run commands. Here they run with their file, shell, web and MCP tools turned off, in an empty folder, without your own instruction or memory files; if one tries to use a tool anyway, it is stopped and its answer thrown away. This tool reads your files itself and passes on only the masked text." }),
    h("p", { class: "msg", text: "Your data, chat and routines are in " + S.home + ", encrypted for your Windows account." }),
    thisPcCard(), gmailCard());
  api("/api/providers", {}).then(({ providers }) => {
    list.replaceChildren(...providers.map((p) => providerRow(p, out)));
  }).catch((e) => { list.replaceChildren(); error(list, e); });
}

function thisPcCard() {
  const a = S.autostart || {}, out = h("div");
  const addr = S.ui_port ? `http://127.0.0.1:${S.ui_port}/` : location.origin + "/";
  return h("div", { class: "card form", id: "pc-card" }, h("h2", { text: "Opening the app" }),
    h("p", { class: "msg" }, "Its address stays ", h("code", { text: addr }), ". In this browser it keeps working after a refresh, from a bookmark, and after you restart the computer, as long as the app is running. Another browser needs the private link from the app's window once."),
    a.supported ? h("label", { class: "switch" }, h("input", { type: "checkbox", id: "autostart", checked: a.on ? true : null, onchange: async (e) => {
      out.replaceChildren();
      try { await api("/api/autostart", { on: e.target.checked }); await refresh();
        toast(e.target.checked ? "The app will start, minimised, when you sign in to Windows." : "The app won't start by itself any more."); }
      catch (err) { e.target.checked = !e.target.checked; error(out, err); } } }),
      "Start the app when I sign in to Windows (minimised; it also starts the model)") : null,
    a.supported ? h("p", { class: "msg", text: "This adds one shortcut to your own Startup folder, and turning it off deletes it. Nothing else in Windows changes." }) : null,
    out);
}

function gmailCard() {
  const g = S.gmail, out = h("div");
  const box = h("div", { class: "card form", id: "gmail-card" }, h("h2", { text: "Gmail (optional)" }),
    h("p", { class: "msg", text: "Some statements arrive by email, such as your mutual fund CAS. With Gmail connected, a source can read the attachments of emails from senders you approve. The emails' own text isn't read or kept, and Claude Code and Codex never see your mail." }));
  if (g.connected) {
    box.append(h("p", {}, h("span", { class: "badge pass", text: "connected" }), " ", g.email, h("span", { class: "msg", text: ` · since ${when(g.since)}` })),
      h("p", { class: "msg", text: "Google's permission is read-only (gmail.readonly), but it covers all your mail: Google has none narrower that can read attachments. This tool itself only runs each Gmail source's search, and checks each email's sender before downloading anything. Internet: " + g.hosts.join(", ") + " only." }),
      h("div", { class: "row" }, h("button", { class: "link danger", onclick: () => confirmText(out, "Disconnect Gmail? Every Gmail source is revoked and its records deleted, and Google is asked to end this tool's access.", async () => {
        try { const r = await api("/api/gmail/disconnect", {}); await refresh(); toast(`Gmail disconnected${r.revoked.length ? `; ${r.revoked.length} source(s) revoked` : ""}.`); } catch (e) { error(out, e); }
      }, null) }, "Disconnect Gmail")), out);
    return box;
  }
  const file = h("input", { type: "file", id: "gmail-client", accept: ".json,application/json" });
  file.addEventListener("change", async () => {
    out.replaceChildren();
    try {
      const doc = JSON.parse(await file.files[0].text());
      await api("/api/gmail/client", { file: doc });
      await refresh(); toast("Client file saved. Now connect Gmail.");
    } catch (e) { error(out, e instanceof SyntaxError ? new Error("That isn't a JSON file.") : e); }
  });
  box.append(h("details", { open: g.client ? null : true }, h("summary", { text: "1 · Your own Google OAuth client (one time, about 10 minutes)" }),
      h("ol", { class: "msg" },
        h("li", { text: "In Google Cloud Console (console.cloud.google.com), create a project of your own and enable the Gmail API." }),
        h("li", { text: "Under Google Auth Platform, set it up for External users and, under Audience, add your own Gmail address as a test user." }),
        h("li", { text: "Under Clients, create an OAuth client of type Desktop app and download its JSON file." }),
        h("li", { text: "Choose that file here. It stays on this PC, encrypted." })),
      h("p", { class: "note", text: "While the app in Google Cloud is in Testing, Google ends the sign-in after 7 days and you connect again. Publishing it for your own use stops that; Google then shows an \"unverified app\" warning, because only you use it." }),
      h("label", { for: "gmail-client", text: g.client ? `Client ${g.client_id} saved. Choose another file to replace it:` : "OAuth client file (.json)" }), file),
    h("h3", { class: "sec", text: "2 · Connect" }),
    h("p", { class: "msg", text: "Your browser opens Google's own sign-in page. This tool never sees your Google password. It asks for read-only access." }),
    h("div", { class: "row" }, h("button", { class: "primary", disabled: g.client ? null : true, onclick: async () => {
      try { const r = await runJob("/api/gmail/connect", {}, out); await refresh(); toast(`Gmail connected: ${r.email}.`); } catch (e) { error(out, e); }
    } }, "Connect Gmail")), out);
  return box;
}

function providerRow(p, out) {
  const id = "prov-" + p.id;
  const model = h("input", { type: "text", id: "model-" + p.id, value: p.model || "", placeholder: p.kind === "api" ? "claude-opus-5-5" : "its default model",
    onchange: async (e) => { if (p.selected) await api("/api/settings", { provider: p.id, model: e.target.value }); } });
  const test = h("button", { class: "secondary", disabled: p.available ? null : true, onclick: async () => {
    try {
      const r = await runJob("/api/providers/test", { id: p.id, model: model.value }, out);
      out.replaceChildren(r.error ? h("div", { class: "err", text: r.error })
        : h("div", { class: "why" }, h("strong", { text: `${r.provider} answered in ${r.seconds} s, with no tools: ` }), r.text,
            h("div", { class: "msg", text: "It was sent this made-up, already-masked question: " + r.sent.replace(/\s+/g, " ") })));
    } catch (e) { error(out, e); }
  } }, "Test");
  return h("label", { for: id, class: p.selected ? "sel" : "" },
    h("input", { type: "radio", name: "provider", id, value: p.id, checked: p.selected ? true : null, onchange: async () => {
      await api("/api/settings", { provider: p.id, model: model.value }); S = await api("/api/state"); chrome(); renderSettings(); } }),
    h("div", { class: "grow" },
      h("div", { class: "row tight spread" }, h("strong", { text: p.name }), h("span", { class: "badge " + (p.available ? "pass" : "warn"), text: p.available ? "ready" : "not ready" })),
      h("div", { class: "d", text: "Uses " + p.uses + "." }),
      h("div", { class: "d", text: p.detail }),
      h("div", { class: "row tight" }, h("span", { class: "d", text: "Model" }), model, test)));
}

$("btn-check").addEventListener("click", async () => {
  const out = $("hw");
  try { await runJob("/api/check", {}, out); await api("/api/plan", { prefer: "speed", save: !S.plan }); await refresh(); }
  catch (e) { error(out, e); }
});
$("btn-test").addEventListener("click", async () => {
  const out = $("test-body");
  try { await runJob("/api/selftest", {}, out); await refresh(); } catch (e) { error(out, e); }
});
for (const b of document.querySelectorAll("#steps button")) b.addEventListener("click", () => go("setup", b.dataset.step));

// ---- chat -----------------------------------------------------------------------------------
let composer = null;

function buildComposer() {
  const sel = h("select", { id: "chat-agent", "aria-label": "Which agent answers", onchange: (e) => { chatAgent = e.target.value; examples(); } });
  const ta = h("textarea", { id: "chat-q", rows: "1", placeholder: "Ask about your data…", "aria-label": "Your question",
    oninput: () => grow(ta),
    onkeydown: (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); ask(); } } });
  const btn = h("button", { class: "send", "aria-label": "Send", title: "Send (Enter)", onclick: () => ask() }, "↑");
  const ex = h("div", { class: "examples" });
  const note = h("div", { class: "fine" });
  composer = { sel, ta, btn, ex, note };
  $("composer").replaceChildren(ex, h("div", { class: "box" }, ta, h("div", { class: "box-foot" }, sel, btn)), note);
}

function grow(ta) { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight, 220) + "px"; }

function composerNote() {
  const lm = S.large_model;
  composer.note.textContent = "Answers come from this PC. " + (lm.enabled
    ? `Hard questions go to ${lm.provider_name} with names and numbers masked.`
    : "Sending hard questions to a large model is off (Setup).") + " Start with @agent to ask one agent.";
}

function examples() {
  const ready = S.agents.filter((a) => a.ready);
  const pick = chatAgent ? ready.filter((a) => a.id === chatAgent) : ready;
  const list = chatItems.length && !chatAgent ? [] : pick.flatMap((a) => a.examples.slice(0, chatAgent ? 4 : 2));
  composer.ex.replaceChildren(...list.map((x) => h("button", { onclick: () => { composer.ta.value = x; composer.ta.focus(); } }, x)));
}

function renderChat() {
  if (!composer) buildComposer();
  if (chatAgent && !S.agents.some((a) => a.id === chatAgent)) chatAgent = "";
  composer.sel.replaceChildren(
    h("option", { value: "", selected: chatAgent ? null : true, text: S.agents.length > 1 ? "Any agent: the orchestrator picks" : "Any agent" }),
    ...S.agents.map((a) => h("option", { value: a.id, selected: a.id === chatAgent ? true : null, text: a.name + (a.ready ? "" : " (no data yet)") })));
  composer.btn.disabled = !S.running || !S.agents.length;
  if (pendingQuestion) { composer.ta.value = pendingQuestion; pendingQuestion = ""; setTimeout(() => { grow(composer.ta); composer.ta.focus(); }, 0); }
  composerNote();
  const top = fill("chat-top");
  if (!S.running) {
    const out = h("div");
    top.append(h("div", { class: "warn" }, "The model is stopped, so questions and routines can't run. ",
      h("button", { class: "link", onclick: async () => { try { await runJob("/api/start", {}, out); refresh(); } catch (e) { error(out, e); } } }, "Start it"), out));
  }
  loadChat(true);
}

async function loadChat(force) {
  const { items } = await api("/api/chat", {});
  const changed = force || items.length !== chatItems.length || (items.at(-1) || {}).id !== (chatItems.at(-1) || {}).id;
  chatItems = items;
  if (!changed) return;
  const log = $("chat-log");
  log.replaceChildren(...(chatItems.length ? chatItems.map(turnView) : [emptyChat()]));
  examples();
  const target = viewArg && $("item-" + viewArg);
  if (target) { target.scrollIntoView({ block: "start" }); target.classList.add("flash"); }
  else window.scrollTo(0, document.body.scrollHeight);
}

function emptyChat() {
  if (!S.agents.length) {
    return h("div", { class: "empty" }, h("h2", { text: "Add your first agent" }),
      h("p", { text: "Agents answer questions from data you connect. Download an agent package, add it, and try it with its sample data." }),
      h("button", { class: "primary", onclick: () => go("agents") }, "Add an agent"));
  }
  const ready = S.agents.filter((a) => a.ready);
  return h("div", { class: "empty" }, h("h2", { text: "Ask about your data" }),
    h("p", { text: ready.length ? `Your agents: ${S.agents.map((a) => a.name).join(", ")}. Ask anything; the orchestrator sends it to the right one. Or choose an agent below.`
      : "None of your agents has data yet. Open one to add a source, or try its sample data." }),
    ready.length ? null : h("button", { class: "primary", onclick: () => go("agents") }, "Go to your agents"));
}

async function ask() {
  const text = composer.ta.value.trim();
  if (!text || busy || !S.running) return;
  let agent = chatAgent, question = text;
  const m = text.match(/^@(\S+)\s+([\s\S]+)$/);
  if (m) {
    const key = m[1].toLowerCase();
    const a = S.agents.find((x) => x.id === key || x.name.toLowerCase().replace(/\s+/g, "").startsWith(key));
    if (a) { agent = a.id; question = m[2]; }
  }
  busy++;
  composer.btn.disabled = true;
  composer.ta.value = "";
  grow(composer.ta);
  const slot = h("div");
  const turn = h("div", { class: "turn" }, youBubble(question, agent, new Date().toISOString()), slot);
  const log = $("chat-log");
  if (!chatItems.length) log.replaceChildren();
  log.append(turn);
  window.scrollTo(0, document.body.scrollHeight);
  try {
    const item = await runJob("/api/ask", { question, agent }, slot, thinking());
    chatItems.push(item);
    turn.replaceWith(turnView(item));
  } catch (e) { error(slot, e); composer.ta.value = text; }
  finally { busy--; composer.btn.disabled = !S.running; examples(); window.scrollTo(0, document.body.scrollHeight); }
}

function youBubble(q, agent, at) {
  return h("div", { class: "you" }, h("div", { class: "bubble", title: when(at) + (agent ? " · asked " + agentName(agent) : ""), text: q }));
}

function turnView(it) {
  const t = h("div", { class: "turn", id: "item-" + it.id });
  if (it.kind === "routine") {
    t.append(h("div", { class: "routine-tag", text: `Routine · ${it.routine.name} · ${it.routine.schedule}${it.late ? " · ran late" : ""}` }));
  }
  t.append(youBubble(it.question, it.agent_choice, it.at), answerView(it.result, it));
  return t;
}

$("btn-clear").addEventListener("click", () => {
  const top = $("chat-top");
  confirmText(top, "Clear the chat? Every question and answer, including routine results, is deleted from this computer. The activity log keeps its record of what happened, without the content.", async () => {
    await api("/api/chat/clear", {}); top.replaceChildren(); loadChat(true);
  }, null);
});

// ---- a small, safe Markdown renderer: builds elements, never HTML strings ----
function inline(text, marks) {
  const out = [];
  // no underscore emphasis: masked tokens such as EQ_1 or PERSON_1 contain underscores
  const re = /(`[^`]+`|\*\*[^*]+\*\*|\*[^*\s][^*]*\*)/g;
  let last = 0, m;
  const plain = (str) => {
    if (!marks || !marks.length) { out.push(str); return; }
    str.split(marks).forEach((part, i) => part && out.push(i % 2 ? h("mark", { title: "Not in your data and not simple arithmetic on it", text: part }) : part));
  };
  while ((m = re.exec(text))) {
    if (m.index > last) plain(text.slice(last, m.index));
    const t = m[0];
    if (t[0] === "`") out.push(h("code", { text: t.slice(1, -1) }));
    else if (t.startsWith("**")) out.push(h("strong", {}, ...inline(t.slice(2, -2), marks)));
    else out.push(h("em", {}, ...inline(t.slice(1, -1), marks)));
    last = m.index + t.length;
  }
  if (last < text.length) plain(text.slice(last));
  return out;
}

function markdown(src, unchecked = []) {
  const esc = unchecked.map((u) => u.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).sort((a, b) => b.length - a.length);
  const marks = esc.length ? new RegExp("(" + esc.join("|") + ")") : null;
  const lines = String(src || "").replace(/\r/g, "").split("\n");
  const root = h("div", { class: "md" });
  let i = 0;
  const isTable = (l) => /^\s*\|.*\|\s*$/.test(l);
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    if (line.startsWith("```")) {
      const code = []; i++;
      while (i < lines.length && !lines[i].startsWith("```")) code.push(lines[i++]);
      i++; root.append(h("pre", {}, h("code", { text: code.join("\n") }))); continue;
    }
    const hd = line.match(/^(#{1,6})\s+(.*)$/);
    if (hd) { root.append(h("h" + Math.min(hd[1].length + 1, 5), {}, ...inline(hd[2], marks))); i++; continue; }
    if (/^\s*([-*_])\s*\1\s*\1[\s\1]*$/.test(line)) { root.append(h("hr")); i++; continue; }
    if (isTable(line) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
      const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const head = cells(line); i += 2;
      const rows = [];
      while (i < lines.length && isTable(lines[i])) rows.push(cells(lines[i++]));
      root.append(h("div", { class: "md-table" }, h("table", {},
        h("thead", {}, h("tr", {}, ...head.map((c) => h("th", {}, ...inline(c, marks))))),
        h("tbody", {}, ...rows.map((r) => h("tr", {}, ...r.map((c) => h("td", {}, ...inline(c, marks)))))))));
      continue;
    }
    if (/^\s*>/.test(line)) {
      const q = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) q.push(lines[i++].replace(/^\s*>\s?/, ""));
      root.append(h("blockquote", {}, ...inline(q.join(" "), marks))); continue;
    }
    const li = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
    if (li.test(line)) {
      const ordered = /\d/.test(line.match(li)[2]);
      const list = h(ordered ? "ol" : "ul");
      let cur = null;
      while (i < lines.length && (li.test(lines[i]) || (/^\s{2,}\S/.test(lines[i]) && cur))) {
        const m = lines[i].match(li);
        if (m && m[1].length < 2) { cur = h("li", {}, ...inline(m[3], marks)); list.append(cur); }
        else if (m) { let sub = cur.querySelector(":scope > ul, :scope > ol"); if (!sub) { sub = h(/\d/.test(m[2]) ? "ol" : "ul"); cur.append(sub); } sub.append(h("li", {}, ...inline(m[3], marks))); }
        else cur.append(" ", ...inline(lines[i].trim(), marks));
        i++;
      }
      root.append(list); continue;
    }
    const para = [];
    while (i < lines.length && lines[i].trim() && !/^(#{1,6}\s|```|\s*>|\s*([-*+]|\d+[.)])\s)/.test(lines[i]) && !isTable(lines[i])) para.push(lines[i++].trim());
    if (!para.length) { para.push(lines[i++].trim()); }
    root.append(h("p", {}, ...inline(para.join(" "), marks)));
  }
  return root;
}

// ---- answers ----
function provenanceView(p) {
  if (!p) return null;
  const warn = [...p.stale.map((x) => "Old data: " + x), ...p.missing.map((x) => "Missing: no " + x + " from any source"), ...p.broken.map((x) => "Broken source: " + x), ...(p.expired || [])];
  return h("div", {}, h("div", { text: "Based on: " + (p.sources.map((s) => `${s.source} (as of ${s.as_of})`).join("; ") || "no sources") }),
    warn.length ? h("div", { class: "warn", text: warn.join(". ") + "." }) : null);
}

function snapshotNote(st, agentId) {
  if (!st || st.state === "confirmed") return null;
  return h("div", { class: "note" }, st.text + " ", h("button", { class: "link", onclick: () => go("agent", agentId, "check") }, "Check it"));
}

function checkTable(s) {
  if (!s.number_check || !s.number_check.length) return null;
  return h("div", {}, h("h4", { text: "How each number was checked" }),
    h("table", {}, s.number_check.map((c) => h("tr", {}, h("td", { text: c.text }),
      h("td", { text: c.status === "unchecked" ? "not checked" : c.status === "given" ? "in your data" : "worked out" }),
      h("td", { text: c.status === "computed" ? c.how : "" })))));
}

function foot(parts, details, it) {
  const bits = parts.filter(Boolean).join(" · ");
  const row = h("div", { class: "foot-line" }, h("span", { text: bits }));
  if (details.some(Boolean)) {
    const box = h("div", { class: "details", hidden: true }, ...details.filter(Boolean));
    row.append(h("button", { class: "link", onclick: (e) => { box.hidden = !box.hidden; e.target.textContent = box.hidden ? "Details" : "Hide details"; } }, "Details"));
    if (it && it.kind === "ask") row.append(h("button", { class: "link", onclick: () => { routineDraft = { question: it.question, agent: it.agent_choice || "" }; go("routines"); } }, "Repeat on a schedule"));
    return h("div", {}, row, box);
  }
  return row;
}

function sentAnswer(r, s, it) {
  if (s.status === "error") {
    const out = h("div");
    return h("div", { class: "assistant" }, h("div", { class: "err", text: s.answer }),
      h("button", { class: "link", onclick: () => sendNow(r, it, out) }, "Try again"), out);
  }
  const unchecked = s.unchecked || [];
  return h("div", { class: "assistant" }, markdown(s.answer, unchecked),
    unchecked.length ? h("div", { class: "note", text: s.note }) : null,
    snapshotNote(r.snapshot, r.agent),
    foot([s.provider || "Large model", s.seconds ? s.seconds + " s" : "", "names restored on this PC", unchecked.length ? "" : "numbers checked"],
      [s.note && !unchecked.length ? h("div", { text: s.note }) : null, checkTable(s), provenanceView(r.provenance),
       h("h4", { text: "What was sent (masked)" }), h("pre", { text: r.masked_context + "\n\n" + r.masked_question })], it));
}

async function sendNow(r, it, out) {
  busy++;
  try {
    const s = await runJob("/api/send", { pending_id: r.pending_id }, out, thinking());
    const el = out.closest(".assistant");
    (el || out).replaceWith(sentAnswer(r, s, it));
  } catch (e) { error(out, e); }
  finally { busy--; }
}

function answerView(r, it) {
  const who = r.agent_name ? r.agent_name : "";
  if (r.status === "error") return h("div", { class: "assistant" }, h("div", { class: "err", text: r.answer }));
  if (r.status === "refused" || r.status === "blocked") {
    return h("div", { class: "assistant" }, markdown(r.answer), foot([r.status === "blocked" ? "Stopped by the leak check: nothing was sent" : "Refused: the tool only answers questions"], []));
  }
  if (r.status === "no_data") {
    return h("div", { class: "assistant" }, markdown(r.answer),
      h("button", { class: "secondary", onclick: () => go("agent", r.agent, "data") }, `Set up ${r.agent_name}`));
  }
  if (r.status === "answered" || r.status === "withheld") {
    return h("div", { class: "assistant" },
      r.status === "withheld" ? h("div", { class: "note", text: r.note }) : markdown(r.answer),
      snapshotNote(r.snapshot, r.agent),
      foot(["On this PC", who, r.seconds + " s"], [provenanceView(r.provenance), h("h4", { text: "The computed facts it used" }), h("pre", { text: r.facts })], it));
  }
  // a hard question
  if (it && it.sent) return sentAnswer(r, it.sent, it);
  const out = h("div");
  return h("div", { class: "assistant" },
    h("p", { text: S.large_model.enabled ? "This one needs a large model." : "This one needs a large model, and sending is turned off." }),
    h("div", { class: "row" },
      h("button", { class: "secondary", onclick: async () => {
        if (!S.large_model.enabled) { await api("/api/settings", { large_model_enabled: true }); S = await api("/api/state"); chrome(); composerNote(); }
        sendNow(r, it, out); } }, S.large_model.enabled ? `Ask ${S.large_model.provider_name}` : `Turn on sending and ask ${S.large_model.provider_name}`)),
    out, foot([who, "masked and leak-checked, not sent"], [h("h4", { text: "What would be sent (masked)" }), h("pre", { text: r.masked_context + "\n\n" + r.masked_question })]));
}

// ---- agents ---------------------------------------------------------------------------------
// ---- agents, sources and their side panels -------------------------------------------------
// Every screen here is drawn from each agent's signature (its manifest): the kinds of data it
// needs, why, its settings and what it may do. Sources are connected once and can feed several agents.
const typeLabel = (t) => (S.types[t] || {}).label || t.replace(/_/g, " ");
const TYPE_TEXT = (types) => types.filter((t) => t !== "identifiers").map(typeLabel).join(", ");
const srcById = (id) => S.sources.find((c) => c.id === id);
const KIND = { folder: "Folder", gmail: "Gmail", mcp: "MCP", api: "API" };
const HOW = (c) => KIND[c.transport || c.kind] || c.kind;
const PALETTE = ["#2457c5", "#1f7a4d", "#7a4fc2", "#b4532a", "#0f6f86", "#5b6878"];
const STATUS = { ready: ["Ready", "p-ok"], check: ["Check data", "p-warn"], needs: ["Needs data", "p-idle"] };

function ago(iso) {
  if (!iso) return "";
  const days = Math.floor((Date.now() - new Date(iso).getTime()) / 864e5);
  return days <= 0 ? "today" : days === 1 ? "yesterday" : days < 45 ? `${days} days ago` : iso.slice(0, 10);
}

function agentIcon(a, big) {
  const el = h("span", { class: "icon" + (big ? " big" : ""), "aria-hidden": "true", text: (a.name || "?").trim()[0].toUpperCase() });
  let n = 0;
  for (const ch of a.id) n = (n * 31 + ch.charCodeAt(0)) % 997;
  el.style.background = a.color || PALETTE[n % PALETTE.length];   // set through the DOM, which the page's CSP allows
  return el;
}

function pill(text, kind) { return h("span", { class: "pill " + kind, text }); }
function statusPill(a) { const [t, k] = STATUS[a.status] || STATUS.needs; return pill(t, k); }
function agentBadge(a) { return statusPill(a); }

function slotHas(slot) { return Object.values(slot.counts || {}).some((n) => n > 0); }
function lastRead(ids) {
  const at = ids.map((id) => (srcById(id) || {}).status).filter((s) => s && s.at).map((s) => s.at).sort().pop();
  return at ? ago(at) : "";
}

function toast(text, action, onAction) {
  const el = h("div", { class: "toast", role: "status" }, h("span", { text }),
    action ? h("button", { class: "link", onclick: () => { el.remove(); onAction(); } }, action) : null,
    h("button", { class: "x", "aria-label": "Dismiss", onclick: () => el.remove() }, "×"));
  $("toasts").append(el);
  setTimeout(() => el.remove(), 12000);
}

// ---- the side panel (one at a time) ----
let drawerClosed = null;
function openDrawer(title, body, opts = {}) {
  $("drawer-title").textContent = title;
  $("drawer-body").replaceChildren(body);
  $("drawer").classList.toggle("wide", !!opts.wide);
  $("drawer").hidden = false; $("scrim").hidden = false;
  document.body.classList.add("drawer-open");
  drawerClosed = opts.onClose || null;
  setTimeout(() => { const f = $("drawer-body").querySelector("input, select, button, textarea"); (f || $("drawer-x")).focus(); }, 30);
}
function closeDrawer() {
  if ($("drawer").hidden) return;
  $("drawer").hidden = true; $("scrim").hidden = true;
  document.body.classList.remove("drawer-open");
  const cb = drawerClosed; drawerClosed = null;
  if (cb) cb();
}
$("drawer-x").addEventListener("click", closeDrawer);
$("scrim").addEventListener("click", closeDrawer);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });

// ---- Agents ----
function renderAgents() {
  const box = fill("agents-body");
  box.append(h("div", { class: "page-head" },
    h("div", {}, h("h1", { text: "Agents" }),
      h("p", { class: "lead", text: "Each agent answers from the data you connect. Open one to choose where its data comes from, change its settings or check what it sees." })),
    h("button", { class: "primary", onclick: addAgentDrawer }, "+ Add an agent")));
  if (!S.agents.length) {
    box.append(h("div", { class: "card empty-card" }, h("h2", { text: "No agents yet" }),
      h("p", {}, "Agents come as packages. Download one from the ",
        h("a", { href: S.agents_page, target: "_blank", rel: "noopener noreferrer", text: "TeckGrow agents page" }), ", then add it here."),
      h("button", { class: "primary", onclick: addAgentDrawer }, "+ Add an agent")));
    return;
  }
  box.append(h("div", { class: "cards" }, S.agents.map(agentCard)));
  box.append(packagesSection());
}

function agentCard(a) {
  const missing = a.slots.filter((s) => s.required && !slotHas(s));
  let foot, action;
  if (a.status === "needs") {
    foot = missing.length ? `Needs ${missing.map((s) => typeLabel(s.type).toLowerCase()).join(" and ")}` : "Connect a source to start";
    action = h("button", { class: "primary sm", onclick: (e) => { e.stopPropagation(); go("agent", a.id, "data"); } }, "Set up");
  } else if (a.status === "check") {
    foot = a.snapshot && a.snapshot.state === "changed" ? "Data changed since you checked it" : "Not checked yet";
    action = h("button", { class: "secondary sm", onclick: (e) => { e.stopPropagation(); go("agent", a.id, "check"); } }, "Check data");
  } else {
    foot = "Checked · read " + (lastRead(a.sources) || "recently");
    action = h("button", { class: "secondary sm", onclick: (e) => { e.stopPropagation(); chatAgent = a.id; go("chat"); } }, "Ask");
  }
  const open = () => go("agent", a.id);
  return h("article", { class: "card acard", tabindex: "0", "aria-label": `${a.name}: ${STATUS[a.status][0]}`, onclick: open,
    onkeydown: (e) => { if (e.key === "Enter" && e.target === e.currentTarget) open(); } },
    h("div", { class: "ahead" }, agentIcon(a),
      h("div", { class: "grow" }, h("h3", { text: a.name }), h("div", { class: "by one-line", title: `${a.package_name || a.package} ${a.package_version || ""}`, text: `By ${a.author || "an unknown author"} · v${a.package_version || "?"}` })),
      statusPill(a)),
    h("p", { class: "desc", text: a.description }),
    h("div", { class: "chips" }, a.slots.map((s) => {
      const has = slotHas(s);
      const cls = has ? "have" : s.required ? "miss" : "opt";
      const tip = has ? "connected" : s.required ? "needed, not connected" : s.required === false ? "optional, not connected" : "not connected";
      return h("span", { class: "chip " + cls, title: `${typeLabel(s.type)}: ${tip}`, text: typeLabel(s.type) + (cls === "opt" && s.required === false ? " (optional)" : "") });
    })),
    h("div", { class: "afoot" }, h("span", { text: foot }), action));
}

function packagesSection() {
  const out = h("div");
  return h("section", { class: "packages" }, h("h2", { text: "Packages" }),
    h("p", { class: "msg", text: "Agents and the connectors that feed them come in packages. Removing one revokes the sources that use its connectors." }),
    h("div", { class: "card flush" }, h("div", { class: "scroll" }, h("table", { class: "plain" },
      h("tr", {}, h("th", { text: "Package" }), h("th", { text: "By" }), h("th", { text: "Agents" }), h("th", { text: "Added" }), h("th", { text: "" })),
      S.packages.map((p) => h("tr", {},
        h("td", {}, h("strong", { text: p.name }), " ", h("span", { class: "muted", text: p.version })),
        h("td", { class: "nowrap", text: p.author || "unknown" }),
        h("td", { text: p.agents.map(agentName).join(", ") || "none" }),
        h("td", { class: "nowrap", text: (p.installed.installed_at || "").slice(0, 10) }),
        h("td", { class: "actions" },
          p.has_sample ? h("button", { class: "link", disabled: !S.running, title: S.running ? null : "Start the model first (Setup)", onclick: () => addSamples(p, out) }, "Try sample data") : null,
          h("button", { class: "link danger", onclick: () => confirmText(out, `Remove ${p.name}? Its code is deleted and every source using its connectors is revoked. Routines that ask its agents stop finding them. Tick the box to delete its agents' own data too.`, async (deleteData) => {
            try { await api("/api/packages/remove", { id: p.id, delete_data: deleteData }); await refresh(); toast(`Removed ${p.name}.`); } catch (e) { error(out, e); }
          }) }, "Remove"))))))),
    out);
}

async function addSamples(p, out) {
  try {
    const r = await runJob("/api/packages/sample", { id: p.id }, out);
    await refresh();
    toast(`Added ${r.length} sample sources with made-up data. Check each agent's data before relying on its answers.`);
  } catch (e) { error(out, e); }
}

function addAgentDrawer() {
  const out = h("div");
  const file = h("input", { type: "file", id: "pkg-file", accept: ".zip,application/zip" });
  openDrawer("Add an agent", h("div", {},
    h("p", {}, "Download an agent package (a .zip file) from the ",
      h("a", { href: S.agents_page, target: "_blank", rel: "noopener noreferrer", text: "TeckGrow agents page" }),
      ", then choose it here. You'll see what each agent reads and what each connector may reach before anything is installed."),
    h("label", { for: "pkg-file", text: "Agent package (.zip)" }),
    h("div", { class: "row" }, file, h("button", { class: "primary", onclick: () => upload(file, out) }, "Upload and review")),
    out), { wide: true });
}

async function upload(input, out) {
  const f = input.files[0];
  out.replaceChildren();
  if (!f) return error(out, new Error("Choose the .zip file you downloaded."));
  out.append(progress());
  try {
    const r = await fetch("/api/agents/upload", { method: "POST", body: f,
      headers: { "Content-Type": "application/zip", "X-Filename": encodeURIComponent(f.name) } });
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || r.statusText);
    input.value = "";
    out.replaceChildren(previewView(j, out));
  } catch (e) { out.replaceChildren(); error(out, e); }
}

function previewView(pv, out) {
  const picks = {};
  const cards = pv.packages.map((p) => {
    const ok = !p.errors.length;
    const cb = h("input", { type: "checkbox", id: "pick-" + p.id, checked: ok ? true : null, disabled: ok ? null : true });
    picks[p.id] = cb;
    return h("div", { class: "card" + (ok ? "" : " expired") },
      h("label", { class: "switch", for: "pick-" + p.id }, cb, h("strong", { text: `${p.name} ${p.version || ""}` })),
      h("div", { class: "meta", text: `${p.category || "Agent package"} · by ${p.author || "unknown"}` + (p.installed_version ? ` · ${p.installed_version === p.version ? "reinstalls" : "replaces"} version ${p.installed_version}; your sources, corrections and chat are kept` : "") }),
      p.description ? h("p", { text: p.description }) : null,
      (p.agents || []).length ? h("h4", { text: "Agents" }) : null,
      h("ul", { class: "reads" }, (p.agents || []).map((a) => h("li", {}, h("strong", { text: a.name + ": " }), a.description,
        h("div", { class: "meta", text: "Reads: " + TYPE_TEXT(a.needs) })))),
      (p.connectors || []).length ? h("h4", { text: "Connectors" }) : null,
      h("ul", { class: "reads" }, (p.connectors || []).map((c) => h("li", {}, h("strong", { text: c.name + ": " }), c.description,
        h("div", { class: "meta", text: `Brings in: ${TYPE_TEXT(c.provides)} · ` + reviewNet(c) })))),
      p.permissions ? h("dl", { class: "perms" }, h("dt", { text: "Large model" }), h("dd", { text: p.permissions.large_model || "not declared" }),
        (p.requires || []).length ? h("dt", { text: "Also installs" }) : null, (p.requires || []).length ? h("dd", { text: p.requires.join(", ") + " (Python libraries, from PyPI)" }) : null) : null,
      p.errors.length ? h("div", { class: "err", text: "Can't be installed: " + p.errors.join("; ") }) : null);
  });
  const res = h("div");
  const installable = pv.packages.filter((p) => !p.errors.length);
  return h("div", { class: "preview" },
    h("h3", { text: "Review before installing" }),
    h("div", { class: "meta", text: `${pv.file}` + (pv.sha256 ? ` · SHA-256 ${pv.sha256}` : "") }),
    pv.sha256 ? h("p", { class: "msg", text: "The TeckGrow agents page lists the SHA-256 of each release. If it doesn't match this one, the file isn't the one we published: don't install it." }) : null,
    ...cards,
    h("div", { class: "warn", text: "A package's code runs on this computer with your permissions. The tool limits which records each agent gets and which calls each connector can make, but add packages only from a source you trust." }),
    h("div", { class: "row" },
      installable.length ? h("button", { class: "primary", onclick: async () => {
        const ids = Object.entries(picks).filter(([, cb]) => cb.checked).map(([id]) => id);
        if (!ids.length) return error(res, new Error("Tick at least one package."));
        try {
          const done = await runJob("/api/agents/install", { token: pv.token, ids }, res);
          closeDrawer();
          await refresh();
          toast(`Installed ${done.map((m) => m.name + " " + m.version).join(", ")}. Run the self-test so its agents are tested on this machine.`, "Run the self-test", () => go("setup", "test"));
        } catch (e) { error(res, e); }
      } }, installable.length > 1 ? "Install the ticked packages" : "Install") : null,
      h("button", { class: "secondary", onclick: async () => { await api("/api/agents/discard", { token: pv.token }); out.replaceChildren(); } }, "Cancel")),
    res);
}

// ---- one agent: Overview · Data · Settings · Activity ----
const TABS = [["overview", "Overview"], ["data", "Data"], ["settings", "Settings"], ["activity", "Activity"]];

function renderAgent() {
  const a = S.agents.find((x) => x.id === viewArg);
  const box = fill("agent-body");
  if (!a) { box.append(h("p", { text: "That agent isn't installed." }), h("button", { class: "primary", onclick: () => go("agents") }, "Back to agents")); return; }
  const openCheck = viewTab === "check";
  const tab = openCheck ? "data" : (TABS.some(([t]) => t === viewTab) ? viewTab : "overview");
  const pkg = S.packages.find((p) => p.id === a.package) || {};
  const perms = [a.network === "none" ? "no internet of its own" : "may reach " + a.network.join(", "), "never acts"];
  box.append(
    h("button", { class: "link back", onclick: () => go("agents") }, "← Agents"),
    h("div", { class: "page-head agent-head" },
      h("div", { class: "who" }, agentIcon(a, true),
        h("div", {}, h("h1", {}, a.name, " ", statusPill(a)),
          h("div", { class: "by", text: `${a.author || "Unknown author"} · ${pkg.name || a.package} ${pkg.version || ""} · ${perms.join(" · ")}` }))),
      h("button", { class: "primary", disabled: !a.ready || null, title: a.ready ? null : "Connect its data first", onclick: () => { chatAgent = a.id; go("chat"); } }, `Ask ${a.name}`)),
    h("nav", { class: "tabs", role: "tablist", "aria-label": `${a.name} sections` }, TABS.map(([t, label]) =>
      h("button", { role: "tab", "aria-selected": t === tab ? "true" : "false", class: t === tab ? "on" : "", onclick: () => go("agent", a.id, t) }, label))));
  const body = h("div", { class: "tab-body" });
  box.append(body);
  ({ overview: agentOverview, data: agentData, settings: agentSettings, activity: agentActivity })[tab](a, pkg, body);
  if (openCheck) {                 // once: the address becomes the Data tab, so a refresh doesn't reopen the panel
    viewTab = "data";
    history.replaceState(null, "", `#agent/${encodeURIComponent(a.id)}/data`);
    if (a.ready) checkDrawer(a);
  }
}

function agentOverview(a, pkg, body) {
  const slots = a.slots;
  const have = slots.filter(slotHas).length;
  const missing = slots.filter((s) => s.required && !slotHas(s));
  const snap = a.snapshot;
  put(body,
    h("p", { class: "lead", text: a.description }),
    a.status === "needs" ? h("div", { class: "callout amber" },
      h("span", { text: missing.length ? `${a.name} needs ${missing.map((s) => typeLabel(s.type).toLowerCase()).join(" and ")} before it can answer.` : `${a.name} needs at least one of its kinds of data before it can answer.` }),
      h("button", { class: "primary sm", onclick: () => go("agent", a.id, "data") }, "Connect data"),
      pkg.has_sample && !S.sources.length ? h("button", { class: "secondary sm", disabled: !S.running, onclick: () => addSamples(pkg, body) }, "Try sample data") : null) : null,
    h("div", { class: "facts" },
      fact("Data", `${have} of ${slots.length} kinds connected`, missing.length ? "Missing: " + missing.map((s) => typeLabel(s.type)).join(", ") : "Every required kind is connected"),
      fact("Sources", String(a.sources.length), a.sources.length ? "Last read " + lastRead(a.sources) : "None yet"),
      fact("Checked", !snap ? "Not yet" : snap.state === "confirmed" ? "Yes" : snap.state === "changed" ? "Data changed" : "Not yet", snap ? snap.text : "Connect its data first."),
      fact("Self-test", a.selftested ? "Passed" : "Not run", a.selftested ? "Tested on this machine" : "Run it from Setup")),
    a.examples.length ? h("h2", { text: "Try asking" }) : null,
    h("div", { class: "ask-list" }, a.examples.map((q) => h("button", { disabled: !a.ready || null, onclick: () => { chatAgent = a.id; pendingQuestion = q; go("chat"); } }, q))));
}

function fact(k, v, s) { return h("div", { class: "fact" }, h("small", { text: k }), h("b", { text: v }), h("span", { class: "msg", text: s })); }

const VKIND = { ok: "ok", warning: "warn", problem: "no", empty: "ask" };

function agentData(a, pkg, body) {
  const anyRequired = a.slots.some((s) => s.required);
  const rows = h("div", { class: "card flush slots" }, a.slots.map((s) => slotRow(a, s)));
  const verdict = h("div", { class: "msg", text: "Checking that the data loaded correctly…" });
  api("/api/agents/verify", { id: a.id }).then((v) => {
    const by = Object.fromEntries(v.types.map((t) => [t.type, t]));
    rows.replaceChildren(...a.slots.map((s) => slotRow(a, s, by[s.type])));
    verdict.replaceChildren(perm(VKIND[v.state], v.summary));
  }).catch((e) => verdict.replaceChildren(h("span", { class: "msg", text: "Couldn't check the data: " + e.message })));
  const right = h("div", { class: "side-cards" },
    h("div", { class: "card" }, h("h2", { text: "Before you rely on it" }), verdict,
      h("p", { class: "msg", text: a.snapshot ? a.snapshot.text : "Connect its data first, then look at what it sees." }),
      h("button", { class: "secondary sm", onclick: () => checkDrawer(a) }, "Check the data")),
    h("div", { class: "card" }, h("h2", { text: "What it may do" }),
      perm("ok", "Reads only " + TYPE_TEXT(a.needs).toLowerCase() + ", from the sources on the left"),
      a.network === "none" ? perm("ok", "Declares no internet use of its own") : perm("ask", "May reach " + a.network.join(", ")),
      perm("ask", "Large model: " + a.large_model),
      perm("no", "Never buys, sells, pays or moves money"),
      pkg.installed && pkg.installed.sha256 ? h("p", { class: "msg", text: `Package SHA-256 ${pkg.installed.sha256.slice(0, 16)}…` }) : null));
  put(body,
    h("div", { class: "two" },
      h("div", {},
        anyRequired ? null : h("p", { class: "msg", text: `${a.name} needs at least one of these.` }),
        rows,
        pkg.has_sample && !S.sources.length ? h("p", { class: "msg" }, "No data of your own yet? ",
          h("button", { class: "link", disabled: !S.running, onclick: () => addSamples(pkg, body) }, "Try it with made-up sample data")) : null),
      right));
}

function perm(kind, text) {
  const sym = { ok: "✓", ask: "?", no: "✕", warn: "!" }[kind];
  return h("div", { class: "perm" }, h("i", { class: kind, "aria-hidden": "true", text: sym }), h("span", { text }));
}

function slotVerdict(v) {
  if (!v || v.state === "empty") return null;
  const first = v.checks.find((c) => c.state === v.state) || v.checks[0];
  const text = v.state === "ok" ? (v.sample ? "Sample loaded correctly" : "Loaded correctly") : first.text;
  return h("div", { class: "verdict " + v.state }, perm(VKIND[v.state], text));
}

async function setSample(a, s, on, where) {
  try {
    await runJob("/api/agents/sample", { id: a.id, type: s.type, on }, where);
    toast(on ? `${a.name} now uses made-up sample data for ${typeLabel(s.type).toLowerCase()}.`
             : `${a.name} now uses only your own sources for ${typeLabel(s.type).toLowerCase()}.`);
    await refresh();
  } catch (e) { error(where, e); }
}

// "5 holdings", "1 loan", "8 SIP purchases", "your profile and goals"
function count(n, label) {
  let t = /^[A-Z]{2}/.test(label) ? label : label.charAt(0).toLowerCase() + label.slice(1);
  if (n === 1 && t.includes(" and ")) return t;
  if (n === 1 && t.endsWith("s")) t = t.slice(0, -1);
  return `${n} ${t}`;
}

function slotRow(a, s, v) {
  const label = typeLabel(s.type);
  const srcs = s.sources.map(srcById).filter(Boolean);
  const out = h("div");
  return h("div", { class: "slot" },
    h("div", { class: "what" },
      h("h3", {}, label, " ", s.required === true ? pill("required", "p-idle") : s.required === false ? pill("optional", "p-idle") : null),
      h("p", { text: s.purpose || (S.types[s.type] || {}).description || "" }),
      slotVerdict(v), out),
    h("div", { class: "srcs" },
      srcs.length ? srcs.map((c) => {
        const n = s.counts[c.id] || 0;
        const others = c.feeds.filter((x) => x !== a.id).length;
        const bits = [!c.live ? "consent ended" : c.status.result === "never" ? "not read yet" : c.status.result === "broken" ? "failed at its last read" : n ? `${count(n, label)} · read ${ago(c.status.at)}` : "none in it yet"];
        if (others) bits.push(`also feeds ${others} other agent${others > 1 ? "s" : ""}`);
        return h("div", { class: "src" }, h("span", { class: "kind", text: HOW(c) }),
          h("button", { class: "link plain", onclick: () => manageDrawer(c) }, c.label),
          h("span", { class: "fresh" + (c.live && c.status.result !== "broken" ? "" : " bad"), text: bits.join(" · ") }));
      }) : h("div", { class: "msg", text: "Not connected." + (s.required ? " Needed before it can answer." : " Answers work without it.") }),
      Array.isArray(s.binding) ? h("div", { class: "msg", text: "Only the sources you chose." }) : null),
    h("div", { class: "slot-act" },
      s.sample_available ? h("label", { class: "switch sample-switch", title: "Use the package's made-up sample data for this, instead of your own sources" },
        h("input", { type: "checkbox", id: `sample-${a.id}-${s.type}`, checked: s.sample ? true : null,
          onchange: (e) => setSample(a, s, e.target.checked, out) }), "Sample data") : null,
      h("button", { class: "secondary sm", onclick: () => addSourceDrawer({ type: s.type }) }, "+ Add source"),
      s.offered.length ? h("button", { class: "link", onclick: () => chooseDrawer(a, s) }, "Choose") : null));
}

function agentSettings(a, pkg, body) {
  const fields = Object.entries(a.settings.fields || {});
  if (!fields.length) { body.append(h("div", { class: "card" }, h("p", { class: "msg", text: `${a.name} has no settings. Its package doesn't declare any.` }))); return; }
  const inputs = {};
  const out = h("div");
  const form = h("div", { class: "card form" }, fields.map(([k, f]) => {
    const id = "set-" + k, v = a.settings.values[k];
    let el;
    if (f.type === "choice") el = h("select", { id }, f.options.map((o) => h("option", { value: o, selected: o === v ? true : null, text: String(o) })));
    else if (f.type === "toggle") el = h("input", { id, type: "checkbox", checked: v ? true : null });
    else if (f.type === "number") el = h("input", { id, type: "number", step: "any", min: f.min, max: f.max, value: v });
    else el = h("input", { id, type: "text", value: v ?? "" });
    inputs[k] = [f, el];
    return h("div", { class: "field-row" }, h("label", { for: id, text: f.label }), el,
      h("div", { class: "msg", text: (f.help || "") + (f.type === "number" && "min" in f ? ` (${f.min.toLocaleString("en-IN")}–${f.max.toLocaleString("en-IN")}; default ${f.default.toLocaleString("en-IN")})` : "") }));
  }), h("div", { class: "row" },
    h("button", { class: "primary", onclick: async () => {
      const values = {};
      for (const [k, [f, el]] of Object.entries(inputs)) values[k] = f.type === "toggle" ? el.checked : f.type === "number" ? Number(el.value) : el.value;
      try { await api("/api/agents/settings", { id: a.id, values }); await refresh(); toast(`Saved ${a.name}'s settings. The next answers use them.`); }
      catch (e) { out.replaceChildren(); error(out, e); }
    } }, "Save"),
    h("button", { class: "secondary", onclick: async () => {
      const values = Object.fromEntries(fields.map(([k, f]) => [k, f.default]));
      try { await api("/api/agents/settings", { id: a.id, values }); await refresh(); toast("Back to the defaults."); } catch (e) { error(out, e); }
    } }, "Use the defaults")), out);
  body.append(h("p", { class: "msg", text: "These change how the agent works things out. They stay on this computer." }), form);
}

async function agentActivity(a, pkg, body) {
  body.append(h("div", { class: "msg", text: "Loading…" }));
  const r = await api("/api/audit", { n: 400 });
  const mine = r.audit.filter((e) => e.agent === a.id || (e.connection && a.sources.includes(e.connection))).reverse().slice(0, 80);
  const val = (v) => typeof v !== "object" || v === null ? v : Array.isArray(v) ? v.join(", ") : Object.entries(v).map(([k, n]) => `${n} ${k}`).join(", ");
  const SKIP = ["at", "event", "agent", "connection", "connector", "where", "sees", "expires", "file"];
  body.replaceChildren(mine.length ? h("div", { class: "card flush" }, h("div", { class: "scroll" }, h("table", { class: "plain activity" },
    h("tr", {}, h("th", { text: "When" }), h("th", { text: "What" }), h("th", { text: "Detail" })),
    mine.map((e) => h("tr", {}, h("td", { text: e.at.slice(5, 16).replace("T", " ") }), h("td", { text: e.event.replace(/_/g, " ") }),
      h("td", { text: Object.entries(e).filter(([k]) => !SKIP.includes(k)).map(([k, v]) => `${k.replace(/_/g, " ")}: ${val(v)}`).join(" · ") }))))))
    : h("p", { class: "msg", text: "Nothing yet: answers, checks and reads of its sources appear here." }));
}

function verifyView(v) {
  return h("div", { class: "verify" },
    h("div", { class: "verify-head " + v.state }, perm(VKIND[v.state], v.summary)),
    v.types.filter((t) => t.state !== "empty").map((t) => h("div", { class: "vt" },
      h("h4", {}, t.label, t.sample ? " · sample data" : ""),
      t.checks.map((c) => perm(VKIND[c.state], c.text)))),
    v.types.some((t) => t.state === "empty") ? h("p", { class: "msg", text: "Not connected (optional): " +
      v.types.filter((t) => t.state === "empty").map((t) => t.label.toLowerCase()).join(", ") + "." }) : null);
}

function checkDrawer(a) {
  const ver = h("div", { class: "msg", text: "Checking that the data loaded correctly…" });
  const body = h("div");
  openDrawer(`Check what ${a.name} sees`, h("div", {},
    h("h3", { class: "sec", text: "Did the data load correctly?" }), ver,
    h("h3", { class: "sec", text: "The data itself" }),
    h("p", { class: "msg", text: "Correct anything that's wrong, leave out anything that isn't yours, then confirm it matches reality. Corrections are kept separately and can each be undone; your files aren't changed." }),
    body), { wide: true, onClose: refresh });
  api("/api/agents/verify", { id: a.id }).then((v) => ver.replaceWith(verifyView(v)))
    .catch((e) => { ver.replaceChildren(); error(ver, e); });
  if (a.ready) loadCheck(a.id, body);
  else body.replaceChildren(h("p", { class: "msg", text: `${a.name} can't answer until its required data is connected.` }));
}

function chooseDrawer(a, s) {
  const label = typeLabel(s.type).toLowerCase();
  const all = h("input", { type: "radio", name: "bind", id: "bind-all", checked: s.binding === "all" ? true : null });
  const some = h("input", { type: "radio", name: "bind", id: "bind-some", checked: s.binding === "all" ? null : true });
  const boxes = s.offered.map(srcById).filter(Boolean).map((c) => {
    const cb = h("input", { type: "checkbox", id: "bind-" + c.id, value: c.id, checked: s.binding === "all" || s.binding.includes(c.id) ? true : null });
    cb.addEventListener("change", () => { some.checked = true; });
    return h("label", { class: "switch", for: "bind-" + c.id }, cb, h("span", {}, c.label, h("span", { class: "muted", text: ` · ${HOW(c)}` + (c.live ? "" : " · consent ended") })));
  });
  const out = h("div");
  openDrawer(`Where ${a.name} gets ${label}`, h("div", {},
    h("div", { class: "choice" },
      h("label", { for: "bind-all", class: "switch" }, all, h("span", {}, h("strong", { text: `Every source with ${label}` }), h("div", { class: "msg", text: "Including any you add later. This is the default." }))),
      h("label", { for: "bind-some", class: "switch" }, some, h("span", {}, h("strong", { text: "Only the sources I tick" }), h("div", { class: "msg", text: "New sources are added only if you tick this agent when you add them." })))),
    h("div", { class: "indent" }, boxes),
    h("div", { class: "row" },
      h("button", { class: "primary", onclick: async () => {
        const sources = all.checked ? "all" : boxes.map((l) => l.querySelector("input")).filter((i) => i.checked).map((i) => i.value);
        try { await api("/api/bindings", { agent: a.id, type: s.type, sources }); closeDrawer(); await refresh(); toast(`${a.name} now gets ${label} from ` + (sources === "all" ? "every source that has them." : `${sources.length} source${sources.length === 1 ? "" : "s"}.`)); }
        catch (e) { error(out, e); }
      } }, "Save"), h("button", { class: "secondary", onclick: closeDrawer }, "Cancel")), out));
}

// ---- Sources ----
function renderSources() {
  const box = fill("sources-body");
  box.append(h("div", { class: "page-head" },
    h("div", {}, h("h1", { text: "Sources" }),
      h("p", { class: "lead", text: "Each source is connected once and can feed several agents. Every one is read-only, and its consent expires." })),
    h("button", { class: "secondary", disabled: !Object.keys(S.connectors).length || null, onclick: () => addSourceDrawer({}) }, "+ Add a source")));
  if (!S.sources.length) {
    box.append(h("div", { class: "card empty-card" }, h("h2", { text: "No sources yet" }),
      h("p", { class: "msg", text: Object.keys(S.connectors).length ? "Add one here, or from an agent's Data tab, which shows only the sources that agent can use." : "Add an agent package first: it brings the connectors that read your data." })));
    return;
  }
  box.append(h("div", { class: "card flush" }, h("div", { class: "scroll" }, h("table", { class: "plain sources" },
    h("tr", {}, ["Source", "How", "Brings in", "Feeds", "Last read", "Consent until", ""].map((t) => h("th", { text: t }))),
    S.sources.map((c) => {
      const st = c.status || {};
      return h("tr", { class: c.live ? "" : "ended" },
        h("td", {}, h("strong", { text: c.label }), connectorLine(c)),
        h("td", { class: "nowrap" }, h("span", { class: "kind", text: HOW(c) })),
        h("td", { text: TYPE_TEXT(c.provides) }),
        h("td", {}, h("div", { class: "feeds" }, c.feeds.length ? c.feeds.map((id) => h("button", { class: "feed", onclick: () => go("agent", id, "data") }, agentName(id))) : h("span", { class: "msg", text: "no agent" }))),
        h("td", { class: "nowrap" }, st.result === "never" ? h("span", { class: "msg", text: "not read yet" }) : h("span", {}, h("span", { class: "badge " + (RESULT_BADGE[st.result] || "warn"), text: st.result }), " ", ago(st.at))),
        h("td", { class: "nowrap", text: c.live ? c.consent.expires : "ended " + c.consent.expires }),
        h("td", { class: "nowrap" }, h("button", { class: "secondary sm", onclick: () => manageDrawer(c) }, "Manage")));
    })))));
}

const RESULT_BADGE = { ok: "pass", warning: "warn", broken: "fail", never: "warn" };

function connectorLine(c) {        // which connector, when the source's own name doesn't already say
  const name = (S.connectors[c.connector] || {}).name || c.connector;
  return c.label.includes(name) ? null : h("div", { class: "msg", text: name });
}

function manageDrawer(c) {
  openDrawer(c.label, sourceDetail(c), { wide: false });
}

function sourceDetail(c) {
  const meta = S.connectors[c.connector] || { name: c.connector, refresh_options: [] };
  const out = h("div");
  const opts = h("div");
  const st = c.status || {};
  const reopen = async () => { await refresh(); const fresh = srcById(c.id); if (fresh && !$("drawer").hidden) openDrawer(fresh.label, sourceDetail(fresh)); };
  for (const o of meta.refresh_options || []) {
    const n = (c.saved || {})[o.id] || 0;
    opts.append(h("label", { for: "opt-" + c.id + o.id, text: o.label }),
      h("input", { id: "opt-" + c.id + o.id, "data-opt": o.id, type: o.secret ? "password" : "text", autocomplete: "off",
        placeholder: n ? (n === 1 ? "Leave empty to use the saved one" : `Leave empty to try the ${n} saved ones`) : null }));
    if (o.help) opts.append(h("p", { class: "msg", text: o.help }));
    if (o.remember && c.live) opts.append(h("label", { class: "switch" }, h("input", { type: "checkbox", id: "rem-" + c.id + o.id, "data-rem": o.id }),
      n && o.several ? "Remember this one too, on this PC" : "Remember it on this PC"));
    if (o.remember) opts.append(h("p", { class: "msg" },
      (n ? `${n} saved on this PC. ` : "") + "Saved encrypted, so only your Windows account on this PC can open it, and kept only once it has opened a file. Nothing is sent anywhere. ",
      n ? h("button", { class: "link", onclick: async () => { await api("/api/sources/forget-saved", { id: c.id }); toast(n === 1 ? "Saved password forgotten." : "Saved passwords forgotten."); await reopen(); } }, n === 1 ? "Forget it" : "Forget them") : null));
  }
  return h("div", {},
    h("div", { class: "row tight" }, h("span", { class: "kind", text: HOW(c) }), h("span", { class: "msg", text: meta.name }),
      h("span", { class: "badge " + (RESULT_BADGE[st.result] || "warn"), text: st.result === "never" ? "not read yet" : st.result })),
    h("p", { class: "msg", text: (st.at ? `Read ${ago(st.at)}: ` : "") + (st.message || "") }),
    c.feeds.length ? h("p", {}, "Feeds ", ...c.feeds.flatMap((id, i) => [i ? ", " : "", h("button", { class: "link", onclick: () => { closeDrawer(); go("agent", id, "data"); } }, agentName(id))])) : h("p", { class: "msg", text: "No agent uses it at the moment." }),
    opts,
    h("div", { class: "row" },
      c.live ? h("button", { class: "primary", onclick: async () => {
        const options = {};
        for (const i of opts.querySelectorAll("input[data-opt]")) if (i.value) options[i.dataset.opt] = i.value;
        const remember = [...opts.querySelectorAll("input[data-rem]")].filter((i) => i.checked && options[i.dataset.rem]).map((i) => i.dataset.rem);
        try {
          const r = await runJob("/api/sources/refresh", { id: c.id, options, remember }, out);
          for (const i of opts.querySelectorAll("input[data-opt]")) i.value = "";
          const held = Object.values(r.prepared || {}).flatMap((p) => p.held_back || []);
          if (held.length) toast(`${held.length} item(s) contained text addressed to an AI. That text was kept away from the models.`);
          await reopen();
        } catch (e) { error(out, e); }
      } }, ["mcp", "api"].includes(c.kind) ? "Connect and read" : c.transport === "gmail" ? "Read from Gmail" : "Read now") : null,
      c.transport === "folder" ? h("button", { class: "secondary", onclick: () => api("/api/sources/open", { id: c.id }).catch((e) => error(out, e)) }, "Open the folder") : null),
    out,
    h("h3", { class: "sec", text: "Your consent" }),
    h("dl", { class: "perms" },
      h("dt", { text: "Reads" }), h("dd", { text: c.consent.where }),
      h("dt", { text: "Sees" }), h("dd", { text: TYPE_TEXT(c.consent.sees) }),
      h("dt", { text: "Can do" }), h("dd", { text: c.consent.can_do + (c.consent.tools ? ": " + c.consent.tools.join("; ") : "") }),
      c.consent.never ? h("dt", { text: "Never" }) : null, c.consent.never ? h("dd", { text: c.consent.never }) : null,
      h("dt", { text: "Internet" }), h("dd", { text: c.consent.network }),
      c.consent.note ? h("dt", { text: "Note" }) : null, c.consent.note ? h("dd", { text: c.consent.note }) : null,
      h("dt", { text: "Purpose" }), h("dd", { text: c.consent.purpose }),
      h("dt", { text: "Until" }), h("dd", { text: c.live ? `${c.consent.expires} (given ${c.consent.granted})` : `Ended ${c.consent.expires}: agents can't use it until you renew it` })),
    (st.files || []).some((f) => f.status !== "ok") ? h("details", {}, h("summary", { text: c.transport === "gmail" ? "Emails and attachments that weren't read" : "Files that weren't read cleanly" }),
      h("table", {}, (st.files || []).map((f) => h("tr", {}, h("td", { text: f.file }), h("td", { text: f.status }), h("td", { text: f.detail }))))) : null,
    h("div", { class: "row" },
      h("button", { class: "secondary", onclick: async () => { try { await api("/api/sources/renew", { id: c.id, days: 90 }); await reopen(); toast("Consent extended by 90 days."); } catch (e) { error(out, e); } } }, c.live ? "Extend 90 days" : "Renew for 90 days"),
      h("button", { class: "link danger", onclick: () => confirmText(out, `Revoke ${c.label}? The source, its records and any stored sign-in are deleted. Your own files are not touched.`, async () => {
        try { await api("/api/sources/revoke", { id: c.id }); closeDrawer(); await refresh(); toast(`Revoked ${c.label}.`); } catch (e) { error(out, e); }
      }, null) }, "Revoke")));
}

function addSourceDrawer({ type }) {
  const ids = Object.keys(S.connectors).filter((id) => !type || S.connectors[id].provides.includes(type));
  const title = type ? `Add a source of ${typeLabel(type).toLowerCase()}` : "Add a source";
  if (!ids.length) {
    openDrawer(title, h("p", { class: "msg", text: `None of your packages has a connector that brings in ${typeLabel(type).toLowerCase()} yet. A package that does can add one.` }));
    return;
  }
  let chosen = null, how = "folder";
  const step2 = h("div", { hidden: true }), step3 = h("div", { hidden: true }), consent = h("div"), out = h("div");
  const senders = h("input", { type: "text", id: "new-senders", placeholder: "statements@bank.example, camsonline.com" });
  const subject = h("input", { type: "text", id: "new-subject" });
  const newest = h("input", { type: "number", id: "new-newest", min: 1, max: 50 });
  const lookback = h("input", { type: "number", id: "new-days-back", min: 1, max: 3650 });
  const keyBox = h("div");
  const whereCfg = () => how === "gmail" ? { senders: senders.value, subject: subject.value, newest: newest.value, days: lookback.value }
    : how === "folder" ? { path: path.value, pattern: pattern.value }
    : how === "api" ? { keys: Object.fromEntries([...keyBox.querySelectorAll("input[data-key]")].map((i) => [i.dataset.key, i.value])) } : {};
  const path = h("input", { type: "text", id: "new-path", placeholder: "D:\\Statements" });
  const pattern = h("input", { type: "text", id: "new-pattern" });
  const label = h("input", { type: "text", id: "new-label" });
  const days = h("select", { id: "new-days" }, S.expiry_days.map((d) => h("option", { value: d, selected: d === 90 ? true : null, text: `${d} days` })));
  const feedBoxes = h("div");
  const add = h("button", { class: "primary", disabled: true }, "Give consent and add");
  const preview = async () => {
    if (!chosen) return;
    const m = S.connectors[chosen];
    try {
      const t = await api("/api/sources/consent", { connector: chosen, how, config: whereCfg() });
      consent.replaceChildren(h("dl", { class: "perms" },
        h("dt", { text: "It sees" }), h("dd", { text: TYPE_TEXT(t.sees) }),
        h("dt", { text: "From" }), h("dd", { text: t.where }),
        h("dt", { text: "It can" }), h("dd", { text: t.can_do + (t.tools ? ": " + t.tools.join("; ") : "") }),
        t.never ? h("dt", { text: "Never" }) : null, t.never ? h("dd", { text: t.never }) : null,
        h("dt", { text: "Internet" }), h("dd", { text: t.network }),
        t.note ? h("dt", { text: "Note" }) : null, t.note ? h("dd", { text: t.note }) : null,
        h("dt", { text: "Purpose" }), h("dd", { text: t.purpose }),
        h("dt", { text: "Revoke" }), h("dd", { text: "Any time: the source and its records are deleted." })));
    } catch (e) { consent.replaceChildren(); error(consent, e); }
  };
  const pick = (id, way) => {
    chosen = id;
    const m = S.connectors[id];
    how = way || m.transports[0];
    for (const el of opts.querySelectorAll(".opt")) el.classList.toggle("sel", el.dataset.id === id);
    step2.hidden = false; step3.hidden = false; add.disabled = false;
    label.value = m.name + (how === "gmail" ? " from Gmail" : "");
    step2.replaceChildren(h("h3", { class: "step", text: "2 · Where" }));
    if (m.transports.length > 1) {
      step2.append(h("div", { class: "row tight", role: "radiogroup", "aria-label": "Where it comes from" }, m.transports.map((w) =>
        h("label", { class: "switch", for: "how-" + w }, h("input", { type: "radio", name: "how", id: "how-" + w, value: w, checked: w === how ? true : null,
          onchange: () => pick(id, w) }), w === "gmail" ? "Emails in Gmail" : "A folder on this PC"))));
    }
    if (how === "gmail") {
      const e = m.email || {};
      senders.value = (e.senders || []).join(", "); subject.value = e.subject || "";
      newest.value = e.newest || 1; lookback.value = e.days || 365;
      if (!S.gmail.connected) {
        add.disabled = true;
        step2.append(h("p", { class: "note", text: "Connect Gmail first. It's in Setup, under Gmail." }),
          h("button", { class: "secondary sm", onclick: () => { closeDrawer(); go("setup"); } }, "Open Setup"));
      }
      step2.append(h("label", { for: "new-senders", text: "From (addresses or domains, separated by commas)" }), senders,
        e.help ? h("p", { class: "msg", text: e.help }) : h("p", { class: "msg", text: "Check the sender on one of your own emails: only emails from these senders are opened." }),
        h("label", { for: "new-subject", text: "Subject contains (optional)" }), subject,
        h("div", { class: "row tight" }, h("label", { for: "new-newest", text: "Read the newest" }), newest, h("label", { for: "new-days-back", text: "emails from the last" }), lookback, h("span", { class: "msg", text: "days" })),
        h("p", { class: "msg", text: `Only attachments matching ${e.attachments || (m.folder || {}).pattern || "*"} are downloaded, then deleted once they're read.` }));
    } else if (how === "folder") {
      pattern.value = (m.folder || {}).pattern || "*";
      step2.append(h("label", { for: "new-path", text: (m.folder || {}).help || "Folder" }),
        h("div", { class: "row tight" }, path, h("button", { class: "secondary sm", onclick: async () => {
          const r = await api("/api/pick-folder", {}); if (r.path) { path.value = r.path; preview(); }
        } }, "Browse…")),
        h("details", {}, h("summary", { text: "Which files" }), h("label", { for: "new-pattern", text: "File pattern (only this folder, not its subfolders)" }), pattern));
    } else if (how === "api") {
      keyBox.replaceChildren(...(m.secrets || []).flatMap((f) => [h("label", { for: "key-" + f.id, text: f.label }),
        h("input", { id: "key-" + f.id, "data-key": f.id, type: f.secret ? "password" : "text", autocomplete: "off", spellcheck: "false" })]));
      step2.append(h("p", { text: `API: ${m.api.base}. Only these reads are ever sent: ${Object.keys(m.api.allow).join(", ")}.` }),
        m.help ? h("p", { class: "msg", text: m.help }) : null,
        m.redirect ? h("p", { class: "msg" }, "Redirect URL to register: ", h("code", { text: m.redirect })) : null,
        keyBox, h("p", { class: "msg", text: "The keys are stored encrypted on this PC and never shown again. When you connect, your browser opens the provider's own login page; this tool never sees your password." }));
    } else {
      step2.append(h("p", { text: `Server: ${m.mcp.url}. When you connect, your browser opens the provider's own login page. This tool never sees your password.` }));
    }
    step2.append(h("label", { for: "new-label", text: "Name" }), label);
    const agents = S.agents.filter((a) => a.needs.some((t) => m.provides.includes(t) && t !== "identifiers"));
    feedBoxes.replaceChildren(h("div", { class: "msg", text: "Feeds" }), ...agents.map((a) =>
      h("label", { class: "switch", for: "feed-" + a.id }, h("input", { type: "checkbox", id: "feed-" + a.id, value: a.id, checked: true }), a.name)));
    preview();
  };
  const opts = h("div", { class: "opts" }, ids.map((id) => {
    const m = S.connectors[id];
    const net = ["mcp", "api"].includes(m.kind) ? m[m.kind].hosts.join(", ") : m.transports.includes("gmail") ? "none from a folder; Google from Gmail" : "none";
    return h("button", { class: "opt", "data-id": id, onclick: () => pick(id) },
      h("span", { class: "kind", text: KIND[m.transports.includes("gmail") ? "gmail" : m.transports[0]] }),
      h("span", { class: "grow" }, h("strong", { text: m.name }), h("span", { class: "msg", text: m.description })),
      h("span", { class: "net", text: "Internet: " + net }));
  }));
  for (const el of [path, pattern, senders, subject, newest, lookback]) el.addEventListener("change", preview);
  add.addEventListener("click", async () => {
    const m = S.connectors[chosen];
    const feed = [...feedBoxes.querySelectorAll("input:checked")].map((i) => i.value);
    try {
      const c = await api("/api/sources/add", { connector: chosen, label: label.value, days: Number(days.value), agents: feed,
        how, config: whereCfg() });
      if (m.kind === "folder" && !(m.refresh_options || []).length) {
        const r = await runJob("/api/sources/refresh", { id: c.id, options: {} }, out);
        closeDrawer(); await refresh();
        toast(`Added ${c.label}: ${r.message}`);
      } else {
        await refresh();
        const fresh = srcById(c.id);
        openDrawer(fresh.label, sourceDetail(fresh));
        toast(["mcp", "api"].includes(m.kind) ? "Added. Now connect and read it." : "Added. Fill in what it needs, then read it.");
      }
    } catch (e) { error(out, e); }
  });
  step3.append(h("h3", { class: "step", text: "3 · Your consent" }), h("div", { class: "consent" }, consent,
    h("div", { class: "row tight" }, h("label", { for: "new-days", text: "Until" }), days, h("span", { class: "msg", text: "You can revoke it at any time." })), feedBoxes));
  openDrawer(title, h("div", { class: "addsrc" },
    h("h3", { class: "step", text: "1 · How it arrives" }), opts, step2, step3, out,
    h("div", { class: "row end" }, h("button", { class: "secondary", onclick: closeDrawer }, "Cancel"), add)), { wide: true });
  if (ids.length === 1) pick(ids[0]);
}

// ---- checking an agent's data ---------------------------------------------------------------
const SNAP_CLASS = { confirmed: "why", changed: "warn", unconfirmed: "warn" };
const money = (v) => typeof v === "number" ? (v < 0 ? "−₹" : "₹") + Math.abs(v).toLocaleString("en-IN", { maximumFractionDigits: 0 }) : v;
// What a connector may reach, as the review before installing shows it.
const reviewNet = (c) => c.kind === "mcp" ? `Internet: ${c.mcp.hosts.join(", ")} only, read-only tools`
  : c.kind === "api" ? `Internet: ${c.api.hosts.join(", ")} only, read-only calls`
  : c.email ? "Internet: none from a folder you choose; Google, if you read it from Gmail"
  : "Internet: none, reads a folder you choose";
const cellText = (v, kind) => v === null || v === undefined ? "" : Array.isArray(v) ? v.join(", ") :
  kind === "money" ? money(v) : typeof v === "number" ? v.toLocaleString("en-IN", { maximumFractionDigits: 3 }) : String(v);

async function loadCheck(agentId, body) {
  body.replaceChildren(h("div", { class: "msg", text: "Loading…" }));
  let snap;
  try { snap = await api("/api/snapshot", { id: agentId }); } catch (e) { body.replaceChildren(); return error(body, e); }
  const out = h("div");
  const again = () => loadCheck(agentId, body);
  body.replaceChildren();
  put(body,
    h("div", { class: SNAP_CLASS[snap.status.state] || "warn", text: snap.status.text }),
    snap.summary.length ? h("div", { class: "grid" }, snap.summary.map(([k, v]) => tile(k, v, ""))) : null,
    ...snap.sections.map((sec) => snapshotSection(snap.agent, sec, again)),
    h("div", { class: "row" }, h("button", { class: "primary", onclick: async () => {
      try { const st = await api("/api/snapshot/confirm", { id: snap.agent }); S = await api("/api/state"); chrome(); await again(); body.append(h("div", { class: "why", text: st.text })); }
      catch (e) { error(out, e); }
    } }, snap.status.state === "confirmed" ? "Confirm again" : "This matches reality: confirm"),
      h("span", { class: "msg", text: "Confirming records exactly this data. New or changed data will ask you to look again." })),
    out);
}

function snapshotSection(agentId, sec, again) {
  const fields = Object.keys(sec.editable || {});
  const table = h("table", { class: "snap" },
    h("tr", {}, sec.columns.map((c) => h("th", { text: c[1] })), h("th", { text: "" })),
    sec.rows.map((r) => {
      const tr = h("tr", { class: (r.excluded ? "excluded" : "") + (r.corrected.length ? " corrected" : "") });
      for (const [key, , kind] of sec.columns) {
        const fixed = r.corrected.includes(key);
        const v = r.cells[key];
        // amounts, numbers and dates stay on one line; names and narrations wrap
        const nw = kind === "money" || typeof v === "number" || /^\d{4}-\d{2}-\d{2}/.test(String(v ?? "")) ? "nw" : "";
        tr.append(h("td", fixed ? { class: ("fixed " + nw).trim(), title: "You corrected this", text: cellText(v, kind) + " ✎" } : { class: nw || null, text: cellText(v, kind) }));
      }
      const act = h("td", { class: "fix" });
      if (r.excluded || r.corrected.length) {
        act.append(h("span", { class: "msg", text: r.excluded ? "Left out" : "" }),
          h("button", { class: "link", onclick: () => api("/api/correct/undo", { record: r.id }).then(again) }, "Undo"));
      }
      if (!r.excluded) {
        if (fields.length) act.append(h("button", { class: "link", onclick: () => editRow(agentId, sec, r, tr, again) }, "Fix"));
        act.append(h("button", { class: "link", onclick: () => api("/api/correct", { id: agentId, type: sec.type, record: r.id, exclude: true }).then(again) }, "Leave out"));
      }
      tr.append(act);
      return tr;
    }));
  return h("div", {}, h("h3", { class: "sec", text: `${sec.title} (${sec.rows.length})` }), sec.note ? h("p", { class: "msg", text: sec.note }) : null,
    h("div", { class: "scroll snap-wrap" }, table));
}

function editRow(agentId, sec, r, tr, again) {
  const form = h("div", { class: "row" });
  const inputs = {};
  for (const [field, spec] of Object.entries(sec.editable)) {
    const id = `fix-${r.id}-${field}`;
    const cur = r.cells[field];
    inputs[field] = Array.isArray(spec)
      ? h("select", { id }, spec.map((v) => h("option", { value: v, selected: String(v) === String(cur) ? true : null, text: String(v) })))
      : h("input", { id, type: "number", step: "any", value: cur ?? "" });
    form.append(h("label", { for: id, text: field.replace(/_/g, " ") }), inputs[field]);
  }
  const msg = h("div");
  form.append(h("button", { class: "primary", onclick: async () => {
    try {
      for (const [field, el] of Object.entries(inputs)) {
        if (String(el.value) !== String(r.cells[field] ?? "")) await api("/api/correct", { id: agentId, type: sec.type, record: r.id, field, value: el.value });
      }
      again();
    } catch (e) { error(msg, e); }
  } }, "Save"), h("button", { class: "secondary", onclick: () => again() }, "Cancel"), msg);
  tr.after(h("tr", {}, h("td", { colspan: sec.columns.length + 1 }, form)));
}

// ---- routines -------------------------------------------------------------------------------
const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const STATUS_TEXT = { answered: "answered", withheld: "answer held back", ready_to_send: "needs the large model: ask it in the chat", no_data: "no data",
  refused: "refused", blocked: "stopped by the leak check", error: "failed" };

function renderRoutines() {
  const box = fill("routines-body");
  if (S.routines.length) {
    for (const r of S.routines) box.append(routineCard(r));
  } else {
    box.append(h("p", { class: "msg", text: "No routines yet." }));
  }
  box.append(h("h2", { text: "New routine" }), routineForm(routineDraft || {}));
  routineDraft = null;
  box.append(h("p", { class: "msg", text: "Routines run while TeckGrow Private AI is open (the Start-menu shortcut keeps it running in its window). If it was closed at the scheduled time, the routine runs once when you next open it, marked late. A routine can only ask: it never sends anything to the large model by itself (a hard question's answer in the chat has a button to ask it), and requests to buy, sell or move money are refused." }));
}

function routineCard(r) {
  const out = h("div");
  const last = r.last_run ? `Last ran ${when(r.last_run)}: ${STATUS_TEXT[r.last_status] || r.last_status}` : "Hasn't run yet";
  return h("div", { class: "card" + (r.enabled ? "" : " expired") },
    h("div", { class: "row spread" }, h("h3", { text: r.name }), h("span", { class: "badge " + (r.enabled ? "pass" : "warn"), text: r.enabled ? "on" : "paused" })),
    h("p", { class: "pre-wrap", text: "“" + r.question + "”" }),
    h("dl", { class: "perms" },
      h("dt", { text: "Asks" }), h("dd", { text: r.agent ? agentName(r.agent) : "Any agent: the orchestrator picks" }),
      h("dt", { text: "When" }), h("dd", { text: r.schedule + (r.enabled ? `. Next: ${when(r.next_run)}` : "") }),
      h("dt", { text: "Last run" }), h("dd", {}, last, r.last_item ? h("button", { class: "link gap", onclick: () => go("chat", r.last_item) }, "See the answer") : null)),
    h("div", { class: "row" },
      h("button", { class: "secondary", disabled: !S.running, onclick: async () => {
        try { const item = await runJob("/api/routines/run", { id: r.id }, out); go("chat", item.id); } catch (e) { error(out, e); }
      } }, "Run now"),
      h("button", { class: "secondary", onclick: async () => { try { await api("/api/routines/update", { id: r.id, enabled: !r.enabled }); refresh(); } catch (e) { error(out, e); } } }, r.enabled ? "Pause" : "Resume"),
      h("button", { class: "link", onclick: () => confirmText(out, `Delete the routine “${r.name}”? Answers it already gave stay in the chat.`, async () => {
        try { await api("/api/routines/remove", { id: r.id }); refresh(); } catch (e) { error(out, e); }
      }, null) }, "Delete")),
    out);
}

function routineForm(d) {
  const out = h("div");
  const name = h("input", { type: "text", id: "rt-name", placeholder: "For example: Monthly spending", value: d.name || "" });
  const q = h("textarea", { id: "rt-q", placeholder: "For example: What did I spend this month, by category?" });
  q.value = d.question || "";
  const agent = h("select", { id: "rt-agent" }, h("option", { value: "", text: "Any agent: the orchestrator picks" }),
    S.agents.map((a) => h("option", { value: a.id, selected: a.id === d.agent ? true : null, text: a.name })));
  const every = h("select", { id: "rt-every" }, [["day", "Every day"], ["week", "Every week"], ["month", "Every month"]].map(([v, t]) => h("option", { value: v, selected: v === "week" ? true : null, text: t })));
  const at = h("input", { type: "time", id: "rt-at", value: "09:00" });
  const weekday = h("select", { id: "rt-weekday" }, WEEKDAYS.map((w, i) => h("option", { value: i, text: w })));
  const day = h("input", { type: "number", id: "rt-day", min: "1", max: "31", value: "1" });
  const wdWrap = h("div", { class: "field" }, h("label", { for: "rt-weekday", text: "On" }), weekday);
  const dayWrap = h("div", { class: "field", hidden: true }, h("label", { for: "rt-day", text: "Day (31 = the last day)" }), day);
  every.addEventListener("change", () => { wdWrap.hidden = every.value !== "week"; dayWrap.hidden = every.value !== "month"; });
  return h("div", { class: "card" },
    h("label", { for: "rt-q", text: "Question" }), q,
    h("div", { class: "fields" },
      h("div", { class: "field grow" }, h("label", { for: "rt-agent", text: "Ask" }), agent),
      h("div", { class: "field" }, h("label", { for: "rt-every", text: "Repeat" }), every),
      wdWrap, dayWrap,
      h("div", { class: "field" }, h("label", { for: "rt-at", text: "At" }), at)),
    h("label", { for: "rt-name", text: "Name (optional)" }), name,
    h("div", { class: "row" }, h("button", { class: "primary", onclick: async () => {
      try {
        await api("/api/routines/add", { name: name.value, question: q.value, agent: agent.value, every: every.value,
          at: at.value, weekday: Number(weekday.value), day: Number(day.value) });
        refresh();
      } catch (e) { out.replaceChildren(); error(out, e); }
    } }, "Save routine")), out);
}

// ---- activity -------------------------------------------------------------------------------
async function renderActivity() {
  const box = fill("activity-body", h("div", { class: "msg", text: "Loading…" }));
  const r = await api("/api/audit", { n: 80 });
  const SKIP = ["at", "event", "connection", "connector", "where", "sees", "expires"];
  const val = (v) => typeof v !== "object" || v === null ? v : Array.isArray(v) ? v.join(", ") : Object.entries(v).map(([k, n]) => `${n} ${k}`).join(", ");
  box.replaceChildren(h("div", { class: "scroll" }, h("table", { class: "activity" }, h("tr", {}, h("th", { text: "When" }), h("th", { text: "Event" }), h("th", { text: "Detail" })),
    r.audit.reverse().map((e) => h("tr", {}, h("td", { text: e.at.slice(5, 16).replace("T", " ") }), h("td", { text: e.event.replace(/_/g, " ") }),
      h("td", { text: Object.entries(e).filter(([k]) => !SKIP.includes(k)).map(([k, v]) => `${k.replace(/_/g, " ")}: ${val(v)}`).join(" · ") }))))));
}

// ---- start ----------------------------------------------------------------------------------
for (const b of document.querySelectorAll("#side button")) b.addEventListener("click", () => go(b.dataset.view));
window.addEventListener("hashchange", show);
setInterval(async () => {          // routine answers and model status arrive without a reload
  if (document.hidden || busy) return;
  try {
    S = await api("/api/state");
    chrome();
    if (view === "chat") { composer.btn.disabled = !S.running || !S.agents.length; await loadChat(false); }
  } catch (e) { /* the server may be restarting */ }
}, 20000);
show();
