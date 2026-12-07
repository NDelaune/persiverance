/* Project Perseverance — visual workflow studio. */
(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const NODE_W = 218;
  const NODE_H = 102;
  const MIN_ZOOM = 0.24;
  const MAX_ZOOM = 2.1;
  const TERMINAL = new Set(["completed", "completed_with_errors", "failed", "cancelled"]);
  const STATUS_LABELS = {
    idle: "READY",
    pending: "QUEUED",
    queued: "QUEUED",
    running: "RUNNING",
    recovering: "RECOVERING",
    success: "COMPLETE",
    warning: "REVIEW",
    failed: "FAILED",
    skipped: "SKIPPED",
    waiting_approval: "APPROVAL",
  };
  const CATEGORY_ORDER = ["Core", "Intelligence", "Actions", "Control", "Reliability"];

  const state = {
    workflow: null,
    selectedNodeId: null,
    selectedEdgeId: null,
    zoom: 1,
    pan: { x: 0, y: 0 },
    dirty: false,
    saving: false,
    saveState: "saved",
    running: false,
    runId: null,
    run: null,
    nodeStates: {},
    events: [],
    latestRuns: [],
    lastReport: "",
    consoleTab: "log",
    consoleOpen: false,
    approvalShown: null,
    activeWorkflowId: null,
    dragging: false,
    viewDirty: false,
    paletteIndex: 0,
    paletteQuery: "",
    quickAddIndex: 0,
    quickAddPoint: null,
  };

  let catalog = { nodeTypes: [] };
  let nodeMap = new Map();
  let templates = [];
  let workflows = [];
  let undoStack = [];
  let redoStack = [];
  let saveTimer = null;
  let pollTimer = null;
  let searchTimer = null;
  let resizeTimer = null;
  let dragMove = null;
  let dragSnapshot = null;
  let connectState = null;
  let panState = null;
  let modalKind = null;
  let lastModalFocus = null;
  let memoryCache = [];
  let paletteResults = [];
  let quickAddResults = [];
  let actionMenuElement = null;
  let minimapFrame = 0;
  let inspectorEditSnapshot = null;
  let confirmResolver = null;

  const els = {};

  function cacheElements() {
    const ids = [
      "app", "shell", "workflow-name", "save-dot", "save-state", "run-button", "node-search", "workflow-search",
      "node-library", "workflow-list", "new-workflow", "side-library", "side-workflows", "system-card",
      "system-version", "sys-engine", "sys-ai", "sys-memory", "canvas", "canvas-grid", "world", "nodes",
      "edges", "temp-edges", "canvas-empty", "canvas-meta", "canvas-title", "canvas-mode", "zoom-value",
      "undo-btn", "redo-btn", "add-node-btn", "zoom-in-btn", "zoom-out-btn", "fit-btn", "inspector-toggle", "console",
      "console-toggle", "console-body", "console-log", "console-output", "log-list", "log-empty",
      "output-body", "output-empty", "run-status", "run-status-text", "run-id", "cancel-run",
      "clear-console", "inspector", "inspector-title", "inspector-body", "inspector-close",
      "modal-layer", "modal", "toast-stack", "boot-screen", "system-card", "sidebar", "sidebar-toggle",
      "workflow-menu-btn", "palette-btn", "auto-layout-btn", "audit-btn", "palette-layer", "palette-input",
      "palette-results", "quick-add", "quick-add-input", "quick-add-list", "minimap", "minimap-svg",
      "minimap-view", "minimap-label", "import-workflow", "import-file",
    ];
    ids.forEach((id) => { els[id] = document.getElementById(id); });
  }

  function icon(name) {
    return `<svg class="icon" aria-hidden="true"><use href="#i-${name}"></use></svg>`;
  }

  function escapeHtml(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (char) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[char]));
  }

  function truncate(value, length = 120) {
    const text = String(value == null ? "" : value).replace(/\s+/g, " ").trim();
    return text.length > length ? `${text.slice(0, length - 1)}…` : text;
  }

  function formatTime(iso) {
    if (!iso) return "";
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return "";
    return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  function formatRelative(iso) {
    if (!iso) return "";
    const time = new Date(iso).getTime();
    if (Number.isNaN(time)) return "";
    const seconds = Math.max(0, Math.round((Date.now() - time) / 1000));
    if (seconds < 60) return "just now";
    const minutes = Math.round(seconds / 60);
    if (minutes < 60) return `${minutes}m ago`;
    const hours = Math.round(minutes / 60);
    if (hours < 24) return `${hours}h ago`;
    const days = Math.round(hours / 24);
    if (days < 14) return `${days}d ago`;
    return new Date(iso).toLocaleDateString([], { month: "short", day: "numeric" });
  }

  function countLabel(value, word) {
    const n = Number(value) || 0;
    return `${n} ${word}${n === 1 ? "" : "s"}`;
  }

  function formatDuration(ms) {
    if (ms == null) return "";
    const value = Number(ms);
    if (!Number.isFinite(value)) return "";
    if (value < 1000) return `${Math.round(value)}ms`;
    return `${(value / 1000).toFixed(value < 10000 ? 1 : 0)}s`;
  }

  function formatNumber(value, digits = 0) {
    const number = Number(value);
    if (!Number.isFinite(number)) return String(value == null ? "" : value);
    return number.toLocaleString(undefined, { maximumFractionDigits: digits, minimumFractionDigits: digits });
  }

  function formatMetric(key, value) {
    const lower = String(key).toLowerCase();
    if (lower.includes("rate") && Number(value) <= 1) return `${(Number(value) * 100).toFixed(1)}%`;
    if (lower.includes("saving") || lower.includes("spend") || lower.includes("cost") || lower.includes("amount")) {
      return `$${formatNumber(value, 2)}`;
    }
    return formatNumber(value, Number(value) % 1 ? 1 : 0);
  }

  function statusClass(status) {
    if (status === "completed") return "success";
    if (status === "completed_with_errors") return "warning";
    if (status === "failed" || status === "cancelled") return "failed";
    if (status === "running" || status === "queued" || status === "waiting_approval") return "running";
    return "idle";
  }

  function showToast(message, type = "info", ttl = 4200) {
    if (!els["toast-stack"]) return;
    const toast = document.createElement("div");
    toast.className = `toast ${type === "error" ? "error" : type === "warn" ? "warn" : ""}`;
    const iconName = type === "error" ? "warning" : type === "warn" ? "warning" : "check";
    toast.innerHTML = `${icon(iconName)}<span>${escapeHtml(message)}</span>`;
    els["toast-stack"].appendChild(toast);
    window.setTimeout(() => {
      toast.style.opacity = "0";
      toast.style.transform = "translateX(8px)";
      window.setTimeout(() => toast.remove(), 240);
    }, ttl);
  }

  async function api(path, options = {}) {
    const init = { method: options.method || "GET", headers: { Accept: "application/json" } };
    if (options.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(options.body);
    }
    let response;
    try {
      response = await fetch(path, init);
    } catch (error) {
      throw new Error("Cannot reach the local server. Is Perseverance still running?");
    }
    const text = await response.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch (error) { data = { error: text }; }
    if (!response.ok) {
      throw new Error((data && data.error) || `Request failed (${response.status})`);
    }
    return data;
  }

  async function init() {
    cacheElements();
    bindEvents();
    try {
      const results = await Promise.all([
        api("/api/catalog"),
        api("/api/templates"),
        api("/api/workflows"),
        api("/api/health"),
      ]);
      catalog = results[0] || { nodeTypes: [] };
      nodeMap = new Map((catalog.nodeTypes || []).map((item) => [item.type, item]));
      templates = (results[1] && results[1].templates) || [];
      workflows = (results[2] && results[2].workflows) || [];
      updateSystem(results[3]);
      renderLibrary();
      renderWorkflowList();
      if (!workflows.length) {
        await api("/api/workflows", { method: "POST", body: { template_id: "blank" } });
        const refreshed = await api("/api/workflows");
        workflows = refreshed.workflows || [];
        renderWorkflowList();
      }
      const remembered = window.localStorage.getItem("perseverance:lastWorkflow");
      const target = workflows.find((item) => item.id === remembered) || workflows.find((item) => item.template === "expense") || workflows[0];
      if (target) await openWorkflow(target.id, { initial: true });
      updateSystem(await api("/api/health"));
    } catch (error) {
      console.error(error);
      showToast(error.message || "Could not load the workspace.", "error", 8000);
      if (els["boot-screen"]) els["boot-screen"].innerHTML = `<div class="boot-mark">${icon("warning")}</div><div class="boot-text">${escapeHtml(error.message || "Could not connect to the local server.")}</div>`;
      return;
    }
    window.setTimeout(() => { if (els["boot-screen"]) els["boot-screen"].classList.add("is-hidden"); }, 180);
  }

  function updateSystem(health) {
    if (!health) return;
    const stats = health.stats || {};
    const ollama = health.ollama || {};
    if (els["system-version"]) els["system-version"].textContent = `v${health.version || "1.0"}`;
    if (els["sys-memory"]) els["sys-memory"].textContent = `${formatNumber(stats.memories || 0)} items`;
    if (els["sys-engine"]) els["sys-engine"].textContent = "Python · stdlib";
    const ai = els["sys-ai"];
    if (!ai) return;
    const models = ollama.models || [];
    const usable = models.includes(ollama.default_model) ? ollama.default_model : (ollama.suggested_model || "");
    if (ollama.available && usable) {
      ai.textContent = `Ollama · ${usable}`;
      ai.title = `Local models: ${models.join(", ")}`;
      ai.style.color = "var(--accent)";
    } else if (ollama.available) {
      ai.textContent = "Ollama · model missing";
      ai.title = `Ollama is online but ${ollama.default_model || "qwen2.5:7b"} is not installed. Pull it with: ollama pull ${ollama.default_model || "qwen2.5:7b"}. The deterministic engine still runs every workflow.`;
      ai.style.color = "var(--warning)";
    } else {
      ai.textContent = "Deterministic mode";
      ai.title = "Ollama is offline. Planning, data analysis, verification, recovery and reporting still run deterministically.";
      ai.style.color = "var(--muted)";
    }
  }

  function nodeMeta(type) {
    return nodeMap.get(type) || {
      type,
      label: type,
      category: "Core",
      icon: "command",
      color: "#8b98aa",
      description: "Workflow node",
      fields: [],
      defaultConfig: {},
      ports: { in: true, out: [{ id: "out", label: "OUT" }] },
    };
  }

  function renderLibrary() {
    if (!els["node-library"]) return;
    const query = (els["node-search"] && els["node-search"].value || "").trim().toLowerCase();
    const groups = new Map();
    (catalog.nodeTypes || []).forEach((meta) => {
      if (query && !`${meta.label} ${meta.type} ${meta.category} ${meta.description}`.toLowerCase().includes(query)) return;
      if (!groups.has(meta.category)) groups.set(meta.category, []);
      groups.get(meta.category).push(meta);
    });
    if (!groups.size) {
      els["node-library"].innerHTML = `<div class="log-empty">No nodes match “${escapeHtml(query)}”.</div>`;
      return;
    }
    const order = [...CATEGORY_ORDER.filter((name) => groups.has(name)), ...[...groups.keys()].filter((name) => !CATEGORY_ORDER.includes(name))];
    els["node-library"].innerHTML = order.map((category) => {
      const items = groups.get(category).map((meta) => `
        <button class="node-item" draggable="true" data-node-type="${escapeHtml(meta.type)}" title="${escapeHtml(meta.description)}">
          <span class="mini-icon" style="--node-color:${escapeHtml(meta.color)}">${icon(meta.icon)}</span>
          <span class="node-item-copy"><b>${escapeHtml(meta.label)}</b><small>${escapeHtml(meta.description)}</small></span>
          <span class="add-mark">+</span>
        </button>`).join("");
      return `<div class="library-group"><div class="library-label">${escapeHtml(category)}</div>${items}</div>`;
    }).join("");
  }

  function renderWorkflowList() {
    if (!els["workflow-list"]) return;
    const query = (els["workflow-search"] && els["workflow-search"].value || "").trim().toLowerCase();
    const rows = workflows.filter((item) => !query || `${item.name} ${item.description}`.toLowerCase().includes(query));
    if (!rows.length) {
      els["workflow-list"].innerHTML = `<div class="history-empty">No workflows found.</div>`;
      return;
    }
    els["workflow-list"].innerHTML = rows.map((item) => `
      <div class="workflow-card ${item.id === state.activeWorkflowId ? "active" : ""}" data-workflow-id="${escapeHtml(item.id)}" role="button" tabindex="0" aria-label="Open ${escapeHtml(item.name)}">
        <span class="wf-card-top"><b>${escapeHtml(item.name)}</b><button class="wf-card-menu" data-workflow-menu="${escapeHtml(item.id)}" title="Workflow actions" aria-label="Actions for ${escapeHtml(item.name)}">${icon("more")}</button></span>
        <span class="wf-card-meta"><span>${countLabel(item.node_count, "node")}</span><span class="dot">·</span><span>${countLabel(item.edge_count, "link")}</span><span class="dot">·</span><span>${escapeHtml(formatRelative(item.updated_at))}</span><span class="template-tag" style="--template-accent:${item.template === "expense" ? "#5eead4" : item.template === "invoice" ? "#f5c451" : item.template === "customer" ? "#c4b5fd" : "#94a3b8"}">${escapeHtml(item.template || "custom")}</span></span>
      </div>`).join("");
  }

  document.getElementById("test-replay-open").addEventListener("click", () => {
    if (!state.workflow) {
      showToast("Open a workflow before using Test & Replay.", "warn");
      return;
    }
    document.dispatchEvent(new CustomEvent("persev:test-replay", {
      detail: { id: state.workflow.id, name: state.workflow.name },
    }));
  });

  async function openWorkflow(workflowId, options = {}) {
    if (!workflowId) return;
    if (state.running && !options.initial) {
      showToast("Finish or cancel the active run before switching workflows.", "warn");
      return;
    }
    if (state.workflow && state.dirty) {
      await saveWorkflow({ quiet: true });
    }
    try {
      const data = await api(`/api/workflows/${encodeURIComponent(workflowId)}`);
      state.workflow = normalizeWorkflow(data.workflow);
      state.activeWorkflowId = state.workflow.id;
      state.selectedNodeId = null;
      state.selectedEdgeId = null;
      state.nodeStates = {};
      state.run = null;
      state.runId = null;
      state.events = [];
      state.lastReport = "";
      state.dirty = false;
      undoStack = [];
      redoStack = [];
      window.localStorage.setItem("perseverance:lastWorkflow", state.workflow.id);
      if (els["workflow-name"]) els["workflow-name"].value = state.workflow.name;
      renderAll();
      resetConsole();
      setSaveState("saved");
      window.requestAnimationFrame(() => fitView(false));
      loadLatestRuns();
    } catch (error) {
      showToast(error.message || "Could not open that workflow.", "error");
    }
  }

  function normalizeWorkflow(workflow) {
    const copy = JSON.parse(JSON.stringify(workflow || {}));
    copy.nodes = (copy.nodes || []).map((node, index) => ({
      ...node,
      title: node.title || nodeMeta(node.type).label,
      x: Number.isFinite(Number(node.x)) ? Number(node.x) : 220 + (index % 3) * 280,
      y: Number.isFinite(Number(node.y)) ? Number(node.y) : 160 + Math.floor(index / 3) * 180,
      config: node.config && typeof node.config === "object" ? node.config : {},
    }));
    copy.edges = (copy.edges || []).map((edge, index) => ({
      ...edge,
      id: edge.id || `edge-${index + 1}`,
      sourceHandle: edge.sourceHandle || "out",
      targetHandle: edge.targetHandle || "in",
    }));
    return copy;
  }

  async function saveWorkflow(options = {}) {
    if (!state.workflow) return true;
    if (state.savePromise) return state.savePromise;
    const snapshot = JSON.stringify(state.workflow);
    state.saving = true;
    setSaveState("saving");
    state.savePromise = (async () => {
      try {
        const data = await api(`/api/workflows/${encodeURIComponent(state.workflow.id)}`, {
          method: "PUT",
          body: {
            workflow: state.workflow,
            checkpoint: Boolean(options.checkpoint),
            reason: options.checkpoint ? "checkpoint" : "autosave",
          },
        });
        const current = JSON.stringify(state.workflow);
        if (current === snapshot && data.workflow) {
          state.workflow = normalizeWorkflow(data.workflow);
          state.dirty = false;
        }
        setSaveState("saved");
        updateWorkflowSummary(data.workflow);
        return true;
      } catch (error) {
        setSaveState("error");
        if (!options.quiet) showToast(error.message || "Could not save the workflow.", "error");
        return false;
      } finally {
        state.saving = false;
        state.savePromise = null;
      }
    })();
    return state.savePromise;
  }

  function updateWorkflowSummary(workflow) {
    if (!workflow) return;
    const index = workflows.findIndex((item) => item.id === workflow.id);
    const summary = {
      id: workflow.id,
      name: workflow.name,
      description: workflow.description || "",
      updated_at: workflow.updated_at || new Date().toISOString(),
      node_count: (workflow.nodes || []).length,
      edge_count: (workflow.edges || []).length,
      template: workflow.template || "custom",
    };
    if (index >= 0) workflows[index] = { ...workflows[index], ...summary };
    else workflows.unshift(summary);
    renderWorkflowList();
  }

  function setSaveState(mode) {
    state.saveState = mode;
    if (!els["save-state"] || !els["save-dot"]) return;
    const labels = { saving: "Saving…", saved: "All changes saved", unsaved: "Unsaved changes", error: "Save failed" };
    els["save-state"].textContent = labels[mode] || "";
    els["save-dot"].className = `save-dot ${mode}`;
  }

  function markDirty() {
    if (!state.workflow) return;
    state.dirty = true;
    setSaveState("unsaved");
    window.clearTimeout(saveTimer);
    saveTimer = window.setTimeout(() => saveWorkflow({ quiet: true }), 700);
  }

  function renderAll() {
    renderNodes();
    renderEdges();
    renderInspector();
    updateHeader();
  }

  function updateHeader() {
    if (!state.workflow) return;
    const nodeCount = state.workflow.nodes.length;
    const edgeCount = state.workflow.edges.length;
    if (els["canvas-meta"]) els["canvas-meta"].textContent = `${countLabel(nodeCount, "node")} · ${countLabel(edgeCount, "link")}`;
    if (els["canvas-empty"]) els["canvas-empty"].hidden = nodeCount > 0;
    if (els["undo-btn"]) els["undo-btn"].disabled = !undoStack.length;
    if (els["redo-btn"]) els["redo-btn"].disabled = !redoStack.length;
    if (els["run-button"]) {
      els["run-button"].disabled = state.running;
      const label = els["run-button"].querySelector("span");
      if (label) label.textContent = state.running ? "Running…" : "Run workflow";
    }
    renderWorkflowList();
  }

  function outputTops(count) {
    if (count <= 1) return [51];
    if (count === 2) return [38, 66];
    if (count === 3) return [29, 51, 73];
    return Array.from({ length: count }, (_, index) => 26 + (index * 48) / Math.max(1, count - 1));
  }

  function portTop(node, handle, direction) {
    if (direction === "in") return 51;
    const meta = nodeMeta(node.type);
    const ports = meta.ports && meta.ports.out ? meta.ports.out : [];
    const index = Math.max(0, ports.findIndex((port) => port.id === handle));
    return outputTops(ports.length)[index] || 51;
  }

  function portPosition(node, handle, direction) {
    const top = portTop(node, handle, direction);
    return {
      x: node.x + (direction === "in" ? 0 : NODE_W),
      y: node.y + (NODE_H * top) / 100,
    };
  }

  function nodeRunState(nodeId) {
    const value = state.nodeStates[nodeId];
    if (value && value.status) return value;
    if (state.run) return { status: "pending", summary: "", attempts: 0 };
    return { status: "idle", summary: "", attempts: 0 };
  }

  function isPortConnected(nodeId, handle, direction) {
    if (!state.workflow) return false;
    return state.workflow.edges.some((edge) => direction === "out"
      ? edge.source === nodeId && edge.sourceHandle === handle
      : edge.target === nodeId && edge.targetHandle === handle);
  }

  function renderNodes() {
    if (!els.nodes || !state.workflow) return;
    els.nodes.innerHTML = state.workflow.nodes.map((node) => {
      const meta = nodeMeta(node.type);
      const run = nodeRunState(node.id);
      const status = run.status || "idle";
      const selected = node.id === state.selectedNodeId;
      const summary = run.summary || meta.description || "";
      const stateLabel = STATUS_LABELS[status] || String(status).toUpperCase();
      const attempts = Number(run.attempts || 0);
      const duration = run.duration_ms ? formatDuration(run.duration_ms) : "";
      const ports = meta.ports || {};
      const outs = ports.out || [];
      const outMarkup = outs.map((port) => {
        const connected = isPortConnected(node.id, port.id, "out");
        return `<button class="port port-out ${connected ? "is-connected" : ""}" data-port="out" data-node-id="${escapeHtml(node.id)}" data-handle="${escapeHtml(port.id)}" style="top:${portTop(node, port.id, "out")}%" title="Connect ${escapeHtml(port.label || port.id)}"><span class="port-label">${escapeHtml(port.label || port.id)}</span></button>`;
      }).join("");
      const inMarkup = ports.in ? `<button class="port port-in ${isPortConnected(node.id, "in", "in") ? "is-connected" : ""}" data-port="in" data-node-id="${escapeHtml(node.id)}" data-handle="in" style="top:51%" title="Input"></button>` : "";
      return `
        <article class="node status-${escapeHtml(status)} ${selected ? "is-selected" : ""}" data-node-id="${escapeHtml(node.id)}" style="left:${node.x}px;top:${node.y}px;--node-color:${escapeHtml(meta.color)}" title="${escapeHtml(meta.label)}">
          <div class="node-head">
            <span class="node-icon">${icon(meta.icon)}</span>
            <span class="node-title"><b>${escapeHtml(node.title || meta.label)}</b><span>${escapeHtml(meta.label)}</span></span>
            <span class="node-state-dot"></span>
          </div>
          <div class="node-summary">${escapeHtml(summary)}</div>
          <div class="node-foot"><span class="state-label">${escapeHtml(stateLabel)}</span><span>${attempts > 1 ? `retry ${attempts}` : duration || escapeHtml(node.id)}</span></div>
          ${inMarkup}${outMarkup}
        </article>`;
    }).join("");
    scheduleMinimap();
  }

  function edgeGeometry(edge) {
    const source = state.workflow.nodes.find((node) => node.id === edge.source);
    const target = state.workflow.nodes.find((node) => node.id === edge.target);
    if (!source || !target) return null;
    const start = portPosition(source, edge.sourceHandle, "out");
    const end = portPosition(target, edge.targetHandle || "in", "in");
    const direction = end.x >= start.x ? 1 : -1;
    const distance = Math.abs(end.x - start.x);
    const bend = Math.max(54, Math.min(170, distance * 0.48));
    const c1 = { x: start.x + bend * direction, y: start.y };
    const c2 = { x: end.x - bend * direction, y: end.y };
    const path = `M ${start.x} ${start.y} C ${c1.x} ${c1.y}, ${c2.x} ${c2.y}, ${end.x} ${end.y}`;
    const label = {
      x: (start.x + 3 * c1.x + 3 * c2.x + end.x) / 8,
      y: (start.y + 3 * c1.y + 3 * c2.y + end.y) / 8,
    };
    return { path, label, start, end };
  }

  function edgeClass(edge) {
    const classes = ["edge"];
    if (edge.id === state.selectedEdgeId) classes.push("selected");
    const source = nodeRunState(edge.source).status;
    const target = nodeRunState(edge.target).status;
    if (state.run && (source === "running" || target === "running")) classes.push("running");
    else if (state.run && ["success", "warning"].includes(source) && !["skipped", "pending", "idle"].includes(target)) classes.push("active");
    if (state.run && target === "skipped") classes.push("inactive");
    return classes.join(" ");
  }

  function renderEdges() {
    if (!els.edges || !state.workflow) return;
    const pieces = [];
    state.workflow.edges.forEach((edge) => {
      const geometry = edgeGeometry(edge);
      if (!geometry) return;
      const sourceNode = state.workflow.nodes.find((node) => node.id === edge.source);
      const meta = sourceNode ? nodeMeta(sourceNode.type) : null;
      const port = meta && meta.ports && meta.ports.out ? meta.ports.out.find((item) => item.id === edge.sourceHandle) : null;
      const showLabel = edge.sourceHandle !== "out" && port;
      pieces.push(`
        <g class="${edgeClass(edge)}" data-edge-group="${escapeHtml(edge.id)}">
          <path class="edge-path" d="${geometry.path}"></path>
          <path class="edge-hit" d="${geometry.path}" data-edge-id="${escapeHtml(edge.id)}"></path>
          ${showLabel ? `<text class="edge-label" x="${geometry.label.x}" y="${geometry.label.y - 6}">${escapeHtml(port.label || edge.sourceHandle)}</text>` : ""}
          <path class="edge-flow" d="${geometry.path}"></path>
        </g>`);
    });
    els.edges.innerHTML = pieces.join("");
  }

  /* ------------------------------------------------------------- viewport */
  function applyTransform() {
    if (!els.world) return;
    els.world.style.transform = `translate3d(${state.pan.x}px, ${state.pan.y}px, 0) scale(${state.zoom})`;
    if (els["canvas-grid"]) {
      els["canvas-grid"].style.setProperty("--zoom", String(state.zoom));
      els["canvas-grid"].style.setProperty("--pan-x", `${state.pan.x}px`);
      els["canvas-grid"].style.setProperty("--pan-y", `${state.pan.y}px`);
    }
    if (els["zoom-value"]) els["zoom-value"].textContent = `${Math.round(state.zoom * 100)}%`;
    scheduleMinimap();
  }


  let minimapTransform = null;
  let minimapDrag = false;

  function scheduleMinimap() {
    if (minimapFrame) return;
    minimapFrame = window.requestAnimationFrame(() => {
      minimapFrame = 0;
      renderMinimap();
    });
  }

  function renderMinimap() {
    if (!els.minimap || !els["minimap-svg"] || !state.workflow) return;
    const nodes = state.workflow.nodes || [];
    if (!nodes.length) {
      els.minimap.hidden = true;
      minimapTransform = null;
      return;
    }
    els.minimap.hidden = false;
    if (els["minimap-label"]) els["minimap-label"].textContent = `${nodes.length} node${nodes.length === 1 ? "" : "s"}`;
    const width = 180;
    const height = 96;
    const pad = 7;
    const minX = Math.min(...nodes.map((node) => node.x));
    const minY = Math.min(...nodes.map((node) => node.y));
    const maxX = Math.max(...nodes.map((node) => node.x + NODE_W));
    const maxY = Math.max(...nodes.map((node) => node.y + NODE_H));
    const worldW = Math.max(1, maxX - minX);
    const worldH = Math.max(1, maxY - minY);
    const scale = Math.min((width - pad * 2) / worldW, (height - pad * 2) / worldH);
    const offsetX = (width - worldW * scale) / 2 - minX * scale;
    const offsetY = (height - worldH * scale) / 2 - minY * scale;
    minimapTransform = { scale, offsetX, offsetY, minX, minY, width, height };

    const rects = nodes.map((node) => {
      const meta = nodeMeta(node.type);
      const x = node.x * scale + offsetX;
      const y = node.y * scale + offsetY;
      const w = Math.max(3, NODE_W * scale);
      const h = Math.max(2.5, NODE_H * scale);
      const fill = node.id === state.selectedNodeId ? "#e8eef7" : meta.color;
      return `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${w.toFixed(1)}" height="${h.toFixed(1)}" rx="1.5" fill="${escapeHtml(fill)}" opacity="${node.id === state.selectedNodeId ? "0.95" : "0.72"}"></rect>`;
    }).join("");
    els["minimap-svg"].innerHTML = rects;

    const canvasRect = els.canvas.getBoundingClientRect();
    const topLeft = screenToWorld(canvasRect.left, canvasRect.top);
    const bottomRight = screenToWorld(canvasRect.right, canvasRect.bottom);
    const svgRect = els["minimap-svg"].getBoundingClientRect();
    const boxRect = els.minimap.getBoundingClientRect();
    if (!svgRect.width || !boxRect.width) return;
    const viewLeft = (topLeft.x * scale + offsetX) / width * svgRect.width + (svgRect.left - boxRect.left);
    const viewTop = (topLeft.y * scale + offsetY) / height * svgRect.height + (svgRect.top - boxRect.top);
    const viewWidth = Math.max(5, (bottomRight.x - topLeft.x) * scale / width * svgRect.width);
    const viewHeight = Math.max(4, (bottomRight.y - topLeft.y) * scale / height * svgRect.height);
    if (els["minimap-view"]) {
      els["minimap-view"].style.left = `${Math.max(0, Math.min(boxRect.width - 4, viewLeft))}px`;
      els["minimap-view"].style.top = `${Math.max(0, Math.min(boxRect.height - 4, viewTop))}px`;
      els["minimap-view"].style.width = `${Math.min(boxRect.width - 4, viewWidth)}px`;
      els["minimap-view"].style.height = `${Math.min(boxRect.height - 4, viewHeight)}px`;
    }
  }

  function minimapToWorld(event) {
    if (!minimapTransform || !els["minimap-svg"]) return null;
    const rect = els["minimap-svg"].getBoundingClientRect();
    const x = (event.clientX - rect.left) / Math.max(1, rect.width) * minimapTransform.width;
    const y = (event.clientY - rect.top) / Math.max(1, rect.height) * minimapTransform.height;
    return {
      x: (x - minimapTransform.offsetX) / minimapTransform.scale,
      y: (y - minimapTransform.offsetY) / minimapTransform.scale,
    };
  }

  function centerViewOn(world) {
    if (!els.canvas || !world) return;
    const rect = els.canvas.getBoundingClientRect();
    state.pan.x = rect.width / 2 - world.x * state.zoom;
    state.pan.y = rect.height / 2 - world.y * state.zoom;
    state.viewDirty = true;
    applyTransform();
  }

  function handleMinimapPointer(event) {
    event.preventDefault();
    minimapDrag = true;
    const world = minimapToWorld(event);
    if (world) centerViewOn(world);
  }

  function handleMinimapMove(event) {
    if (!minimapDrag) return;
    const world = minimapToWorld(event);
    if (world) centerViewOn(world);
  }

  function screenToWorld(clientX, clientY) {
    const rect = els.canvas.getBoundingClientRect();
    return {
      x: (clientX - rect.left - state.pan.x) / state.zoom,
      y: (clientY - rect.top - state.pan.y) / state.zoom,
    };
  }

  function worldToScreen(point) {
    const rect = els.canvas.getBoundingClientRect();
    return {
      x: point.x * state.zoom + state.pan.x + rect.left,
      y: point.y * state.zoom + state.pan.y + rect.top,
    };
  }

  function setZoom(nextZoom, anchorClient) {
    state.viewDirty = true;
    const clamped = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, nextZoom));
    const rect = els.canvas.getBoundingClientRect();
    const anchor = anchorClient || { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
    const world = screenToWorld(anchor.x, anchor.y);
    state.zoom = clamped;
    state.pan.x = anchor.x - rect.left - world.x * clamped;
    state.pan.y = anchor.y - rect.top - world.y * clamped;
    applyTransform();
  }

  function zoomBy(factor, anchorClient) {
    setZoom(state.zoom * factor, anchorClient);
  }

  function fitView(notify = false, options = {}) {
    state.viewDirty = false;
    if (!state.workflow || !state.workflow.nodes.length) {
      state.zoom = 1;
      state.pan = { x: 80, y: 80 };
      applyTransform();
      return;
    }
    const nodes = state.workflow.nodes;
    const minX = Math.min(...nodes.map((node) => node.x));
    const minY = Math.min(...nodes.map((node) => node.y));
    const maxX = Math.max(...nodes.map((node) => node.x + NODE_W));
    const maxY = Math.max(...nodes.map((node) => node.y + NODE_H));
    const width = Math.max(1, maxX - minX);
    const height = Math.max(1, maxY - minY);
    const availableWidth = Math.max(240, els.canvas.clientWidth - 120);
    const availableHeight = Math.max(180, els.canvas.clientHeight - 110);
    const narrow = window.innerWidth <= 700 && !options.all;
    if (narrow) {
      const readable = Math.max(0.4, Math.min(0.46, availableHeight / height));
      state.zoom = readable;
      state.pan.x = 18 - minX * readable;
      state.pan.y = Math.max(18, (els.canvas.clientHeight - height * readable) / 2) - minY * readable;
    } else {
      const nextZoom = Math.max(MIN_ZOOM, Math.min(1.15, Math.min(availableWidth / width, availableHeight / height)));
      state.zoom = nextZoom;
      state.pan.x = (els.canvas.clientWidth - width * nextZoom) / 2 - minX * nextZoom;
      state.pan.y = (els.canvas.clientHeight - height * nextZoom) / 2 - minY * nextZoom;
    }
    applyTransform();
    if (notify) showToast(narrow ? "Showing the first steps — pan right to explore." : "View fitted to the workflow.");
  }

  /* ------------------------------------------------------------- selection */
  function selectNode(nodeId) {
    state.selectedNodeId = nodeId;
    state.selectedEdgeId = null;
    $$(".node", els.nodes).forEach((element) => {
      element.classList.toggle("is-selected", element.dataset.nodeId === nodeId);
    });
    renderEdges();
    renderInspector();
    if (window.innerWidth <= 880 && els.sidebar) els.sidebar.classList.remove("is-open");
    setInspectorOpen(true);
  }

  function setInspectorOpen(open) {
    if (!els.inspector) return;
    els.inspector.classList.toggle("is-open", open);
    if (els.shell && window.innerWidth > 1180) {
      els.shell.classList.toggle("is-inspector-closed", !open);
    }
  }

  function selectEdge(edgeId) {
    state.selectedEdgeId = edgeId;
    state.selectedNodeId = null;
    $$(".node", els.nodes).forEach((element) => element.classList.remove("is-selected"));
    renderEdges();
    renderInspector();
    setInspectorOpen(true);
  }

  function clearSelection() {
    if (!state.selectedNodeId && !state.selectedEdgeId) return;
    state.selectedNodeId = null;
    state.selectedEdgeId = null;
    $$(".node.is-selected", els.nodes).forEach((element) => element.classList.remove("is-selected"));
    renderEdges();
    renderInspector();
  }

  /* ------------------------------------------------------------ graph edits */
  function pushUndoSnapshot(snapshot) {
    const value = snapshot || JSON.stringify(state.workflow);
    if (!value) return;
    if (undoStack[undoStack.length - 1] === value) return;
    undoStack.push(value);
    if (undoStack.length > 60) undoStack.shift();
    redoStack = [];
    updateHeader();
  }

  function restoreSnapshot(snapshot) {
    state.workflow = normalizeWorkflow(JSON.parse(snapshot));
    if (!state.workflow.nodes.some((node) => node.id === state.selectedNodeId)) state.selectedNodeId = null;
    if (!state.workflow.edges.some((edge) => edge.id === state.selectedEdgeId)) state.selectedEdgeId = null;
    if (els["workflow-name"]) els["workflow-name"].value = state.workflow.name;
    renderAll();
    markDirty();
  }

  function undo() {
    if (state.running) { showToast("Wait for the current run to finish.", "warn"); return; }
    if (!undoStack.length) return;
    redoStack.push(JSON.stringify(state.workflow));
    restoreSnapshot(undoStack.pop());
    showToast("Change undone.");
  }

  function redo() {
    if (state.running) { showToast("Wait for the current run to finish.", "warn"); return; }
    if (!redoStack.length) return;
    undoStack.push(JSON.stringify(state.workflow));
    restoreSnapshot(redoStack.pop());
    showToast("Change restored.");
  }

  function newId(prefix) {
    return `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
  }

  function addNode(type, position) {
    if (!state.workflow) return;
    if (state.running) { showToast("Wait for the current run to finish.", "warn"); return; }
    const meta = nodeMeta(type);
    let x = position && Number.isFinite(position.x) ? position.x : 0;
    let y = position && Number.isFinite(position.y) ? position.y : 0;
    if (!position) {
      const center = screenToWorld(els.canvas.getBoundingClientRect().left + els.canvas.clientWidth / 2, els.canvas.getBoundingClientRect().top + els.canvas.clientHeight / 2);
      x = center.x - NODE_W / 2 + (state.workflow.nodes.length % 4) * 18;
      y = center.y - NODE_H / 2 + (state.workflow.nodes.length % 3) * 16;
    }
    pushUndoSnapshot();
    const node = {
      id: newId(type),
      type,
      title: meta.label,
      x: Math.round(x / 8) * 8,
      y: Math.round(y / 8) * 8,
      config: JSON.parse(JSON.stringify(meta.defaultConfig || {})),
    };
    state.workflow.nodes.push(node);
    state.selectedNodeId = node.id;
    state.selectedEdgeId = null;
    renderAll();
    markDirty();
    showToast(`${meta.label} added.`);
  }

  function deleteSelected() {
    if (!state.workflow || state.running) return;
    if (state.selectedEdgeId) {
      pushUndoSnapshot();
      state.workflow.edges = state.workflow.edges.filter((edge) => edge.id !== state.selectedEdgeId);
      state.selectedEdgeId = null;
      renderAll();
      markDirty();
      showToast("Connection removed.");
      return;
    }
    if (!state.selectedNodeId) return;
    if (state.workflow.nodes.length <= 1) {
      showToast("A workflow needs at least one node.", "warn");
      return;
    }
    const node = state.workflow.nodes.find((item) => item.id === state.selectedNodeId);
    pushUndoSnapshot();
    state.workflow.nodes = state.workflow.nodes.filter((item) => item.id !== state.selectedNodeId);
    state.workflow.edges = state.workflow.edges.filter((edge) => edge.source !== state.selectedNodeId && edge.target !== state.selectedNodeId);
    state.selectedNodeId = null;
    renderAll();
    markDirty();
    showToast(`${node ? node.title : "Node"} removed.`);
  }

  function duplicateNode(nodeId) {
    if (!state.workflow || state.running) return;
    const source = state.workflow.nodes.find((node) => node.id === nodeId);
    if (!source) return;
    pushUndoSnapshot();
    const copy = JSON.parse(JSON.stringify(source));
    copy.id = newId(source.type);
    copy.title = `${source.title} copy`;
    copy.x += 34;
    copy.y += 34;
    state.workflow.nodes.push(copy);
    state.selectedNodeId = copy.id;
    state.selectedEdgeId = null;
    renderAll();
    markDirty();
    showToast("Node duplicated.");
  }

  function connectNodes(sourceId, sourceHandle, targetId) {
    if (!state.workflow || state.running) return;
    if (sourceId === targetId) { showToast("A node cannot connect to itself.", "warn"); return; }
    const duplicate = state.workflow.edges.some((edge) => edge.source === sourceId && edge.target === targetId && edge.sourceHandle === sourceHandle);
    if (duplicate) { showToast("Those ports are already connected.", "warn"); return; }
    pushUndoSnapshot();
    state.workflow.edges.push({
      id: newId("edge"),
      source: sourceId,
      target: targetId,
      sourceHandle: sourceHandle || "out",
      targetHandle: "in",
    });
    renderAll();
    markDirty();
    showToast("Nodes connected.");
  }

  /* ------------------------------------------------------------- gestures */
  function handleNodePointerDown(event) {
    if (event.button !== 0) return;
    const port = event.target.closest(".port");
    if (port) {
      event.preventDefault();
      event.stopPropagation();
      if (port.dataset.port === "out" && !state.running) beginConnect(port, event);
      return;
    }
    const nodeElement = event.target.closest(".node");
    if (!nodeElement) return;
    const nodeId = nodeElement.dataset.nodeId;
    const node = state.workflow.nodes.find((item) => item.id === nodeId);
    if (!node) return;
    selectNode(nodeId);
    if (state.running) return;
    dragMove = {
      node,
      element: nodeElement,
      startX: event.clientX,
      startY: event.clientY,
      originX: node.x,
      originY: node.y,
      snapshot: JSON.stringify(state.workflow),
      moved: false,
    };
    nodeElement.classList.add("is-dragging");
    state.dragging = true;
    event.preventDefault();
    event.stopPropagation();
  }

  function beginConnect(portElement, event) {
    const nodeId = portElement.dataset.nodeId;
    const handle = portElement.dataset.handle || "out";
    const node = state.workflow.nodes.find((item) => item.id === nodeId);
    if (!node) return;
    const start = portPosition(node, handle, "out");
    connectState = { source: nodeId, handle, start, target: null };
    if (els["temp-edges"]) els["temp-edges"].innerHTML = `<path class="temp-edge" d="${tempPath(start, start)}"></path>`;
    portElement.classList.add("is-target");
  }

  function tempPath(start, end) {
    const direction = end.x >= start.x ? 1 : -1;
    const bend = Math.max(48, Math.min(180, Math.abs(end.x - start.x) * 0.46));
    return `M ${start.x} ${start.y} C ${start.x + bend * direction} ${start.y}, ${end.x - bend * direction} ${end.y}, ${end.x} ${end.y}`;
  }

  function finishConnection(event) {
    if (!connectState) return;
    const under = document.elementFromPoint(event.clientX, event.clientY);
    const targetPort = under ? under.closest(".port-in") : null;
    const sourceId = connectState.source;
    const handle = connectState.handle;
    const targetId = targetPort ? targetPort.dataset.nodeId : null;
    clearTempConnection();
    if (targetId) connectNodes(sourceId, handle, targetId);
  }

  function clearTempConnection() {
    connectState = null;
    if (els["temp-edges"]) els["temp-edges"].innerHTML = "";
    $$(".port.is-target", els.nodes).forEach((element) => element.classList.remove("is-target"));
  }

  function handleCanvasPointerDown(event) {
    if (event.button !== 0) return;
    if (event.target.closest(".node") || event.target.closest(".edge-hit") || event.target.closest(".canvas-empty")) return;
    if (window.innerWidth <= 880 && els.sidebar) els.sidebar.classList.remove("is-open");
    clearSelection();
    panState = {
      startX: event.clientX,
      startY: event.clientY,
      originX: state.pan.x,
      originY: state.pan.y,
      moved: false,
    };
    els.canvas.classList.add("is-panning");
    event.preventDefault();
  }

  function handleEdgePointerDown(event) {
    const hit = event.target.closest(".edge-hit");
    if (!hit) return;
    event.preventDefault();
    event.stopPropagation();
    selectEdge(hit.dataset.edgeId);
  }

  function handlePointerMove(event) {
    if (panState) {
      const dx = event.clientX - panState.startX;
      const dy = event.clientY - panState.startY;
      if (Math.abs(dx) + Math.abs(dy) > 2) { panState.moved = true; state.viewDirty = true; }
      state.pan.x = panState.originX + dx;
      state.pan.y = panState.originY + dy;
      applyTransform();
      return;
    }
    if (dragMove) {
      const dx = (event.clientX - dragMove.startX) / state.zoom;
      const dy = (event.clientY - dragMove.startY) / state.zoom;
      if (Math.abs(dx) + Math.abs(dy) > 2) dragMove.moved = true;
      dragMove.node.x = Math.round((dragMove.originX + dx) / 4) * 4;
      dragMove.node.y = Math.round((dragMove.originY + dy) / 4) * 4;
      dragMove.element.style.left = `${dragMove.node.x}px`;
      dragMove.element.style.top = `${dragMove.node.y}px`;
      renderEdges();
      scheduleMinimap();
      return;
    }
    if (connectState) {
      const world = screenToWorld(event.clientX, event.clientY);
      const path = els["temp-edges"] && els["temp-edges"].querySelector(".temp-edge");
      if (path) path.setAttribute("d", tempPath(connectState.start, world));
      const under = document.elementFromPoint(event.clientX, event.clientY);
      const targetPort = under ? under.closest(".port-in") : null;
      connectState.target = targetPort ? targetPort.dataset.nodeId : null;
      $$(".port-in", els.nodes).forEach((port) => port.classList.toggle("is-target", port === targetPort));
    }
  }

  function handlePointerUp(event) {
    if (connectState) finishConnection(event);
    if (dragMove) {
      dragMove.element.classList.remove("is-dragging");
      if (dragMove.moved) {
        pushUndoSnapshot(dragMove.snapshot);
        markDirty();
      }
      dragMove = null;
      state.dragging = false;
    }
    if (panState) {
      panState = null;
      els.canvas.classList.remove("is-panning");
    }
  }

  function handleWheel(event) {
    if (!els.canvas.contains(event.target)) return;
    event.preventDefault();
    const factor = Math.exp(-event.deltaY * 0.0016);
    zoomBy(factor, { x: event.clientX, y: event.clientY });
  }





  /* --------------------------------------------------- studio dialogs */
  function confirmAction(options = {}) {
    if (confirmResolver) {
      const previous = confirmResolver;
      confirmResolver = null;
      previous(false);
    }
    return new Promise((resolve) => {
      confirmResolver = resolve;
      const title = options.title || "Confirm action";
      const message = options.message || "Are you sure?";
      const label = options.confirmLabel || "Confirm";
      const buttonClass = options.danger === false ? "primary-btn" : "danger-btn";
      openModal(`
        ${modalHeader("Confirm", options.danger === false ? "check" : "warning", title, message)}
        <div class="modal-body">
          <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:4px">
            <button class="ghost-btn" data-confirm="no">Cancel</button>
            <button class="${buttonClass}" data-confirm="yes">${escapeHtml(label)}</button>
          </div>
        </div>`, "confirm");
    });
  }

  async function openVersionsModal(id = null) {
    const targetId = id || state.activeWorkflowId;
    if (!targetId) { showToast("Open a workflow first.", "warn"); return; }
    try {
      const data = await api(`/api/workflows/${encodeURIComponent(targetId)}/versions?limit=30`);
      const versions = data.versions || [];
      const workflow = state.workflow && state.workflow.id === targetId ? state.workflow : null;
      const name = workflow ? workflow.name : (workflows.find((item) => item.id === targetId) || {}).name || "Workflow";
      const rows = versions.map((version) => `
        <div class="version-row">
          <span class="version-badge">v${version.version}</span>
          <span class="version-copy">
            <b>${escapeHtml(version.reason === "checkpoint" ? "Manual checkpoint" : version.reason === "autosave" ? "Autosave" : version.reason || "Snapshot")}</b>
            <small>${escapeHtml(formatRelative(version.created_at))} · ${countLabel(version.node_count, "node")} · ${countLabel(version.edge_count, "link")}</small>
          </span>
          <button class="ghost-btn" data-version-restore="${version.version}" data-version-workflow="${escapeHtml(targetId)}">Restore</button>
        </div>`).join("");
      openModal(`
        ${modalHeader("Version control", "history", "Workflow history", "Every checkpoint is stored locally. Restoring keeps a new snapshot, so nothing is ever lost.")}
        <div class="modal-body">
          <div class="version-list">${rows || '<div class="history-empty">No checkpoints yet. Save one now to start a recoverable timeline.</div>'}</div>
          <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-top:16px">
            <span style="font-size:10px;color:var(--muted-2)">The latest 50 checkpoints are retained.</span>
            <div style="display:flex;gap:8px">
              <button class="ghost-btn" data-close-modal>Done</button>
              <button class="primary-btn" data-version-checkpoint="${escapeHtml(targetId)}">${icon("check")} Save checkpoint now</button>
            </div>
          </div>
        </div>`, "versions");
    } catch (error) {
      showToast(error.message || "Could not load version history.", "error");
    }
  }

  async function restoreVersion(workflowId, version) {
    const confirmed = await confirmAction({
      title: `Restore version ${version}?`,
      message: "The workflow will return to this checkpoint. A new checkpoint is saved first, so you can always come back to the current graph.",
      confirmLabel: `Restore v${version}`,
      danger: false,
    });
    if (!confirmed) return;
    try {
      if (state.workflow && state.workflow.id === workflowId) {
        if (state.savePromise) await state.savePromise;
        const saved = await saveWorkflow({ checkpoint: true, quiet: true });
        if (!saved) throw new Error("Could not checkpoint the current graph before restoring.");
      } else {
        await api(`/api/workflows/${encodeURIComponent(workflowId)}/checkpoint`, { method: "POST", body: {} });
      }
      await api(`/api/workflows/${encodeURIComponent(workflowId)}/versions/${version}/restore`, { method: "POST", body: {} });
      closeModal(true);
      await refreshWorkflowList();
      if (state.workflow && state.workflow.id === workflowId) await openWorkflow(workflowId);
      else await openWorkflow(workflowId);
      showToast(`Restored version ${version}.`);
    } catch (error) {
      showToast(error.message || "Could not restore that version.", "error");
    }
  }

  async function openAuditModal(id = null) {
    const targetId = id || state.activeWorkflowId;
    if (!targetId) { showToast("Open a workflow first.", "warn"); return; }
    try {
      const data = await api(`/api/workflows/${encodeURIComponent(targetId)}/audit`);
      const audit = data.audit || {};
      const workflow = data.workflow || {};
      const metrics = audit.metrics || {};
      const checks = (audit.checks || []).map((check) => `
        <div class="audit-check ${escapeHtml(check.status)}">
          <span class="audit-icon">${check.status === "pass" ? "✓" : check.status === "warn" ? "!" : check.status === "fail" ? "✕" : "i"}</span>
          <span><b>${escapeHtml(check.label)}</b><p>${escapeHtml(check.detail)}</p></span>
        </div>`).join("");
      const metric = (label, value) => `<div class="audit-metric"><b>${value}</b><span>${escapeHtml(label)}</span></div>`;
      openModal(`
        ${modalHeader("Graph intelligence", "shield", "Workflow review", "A static audit of structure, reachability, branch coverage and operational safeguards.")}
        <div class="modal-body">
          <div class="audit-hero">
            <div class="audit-score" style="--score:${Number(audit.score) || 0}"><div class="audit-score-inner"><b>${audit.score ?? 0}</b><small>/ 100</small></div></div>
            <div class="audit-summary">
              <span class="audit-grade">${icon("shield")} Grade ${escapeHtml(audit.grade || "—")}</span>
              <h3>${escapeHtml(workflow.name || "Workflow")}</h3>
              <p>${escapeHtml(audit.summary || "No review available.")}</p>
            </div>
          </div>
          <div class="audit-metrics">
            ${metric("Nodes", metrics.nodes ?? 0)}
            ${metric("Links", metrics.edges ?? 0)}
            ${metric("Reachable", metrics.reachable ?? 0)}
            ${metric("Dead ends", metrics.dead_ends ?? 0)}
          </div>
          <div class="audit-list" style="margin-top:12px">${checks || '<div class="history-empty">No checks ran.</div>'}</div>
          <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-top:16px">
            <button class="ghost-btn" data-audit-action="versions" data-audit-workflow="${escapeHtml(targetId)}">${icon("history")} Version history</button>
            <div style="display:flex;gap:8px">
              <button class="ghost-btn" data-close-modal>Close</button>
              <button class="primary-btn" data-audit-action="layout" data-audit-workflow="${escapeHtml(targetId)}">${icon("layers")} Auto-layout</button>
            </div>
          </div>
        </div>`, "audit");
    } catch (error) {
      showToast(error.message || "Could not review this workflow.", "error");
    }
  }

  function openShortcutsModal() {
    const rows = [
      ["Command palette", "Ctrl K"],
      ["Quick-add node", "Double-click canvas"],
      ["Search node library", "/"],
      ["Save workflow", "Ctrl S"],
      ["Run workflow", "Ctrl ↵"],
      ["Undo / redo", "Ctrl Z / Ctrl ⇧ Z"],
      ["Delete selection", "Delete"],
      ["Auto-layout", "Ctrl ⇧ L"],
      ["Review workflow", "Ctrl ⇧ A"],
      ["Fit view", "F"],
      ["Close overlays", "Esc"],
      ["Shortcuts", "?"],
    ].map(([label, key]) => `
      <div class="version-row" style="padding:7px 9px">
        <span class="version-copy"><b>${escapeHtml(label)}</b></span>
        <kbd style="font-family:var(--mono);font-size:9px;color:var(--muted);border:1px solid var(--line);border-radius:4px;padding:3px 6px">${escapeHtml(key)}</kbd>
      </div>`).join("");
    openModal(`
      ${modalHeader("Studio controls", "command", "Keyboard shortcuts", "Build faster without leaving the canvas.")}
      <div class="modal-body"><div class="version-list">${rows}</div></div>`, "shortcuts");
  }

  /* ------------------------------------------------------ action menus */

  function closeActionMenu() {
    if (!actionMenuElement) return;
    actionMenuElement.remove();
    actionMenuElement = null;
  }

  function menuButton(action, label, iconName, opts = {}) {
    const danger = opts.danger ? " danger" : "";
    const disabled = opts.disabled ? " disabled" : "";
    const hint = opts.hint ? `<small>${escapeHtml(opts.hint)}</small>` : "";
    return `<button class="${danger.trim()}" data-menu-action="${action}"${disabled}>${icon(iconName)}<span>${escapeHtml(label)}</span>${hint}</button>`;
  }

  function openWorkflowMenu(anchor, workflowId = null) {
    closeActionMenu();
    const targetId = workflowId || state.activeWorkflowId;
    const target = workflows.find((item) => item.id === targetId) || null;
    const isActive = Boolean(targetId && state.workflow && targetId === state.workflow.id);
    const menu = document.createElement("div");
    menu.className = "action-menu";
    menu.dataset.workflowId = targetId || "";
    const rows = [];
    if (target && !isActive) rows.push(menuButton("open", "Open workflow", "layers"));
    if (target) {
      rows.push(menuButton("save-checkpoint", "Save checkpoint", "check", { hint: "Ctrl S" }));
      rows.push(menuButton("export", "Export JSON", "output"));
      rows.push(menuButton("versions", "Version history", "history"));
      rows.push(menuButton("audit", "Review workflow", "shield"));
      rows.push(menuButton("duplicate", "Duplicate", "copy"));
      rows.push("<hr>");
      rows.push(menuButton("delete", "Delete workflow", "trash", { danger: true }));
      rows.push("<hr>");
    }
    rows.push(menuButton("new", "New blank workflow", "plus"));
    rows.push(menuButton("templates", "Template gallery", "layers"));
    rows.push(menuButton("import", "Import JSON", "file"));
    if (!target) rows.push(menuButton("architect", "AI Architect", "sparkles"));
    menu.innerHTML = rows.join("");
    document.body.appendChild(menu);
    actionMenuElement = menu;
    const rect = anchor.getBoundingClientRect();
    const width = menu.offsetWidth || 224;
    const height = menu.offsetHeight || 300;
    let left = rect.right - width;
    let top = rect.bottom + 6;
    if (left < 8) left = 8;
    if (left + width > window.innerWidth - 8) left = window.innerWidth - width - 8;
    if (top + height > window.innerHeight - 8) top = Math.max(8, rect.top - height - 6);
    menu.style.left = `${left}px`;
    menu.style.top = `${top}px`;
    menu.addEventListener("click", (event) => {
      const button = event.target.closest("[data-menu-action]");
      if (!button || button.disabled) return;
      handleActionMenuAction(button.dataset.menuAction, menu.dataset.workflowId || null);
    });
  }

  async function handleActionMenuAction(action, workflowId) {
    const id = workflowId || state.activeWorkflowId;
    closeActionMenu();
    if (action === "open" && id) { openWorkflow(id); return; }
    if (action === "save-checkpoint") { await saveCheckpoint(id); return; }
    if (action === "export") { await exportWorkflow(id); return; }
    if (action === "versions") { await openVersionsModal(id); return; }
    if (action === "audit") { await openAuditModal(id); return; }
    if (action === "duplicate") { await duplicateWorkflow(id); return; }
    if (action === "delete") { await deleteWorkflow(id); return; }
    if (action === "new") { createBlankWorkflow(); return; }
    if (action === "templates") { openTemplatesModal(); return; }
    if (action === "import") { triggerImport(); return; }
    if (action === "architect") { openArchitectModal(); return; }
    if (action === "shortcuts") { openShortcutsModal(); return; }
  }

  function triggerImport() {
    if (state.running) { showToast("Finish or cancel the active run first.", "warn"); return; }
    if (els["import-file"]) {
      els["import-file"].value = "";
      els["import-file"].click();
    }
  }

  async function importWorkflowFile(event) {
    const input = event.target;
    const file = input.files && input.files[0];
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      const candidate = parsed && parsed.workflow ? parsed.workflow : parsed;
      if (!candidate || !Array.isArray(candidate.nodes) || !Array.isArray(candidate.edges)) {
        throw new Error("This file does not contain a workflow with nodes and edges.");
      }
      const created = await api("/api/workflows/import", {
        method: "POST",
        body: { workflow: candidate, name: file.name.replace(/[.]json$/i, "") },
      });
      await refreshWorkflowList();
      await openWorkflow(created.workflow.id);
      showToast(`“${created.workflow.name}” imported.`);
    } catch (error) {
      showToast(error.message || "Could not import that workflow file.", "error", 7000);
    } finally {
      input.value = "";
    }
  }

  function slugify(value) {
    return String(value || "workflow").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60) || "workflow";
  }

  async function workflowFor(id) {
    if (!id) return null;
    if (state.workflow && state.workflow.id === id) return state.workflow;
    const data = await api(`/api/workflows/${encodeURIComponent(id)}`);
    return data.workflow;
  }

  async function exportWorkflow(id = null) {
    const targetId = id || state.activeWorkflowId;
    if (!targetId) { showToast("Open a workflow before exporting.", "warn"); return; }
    try {
      const workflow = await workflowFor(targetId);
      if (!workflow) throw new Error("Workflow not found.");
      const copy = JSON.parse(JSON.stringify(workflow));
      delete copy.id;
      delete copy.created_at;
      delete copy.updated_at;
      const payload = {
        format: "perseverance.workflow",
        schemaVersion: 1,
        exportedAt: new Date().toISOString(),
        workflow: copy,
      };
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `${slugify(workflow.name)}.perseverance.json`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1200);
      showToast(`“${workflow.name}” exported.`);
    } catch (error) {
      showToast(error.message || "Could not export the workflow.", "error");
    }
  }

  async function saveCheckpoint(id = null) {
    const targetId = id || state.activeWorkflowId;
    if (!targetId) return;
    try {
      if (state.workflow && state.workflow.id === targetId) {
        if (state.savePromise) await state.savePromise;
        const ok = await saveWorkflow({ checkpoint: true, quiet: true });
        if (ok) showToast("Checkpoint saved to version history.");
        return;
      }
      await api(`/api/workflows/${encodeURIComponent(targetId)}/checkpoint`, { method: "POST", body: {} });
      await refreshWorkflowList();
      showToast("Checkpoint saved to version history.");
    } catch (error) {
      showToast(error.message || "Could not save a checkpoint.", "error");
    }
  }

  async function duplicateWorkflow(id = null) {
    const targetId = id || state.activeWorkflowId;
    if (!targetId) return;
    if (state.running) { showToast("Finish or cancel the active run first.", "warn"); return; }
    try {
      if (state.workflow && state.workflow.id === targetId && state.dirty) await saveWorkflow({ quiet: true });
      const data = await api(`/api/workflows/${encodeURIComponent(targetId)}/duplicate`, { method: "POST", body: {} });
      await refreshWorkflowList();
      await openWorkflow(data.workflow.id);
      showToast(`“${data.workflow.name}” created.`);
    } catch (error) {
      showToast(error.message || "Could not duplicate the workflow.", "error");
    }
  }

  async function deleteWorkflow(id = null) {
    const targetId = id || state.activeWorkflowId;
    if (!targetId) return;
    const summary = workflows.find((item) => item.id === targetId);
    const name = summary ? summary.name : "this workflow";
    if (state.running && state.workflow && state.workflow.id === targetId) {
      showToast("Finish or cancel the active run first.", "warn");
      return;
    }
    const confirmed = await confirmAction({
      title: "Delete workflow",
      message: `“${name}” and its checkpoint history will be permanently removed. Run history and memories are kept.`,
      confirmLabel: "Delete workflow",
      danger: true,
    });
    if (!confirmed) return;
    try {
      await api(`/api/workflows/${encodeURIComponent(targetId)}`, { method: "DELETE" });
      const wasActive = state.workflow && state.workflow.id === targetId;
      workflows = workflows.filter((item) => item.id !== targetId);
      if (wasActive) {
        state.workflow = null;
        state.activeWorkflowId = null;
        state.selectedNodeId = null;
        state.selectedEdgeId = null;
        state.dirty = false;
        state.run = null;
        state.runId = null;
        state.nodeStates = {};
        state.events = [];
        undoStack = [];
        redoStack = [];
        window.localStorage.removeItem("perseverance:lastWorkflow");
        if (els["workflow-name"]) els["workflow-name"].value = "";
        if (els.nodes) els.nodes.innerHTML = "";
        if (els.edges) els.edges.innerHTML = "";
        renderWorkflowList();
        if (els["canvas-empty"]) els["canvas-empty"].hidden = false;
        if (els["canvas-meta"]) els["canvas-meta"].textContent = `${countLabel(0, "node")} · ${countLabel(0, "link")}`;
        renderInspector();
      }
      renderWorkflowList();
      showToast(`“${name}” deleted.`);
      if (wasActive) {
        if (workflows.length) await openWorkflow(workflows[0].id);
        else await createBlankWorkflow();
      }
    } catch (error) {
      showToast(error.message || "Could not delete the workflow.", "error");
    }
  }

  /* --------------------------------------------------- command palette */
  function commandActions() {
    const actions = [];
    const add = (label, detail, iconName, color, meta, run) => actions.push({
      group: "Actions", label, detail, icon: iconName, color, meta, run, isAction: true,
    });
    if (state.workflow) {
      add("Run workflow", "Execute the graph with gates, approvals and recovery", "play", "#5eead4", "Ctrl ↵", runWorkflow);
      add("Save checkpoint", "Snapshot the current graph into version history", "check", "#4ade80", "Ctrl S", async () => {
        const ok = await saveWorkflow({ checkpoint: true });
        if (ok) showToast("Checkpoint saved to version history.");
      });
      add("Review workflow", "Audit structure, reachability, branches and safeguards", "shield", "#7dd3fc", "Review", () => openAuditModal());
      add("Version history", "Browse, compare and restore earlier checkpoints", "history", "#c4b5fd", "", () => openVersionsModal());
      add("Auto-layout graph", "Arrange the DAG into clean left-to-right stages", "layers", "#f5c451", "Ctrl ⇧ L", () => autoLayoutWorkflow());
      add("Export workflow JSON", "Download a portable copy of this graph", "output", "#94a3b8", "", () => exportWorkflow());
      add("Duplicate workflow", "Clone this graph as a new workflow", "copy", "#94a3b8", "", () => duplicateWorkflow());
    }
    add("Import workflow JSON", "Bring a shared workflow into this studio", "file", "#5eead4", "", () => triggerImport());
    add("New blank workflow", "Start from an empty canvas", "plus", "#5eead4", "", createBlankWorkflow);
    add("Template gallery", "Start from a proven business system", "layers", "#f5c451", "", openTemplatesModal);
    add("AI Architect", "Describe an objective and draft a complete graph", "sparkles", "#5eead4", "", openArchitectModal);
    if (state.workflow) {
      add("Fit view", "Frame the whole workflow", "fit", "#94a3b8", "F", () => fitView(true));
      add("Toggle console", "Show or hide run logs and output", "command", "#94a3b8", "", () => setConsoleOpen(!state.consoleOpen));
      add("Memory library", "Review what the system has learned", "memory", "#c4b5fd", "", () => switchSidePanel("memory"));
    }
    add("Keyboard shortcuts", "See every studio control at a glance", "command", "#94a3b8", "?", openShortcutsModal);
    return actions;
  }

  function paletteMatches(query) {
    const nodes = (catalog.nodeTypes || []).map((meta) => ({
      group: "Add node",
      label: meta.label,
      detail: meta.description,
      meta: meta.category,
      icon: meta.icon,
      color: meta.color,
      run: () => addNodeAtCenter(meta.type),
    }));
    const workflowItems = workflows
      .filter((item) => state.workflow && item.id !== state.workflow.id)
      .map((item) => ({
        group: "Switch workflow",
        label: item.name,
        detail: item.description || "Open this workflow",
        meta: countLabel(item.node_count, "node"),
        icon: "layers",
        color: item.template === "expense" ? "#5eead4" : item.template === "invoice" ? "#f5c451" : item.template === "customer" ? "#c4b5fd" : "#94a3b8",
        run: () => openWorkflow(item.id),
      }));
    const all = [...commandActions(), ...nodes, ...workflowItems];
    const q = String(query || "").trim().toLowerCase();
    if (!q) return all;
    return all.filter((item) => `${item.label} ${item.detail} ${item.group} ${item.meta || ""}`.toLowerCase().includes(q));
  }

  function openCommandPalette() {
    if (!els["palette-layer"]) return;
    if (els["modal-layer"] && !els["modal-layer"].hidden) closeModal();
    closeQuickAdd();
    closeActionMenu();
    els["palette-layer"].hidden = false;
    if (els["palette-input"]) els["palette-input"].value = "";
    state.paletteIndex = 0;
    state.paletteQuery = "";
    renderPalette();
    window.requestAnimationFrame(() => {
      if (els["palette-input"]) els["palette-input"].focus();
    });
  }

  function closeCommandPalette() {
    if (els["palette-layer"]) els["palette-layer"].hidden = true;
    state.paletteQuery = "";
    state.paletteIndex = 0;
  }

  function renderPalette() {
    if (!els["palette-results"]) return;
    const query = els["palette-input"] ? els["palette-input"].value : "";
    state.paletteQuery = query;
    paletteResults = paletteMatches(query);
    if (!paletteResults.length) {
      els["palette-results"].innerHTML = `<div class="palette-empty"><b>No matches</b>Try a node name, workflow, or action.</div>`;
      return;
    }
    state.paletteIndex = Math.max(0, Math.min(paletteResults.length - 1, state.paletteIndex));
    const groups = new Map();
    paletteResults.forEach((item, index) => {
      if (!groups.has(item.group)) groups.set(item.group, []);
      groups.get(item.group).push({ item, index });
    });
    let html = "";
    groups.forEach((entries, group) => {
      html += `<div class="palette-section">${escapeHtml(group)}</div>`;
      html += entries.map(({ item, index }) => `
        <button class="palette-item ${index === state.paletteIndex ? "active" : ""}" data-palette-index="${index}" role="option" aria-selected="${index === state.paletteIndex ? "true" : "false"}">
          <span class="palette-item-icon" style="--node-color:${escapeHtml(item.color || "#5eead4")}">${icon(item.icon || "command")}</span>
          <span class="palette-item-copy"><b>${escapeHtml(item.label)}</b><small>${escapeHtml(item.detail || "")}</small></span>
          <span class="palette-item-meta">${escapeHtml(item.meta || "")}</span>
        </button>`).join("");
    });
    els["palette-results"].innerHTML = html;
    const active = els["palette-results"].querySelector(".palette-item.active");
    if (active) active.scrollIntoView({ block: "nearest" });
  }

  function movePalette(delta) {
    if (!paletteResults.length) return;
    state.paletteIndex = (state.paletteIndex + delta + paletteResults.length) % paletteResults.length;
    renderPalette();
  }

  function runPaletteIndex(index = state.paletteIndex) {
    const item = paletteResults[index];
    if (!item || typeof item.run !== "function") return;
    closeCommandPalette();
    window.setTimeout(() => item.run(), 0);
  }

  function handlePaletteKeydown(event) {
    if (event.key === "Escape") { event.preventDefault(); closeCommandPalette(); return; }
    if (event.key === "ArrowDown") { event.preventDefault(); movePalette(1); return; }
    if (event.key === "ArrowUp") { event.preventDefault(); movePalette(-1); return; }
    if (event.key === "Home") { event.preventDefault(); state.paletteIndex = 0; renderPalette(); return; }
    if (event.key === "End") { event.preventDefault(); state.paletteIndex = Math.max(0, paletteResults.length - 1); renderPalette(); return; }
    if (event.key === "Enter") { event.preventDefault(); runPaletteIndex(); return; }
  }

  /* ---------------------------------------------------------- quick add */
  function quickAddMatches(query) {
    const q = String(query || "").trim().toLowerCase();
    const rows = (catalog.nodeTypes || []).filter((meta) => {
      if (!q) return true;
      return `${meta.label} ${meta.type} ${meta.category} ${meta.description}`.toLowerCase().includes(q);
    });
    rows.sort((a, b) => {
      const aLabel = a.label.toLowerCase();
      const bLabel = b.label.toLowerCase();
      const aStarts = q && aLabel.startsWith(q) ? 0 : 1;
      const bStarts = q && bLabel.startsWith(q) ? 0 : 1;
      return aStarts - bStarts || aLabel.localeCompare(bLabel);
    });
    return rows.slice(0, 28);
  }

  function openQuickAdd(clientX, clientY) {
    if (!state.workflow) return;
    if (state.running) { showToast("Wait for the current run to finish.", "warn"); return; }
    closeActionMenu();
    state.quickAddPoint = screenToWorld(clientX, clientY);
    state.quickAddIndex = 0;
    if (els["quick-add-input"]) els["quick-add-input"].value = "";
    quickAddResults = quickAddMatches("");
    renderQuickAdd();
    if (!els["quick-add"]) return;
    els["quick-add"].hidden = false;
    positionQuickAdd(clientX, clientY);
    window.requestAnimationFrame(() => {
      if (els["quick-add-input"]) {
        els["quick-add-input"].focus();
        els["quick-add-input"].select();
      }
    });
  }

  function positionQuickAdd(clientX, clientY) {
    if (!els["quick-add"]) return;
    const panel = els["quick-add"];
    const width = panel.offsetWidth || 296;
    const height = panel.offsetHeight || 330;
    const gap = 13;
    let left = clientX + gap;
    let top = clientY + gap;
    if (left + width > window.innerWidth - 10) left = clientX - width - gap;
    if (top + height > window.innerHeight - 10) top = clientY - height - gap;
    panel.style.left = `${Math.max(10, Math.min(window.innerWidth - width - 10, left))}px`;
    panel.style.top = `${Math.max(10, Math.min(window.innerHeight - height - 10, top))}px`;
  }

  function renderQuickAdd() {
    if (!els["quick-add-list"]) return;
    const query = els["quick-add-input"] ? els["quick-add-input"].value : "";
    quickAddResults = quickAddMatches(query);
    if (!quickAddResults.length) {
      els["quick-add-list"].innerHTML = `<div class="palette-empty"><b>No nodes found</b>Try a different search.</div>`;
      return;
    }
    state.quickAddIndex = Math.max(0, Math.min(quickAddResults.length - 1, state.quickAddIndex));
    els["quick-add-list"].innerHTML = quickAddResults.map((meta, index) => `
      <button class="quick-add-item ${index === state.quickAddIndex ? "active" : ""}" data-quick-add-index="${index}" style="--node-color:${escapeHtml(meta.color)}">
        <span class="mini-icon">${icon(meta.icon)}</span>
        <span><b>${escapeHtml(meta.label)}</b><small>${escapeHtml(meta.description)}</small></span>
      </button>`).join("");
    const active = els["quick-add-list"].querySelector(".quick-add-item.active");
    if (active) active.scrollIntoView({ block: "nearest" });
  }

  function moveQuickAdd(delta) {
    if (!quickAddResults.length) return;
    state.quickAddIndex = (state.quickAddIndex + delta + quickAddResults.length) % quickAddResults.length;
    renderQuickAdd();
  }

  function commitQuickAdd(index = state.quickAddIndex) {
    const meta = quickAddResults[index];
    if (!meta) return;
    const point = state.quickAddPoint || null;
    closeQuickAdd();
    addNode(meta.type, point ? { x: point.x - NODE_W / 2, y: point.y - NODE_H / 2 } : undefined);
  }

  function closeQuickAdd() {
    if (els["quick-add"]) els["quick-add"].hidden = true;
    state.quickAddPoint = null;
    state.quickAddIndex = 0;
  }

  function handleQuickAddKeydown(event) {
    if (event.key === "Escape") { event.preventDefault(); closeQuickAdd(); return; }
    if (event.key === "ArrowDown") { event.preventDefault(); moveQuickAdd(1); return; }
    if (event.key === "ArrowUp") { event.preventDefault(); moveQuickAdd(-1); return; }
    if (event.key === "Enter") { event.preventDefault(); commitQuickAdd(); return; }
  }

  function addNodeAtCenter(type) {
    if (!type || !els.canvas) return;
    const rect = els.canvas.getBoundingClientRect();
    const world = screenToWorld(rect.left + rect.width / 2, rect.top + rect.height / 2);
    addNode(type, { x: world.x - NODE_W / 2, y: world.y - NODE_H / 2 });
  }

  /* -------------------------------------------------------- auto layout */
  function autoLayoutWorkflow(notify = true) {
    if (!state.workflow || state.running) {
      if (state.running) showToast("Wait for the current run to finish.", "warn");
      return;
    }
    const nodes = state.workflow.nodes || [];
    if (!nodes.length) { showToast("Add a node before laying out the graph.", "warn"); return; }
    pushUndoSnapshot();
    const depth = new Map(nodes.map((node) => [node.id, 0]));
    for (let pass = 0; pass < nodes.length; pass += 1) {
      let changed = false;
      (state.workflow.edges || []).forEach((edge) => {
        if (!depth.has(edge.source) || !depth.has(edge.target)) return;
        const next = depth.get(edge.source) + 1;
        if (next > depth.get(edge.target) && next < nodes.length + 1) {
          depth.set(edge.target, next);
          changed = true;
        }
      });
      if (!changed) break;
    }
    const groups = new Map();
    nodes.forEach((node) => {
      const level = depth.get(node.id) || 0;
      if (!groups.has(level)) groups.set(level, []);
      groups.get(level).push(node);
    });
    const levels = [...groups.keys()].sort((a, b) => a - b);
    const maxRows = Math.max(...[...groups.values()].map((list) => list.length));
    const gapX = 318;
    const gapY = 146;
    levels.forEach((level, column) => {
      const list = groups.get(level).sort((a, b) => (a.y - b.y) || String(a.title).localeCompare(String(b.title)));
      const offset = (maxRows - list.length) * gapY / 2;
      list.forEach((node, row) => {
        node.x = Math.round((76 + column * gapX) / 8) * 8;
        node.y = Math.round((88 + offset + row * gapY) / 8) * 8;
      });
    });
    renderAll();
    markDirty();
    window.requestAnimationFrame(() => {
      fitView(false);
      let panned = false;
      if (state.zoom < 0.38 && window.innerWidth > 700) {
        const minX = Math.min(...nodes.map((node) => node.x));
        const minY = Math.min(...nodes.map((node) => node.y));
        const maxY = Math.max(...nodes.map((node) => node.y + NODE_H));
        state.zoom = 0.38;
        state.pan.x = 46 - minX * state.zoom;
        state.pan.y = (els.canvas.clientHeight - (maxY - minY) * state.zoom) / 2 - minY * state.zoom;
        applyTransform();
        panned = true;
      }
      if (notify) showToast(panned
        ? `Graph laid out across ${levels.length} stages — pan right to explore.`
        : `Graph laid out across ${levels.length} stages.`);
    });
  }

  function handleCanvasDoubleClick(event) {
    if (event.target.closest(".node") || event.target.closest(".edge-hit") || event.target.closest(".minimap")) return;
    event.preventDefault();
    openQuickAdd(event.clientX, event.clientY);
  }

  /* ------------------------------------------------------------- inspector */
  function stateBadge(status) {
    const cls = status === "success" ? "success" : status === "failed" ? "failed" : status === "warning" || status === "recovering" ? "warning" : status === "running" ? "running" : "";
    return `<span class="template-tag" style="--template-accent:${status === "failed" ? "#fb7185" : status === "success" ? "#4ade80" : status === "running" ? "#5eead4" : "#f5c451"}">${escapeHtml(STATUS_LABELS[status] || status || "READY")}</span>`;
  }

  function renderInspector() {
    if (!els["inspector-body"] || !state.workflow) return;
    const node = state.workflow.nodes.find((item) => item.id === state.selectedNodeId);
    if (node) {
      els["inspector-title"].textContent = node.title || nodeMeta(node.type).label;
      els["inspector-body"].innerHTML = nodeInspectorHtml(node);
      return;
    }
    const edge = state.workflow.edges.find((item) => item.id === state.selectedEdgeId);
    if (edge) {
      els["inspector-title"].textContent = "Connection";
      els["inspector-body"].innerHTML = edgeInspectorHtml(edge);
      return;
    }
    els["inspector-title"].textContent = "Workflow overview";
    els["inspector-body"].innerHTML = overviewHtml();
  }

  function nodeInspectorHtml(node) {
    const meta = nodeMeta(node.type);
    const run = nodeRunState(node.id);
    const fields = (meta.fields || []).map((field) => fieldControl(field, node)).join("");
    const incoming = state.workflow.edges.filter((edge) => edge.target === node.id);
    const outgoing = state.workflow.edges.filter((edge) => edge.source === node.id);
    let outputText = "";
    try {
      if (run.output_preview != null) outputText = typeof run.output_preview === "string" ? run.output_preview : JSON.stringify(run.output_preview, null, 2);
    } catch (error) { outputText = ""; }
    const connectionRows = [...incoming.map((edge) => ({ edge, direction: "in" })), ...outgoing.map((edge) => ({ edge, direction: "out" }))].map(({ edge, direction }) => {
      const otherId = direction === "in" ? edge.source : edge.target;
      const other = state.workflow.nodes.find((item) => item.id === otherId);
      if (!other) return "";
      return `<button class="connection-row" data-goto-node="${escapeHtml(other.id)}" style="border:0;background:transparent;width:100%;text-align:left;cursor:pointer">
        <span>${direction === "in" ? "←" : "→"}</span><span>${escapeHtml(other.title)}</span>
        <span class="handle" style="margin-left:auto">${escapeHtml(direction === "out" ? edge.sourceHandle : edge.targetHandle)}</span>
      </button>`;
    }).join("");
    return `
      <div class="node-identity" data-inspector-node="${escapeHtml(node.id)}">
        <span class="node-icon" style="--node-color:${escapeHtml(meta.color)}">${icon(meta.icon)}</span>
        <span class="node-identity-copy"><b>${escapeHtml(meta.label)}</b><span>${escapeHtml(meta.category)} · ${escapeHtml(node.id)}</span></span>
        ${stateBadge(run.status)}
      </div>
      ${run.summary ? `<div class="architect-result" style="border-color:var(--line);background:var(--panel);margin-bottom:13px"><b style="font-size:10px">Latest output</b><p>${escapeHtml(truncate(run.summary, 220))}</p></div>` : ""}
      <div class="inspector-section">
        <div class="section-label">Identity</div>
        <div class="field"><label for="node-title-input">Display name</label><input id="node-title-input" type="text" value="${escapeHtml(node.title)}" data-node-title="${escapeHtml(node.id)}" maxlength="120"></div>
      </div>
      <div class="inspector-section">
        <div class="section-label">Configuration</div>
        ${fields || `<div class="field-help">This node has no editable options.</div>`}
      </div>
      ${connectionRows ? `<div class="inspector-section"><div class="section-label">Connections</div><div class="node-connections">${connectionRows}</div></div>` : ""}
      ${outputText ? `<details class="node-output"><summary>Inspect structured output</summary><pre>${escapeHtml(outputText)}</pre><button class="ghost-btn" data-copy-node-output="${escapeHtml(node.id)}">${icon("copy")} Copy output</button></details>` : ""}
      <details class="advanced-config">
        <summary>Raw configuration</summary>
        <div class="field" style="margin-top:8px"><textarea class="json-editor" id="raw-config" spellcheck="false">${escapeHtml(JSON.stringify(node.config || {}, null, 2))}</textarea></div>
        <button class="ghost-btn" data-apply-raw="${escapeHtml(node.id)}">${icon("check")} Apply JSON</button>
      </details>
      <div class="inspector-actions">
        <button class="ghost-btn" data-action="duplicate-node" data-node-id="${escapeHtml(node.id)}">${icon("copy")} Duplicate</button>
        <button class="danger-btn" data-action="delete-node" data-node-id="${escapeHtml(node.id)}">${icon("trash")} Delete</button>
      </div>`;
  }

  function fieldControl(field, node) {
    const key = field.key;
    const value = node.config && Object.prototype.hasOwnProperty.call(node.config, key) ? node.config[key] : nodeMeta(node.type).defaultConfig[key];
    const help = field.help ? `<span class="field-help">${escapeHtml(field.help)}</span>` : "";
    const attrs = `data-field-key="${escapeHtml(key)}" data-node-id="${escapeHtml(node.id)}"`;
    const label = `<label>${escapeHtml(field.label)}</label>`;
    if (field.type === "toggle") {
      return `<div class="field"><div class="toggle-row"><span class="toggle-copy"><b>${escapeHtml(field.label)}</b><span>${escapeHtml(field.help || "Enable or disable this behavior.")}</span></span><span class="switch"><input type="checkbox" ${attrs} ${value ? "checked" : ""}><span></span></span></div></div>`;
    }
    if (field.type === "select") {
      const options = (field.options || []).map((option) => {
        const optionValue = typeof option === "object" ? option.value : option;
        const optionLabel = typeof option === "object" ? option.label : String(option).replace(/_/g, " ");
        return `<option value="${escapeHtml(optionValue)}" ${String(value) === String(optionValue) ? "selected" : ""}>${escapeHtml(optionLabel)}</option>`;
      }).join("");
      return `<div class="field">${label}<select ${attrs}>${options}</select>${help}</div>`;
    }
    if (field.type === "textarea" || field.type === "json") {
      const text = field.type === "json" ? JSON.stringify(value == null ? {} : value, null, 2) : (value == null ? "" : String(value));
      return `<div class="field">${label}<textarea ${field.type === "json" ? 'class="json-editor" spellcheck="false" data-json-field="true"' : ""} ${attrs} placeholder="${escapeHtml(field.placeholder || "")}">${escapeHtml(text)}</textarea>${help}</div>`;
    }
    if (field.type === "number") {
      const min = field.min != null ? `min="${field.min}"` : "";
      const max = field.max != null ? `max="${field.max}"` : "";
      const step = field.step != null ? `step="${field.step}"` : 'step="any"';
      return `<div class="field">${label}<input type="number" ${min} ${max} ${step} ${attrs} value="${escapeHtml(value == null ? "" : value)}">${help}</div>`;
    }
    return `<div class="field">${label}<input type="text" ${attrs} value="${escapeHtml(value == null ? "" : value)}" placeholder="${escapeHtml(field.placeholder || "")}">${help}</div>`;
  }

  function edgeInspectorHtml(edge) {
    const source = state.workflow.nodes.find((node) => node.id === edge.source);
    const target = state.workflow.nodes.find((node) => node.id === edge.target);
    const sourceMeta = source ? nodeMeta(source.type) : null;
    const targetMeta = target ? nodeMeta(target.type) : null;
    const port = sourceMeta && sourceMeta.ports && sourceMeta.ports.out ? sourceMeta.ports.out.find((item) => item.id === edge.sourceHandle) : null;
    return `
      <div class="node-identity"><span class="node-icon" style="--node-color:#5eead4">${icon("branch")}</span><span class="node-identity-copy"><b>Data connection</b><span>${escapeHtml(edge.id)}</span></span></div>
      <div class="inspector-section">
        <div class="section-label">Route</div>
        <button class="connection-row" data-goto-node="${escapeHtml(source ? source.id : "")}" style="border:1px solid var(--line);border-radius:7px;padding:9px;margin-bottom:6px;width:100%;background:transparent;text-align:left;cursor:pointer"><span>FROM</span><span>${escapeHtml(source ? source.title : "Missing node")}</span></button>
        <button class="connection-row" data-goto-node="${escapeHtml(target ? target.id : "")}" style="border:1px solid var(--line);border-radius:7px;padding:9px;width:100%;background:transparent;text-align:left;cursor:pointer"><span>TO</span><span>${escapeHtml(target ? target.title : "Missing node")}</span></button>
      </div>
      <div class="inspector-section"><div class="section-label">Branch</div><p class="overview-copy" style="margin-bottom:0">The source emits through the <b style="color:var(--accent)">${escapeHtml(port ? port.label : edge.sourceHandle)}</b> handle. The target merges it with any other incoming inputs.</p></div>
      <div class="inspector-actions"><button class="danger-btn" data-action="delete-edge" data-edge-id="${escapeHtml(edge.id)}">${icon("trash")} Remove connection</button></div>`;
  }

  function overviewHtml() {
    const workflow = state.workflow;
    const nodes = workflow.nodes;
    const edges = workflow.edges;
    const trigger = nodes.find((node) => node.type === "trigger");
    const output = nodes.find((node) => node.type === "output" || node.type === "analytics");
    const isolated = nodes.filter((node) => !edges.some((edge) => edge.source === node.id || edge.target === node.id));
    const incoming = new Set(edges.map((edge) => edge.target));
    const connectedSources = new Set(edges.map((edge) => edge.source));
    const needsWiring = nodes.length > 1 && (!trigger || !output || isolated.length > 0);
    const recent = state.latestRuns.slice(0, 4);
    return `
      <div class="overview-grid">
        <div class="overview-stat"><span>Nodes</span><b>${nodes.length}</b></div>
        <div class="overview-stat"><span>Connections</span><b>${edges.length}</b></div>
        <div class="overview-stat"><span>Trigger</span><b class="${trigger ? "green" : ""}" style="font-size:12px">${trigger ? "Ready" : "Missing"}</b></div>
        <div class="overview-stat"><span>Last run</span><b style="font-size:11px">${escapeHtml(recent[0] ? recent[0].status.replace(/_/g, " ") : "Never")}</b></div>
      </div>
      <div class="inspector-section">
        <div class="section-label">About this workflow</div>
        <div class="field"><label>Description</label><textarea data-workflow-description placeholder="What business outcome does this workflow produce?">${escapeHtml(workflow.description || "")}</textarea><span class="field-help">Context is saved with the workflow and used by the AI architect when refining it.</span></div>
      </div>
      <div class="inspector-section">
        <div class="section-label">Readiness</div>
        <div class="readiness">
          <div class="readiness-row ${trigger ? "" : "warn"}">${icon(trigger ? "check" : "warning")}<span>${trigger ? "Trigger is ready to start the graph." : "Add a Trigger node so the workflow can start."}</span></div>
          <div class="readiness-row ${output ? "" : "warn"}">${icon(output ? "check" : "warning")}<span>${output ? "A reporting or output stage is present." : "Add an Output node to surface the result."}</span></div>
          <div class="readiness-row ${isolated.length ? "warn" : ""}">${icon(isolated.length ? "warning" : "check")}<span>${isolated.length ? `${isolated.length} node${isolated.length === 1 ? "" : "s"} not connected yet.` : "Every node is connected to the flow."}</span></div>
          <div class="readiness-row ${needsWiring ? "warn" : ""}">${icon(needsWiring ? "warning" : "check")}<span>${needsWiring ? "Review the wiring before running." : "The graph passes structural checks."}</span></div>
        </div>
      </div>
      ${nodes.length > 2 ? `<div class="inspector-section"><div class="section-label">Graph coverage</div><div class="readiness"><div class="readiness-row">${icon("check")}<span>${connectedSources.size} sources · ${incoming.size} merge points · ${nodes.filter((node) => ["ai_agent", "ai_model"].includes(node.type)).length} AI stages</span></div></div></div>` : ""}
      <div class="inspector-section">
        <div class="section-label">Recent runs <button class="icon-btn" data-action="open-history" title="All runs" style="width:20px;height:20px">${icon("history")}</button></div>
        <div>${recent.length ? recent.map((run) => `<button class="recent-run ${statusClass(run.status)}" data-recent-run="${escapeHtml(run.id)}"><span class="dot"></span><span>${escapeHtml(run.status.replace(/_/g, " "))}</span><span class="recent-run-time">${escapeHtml(formatRelative(run.started_at))}</span></button>`).join("") : `<div class="history-empty" style="padding:12px 4px">No runs yet. Press Run workflow to try it.</div>`}</div>
      </div>
      <div class="inspector-section"><div class="section-label">Execution</div><p class="overview-copy" style="margin-bottom:0">The engine validates the graph, runs each node with retries, repairs recoverable failures, and pauses here when a Human approval node is reached. Every event is persisted for audit.</p></div>`;
  }

  async function loadLatestRuns() {
    if (!state.workflow) return;
    try {
      const data = await api(`/api/workflows/${encodeURIComponent(state.workflow.id)}/runs?limit=6`);
      state.latestRuns = data.runs || [];
      if (!state.selectedNodeId && !state.selectedEdgeId) renderInspector();
    } catch (error) {
      state.latestRuns = [];
    }
  }

  function handleInspectorInput(event) {
    const target = event.target;
    if (target.matches("[data-workflow-description]")) {
      state.workflow.description = target.value;
      markDirty();
      return;
    }
    if (target.matches("[data-node-title]")) {
      const node = state.workflow.nodes.find((item) => item.id === target.dataset.nodeTitle);
      if (!node) return;
      node.title = target.value || nodeMeta(node.type).label;
      const title = els["inspector-title"];
      if (title) title.textContent = node.title;
      const nodeElement = $(`.node[data-node-id="${CSS.escape(node.id)}"] .node-title b`, els.nodes);
      if (nodeElement) nodeElement.textContent = node.title;
      markDirty();
      return;
    }
    const key = target.dataset.fieldKey;
    if (!key) return;
    const node = state.workflow.nodes.find((item) => item.id === target.dataset.nodeId);
    if (!node) return;
    if (target.type === "checkbox") {
      node.config[key] = target.checked;
    } else if (target.dataset.jsonField === "true") {
      return;
    } else if (target.type === "number") {
      node.config[key] = target.value === "" ? 0 : Number(target.value);
    } else {
      node.config[key] = target.value;
    }
    markDirty();
  }

  function handleInspectorChange(event) {
    const target = event.target;
    if (target.dataset.jsonField === "true") {
      const key = target.dataset.fieldKey;
      const node = state.workflow.nodes.find((item) => item.id === target.dataset.nodeId);
      if (!node || !key) return;
      try {
        node.config[key] = JSON.parse(target.value || "null");
        target.style.borderColor = "";
        markDirty();
      } catch (error) {
        target.style.borderColor = "var(--danger)";
        showToast("That field expects valid JSON.", "error");
      }
    }
  }

  function handleInspectorClick(event) {
    const copyOutput = event.target.closest("[data-copy-node-output]");
    if (copyOutput) {
      const run = nodeRunState(copyOutput.dataset.copyNodeOutput);
      try {
        const text = typeof run.output_preview === "string" ? run.output_preview : JSON.stringify(run.output_preview, null, 2);
        copyText(text || "", "Node output copied.");
      } catch (error) { showToast("No output to copy yet.", "warn"); }
      return;
    }
    const goto = event.target.closest("[data-goto-node]");
    if (goto && goto.dataset.gotoNode) {
      selectNode(goto.dataset.gotoNode);
      return;
    }
    const recent = event.target.closest("[data-recent-run]");
    if (recent) {
      loadRun(recent.dataset.recentRun);
      return;
    }
    const raw = event.target.closest("[data-apply-raw]");
    if (raw) {
      const node = state.workflow.nodes.find((item) => item.id === raw.dataset.applyRaw);
      const editor = $("#raw-config", els["inspector-body"]);
      if (!node || !editor) return;
      try {
        const parsed = JSON.parse(editor.value);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("Configuration must be a JSON object.");
        pushUndoSnapshot();
        node.config = parsed;
        renderInspector();
        markDirty();
        showToast("Configuration applied.");
      } catch (error) {
        showToast(error.message || "Invalid JSON configuration.", "error");
      }
      return;
    }
    const action = event.target.closest("[data-action]");
    if (!action) return;
    const name = action.dataset.action;
    if (name === "delete-node") deleteSelected();
    else if (name === "duplicate-node") duplicateNode(action.dataset.nodeId);
    else if (name === "delete-edge") {
      state.selectedEdgeId = action.dataset.edgeId;
      state.selectedNodeId = null;
      deleteSelected();
    } else if (name === "open-history") openHistoryModal();
  }

  /* --------------------------------------------------------------- console */
  function setConsoleOpen(open) {
    state.consoleOpen = Boolean(open);
    if (!els.console) return;
    els.console.classList.toggle("is-collapsed", !open);
    if (els["console-toggle"]) els["console-toggle"].setAttribute("aria-expanded", open ? "true" : "false");
  }

  function setConsoleTab(tab) {
    state.consoleTab = tab;
    $$("[data-console-tab]").forEach((button) => button.classList.toggle("active", button.dataset.consoleTab === tab));
    if (els["console-log"]) els["console-log"].hidden = tab !== "log";
    if (els["console-output"]) els["console-output"].hidden = tab !== "output";
  }

  function setRunStatus(status, text) {
    const cls = statusClass(status);
    if (els["run-status"]) {
      els["run-status"].className = `run-status ${cls}`;
      els["run-status-text"].textContent = text || ({
        idle: "Ready",
        queued: "Queued",
        running: "Running",
        waiting_approval: "Waiting for approval",
        completed: "Completed",
        completed_with_errors: "Completed · review",
        failed: "Failed",
        cancelled: "Cancelled",
      }[status] || status);
    }
    if (els["canvas-mode"]) {
      const chipText = status === "idle" ? "Design mode" : status === "running" || status === "queued" ? "Autonomous run" : status === "waiting_approval" ? "Human checkpoint" : status === "completed" ? "Run complete" : status === "completed_with_errors" ? "Review needed" : status === "failed" ? "Run failed" : "Run stopped";
      els["canvas-mode"].className = `status-chip ${status === "running" || status === "queued" || status === "waiting_approval" ? "is-running" : ""} ${status === "failed" || status === "cancelled" ? "is-failed" : ""}`;
      els["canvas-mode"].innerHTML = `<span class="dot"></span>${escapeHtml(chipText)}`;
    }
  }

  function resetConsole() {
    state.events = [];
    state.lastReport = "";
    if (els["log-list"]) els["log-list"].innerHTML = "";
    if (els["log-empty"]) els["log-empty"].hidden = false;
    if (els["output-empty"]) els["output-empty"].hidden = false;
    if (els["output-body"]) els["output-body"].innerHTML = "";
    if (els["run-id"]) els["run-id"].textContent = "";
    if (els["cancel-run"]) els["cancel-run"].hidden = true;
    setConsoleTab("log");
    setConsoleOpen(false);
    setRunStatus("idle", "Ready");
  }

  function eventVisual(kind) {
    const map = {
      run_started: ["play", "run"],
      node_started: ["bolt", "run"],
      node_completed: ["check", "ok"],
      node_failed: ["warning", "bad"],
      node_recovered: ["heal", "ok"],
      recovery_attempt: ["heal", "warn"],
      node_skipped: ["branch", ""],
      approval_required: ["user", "warn"],
      approval_resolved: ["check", "ok"],
      approval_auto: ["user", ""],
      run_completed: ["flag", "ok"],
      run_failed: ["warning", "bad"],
      run_cancelled: ["close", "warn"],
    };
    return map[kind] || ["command", ""];
  }

  function renderLogs() {
    if (!els["log-list"]) return;
    if (!state.events.length) {
      els["log-list"].innerHTML = "";
      if (els["log-empty"]) els["log-empty"].hidden = false;
      return;
    }
    if (els["log-empty"]) els["log-empty"].hidden = true;
    const events = state.events.slice(-500);
    els["log-list"].innerHTML = events.map((event) => {
      const [iconName, cls] = eventVisual(event.kind);
      const node = event.node_id ? state.workflow.nodes.find((item) => item.id === event.node_id) : null;
      return `<div class="log-row" ${event.node_id ? `data-log-node="${escapeHtml(event.node_id)}" style="cursor:pointer"` : ""}>
        <span class="log-time">${escapeHtml(formatTime(event.ts))}</span>
        <span class="log-icon ${cls}">${icon(iconName)}</span>
        <span class="log-message">${escapeHtml(event.message)}</span>
        ${node ? `<span class="log-node">${escapeHtml(node.title)}</span>` : ""}
      </div>`;
    }).join("");
    const pane = els["console-log"];
    if (pane && state.consoleOpen) pane.scrollTop = pane.scrollHeight;
  }

  function renderOutput() {
    if (!els["output-body"] || !els["output-empty"]) return;
    const run = state.run;
    const result = run && run.result;
    if (!result) {
      if (state.running) {
        els["output-empty"].hidden = true;
        els["output-body"].innerHTML = `<div class="output-body"><div class="architect-loading" style="padding:22px 10px"><span class="spinner"></span><span>The workflow is running. Results appear when the final output node completes.</span></div></div>`;
      } else {
        els["output-empty"].hidden = false;
        els["output-body"].innerHTML = "";
      }
      return;
    }
    els["output-empty"].hidden = true;
    const metrics = result.metrics && typeof result.metrics === "object" ? result.metrics : {};
    const metricEntries = Object.entries(metrics).filter(([, value]) => value != null && typeof value !== "object").slice(0, 8);
    const metricMarkup = metricEntries.map(([key, value]) => `<div class="metric-card"><span>${escapeHtml(key.replace(/_/g, " "))}</span><b class="${String(key).includes("saving") ? "accent" : ""}">${escapeHtml(formatMetric(key, value))}</b></div>`).join("");
    const warnings = Array.isArray(result.warnings) ? result.warnings : [];
    const recovered = Array.isArray(result.recovered_nodes) ? result.recovered_nodes : [];
    const reportButton = result.markdown ? `<button class="console-btn" data-output-action="report">${icon("file")} Open full report</button>` : "";
    els["output-body"].innerHTML = `
      <div class="output-body">
        ${result.title ? `<div class="architect-result" style="margin-bottom:10px"><b>${escapeHtml(result.title)}</b><p>${escapeHtml(result.summary || "")}</p></div>` : `<p class="output-summary-text">${escapeHtml(result.summary || "Run completed.")}</p>`}
        ${metricMarkup ? `<div class="output-summary">${metricMarkup}</div>` : ""}
        ${warnings.length || recovered.length ? `<div class="approval-evidence">${recovered.length ? `<span class="evidence-chip"><b>${recovered.length}</b> recovered interruption${recovered.length === 1 ? "" : "s"}</span>` : ""}${warnings.length ? `<span class="evidence-chip" style="border-color:rgba(245,196,81,.3);color:#e3c57d"><b>${warnings.length}</b> item${warnings.length === 1 ? "" : "s"} to review</span>` : ""}</div>` : ""}
        <div class="output-actions">${reportButton}<button class="console-btn" data-output-action="copy">${icon("copy")} Copy summary</button><button class="console-btn" data-output-action="download">${icon("output")} Download .md</button></div>
        ${result.error ? `<p class="output-summary-text" style="color:var(--danger)">${escapeHtml(result.error)}</p>` : ""}
        ${result.markdown ? `<details class="advanced-config" style="margin-top:12px"><summary>Preview report</summary><div class="report" style="margin-top:10px">${renderMarkdown(result.markdown)}</div></details>` : ""}
      </div>`;
  }

  async function runWorkflow() {
    if (!state.workflow || state.running) return;
    const trigger = state.workflow.nodes.find((node) => node.type === "trigger");
    if (!trigger) {
      showToast("Add a Trigger node before running this workflow.", "error");
      return;
    }
    setConsoleOpen(true);
    setConsoleTab("log");
    if (!(await saveWorkflow())) {
      showToast("The workflow could not be saved, so the run was not started.", "error");
      return;
    }
    state.running = true;
    state.runId = null;
    state.run = null;
    state.nodeStates = {};
    state.events = [];
    state.lastReport = "";
    state.approvalShown = null;
    if (els["log-list"]) els["log-list"].innerHTML = "";
    if (els["log-empty"]) els["log-empty"].hidden = true;
    if (els["output-empty"]) els["output-empty"].hidden = false;
    if (els["output-body"]) els["output-body"].innerHTML = "";
    if (els["cancel-run"]) els["cancel-run"].hidden = false;
    setRunStatus("queued", "Starting");
    updateHeader();
    renderNodes();
    renderEdges();
    try {
      const data = await api(`/api/workflows/${encodeURIComponent(state.workflow.id)}/run`, { method: "POST", body: {} });
      state.runId = data.run.id;
      state.run = data.run;
      if (els["run-id"]) els["run-id"].textContent = data.run.id;
      setRunStatus("running", "Running");
      showToast("Autonomous run started.");
      window.clearTimeout(pollTimer);
      pollTimer = window.setTimeout(pollRun, 220);
    } catch (error) {
      state.running = false;
      state.runId = null;
      updateHeader();
      setRunStatus("failed", "Could not start");
      showToast(error.message || "The run could not be started.", "error");
    }
  }

  async function pollRun() {
    if (!state.runId) return;
    const activeId = state.runId;
    try {
      const data = await api(`/api/runs/${encodeURIComponent(activeId)}`);
      if (state.runId !== activeId) return;
      const run = data.run;
      applyRun(run);
      state.pollErrors = 0;
      if (TERMINAL.has(run.status)) {
        finishRun(run);
        return;
      }
      state.running = true;
      updateHeader();
      pollTimer = window.setTimeout(pollRun, 650);
    } catch (error) {
      state.pollErrors = (state.pollErrors || 0) + 1;
      if (state.pollErrors <= 3) {
        pollTimer = window.setTimeout(pollRun, 900);
        return;
      }
      state.running = false;
      updateHeader();
      setRunStatus("failed", "Connection lost");
      showToast(error.message || "Lost connection to the run.", "error");
    }
  }

  function applyRun(run) {
    state.run = run;
    state.nodeStates = run.node_states || {};
    state.events = run.events || [];
    if (!state.dragging) renderNodes();
    renderEdges();
    renderLogs();
    setRunStatus(run.status, run.status === "waiting_approval" ? "Waiting for approval" : undefined);
    if (els["cancel-run"]) els["cancel-run"].hidden = TERMINAL.has(run.status);
    const pending = (run.approvals || []).find((item) => item.status === "pending");
    if (pending && state.approvalShown !== pending.id) {
      state.approvalShown = pending.id;
      window.setTimeout(() => openApprovalModal(pending), 100);
    }
    if (run.result) {
      state.lastReport = run.result.markdown || "";
      renderOutput();
    }
  }

  function finishRun(run) {
    window.clearTimeout(pollTimer);
    state.running = false;
    state.approvalShown = null;
    state.lastReport = (run.result && run.result.markdown) || "";
    updateHeader();
    setConsoleOpen(true);
    setConsoleTab("output");
    renderOutput();
    renderInspector();
    loadLatestRuns();
    refreshWorkflowList();
    refreshHealth();
    if (els["cancel-run"]) els["cancel-run"].hidden = true;
    const duration = run.result && run.result.duration_ms ? ` in ${formatDuration(run.result.duration_ms)}` : "";
    if (run.status === "completed") {
      setRunStatus("completed", "Completed");
      showToast(`Workflow completed${duration}.`);
    } else if (run.status === "completed_with_errors") {
      setRunStatus("completed_with_errors", "Completed · review");
      showToast("Workflow completed, with items flagged for review.", "warn", 6000);
    } else if (run.status === "cancelled") {
      setRunStatus("cancelled", "Cancelled");
      showToast("Run cancelled.", "warn");
    } else {
      setRunStatus("failed", "Failed");
      const message = (run.result && run.result.error) || run.error || "The workflow failed.";
      showToast(message, "error", 7000);
    }
  }

  async function cancelRun() {
    if (!state.runId || !state.running) return;
    const button = els["cancel-run"];
    if (button) button.disabled = true;
    try {
      await api(`/api/runs/${encodeURIComponent(state.runId)}/cancel`, { method: "POST", body: {} });
      showToast("Cancellation requested.", "warn");
    } catch (error) {
      showToast(error.message || "The run could not be cancelled.", "error");
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function refreshWorkflowList() {
    try {
      const data = await api("/api/workflows");
      workflows = data.workflows || workflows;
      renderWorkflowList();
    } catch (error) { /* keep the current list */ }
  }

  async function refreshHealth() {
    try { updateSystem(await api("/api/health")); } catch (error) { /* non-critical */ }
  }

  async function loadRun(runId) {
    try {
      const data = await api(`/api/runs/${encodeURIComponent(runId)}`);
      const run = data.run;
      if (state.workflow && run.workflow_id !== state.workflow.id) {
        await openWorkflow(run.workflow_id, { initial: true });
        if (!state.workflow || state.workflow.id !== run.workflow_id) return;
      }
      state.runId = run.id;
      state.running = !TERMINAL.has(run.status);
      state.approvalShown = null;
      state.nodeStates = run.node_states || {};
      state.events = run.events || [];
      state.run = run;
      state.lastReport = (run.result && run.result.markdown) || "";
      if (els["run-id"]) els["run-id"].textContent = run.id;
      closeModal();
      setConsoleOpen(true);
      setConsoleTab("log");
      setRunStatus(run.status);
      renderNodes();
      renderEdges();
      renderLogs();
      renderOutput();
      if (els["cancel-run"]) els["cancel-run"].hidden = TERMINAL.has(run.status);
      if (!TERMINAL.has(run.status)) pollTimer = window.setTimeout(pollRun, 400);
      showToast(`Loaded run from ${formatRelative(run.started_at)}.`);
    } catch (error) {
      showToast(error.message || "Could not load that run.", "error");
    }
  }

  /* ----------------------------------------------------------------- modal */
  function modalHeader(kicker, iconName, title, subtitle, dismissible = true) {
    return `<div class="modal-head"><div class="modal-head-copy"><div class="modal-kicker">${icon(iconName)}${escapeHtml(kicker)}</div><h2 id="modal-title">${escapeHtml(title)}</h2>${subtitle ? `<p>${escapeHtml(subtitle)}</p>` : ""}</div>${dismissible ? `<button class="modal-close" data-close-modal aria-label="Close">${icon("close")}</button>` : ""}</div>`;
  }

  function openModal(html, kind, options = {}) {
    if (!els["modal-layer"] || !els.modal) return;
    lastModalFocus = document.activeElement;
    modalKind = kind;
    state.modalDismissible = options.dismissible !== false;
    els.modal.innerHTML = html;
    els["modal-layer"].hidden = false;
    document.body.classList.add("modal-open");
    window.setTimeout(() => {
      const focusTarget = els.modal.querySelector("[autofocus], input, textarea, select, button");
      if (focusTarget) focusTarget.focus();
    }, 30);
  }

  function closeModal(force = false) {
    if (!els["modal-layer"] || els["modal-layer"].hidden) return;
    if (modalKind === "approval" && !force) return;
    if (modalKind === "confirm" && confirmResolver) {
      const resolve = confirmResolver;
      confirmResolver = null;
      resolve(false);
    }
    els["modal-layer"].hidden = true;
    if (els.modal) els.modal.innerHTML = "";
    document.body.classList.remove("modal-open");
    modalKind = null;
    if (lastModalFocus && typeof lastModalFocus.focus === "function") lastModalFocus.focus();
    lastModalFocus = null;
  }

  function openTemplatesModal() {
    if (state.running) { showToast("Finish or cancel the active run first.", "warn"); return; }
    const cards = templates.map((template) => `
      <button class="template-card" data-template-id="${escapeHtml(template.id)}" style="--template-accent:${escapeHtml(template.accent || "#5eead4")}">
        <span class="template-top"><span class="template-tag">${escapeHtml(template.tag || "Template")}</span><span class="template-nodes">${template.nodes || 0} nodes</span></span>
        <h3>${escapeHtml(template.name)}</h3>
        <p>${escapeHtml(template.description)}</p>
        <span class="template-go">${icon("plus")} Use this template</span>
      </button>`).join("");
    openModal(`
      ${modalHeader("Template gallery", "layers", "Start from a proven system", "Every template is a complete, editable graph. Run it immediately, then adapt the nodes and thresholds to your business.")}
      <div class="modal-body"><div class="template-grid">${cards || `<div class="history-empty">Templates are unavailable right now.</div>`}</div></div>`,
      "templates");
  }

  async function createFromTemplate(templateId) {
    closeModal();
    showToast("Instantiating the workflow…");
    try {
      const data = await api("/api/workflows", { method: "POST", body: { template_id: templateId } });
      await refreshWorkflowList();
      await openWorkflow(data.workflow.id);
      showToast(`“${data.workflow.name}” is ready to run.`);
    } catch (error) {
      showToast(error.message || "Could not create the workflow.", "error");
    }
  }

  function openArchitectModal() {
    if (state.running) { showToast("Finish or cancel the active run first.", "warn"); return; }
    openModal(`
      ${modalHeader("AI Architect", "sparkles", "Describe the outcome. Get a working system.", "The architect turns a business objective into a validated graph with planning, research, verification, recovery, memory and output stages.")}
      <div class="modal-body">
        <form id="architect-form">
          <div class="form-field"><label>Business objective <span>be specific</span></label><textarea id="architect-objective" placeholder="Example: Reduce customer churn by identifying at-risk accounts, explaining why they are leaving, and drafting a save play for the account team." autofocus></textarea><div class="hint">Name the outcome, the data you have, and the decision you want the system to support.</div></div>
          <div class="form-row">
            <div class="form-field"><label>Industry</label><select id="architect-industry"><option>General business</option><option>Retail &amp; e-commerce</option><option>Professional services</option><option>Financial services</option><option>SaaS &amp; technology</option><option>Healthcare</option><option>Manufacturing</option><option>Non-profit</option></select></div>
            <div class="form-field"><label>Workflow name <span>optional</span></label><input id="architect-name" type="text" placeholder="Auto-generated" maxlength="120"></div>
          </div>
          <div class="architect-note">${icon("shield")}<span>The draft is validated for missing nodes, dangling connections and cycles before it is saved. You stay in control: inspect it, edit it, then run it. Nothing is deployed automatically.</span></div>
          <div id="architect-error" class="field-help" style="color:var(--danger);margin-top:10px" hidden></div>
        </form>
      </div>
      <div class="modal-foot"><button class="modal-btn" data-close-modal>Cancel</button><button class="modal-btn primary" data-submit-architect>${icon("sparkles")} Design workflow</button></div>`,
      "architect");
  }

  async function submitArchitect() {
    const objectiveField = $("#architect-objective");
    const objective = objectiveField ? objectiveField.value.trim() : "";
    if (objective.length < 12) {
      const error = $("#architect-error");
      if (error) { error.hidden = false; error.textContent = "Describe the objective in at least 12 characters."; }
      if (objectiveField) objectiveField.focus();
      return;
    }
    const industry = $("#architect-industry") ? $("#architect-industry").value : "General business";
    const name = $("#architect-name") ? $("#architect-name").value.trim() : "";
    const button = $("[data-submit-architect]");
    if (button) { button.disabled = true; button.innerHTML = `<span class="spinner" style="width:13px;height:13px;border-width:1.5px"></span> Designing…`; }
    const body = $("#architect-form");
    if (body) {
      const loading = document.createElement("div");
      loading.className = "architect-loading";
      loading.innerHTML = `<span class="spinner"></span><span>Planning the graph, checking wiring, and preparing the draft…</span>`;
      body.style.opacity = ".35";
      body.style.pointerEvents = "none";
      body.appendChild(loading);
    }
    try {
      const data = await api("/api/architect", { method: "POST", body: { objective, industry, name } });
      closeModal();
      await refreshWorkflowList();
      await openWorkflow(data.workflow.id);
      showToast("AI Architect built a validated workflow draft.");
    } catch (error) {
      if (button) { button.disabled = false; button.innerHTML = `${icon("sparkles")} Design workflow`; }
      if (body) { body.style.opacity = ""; body.style.pointerEvents = ""; const loading = body.querySelector(".architect-loading"); if (loading) loading.remove(); }
      const inline = $("#architect-error");
      if (inline) { inline.hidden = false; inline.textContent = error.message || "The workflow could not be designed."; }
      showToast(error.message || "The workflow could not be designed.", "error");
    }
  }

  async function openHistoryModal() {
    openModal(`
      ${modalHeader("Audit trail", "clock", "Run history", "Every execution and node event is persisted locally in SQLite. Select a run to inspect its trace and output.")}
      <div class="modal-body" id="history-body"><div class="architect-loading"><span class="spinner"></span><span>Loading run history…</span></div></div>`,
      "history");
    try {
      const data = await api("/api/runs?limit=50");
      const body = $("#history-body");
      if (!body) return;
      const runs = data.runs || [];
      if (!runs.length) {
        body.innerHTML = `<div class="history-empty">No runs recorded yet. Run a workflow to create the first audit trail.</div>`;
        return;
      }
      body.innerHTML = `<div class="history-list">${runs.map((run) => `
        <button class="history-item" data-run-id="${escapeHtml(run.id)}">
          <span class="history-status ${statusClass(run.status)}"></span>
          <span class="history-copy"><b>${escapeHtml(run.workflow_name)}</b><span>${escapeHtml(run.objective || "Manual run")} · ${escapeHtml(run.status.replace(/_/g, " "))}</span></span>
          <span class="history-time">${escapeHtml(formatRelative(run.started_at))}</span>
        </button>`).join("")}</div>`;
    } catch (error) {
      const body = $("#history-body");
      if (body) body.innerHTML = `<div class="history-empty">${escapeHtml(error.message || "Could not load run history.")}</div>`;
    }
  }

  /* ----------------------------------------------------------------- memory */
  async function openMemoryModal() {
    openModal(`
      ${modalHeader("Persistent knowledge", "memory", "Business memory", "Facts, decisions and run summaries that outlive a single workflow. Agents retrieve the most relevant entries by keyword and scope.")}
      <div class="modal-body">
        <div class="memory-toolbar"><input id="memory-search" type="text" placeholder="Search memory…" autofocus><button class="modal-btn" data-memory-refresh style="height:34px">${icon("refresh")} Refresh</button></div>
        <form class="memory-add" id="memory-form">
          <h3>Store a new memory</h3>
          <div class="memory-add-grid"><input id="memory-title" type="text" placeholder="Title (optional)" maxlength="180"><select id="memory-scope"><option value="business">Business</option><option value="finance">Finance</option><option value="customer">Customer</option><option value="operations">Operations</option><option value="research">Research</option></select></div>
          <textarea id="memory-content" placeholder="What should the system remember? Include evidence, constraints and decisions."></textarea>
          <div style="display:flex;align-items:center;justify-content:space-between;gap:10px"><span class="hint" style="margin:0">Stored locally. No external upload.</span><button type="submit">Store memory</button></div>
        </form>
        <div id="memory-list"><div class="architect-loading"><span class="spinner"></span><span>Loading memory…</span></div></div>
      </div>`,
      "memory");
    await loadMemories("");
  }

  async function loadMemories(query) {
    memoryCache = [];
    try {
      const data = await api(`/api/memories?limit=60${query ? `&q=${encodeURIComponent(query)}` : ""}`);
      memoryCache = data.memories || [];
      renderMemoryList();
    } catch (error) {
      const list = $("#memory-list");
      if (list) list.innerHTML = `<div class="history-empty">${escapeHtml(error.message || "Could not load memory.")}</div>`;
    }
  }

  function renderMemoryList() {
    const list = $("#memory-list");
    if (!list) return;
    if (!memoryCache.length) {
      list.innerHTML = `<div class="history-empty">No memories yet. Run the demo or add a note above.</div>`;
      return;
    }
    list.innerHTML = `<div class="memory-list">${memoryCache.map((memory) => `
      <div class="memory-item">
        <div class="memory-item-top"><b>${escapeHtml(memory.title || "Untitled")}</b><span class="memory-scope">${escapeHtml(memory.scope || "business")}</span><button class="memory-del" data-delete-memory="${escapeHtml(memory.id)}" title="Delete memory">${icon("trash")}</button></div>
        <p>${escapeHtml(truncate(memory.content || memory.snippet || "", 320))}</p>
        <div class="memory-item-foot"><span>${escapeHtml(memory.id)}</span><span>${escapeHtml(formatRelative(memory.created_at))}</span></div>
      </div>`).join("")}</div>`;
  }

  async function submitMemoryForm() {
    const content = $("#memory-content") ? $("#memory-content").value.trim() : "";
    if (!content) { showToast("Add some content to remember.", "warn"); return; }
    const title = $("#memory-title") ? $("#memory-title").value.trim() : "";
    const scope = $("#memory-scope") ? $("#memory-scope").value : "business";
    const button = $("#memory-form button[type=submit]");
    if (button) button.disabled = true;
    try {
      await api("/api/memories", { method: "POST", body: { title: title || "Untitled memory", content, scope } });
      if ($("#memory-content")) $("#memory-content").value = "";
      if ($("#memory-title")) $("#memory-title").value = "";
      showToast("Memory stored.");
      await loadMemories($("#memory-search") ? $("#memory-search").value.trim() : "");
      refreshHealth();
    } catch (error) {
      showToast(error.message || "Could not store that memory.", "error");
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function deleteMemory(memoryId) {
    try {
      await api(`/api/memories/${encodeURIComponent(memoryId)}`, { method: "DELETE" });
      showToast("Memory removed.");
      await loadMemories($("#memory-search") ? $("#memory-search").value.trim() : "");
      refreshHealth();
    } catch (error) {
      showToast(error.message || "Could not delete that memory.", "error");
    }
  }

  /* --------------------------------------------------------------- approval */
  function openApprovalModal(approval) {
    const node = state.workflow ? state.workflow.nodes.find((item) => item.id === approval.node_id) : null;
    const run = state.run;
    const prompt = approval.prompt || "A human decision is required before this workflow can continue.";
    openModal(`
      ${modalHeader("Human checkpoint", "user", "Approval required", "The workflow is paused mid-run. Nothing downstream executes until you decide.", false)}
      <div class="modal-body">
        <div class="approval-banner">${icon("user")}<div><b>${escapeHtml(node ? node.title : "Human approval")}</b><p>The graph reached a deliberate checkpoint. Review the evidence, then approve or reject the next step.</p></div></div>
        <div class="approval-prompt">${escapeHtml(prompt)}</div>
        <div class="approval-evidence">
          <span class="evidence-chip">Run <b>${escapeHtml(run ? run.id : approval.run_id)}</b></span>
          <span class="evidence-chip">Workflow <b>${escapeHtml(state.workflow ? state.workflow.name : "")}</b></span>
          ${run && run.objective ? `<span class="evidence-chip">Objective <b>${escapeHtml(truncate(run.objective, 90))}</b></span>` : ""}
        </div>
        <div class="field"><label for="approval-note">Decision note <span style="color:var(--muted-2);font-weight:400">optional</span></label><textarea id="approval-note" placeholder="Record why you approved or rejected this step. The note is persisted with the audit trail."></textarea></div>
      </div>
      <div class="modal-foot" style="justify-content:space-between"><button class="modal-btn" data-approval-cancel>Cancel run</button><div style="display:flex;gap:8px"><button class="modal-btn danger" data-approval-decision="rejected">Reject</button><button class="modal-btn primary" data-approval-decision="approved">${icon("check")} Approve &amp; continue</button></div></div>`,
      "approval", { dismissible: false });
  }

  async function decideApproval(decision) {
    if (!state.run) return;
    const pending = (state.run.approvals || []).find((item) => item.status === "pending");
    if (!pending) return;
    const note = $("#approval-note") ? $("#approval-note").value.trim() : "";
    const buttons = $$("[data-approval-decision], [data-approval-cancel]", els.modal);
    buttons.forEach((button) => { button.disabled = true; });
    try {
      await api(`/api/approvals/${encodeURIComponent(pending.id)}/decide`, { method: "POST", body: { decision, note } });
      state.approvalShown = pending.id;
      closeModal(true);
      showToast(decision === "approved" ? "Approved. The workflow is continuing." : "Rejected. The workflow is taking the rejected branch.", decision === "approved" ? "info" : "warn");
      window.clearTimeout(pollTimer);
      pollTimer = window.setTimeout(pollRun, 280);
    } catch (error) {
      buttons.forEach((button) => { button.disabled = false; });
      showToast(error.message || "The decision could not be recorded.", "error");
    }
  }

  async function cancelFromApproval() {
    await cancelRun();
    state.approvalShown = null;
    closeModal(true);
  }

  /* ----------------------------------------------------------------- report */
  function openReportModal() {
    if (!state.lastReport) { showToast("Run the workflow to generate a report first.", "warn"); return; }
    const result = state.run && state.run.result;
    const title = (result && result.title) || (state.workflow && state.workflow.name) || "Workflow report";
    openModal(`
      ${modalHeader("Generated deliverable", "file", title, "Produced by the output stage and stored with the run.")}
      <div class="modal-body"><div class="report">${renderMarkdown(state.lastReport)}</div></div>
      <div class="modal-foot"><button class="modal-btn" data-close-modal>Close</button><button class="modal-btn" data-report-action="copy">${icon("copy")} Copy</button><button class="modal-btn primary" data-report-action="download">${icon("output")} Download Markdown</button></div>`,
      "report");
  }

  async function copyText(text, successMessage) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const helper = document.createElement("textarea");
        helper.value = text;
        helper.style.position = "fixed";
        helper.style.opacity = "0";
        document.body.appendChild(helper);
        helper.select();
        document.execCommand("copy");
        helper.remove();
      }
      showToast(successMessage || "Copied to clipboard.");
    } catch (error) {
      showToast("Clipboard access was blocked by the browser.", "warn");
    }
  }

  function downloadReport() {
    if (!state.lastReport) return;
    const rawName = (state.run && state.run.result && state.run.result.title) || (state.workflow && state.workflow.name) || "perseverance-report";
    const filename = `${rawName.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 70) || "report"}.md`;
    const blob = new Blob([state.lastReport], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = filename;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function inlineMarkdown(text) {
    return text
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>');
  }

  function isTableSeparator(line) {
    return /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(line);
  }

  function splitTableRow(line) {
    return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((cell) => cell.trim());
  }

  function renderMarkdown(markdown) {
    const escaped = escapeHtml(markdown || "").replace(/\r\n/g, "\n");
    const lines = escaped.split("\n");
    const html = [];
    let paragraph = [];
    let listType = null;
    let code = null;
    const flushParagraph = () => {
      if (!paragraph.length) return;
      html.push(`<p>${inlineMarkdown(paragraph.join(" "))}</p>`);
      paragraph = [];
    };
    const closeList = () => {
      if (!listType) return;
      html.push(`</${listType}>`);
      listType = null;
    };
    for (let index = 0; index < lines.length; index += 1) {
      const line = lines[index];
      if (code !== null) {
        if (/^\s*```/.test(line)) {
          html.push(`<pre><code>${code.join("\n")}</code></pre>`);
          code = null;
        } else {
          code.push(line);
        }
        continue;
      }
      if (/^\s*```/.test(line)) {
        flushParagraph();
        closeList();
        code = [];
        continue;
      }
      if (!line.trim()) {
        flushParagraph();
        closeList();
        continue;
      }
      const heading = line.match(/^\s*(#{1,6})\s+(.*)$/);
      if (heading) {
        flushParagraph();
        closeList();
        const level = Math.min(4, heading[1].length);
        html.push(`<h${level}>${inlineMarkdown(heading[2].trim())}</h${level}>`);
        continue;
      }
      if (/^\s*(---+|\*\*\*+|___+)\s*$/.test(line)) {
        flushParagraph();
        closeList();
        html.push("<hr>");
        continue;
      }
      if (/^\s*>\s?/.test(line)) {
        flushParagraph();
        closeList();
        html.push(`<blockquote>${inlineMarkdown(line.replace(/^\s*>\s?/, ""))}</blockquote>`);
        continue;
      }
      if (line.includes("|") && index + 1 < lines.length && isTableSeparator(lines[index + 1])) {
        flushParagraph();
        closeList();
        const headers = splitTableRow(line);
        index += 2;
        const rows = [];
        while (index < lines.length && lines[index].trim() && lines[index].includes("|")) {
          rows.push(splitTableRow(lines[index]));
          index += 1;
        }
        index -= 1;
        html.push(`<table><thead><tr>${headers.map((cell) => `<th>${inlineMarkdown(cell)}</th>`).join("")}</tr></thead><tbody>${rows.map((row) => `<tr>${row.map((cell) => `<td>${inlineMarkdown(cell)}</td>`).join("")}</tr>`).join("")}</tbody></table>`);
        continue;
      }
      const bullet = line.match(/^\s*[-*+]\s+(.*)$/);
      const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
      if (bullet || numbered) {
        flushParagraph();
        const wanted = bullet ? "ul" : "ol";
        if (listType !== wanted) {
          closeList();
          listType = wanted;
          html.push(`<${wanted}>`);
        }
        html.push(`<li>${inlineMarkdown((bullet || numbered)[1])}</li>`);
        continue;
      }
      if (listType) closeList();
      paragraph.push(line.trim());
    }
    if (code !== null) html.push(`<pre><code>${code.join("\n")}</code></pre>`);
    flushParagraph();
    if (listType) closeList();
    return html.join("\n");
  }

  /* ------------------------------------------------------------------ wiring */
  function switchSidePanel(name) {
    $$(".side-tab").forEach((button) => {
      const active = button.dataset.side === name;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", active ? "true" : "false");
    });
    const library = els["side-library"];
    const workflowPanel = els["side-workflows"];
    if (library) library.hidden = name !== "library";
    if (workflowPanel) workflowPanel.hidden = name !== "workflows";
  }

  function focusNodeSearch() {
    switchSidePanel("library");
    if (els.sidebar && window.innerWidth <= 880) els.sidebar.classList.add("is-open");
    if (els["node-search"]) {
      els["node-search"].focus();
      els["node-search"].select();
    }
  }

  async function createBlankWorkflow() {
    if (state.running) { showToast("Finish or cancel the active run first.", "warn"); return; }
    try {
      const data = await api("/api/workflows", { method: "POST", body: { template_id: "blank" } });
      await refreshWorkflowList();
      await openWorkflow(data.workflow.id);
      showToast("Blank workflow created. Add a trigger to begin.");
    } catch (error) {
      showToast(error.message || "Could not create a blank workflow.", "error");
    }
  }

  function renameWorkflow(value) {
    if (!state.workflow) return;
    const name = value.trim() || "Untitled workflow";
    if (state.workflow.name === name) return;
    state.workflow.name = name;
    const summary = workflows.find((item) => item.id === state.workflow.id);
    if (summary) summary.name = name;
    renderWorkflowList();
    markDirty();
  }

  function clearConsole() {
    state.events = [];
    if (els["log-list"]) els["log-list"].innerHTML = "";
    if (els["log-empty"]) els["log-empty"].hidden = false;
    if (els["output-body"]) els["output-body"].innerHTML = "";
    if (els["output-empty"]) els["output-empty"].hidden = false;
    showToast("Console cleared.");
  }

  function handleKeyDown(event) {
    if (document.querySelector("dialog[open]")) return;
    const target = event.target;
    const typing = target && (/^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName) || target.isContentEditable);
    const modifier = event.ctrlKey || event.metaKey;
    if (els["palette-layer"] && !els["palette-layer"].hidden) {
      handlePaletteKeydown(event);
      return;
    }
    if (els["quick-add"] && !els["quick-add"].hidden) {
      handleQuickAddKeydown(event);
      return;
    }
    if (event.key === "Escape") {
      if (actionMenuElement) { closeActionMenu(); return; }
      if (els["modal-layer"] && !els["modal-layer"].hidden) { closeModal(); return; }
      if (connectState) { clearTempConnection(); return; }
      if (panState) { panState = null; els.canvas.classList.remove("is-panning"); return; }
      if (typing) { target.blur(); return; }
      if (els.inspector && els.inspector.classList.contains("is-open")) { setInspectorOpen(false); return; }
      if (els.sidebar && els.sidebar.classList.contains("is-open")) { els.sidebar.classList.remove("is-open"); return; }
      clearSelection();
      return;
    }
    if (modifier && event.key.toLowerCase() === "k") {
      event.preventDefault();
      if (!els["modal-layer"] || els["modal-layer"].hidden) openCommandPalette();
      return;
    }
    if (!typing && modifier && event.shiftKey && event.key.toLowerCase() === "l") {
      event.preventDefault();
      autoLayoutWorkflow();
      return;
    }
    if (!typing && modifier && event.shiftKey && event.key.toLowerCase() === "a") {
      event.preventDefault();
      openAuditModal();
      return;
    }
    if (modifier && event.key.toLowerCase() === "s") {
      event.preventDefault();
      saveWorkflow().then((ok) => { if (ok) showToast("Workflow saved."); });
      return;
    }
    if (modifier && event.key === "Enter") {
      event.preventDefault();
      runWorkflow();
      return;
    }
    if (!typing && modifier && event.key.toLowerCase() === "z") {
      event.preventDefault();
      if (event.shiftKey) redo(); else undo();
      return;
    }
    if (!typing && modifier && event.key.toLowerCase() === "y") {
      event.preventDefault();
      redo();
      return;
    }
    if (!typing && (event.key === "Delete" || event.key === "Backspace")) {
      if (els["modal-layer"] && !els["modal-layer"].hidden) return;
      event.preventDefault();
      deleteSelected();
      return;
    }
    if (!typing && event.key === "/") {
      event.preventDefault();
      focusNodeSearch();
      return;
    }
    if (!typing && event.key === "?") {
      event.preventDefault();
      openShortcutsModal();
      return;
    }
    if (!typing && !modifier && event.key.toLowerCase() === "f") {
      event.preventDefault();
      fitView(true);
    }
  }

  function handleModalClick(event) {
    const confirmButton = event.target.closest("[data-confirm]");
    if (confirmButton) {
      const confirmed = confirmButton.dataset.confirm === "yes";
      const resolve = confirmResolver;
      confirmResolver = null;
      closeModal(true);
      if (resolve) resolve(confirmed);
      return;
    }
    if (event.target.closest("[data-close-modal]")) {
      closeModal();
      return;
    }
    const restoreButton = event.target.closest("[data-version-restore]");
    if (restoreButton) {
      restoreVersion(restoreButton.dataset.versionWorkflow, Number(restoreButton.dataset.versionRestore));
      return;
    }
    const checkpointButton = event.target.closest("[data-version-checkpoint]");
    if (checkpointButton) {
      const workflowId = checkpointButton.dataset.versionCheckpoint;
      closeModal(true);
      saveCheckpoint(workflowId).then(() => openVersionsModal(workflowId));
      return;
    }
    const auditAction = event.target.closest("[data-audit-action]");
    if (auditAction) {
      const workflowId = auditAction.dataset.auditWorkflow;
      const action = auditAction.dataset.auditAction;
      closeModal(true);
      if (action === "versions") openVersionsModal(workflowId);
      else if (action === "layout") {
        if (state.workflow && state.workflow.id === workflowId) autoLayoutWorkflow();
        else openWorkflow(workflowId).then(() => autoLayoutWorkflow());
      }
      return;
    }
    const template = event.target.closest("[data-template-id]");
    if (template) { createFromTemplate(template.dataset.templateId); return; }
    const submitArchitectButton = event.target.closest("[data-submit-architect]");
    if (submitArchitectButton) { submitArchitect(); return; }
    const runRow = event.target.closest("[data-run-id]");
    if (runRow) { loadRun(runRow.dataset.runId); return; }
    const decision = event.target.closest("[data-approval-decision]");
    if (decision) { decideApproval(decision.dataset.approvalDecision); return; }
    if (event.target.closest("[data-approval-cancel]")) { cancelFromApproval(); return; }
    const reportAction = event.target.closest("[data-report-action]");
    if (reportAction) {
      if (reportAction.dataset.reportAction === "copy") copyText(state.lastReport, "Report copied.");
      else if (reportAction.dataset.reportAction === "download") downloadReport();
      return;
    }
    if (event.target.closest("[data-memory-refresh]")) { loadMemories($("#memory-search") ? $("#memory-search").value.trim() : ""); return; }
    const deleteMemoryButton = event.target.closest("[data-delete-memory]");
    if (deleteMemoryButton) { deleteMemory(deleteMemoryButton.dataset.deleteMemory); return; }
  }

  function handleModalSubmit(event) {
    if (event.target.id === "architect-form") {
      event.preventDefault();
      submitArchitect();
    } else if (event.target.id === "memory-form") {
      event.preventDefault();
      submitMemoryForm();
    }
  }

  function handleModalInput(event) {
    if (event.target.id === "memory-search") {
      window.clearTimeout(searchTimer);
      const value = event.target.value.trim();
      searchTimer = window.setTimeout(() => loadMemories(value), 260);
    } else if (event.target.id === "architect-objective") {
      const error = $("#architect-error");
      if (error) error.hidden = true;
    }
  }

  function bindEvents() {
    $$("[data-open]").forEach((button) => {
      button.addEventListener("click", () => {
        const kind = button.dataset.open;
        if (kind === "templates") openTemplatesModal();
        else if (kind === "memory") openMemoryModal();
        else if (kind === "history") openHistoryModal();
        else if (kind === "architect") openArchitectModal();
      });
    });
    if (els["run-button"]) els["run-button"].addEventListener("click", runWorkflow);
    if (els["sidebar-toggle"]) {
      els["sidebar-toggle"].addEventListener("click", () => {
        if (window.innerWidth <= 880 && els.sidebar) els.sidebar.classList.toggle("is-open");
        else focusNodeSearch();
      });
    }
    const refitCanvas = () => {
      if (state.viewDirty || !state.workflow) return;
      window.clearTimeout(resizeTimer);
      resizeTimer = window.setTimeout(() => { if (!state.viewDirty) fitView(false); }, 130);
    };
    window.addEventListener("resize", refitCanvas);
    if (window.ResizeObserver && els.canvas) new ResizeObserver(refitCanvas).observe(els.canvas);
    if (els["workflow-name"]) {
      els["workflow-name"].addEventListener("input", (event) => renameWorkflow(event.target.value));
      els["workflow-name"].addEventListener("change", (event) => { renameWorkflow(event.target.value); saveWorkflow({ quiet: true }); });
      els["workflow-name"].addEventListener("keydown", (event) => { if (event.key === "Enter") event.target.blur(); });
    }
    $$(".side-tab").forEach((button) => button.addEventListener("click", () => switchSidePanel(button.dataset.side)));
    if (els["node-search"]) els["node-search"].addEventListener("input", renderLibrary);
    if (els["workflow-search"]) els["workflow-search"].addEventListener("input", renderWorkflowList);
    if (els["new-workflow"]) els["new-workflow"].addEventListener("click", createBlankWorkflow);
    if (els["import-workflow"]) els["import-workflow"].addEventListener("click", triggerImport);
    if (els["import-file"]) els["import-file"].addEventListener("change", importWorkflowFile);
    if (els["workflow-menu-btn"]) els["workflow-menu-btn"].addEventListener("click", (event) => {
      event.stopPropagation();
      openWorkflowMenu(els["workflow-menu-btn"]);
    });
    if (els["palette-btn"]) els["palette-btn"].addEventListener("click", openCommandPalette);
    if (els["auto-layout-btn"]) els["auto-layout-btn"].addEventListener("click", () => autoLayoutWorkflow());
    if (els["audit-btn"]) els["audit-btn"].addEventListener("click", () => openAuditModal());
    if (els["node-library"]) {
      els["node-library"].addEventListener("click", (event) => {
        const item = event.target.closest("[data-node-type]");
        if (!item) return;
        addNode(item.dataset.nodeType);
        if (els.sidebar && window.innerWidth <= 880) els.sidebar.classList.remove("is-open");
      });
      els["node-library"].addEventListener("dragstart", (event) => {
        const item = event.target.closest("[data-node-type]");
        if (!item) return;
        event.dataTransfer.effectAllowed = "copy";
        event.dataTransfer.setData("text/plain", item.dataset.nodeType);
      });
    }
    if (els["workflow-list"]) {
      els["workflow-list"].addEventListener("click", (event) => {
        const menuButton = event.target.closest("[data-workflow-menu]");
        if (menuButton) {
          event.stopPropagation();
          openWorkflowMenu(menuButton, menuButton.dataset.workflowMenu);
          return;
        }
        const card = event.target.closest("[data-workflow-id]");
        if (card) openWorkflow(card.dataset.workflowId);
      });
      els["workflow-list"].addEventListener("keydown", (event) => {
        if (event.key !== "Enter" && event.key !== " ") return;
        if (event.target.closest("[data-workflow-menu]")) return;
        const card = event.target.closest("[data-workflow-id]");
        if (!card) return;
        event.preventDefault();
        openWorkflow(card.dataset.workflowId);
      });
    }
    if (els.canvas) {
      els.canvas.addEventListener("pointerdown", handleCanvasPointerDown);
      els.canvas.addEventListener("wheel", handleWheel, { passive: false });
      els.canvas.addEventListener("dblclick", handleCanvasDoubleClick);
      els.canvas.addEventListener("dragover", (event) => {
        if (event.dataTransfer && Array.from(event.dataTransfer.types).includes("text/plain")) {
          event.preventDefault();
          event.dataTransfer.dropEffect = "copy";
        }
      });
      els.canvas.addEventListener("drop", (event) => {
        const type = event.dataTransfer ? event.dataTransfer.getData("text/plain") : "";
        if (!type || !nodeMap.has(type)) return;
        event.preventDefault();
        const world = screenToWorld(event.clientX, event.clientY);
        addNode(type, { x: world.x - NODE_W / 2, y: world.y - NODE_H / 2 });
        if (els.sidebar && window.innerWidth <= 880) els.sidebar.classList.remove("is-open");
      });
    }
    if (els.nodes) els.nodes.addEventListener("pointerdown", handleNodePointerDown);
    if (els.edges) els.edges.addEventListener("pointerdown", handleEdgePointerDown);
    window.addEventListener("pointermove", handlePointerMove);
    window.addEventListener("pointerup", handlePointerUp);
    if (els["undo-btn"]) els["undo-btn"].addEventListener("click", undo);
    if (els["redo-btn"]) els["redo-btn"].addEventListener("click", redo);
    if (els["add-node-btn"]) els["add-node-btn"].addEventListener("click", focusNodeSearch);
    if (els["palette-layer"]) {
      els["palette-layer"].addEventListener("click", (event) => {
        if (event.target.closest("[data-close-palette]")) { closeCommandPalette(); return; }
        const item = event.target.closest("[data-palette-index]");
        if (item) runPaletteIndex(Number(item.dataset.paletteIndex));
      });
    }
    if (els["palette-input"]) els["palette-input"].addEventListener("input", () => {
      state.paletteIndex = 0;
      renderPalette();
    });
    if (els["quick-add"]) {
      els["quick-add"].addEventListener("click", (event) => {
        const item = event.target.closest("[data-quick-add-index]");
        if (item) commitQuickAdd(Number(item.dataset.quickAddIndex));
      });
    }
    if (els["quick-add-input"]) els["quick-add-input"].addEventListener("input", () => {
      state.quickAddIndex = 0;
      renderQuickAdd();
    });
    if (els["minimap-svg"]) {
      els["minimap-svg"].addEventListener("pointerdown", handleMinimapPointer);
    }
    window.addEventListener("pointermove", handleMinimapMove);
    window.addEventListener("pointerup", () => { minimapDrag = false; });
    document.addEventListener("pointerdown", (event) => {
      if (actionMenuElement && !actionMenuElement.contains(event.target)
        && !event.target.closest("#workflow-menu-btn") && !event.target.closest("[data-workflow-menu]")) {
        closeActionMenu();
      }
      if (els["quick-add"] && !els["quick-add"].hidden && !els["quick-add"].contains(event.target)) {
        closeQuickAdd();
      }
    });
    document.addEventListener("click", (event) => {
      if (actionMenuElement && !actionMenuElement.contains(event.target)
        && !event.target.closest("#workflow-menu-btn") && !event.target.closest("[data-workflow-menu]")) {
        closeActionMenu();
      }
      if (els["quick-add"] && !els["quick-add"].hidden && !els["quick-add"].contains(event.target)) {
        closeQuickAdd();
      }
    });
    if (els["zoom-in-btn"]) els["zoom-in-btn"].addEventListener("click", () => zoomBy(1.16));
    if (els["zoom-out-btn"]) els["zoom-out-btn"].addEventListener("click", () => zoomBy(1 / 1.16));
    if (els["fit-btn"]) els["fit-btn"].addEventListener("click", () => fitView(true, { all: true }));
    if (els["zoom-value"]) els["zoom-value"].addEventListener("click", () => setZoom(1));
    if (els["console-toggle"]) els["console-toggle"].addEventListener("click", () => setConsoleOpen(!state.consoleOpen));
    $$("[data-console-tab]").forEach((button) => button.addEventListener("click", () => {
      setConsoleTab(button.dataset.consoleTab);
      setConsoleOpen(true);
    }));
    if (els["cancel-run"]) els["cancel-run"].addEventListener("click", cancelRun);
    if (els["clear-console"]) els["clear-console"].addEventListener("click", clearConsole);
    if (els["log-list"]) {
      els["log-list"].addEventListener("click", (event) => {
        const row = event.target.closest("[data-log-node]");
        if (row) selectNode(row.dataset.logNode);
      });
    }
    if (els["output-body"]) {
      els["output-body"].addEventListener("click", (event) => {
        const action = event.target.closest("[data-output-action]");
        if (!action) return;
        if (action.dataset.outputAction === "report") openReportModal();
        else if (action.dataset.outputAction === "copy") copyText(state.run && state.run.result ? state.run.result.summary || "" : "", "Summary copied.");
        else if (action.dataset.outputAction === "download") downloadReport();
      });
    }
    if (els["inspector-body"]) {
      els["inspector-body"].addEventListener("input", handleInspectorInput);
      els["inspector-body"].addEventListener("change", handleInspectorChange);
      els["inspector-body"].addEventListener("click", handleInspectorClick);
    }
    if (els["inspector-close"]) {
      els["inspector-close"].addEventListener("click", () => {
        clearSelection();
        setInspectorOpen(false);
      });
    }
    if (els["inspector-toggle"]) {
      els["inspector-toggle"].addEventListener("click", () => {
        const mobile = window.innerWidth <= 1180;
        const open = mobile
          ? els.inspector.classList.contains("is-open")
          : !(els.shell && els.shell.classList.contains("is-inspector-closed"));
        setInspectorOpen(!open);
      });
    }
    if (els["modal-layer"]) {
      els["modal-layer"].addEventListener("click", handleModalClick);
      els["modal-layer"].addEventListener("submit", handleModalSubmit);
      els["modal-layer"].addEventListener("input", handleModalInput);
    }
    document.addEventListener("keydown", handleKeyDown);
    window.addEventListener("beforeunload", () => {
      if (!state.dirty || !state.workflow) return;
      try {
        fetch(`/api/workflows/${encodeURIComponent(state.workflow.id)}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ workflow: state.workflow }),
          keepalive: true,
        });
      } catch (error) { /* best effort */ }
    });
    const shortcut = els["run-button"] ? els["run-button"].querySelector("kbd") : null;
    if (shortcut && !/Mac|iPhone|iPad/.test(navigator.platform || "")) shortcut.textContent = "Ctrl↵";
  }

  document.addEventListener("DOMContentLoaded", init);
})();
