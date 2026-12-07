(() => {
  "use strict";

  const get = (id) => document.getElementById("expense-" + id);
  const dialog = get("dialog");
  const form = get("form");
  const current = get("current");
  const previous = get("previous");
  const status = get("status");
  const error = get("error");
  const results = get("results");
  const importButton = get("import");
  const sampleButton = get("sample");
  const opener = get("open");
  const periodNames = {current: "Current month", previous: "Previous month"};
  const maxBytes = 256 * 1024;

  let request = null;

  function element(tag, content, className) {
    const item = document.createElement(tag);
    if (content !== undefined) item.textContent = content;
    if (className) item.className = className;
    return item;
  }

  function button(label, primary = false) {
    const item = element("button", label, primary ? "expense-button expense-primary" : "expense-button");
    item.type = "button";
    return item;
  }

  function begin(message) {
    request?.abort();
    const controller = new AbortController();
    request = controller;
    [importButton, sampleButton, current, previous].forEach((control) => { control.disabled = true; });
    results.setAttribute("aria-busy", "true");
    status.textContent = message;
    error.hidden = true;
    error.textContent = "";
    return controller;
  }

  function finish(controller) {
    if (request !== controller) return;
    request = null;
    [importButton, sampleButton, current, previous].forEach((control) => { control.disabled = false; });
    results.setAttribute("aria-busy", "false");
  }

  function failed(controller, cause) {
    if (controller.signal.aborted || request !== controller) return;
    status.textContent = "";
    error.textContent = cause instanceof Error ? cause.message : "Could not review the expenses.";
    error.hidden = false;
  }

  async function json(path, controller, body) {
    const response = await fetch(path, {
      signal: controller.signal,
      ...(body === undefined ? {} : {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body),
      }),
    });
    const data = await response.json().catch(() => null);
    if (!response.ok || data === null) {
      throw new Error(data?.error || "Could not load the expense review. Check that the studio is running.");
    }
    return data;
  }

  async function readFile(file, label) {
    if (file.size > maxBytes) throw new Error(label + " CSV is over 256 KiB.");
    if (!file.size) throw new Error(label + " CSV is empty.");
    const buffer = await file.arrayBuffer();
    try {
      return new TextDecoder("utf-8", {fatal: true}).decode(buffer);
    } catch {
      throw new Error(label + " CSV is not UTF-8. Export it as a UTF-8 CSV and try again.");
    }
  }

  function section(heading) {
    const box = element("section", undefined, "expense-section");
    box.append(element("h3", heading));
    results.append(box);
    return box;
  }

  function displayAmount(value) {
    // Insert separators as text, without losing decimal precision in JavaScript.
    const match = /^(-?)(\d+)(\.\d{2})$/.exec(String(value));
    if (!match) return String(value);
    return match[1] + "$" + match[2].replace(/\B(?=(\d{3})+(?!\d))/g, ",") + match[3];
  }

  function displayChange(value) {
    const formatted = displayAmount(value);
    return /^\d+\.\d{2}$/.test(String(value)) && value !== "0.00" ? "+" + formatted : formatted;
  }

  function table(container, headings, rows, caption) {
    const box = element("div", undefined, "expense-table-scroll");
    const grid = element("table", undefined, "expense-table");
    grid.setAttribute("aria-label", caption);
    const header = grid.createTHead().insertRow();
    headings.forEach((name, index) => {
      const cell = element("th", name, index === 0 ? "" : "expense-number");
      cell.scope = "col";
      header.append(cell);
    });
    const body = grid.createTBody();
    rows.forEach((row) => {
      const line = body.insertRow();
      row.forEach((value, index) => {
        const cell = element(index === 0 ? "th" : "td", value, index === 0 ? "" : "expense-number");
        if (index === 0) cell.scope = "row";
        line.append(cell);
      });
    });
    box.append(grid);
    container.append(box);
  }

  function renderReview(data, source) {
    const panel = section("Approve conflicting duplicates");
    panel.append(element("p", "An ID has more than one amount or category. Choose the row to keep for each ID. Totals stay hidden until you approve your choices.", "expense-muted"));
    const reviewForm = element("form");
    const choices = {current: Object.create(null), previous: Object.create(null)};
    const approve = button("Approve selected rows", true);
    approve.type = "submit";
    approve.disabled = true;
    let groups = 0;

    for (const period of ["current", "previous"]) {
      const conflicts = data[period]?.conflicts || [];
      for (const conflict of conflicts) {
        groups++;
        const group = "conflict-" + groups;
        const fieldset = element("fieldset", undefined, "expense-review");
        fieldset.append(element("legend", periodNames[period] + " · ID " + conflict.id));
        for (const option of conflict.options) {
          const label = element("label", undefined, "expense-choice");
          const choice = element("input");
          choice.type = "radio";
          choice.name = group;
          choice.required = true;
          choice.checked = source.choices?.[period]?.[conflict.id] === option.line;
          if (choice.checked) choices[period][conflict.id] = option.line;
          choice.addEventListener("change", () => {
            choices[period][conflict.id] = option.line;
            approve.disabled = Object.keys(choices.current).length + Object.keys(choices.previous).length !== groups;
          });
          label.append(choice, "Line " + option.line + " · " + option.category + " · " + displayAmount(option.amount));
          fieldset.append(label);
        }
        reviewForm.append(fieldset);
      }
    }
    if (!groups) throw new Error("The studio requested approval but did not provide any rows to review.");
    approve.disabled = Object.keys(choices.current).length + Object.keys(choices.previous).length !== groups;
    reviewForm.append(approve);
    reviewForm.addEventListener("submit", (event) => {
      event.preventDefault();
      if (request || approve.disabled || !reviewForm.checkValidity()) return;
      approve.disabled = true;
      runReview({...source, choices}, "Calculating approved totals…").finally(() => {
        if (approve.isConnected) approve.disabled = false;
      });
    });
    panel.append(reviewForm);
    panel.querySelector("h3").tabIndex = -1;
    panel.querySelector("h3").focus();
  }

  function renderReport(report, heading) {
    const panel = section(heading);
    const stats = element("dl", undefined, "expense-stats");
    for (const [name, value] of [
      ["Unique expenses", report.unique_records],
      ["Duplicates skipped", report.duplicate_rows],
      ["Grand total", displayAmount(report.grand_total)],
    ]) {
      const tile = element("div");
      tile.append(element("dt", name), element("dd", String(value)));
      stats.append(tile);
    }
    panel.append(stats);
    if (report.duplicate_ids.length) panel.append(element("p", "Duplicate IDs: " + report.duplicate_ids.join(", "), "expense-muted"));
    table(panel, ["Category", "Total"], Object.entries(report.category_totals)
      .map(([category, amount]) => [category, displayAmount(amount)]), heading + " category totals");
  }

  function formatPercent(value) {
    return value == null ? "—" : value + "%";
  }

  function renderComparison(comparison) {
    const panel = section("Month-over-month comparison");
    panel.append(element("p", comparison.summary));
    table(panel, ["Category", "Current", "Previous", "Change", "% change"], [
      ["Grand total", displayAmount(comparison.current_total), displayAmount(comparison.previous_total), displayChange(comparison.delta), formatPercent(comparison.percent_change)],
      ...comparison.categories.map(({category, current, previous, delta, percent_change}) =>
        [category, displayAmount(current), displayAmount(previous), displayChange(delta), formatPercent(percent_change)]),
    ], "Month-over-month totals and changes");
    if (!comparison.openclaw_prompt) return;
    const heading = element("h4", "Optional OpenClaw summary");
    const description = element("p", "Copy the calculated totals into OpenClaw for a written explanation. Nothing is sent automatically.", "expense-muted");
    const prompt = element("textarea", undefined, "expense-prompt");
    prompt.value = comparison.openclaw_prompt;
    prompt.readOnly = true;
    prompt.setAttribute("aria-label", "Prompt for OpenClaw");
    const copy = button("Copy OpenClaw prompt");
    const feedback = element("p", "", "expense-muted");
    feedback.setAttribute("role", "status");
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(prompt.value);
        feedback.textContent = "Prompt copied.";
      } catch {
        prompt.focus();
        prompt.select();
        feedback.textContent = "Prompt selected. Press Ctrl+C or Command+C to copy.";
      }
    });
    panel.append(heading, description, prompt, copy, feedback);
  }

  function display(data, source) {
    results.replaceChildren();
    if (data.status === "needs_review") {
      status.textContent = "Your approval is required before calculating a report.";
      renderReview(data, source);
      return;
    }
    if (data.status !== "ready" || !data.current?.report) throw new Error("The studio did not return a finished expense report.");
    status.textContent = "Expense report ready.";
    renderReport(data.current.report, "Current month report");
    if (data.previous?.report) renderReport(data.previous.report, "Previous month report");
    if (data.comparison) renderComparison(data.comparison);
    else results.append(element("p", "Add a previous-month CSV to see period changes.", "expense-muted"));
  }

  async function runReview(source, message, controller = begin(message)) {
    try {
      const data = await json("/api/expenses/review", controller, source);
      if (request === controller && dialog.open) display(data, source);
    } catch (cause) {
      failed(controller, cause);
    } finally {
      finish(controller);
    }
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (request) return;
    results.replaceChildren();
    const controller = begin("Reading the selected CSV files…");
    try {
      const source = {current_csv: await readFile(current.files[0], periodNames.current)};
      if (previous.files[0]) source.previous_csv = await readFile(previous.files[0], periodNames.previous);
      if (request === controller) await runReview(source, "Reviewing import…", controller);
    } catch (cause) {
      failed(controller, cause);
    } finally {
      finish(controller);
    }
  });
  for (const field of [current, previous]) field.addEventListener("change", () => {
    status.textContent = "";
    error.hidden = true;
    results.replaceChildren();
  });

  sampleButton.addEventListener("click", async () => {
    if (request) return;
    form.reset();
    results.replaceChildren();
    const controller = begin("Loading the sample expenses…");
    try {
      const sample = await json("/api/expenses/sample", controller);
      const source = {current_csv: sample.current_csv};
      if (sample.previous_csv != null) source.previous_csv = sample.previous_csv;
      if (request === controller) await runReview(source, "Reviewing sample expenses…", controller);
    } catch (cause) {
      failed(controller, cause);
    } finally {
      finish(controller);
    }
  });

  opener.addEventListener("click", () => dialog.showModal());
  get("close").addEventListener("click", () => dialog.close());
  dialog.addEventListener("keydown", (event) => event.stopPropagation());
  dialog.addEventListener("close", () => {
    if (request) {
      request.abort();
      finish(request);
    }
    form.reset();
    status.textContent = "";
    error.hidden = true;
    error.textContent = "";
    results.replaceChildren();
    opener.focus();
  });
})();
