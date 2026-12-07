(() => {
  "use strict";

  const byId = (id) => document.getElementById(id);
  const dialog = byId("test-replay-dialog");
  const content = byId("test-replay-content");
  const status = byId("test-replay-status");
  const errorText = byId("test-replay-error");
  const fixtureForm = byId("test-fixture-form");
  const fixtureList = byId("test-fixture-list");
  const evaluationList = byId("test-evaluation-list");
  const runSelect = byId("test-replay-run");
  const replayButton = byId("test-replay-form").querySelector("button");
  const refreshButton = byId("test-replay-refresh");
  const terminal = new Set(["completed", "completed_with_errors", "failed", "cancelled"]);
  let session = null;
  let busy = false;

  const element = (tag, text, className) => {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (className) el.className = className;
    return el;
  };
  const pretty = (value) => value === undefined ? "(not present)" : JSON.stringify(value, null, 2);
  const readable = (value) => String(value ?? "unknown").replace(/_/g, " ");
  const emptyItem = (message) => element("li", message, "expense-muted");
  const workflowRoot = (context) => `/api/workflows/${encodeURIComponent(context.id)}`;
  const formatDate = (value) => {
    if (!value) return "";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "" : date.toLocaleString();
  };

  async function api(context, path, body) {
    const options = { signal: context.controller.signal, cache: "no-store" };
    if (body !== undefined) {
      options.method = "POST";
      options.headers = { "Content-Type": "application/json" };
      options.body = JSON.stringify(body);
    }
    const response = await fetch(path, options);
    const data = await response.json().catch(() => null);
    if (!response.ok || !data) {
      const message = data?.error?.message ?? data?.error ?? data?.message;
      throw new Error(typeof message === "string" ? message : `Request failed (HTTP ${response.status}).`);
    }
    return data;
  }

  function showError(message = "") {
    errorText.textContent = message;
    errorText.hidden = !message;
  }

  function setBusy(value) {
    busy = value;
    content.setAttribute("aria-busy", String(value));
    for (const control of content.querySelectorAll("button, input, textarea, select")) {
      control.disabled = value;
    }
    replayButton.disabled = value || !runSelect.value;
    runSelect.disabled = value || runSelect.options.length === 1;
  }

  function renderFixtures(fixtures) {
    fixtureList.replaceChildren();
    if (!fixtures.length) fixtureList.append(emptyItem("No fixtures yet."));
    for (const fixture of fixtures) {
      const card = element("li", undefined, "test-card");
      const head = element("div", undefined, "test-row");
      const button = element("button", "Run test (dry run)", "expense-button");
      button.type = "button";
      button.setAttribute("aria-label", `Run test (dry run): ${fixture.name}`);
      button.addEventListener("click", () => perform("Running fixture in dry-run mode…", async (context) => {
        const data = await api(context, `/api/fixtures/${encodeURIComponent(fixture.id)}/run`, {});
        return presentEvaluation(context, data.evaluation);
      }));
      head.append(element("strong", fixture.name), button);
      card.append(head, element("p", fixture.objective, "expense-muted"));
      if (fixture.expected && Object.values(fixture.expected).some((value) => typeof value === "string" || Object.keys(value || {}).length)) {
        const details = element("details");
        details.append(element("summary", "Expected results"), element("pre", pretty(fixture.expected)));
        card.append(details);
      }
      fixtureList.append(card);
    }
  }

  function renderRuns(runs) {
    const selected = runSelect.value;
    const compatible = runs.filter((run) => terminal.has(run.status) && run.replayable !== false && run.has_snapshot !== false);
    const placeholder = element("option", compatible.length ? "Choose a run" : "No finished runs available");
    placeholder.value = "";
    runSelect.replaceChildren(placeholder);
    for (const run of compatible) {
      const date = formatDate(run.started_at || run.created_at);
      const option = element("option", [readable(run.status), date, run.id].filter(Boolean).join(" · "));
      option.value = run.id;
      runSelect.append(option);
    }
    if (compatible.some((run) => run.id === selected)) runSelect.value = selected;
  }

  function renderEvaluations(evaluations, focusedId = null) {
    evaluationList.replaceChildren();
    if (!evaluations.length) evaluationList.append(emptyItem("No evaluations yet."));
    let focused = null;
    for (const evaluation of evaluations) {
      const card = element("li", undefined, "test-card");
      const details = element("details");
      const label = element("strong", evaluation.passed ? "Passed" : "Failed");
      label.dataset.result = evaluation.passed ? "passed" : "failed";
      const summary = element("summary");
      const when = formatDate(evaluation.created_at);
      summary.append(label, document.createTextNode(` · ${[readable(evaluation.status), when, evaluation.source_run_id ? "Replay" : "Fixture test"].filter(Boolean).join(" · ")}`));
      details.append(summary);
      if (evaluation.source_run_id) details.append(element("p", `Source run: ${evaluation.source_run_id}`, "expense-muted"));
      details.append(element("p", `Evaluation: ${evaluation.id}`, "expense-muted"));
      if (evaluation.fixture_id) details.append(element("p", `Fixture: ${evaluation.fixture_id}`, "expense-muted"));
      if (evaluation.workflow_hash) details.append(element("p", `Workflow snapshot: ${evaluation.workflow_hash}`, "expense-muted"));
      const diffs = evaluation.diffs || [];
      if (diffs.length) {
        for (const diff of diffs) {
          const entry = element("div", undefined, "test-diff");
          entry.append(element("strong", diff.field), element("pre", `Expected: ${pretty(diff.expected)}\nActual:   ${pretty(diff.missing ? undefined : diff.actual)}`));
          details.append(entry);
        }
      } else {
        details.append(element("p", "No differences reported."));
      }
      if (evaluation.metrics) details.append(element("p", "Actual metrics"), element("pre", pretty(evaluation.metrics)));
      if (evaluation.node_states) details.append(element("p", "Node results"), element("pre", pretty(evaluation.node_states)));
      card.append(details);
      evaluationList.append(card);
      if (evaluation.id === focusedId) {
        details.open = true;
        focused = summary;
      }
    }
    return focused;
  }

  async function load(context) {
    const root = workflowRoot(context);
    const results = await Promise.allSettled([
      api(context, `${root}/fixtures`),
      api(context, `${root}/runs?limit=20`),
      api(context, `${root}/evaluations`),
    ]);
    if (session !== context) return "";
    const renderers = [
      ["fixtures", renderFixtures],
      ["runs", renderRuns],
      ["evaluations", renderEvaluations],
    ];
    const failures = [];
    results.forEach((result, index) => {
      const [key, render] = renderers[index];
      if (result.status === "fulfilled") {
        render(result.value[key] || []);
      } else {
        failures.push(`Could not load ${key}: ${result.reason.message}`);
      }
    });
    if (failures.length) showError(failures.join(" "));
    return failures.length ? "Some data couldn’t be loaded." : "Test & Replay is ready.";
  }

  async function presentEvaluation(context, evaluation) {
    if (session !== context) return "";
    const result = evaluation.passed ? "Dry run saved: passed." : "Dry run saved: failed. See the differences below.";
    let evaluations = [evaluation];
    try {
      const data = await api(context, `${workflowRoot(context)}/evaluations`);
      evaluations.push(...(data.evaluations || []).filter((item) => item.id !== evaluation.id));
    } catch (error) {
      if (session === context) showError(`The evaluation was saved, but history could not be refreshed: ${error.message}`);
    }
    if (session === context) renderEvaluations(evaluations, evaluation.id)?.focus();
    return result;
  }

  async function perform(message, action) {
    const context = session;
    if (!context || busy) return;
    showError();
    status.textContent = message;
    setBusy(true);
    try {
      const outcome = await action(context);
      if (session === context) status.textContent = outcome;
    } catch (error) {
      if (session === context) {
        showError(error.message);
        status.textContent = "";
      }
    } finally {
      if (session === context) setBusy(false);
    }
  }

  function readExpected() {
    const input = byId("test-fixture-expected");
    if (!input.value.trim()) return {};
    const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
    let expected;
    try {
      expected = JSON.parse(input.value);
    } catch (_) {
      throw new Error("Expected results must be valid JSON.");
    }
    if (!isObject(expected) || Object.keys(expected).some((key) => !["status", "metrics", "nodes"].includes(key))) {
      throw new Error("Expected results must be an object with status, metrics and/or nodes.");
    }
    if (("status" in expected && (typeof expected.status !== "string" || !expected.status.trim()))
      || ("metrics" in expected && !isObject(expected.metrics))
      || ("nodes" in expected && (!isObject(expected.nodes)
        || Object.values(expected.nodes).some((value) => typeof value !== "string" || !value.trim())))) {
      throw new Error("Use a status string, a metrics object and a nodes object mapping node IDs to status strings.");
    }
    return expected;
  }

  fixtureForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const name = byId("test-fixture-name").value.trim();
    const objective = byId("test-fixture-objective").value.trim();
    if (!name || !objective) {
      showError("Enter a name and objective before saving.");
      (!name ? byId("test-fixture-name") : byId("test-fixture-objective")).focus();
      return;
    }
    let expected;
    try {
      expected = readExpected();
    } catch (error) {
      showError(error.message);
      byId("test-fixture-expected").focus();
      return;
    }
    perform("Saving fixture…", async (context) => {
      const root = workflowRoot(context);
      await api(context, `${root}/fixtures`, { name, objective, expected });
      if (session !== context) return "";
      fixtureForm.reset();
      try {
        const data = await api(context, `${root}/fixtures`);
        if (session === context) renderFixtures(data.fixtures || []);
      } catch (error) {
        if (session === context) showError(`Fixture saved, but the list could not be refreshed: ${error.message}`);
      }
      return "Fixture saved.";
    });
  });

  byId("test-replay-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const runId = runSelect.value;
    if (!runId) return;
    perform("Replaying the saved snapshot in dry-run mode…", async (context) => {
      const data = await api(context, `/api/runs/${encodeURIComponent(runId)}/replay`, {});
      return presentEvaluation(context, data.evaluation);
    });
  });
  runSelect.addEventListener("change", () => { replayButton.disabled = busy || !runSelect.value; });
  refreshButton.addEventListener("click", () => perform("Refreshing saved fixtures, runs and evaluations…", load));

  document.addEventListener("persev:test-replay", ({ detail }) => {
    if (!detail?.id || dialog.open) return;
    session = { id: detail.id, controller: new AbortController() };
    byId("test-replay-workflow").textContent = detail.name;
    fixtureForm.reset();
    fixtureList.replaceChildren(emptyItem("Loading fixtures…"));
    evaluationList.replaceChildren(emptyItem("Loading evaluations…"));
    renderRuns([]);
    setBusy(false);
    dialog.showModal();
    perform("Loading saved fixtures, runs and evaluations…", load);
  });

  byId("test-replay-close").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => {
    session?.controller.abort();
    session = null;
    setBusy(false);
    byId("test-replay-open").focus();
  });
})();
