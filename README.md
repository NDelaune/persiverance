# Project Perseverance

**An autonomous workflow studio for business problems.** Visually assemble planning agents, data steps, verification gates, recovery paths, human checkpoints, memory and reports — then run the whole graph locally and watch every decision. It recovers from interruptions, remembers what it learned, and keeps the human in control at the moments that matter.

> **Status: v1.0 local workflow studio.** The builder, validated DAG runtime, persistence, recovery loop, approvals, version history, graph audit and reporting are implemented. The AI planning agent uses a local model when available and falls back deterministically; graph assembly and validation stay deterministic. This is a single-user local product, not a hardened multi-tenant service.

---

## See it in 30 seconds

```bash
python run.py
```

Python 3.11+ and a browser. No packages to install. The launcher opens the studio and stores everything in `data/`.

1. The **Expense Intelligence** workflow opens automatically.
2. Press **Run workflow** (or `Ctrl+Enter`).
3. Watch the execution log as each node validates, retries and reports.
4. When the run finishes, open the generated **Monthly Expense Intelligence — January 2025** report.

Expected evidence from the seeded demo:

| Signal | Value |
| --- | --- |
| Transactions processed | 25 |
| Total spend | `$15,020.12` |
| Identified monthly savings | `$1,361.17` |
| Annualized savings | `$16,334.04` |
| Categories | 8 |

---

## Import expenses in the studio

1. Open the studio and select **Import Expenses**.
2. Choose **Open Sample** to see both periods, or pick your current month's CSV and optionally a previous-month CSV. Each UTF-8 CSV needs `id,category,amount` columns and must be no larger than 256 KiB. Enter USD amounts without a currency symbol. Label the periods by selecting the right file for each; dates aren't inferred from the rows.
3. If a transaction ID has differing amounts or categories within one file, choose the row to keep and apply the approvals. Identical duplicates are skipped automatically; totals stay hidden while any conflict is unresolved.
4. Review exact totals and category changes. New or removed categories are treated as zero in the missing period. Percentages are omitted when the prior amount is zero or negative. Use **Copy OpenClaw prompt** if you'd like a narrative using the already-calculated totals. This copies aggregate values and category labels for your review; it does not send them automatically.

The current sample contains **5 unique expenses**, **2 duplicate rows**, and **$90.75 in spending**, up **$1.75** from the previous sample. The import and approvals are scoped to the open dialog: neither the raw CSVs nor the choices are saved to the workflow history or sent to a model. The existing seeded Expense Intelligence workflow is separate and unchanged.

---

## Local CSV expense report

Run the practice report from the repository root with Python 3.11 or later:

```powershell
python scripts/expense_csv.py examples/sample-expenses.csv
```

On Windows, use `py -3` in place of `python` if that's how you launch Python. To save the Markdown report, add `--output expense-report.md`. The script refuses to overwrite an existing file. Use `--format json` to get totals suitable for passing to a local reporting agent.

The CSV needs `id`, `category`, and `amount` columns. The sample has **7 rows, 5 unique expenses, and $90.75 in total spending**. IDs `E01` and `E04` are duplicates. The script keeps the first occurrence of each ID and does the arithmetic with exact decimals. Use OpenClaw to summarize the verified numbers, not to recalculate them.

This is a separate command-line workflow; it doesn't change the studio's seeded Expense Intelligence demo. For spreadsheet work, see the [Windows LibreOffice connector guide](docs/libreoffice.md).

---

## The problem this explores

Most business automation still requires someone to translate a process into code, wire brittle integrations, and discover failure modes in production. The result is automation that only works on the happy path, forgets context between runs, and gives operators no meaningful place to intervene.

Perseverance treats a workflow as a **typed, validated dependency graph** rather than a pile of prompts. Every step has a contract, every branch is explicit, every run emits an audit trail, and recovery is part of the graph — not an afterthought.

### The prototype flow

```text
Business problem
      ↓
AI planning agent
      ↓
Data processing
      ↓
Verification agent ── fail ──→ Recovery agent ──┐
      ↓ pass                                    │
Report generator ←───────────────────────────────┘
      ↓
Persistent business memory
      ↓
Executive report
```

The seeded expense workflow adds the recovery branch explicitly. The verification gate emits `pass` or `fail`; the recovery agent emits `recovered` or `escalate`; the report stage accepts either a verified path or a recovered path.

---

## What is in the slice

### Visual studio

- Drag-and-drop canvas with pan, wheel zoom, fit-to-view and a live minimap you can click or drag to navigate.
- `Ctrl/Cmd+K` command palette for nodes, workflows and actions; double-click the canvas for a quick-add popover at that exact point.
- 15 node types in a searchable library, with automatic DAG layout (`Ctrl+Shift+L`).
- Typed ports and branch handles (`true`/`false`, `pass`/`fail`, `approved`/`rejected`, `recovered`/`escalate`).
- Node inspector generated from the node catalog — text, JSON, number, select and toggle fields — plus structured node-output inspection.
- Edge inspector for branch semantics and deletion.
- Undo/redo, duplicate, multi-input merge, keyboard shortcuts and autosave.
- Workflow actions menu: save checkpoint, export/import JSON, duplicate, delete, version history and graph review.
- Version history with restorable checkpoints; static audit with a readiness score, grade and specific structural warnings.
- Run console with execution log, live node status, metrics and generated output.
- Modals for templates, AI Architect, run history, business memory and full reports.

### Runtime

| Node | Purpose |
| --- | --- |
| **Trigger** | Starts a run from an objective or event payload. |
| **AI model** | Direct model call with deterministic fallback. |
| **AI agent** | Structured planning and report commentary from the local model, with deterministic fallback. |
| **Data** | Normalizes the sample ledger into rows, categories and savings. |
| **Memory** | Stores or retrieves durable business knowledge. |
| **Decision** | Evaluates a safe expression and routes `true`/`false`. |
| **Code** | Sandboxed expression evaluation with no `exec`/`eval`. |
| **File** | Reads or writes inside `data/files` only. |
| **Research** | Searches memory and optionally local AI for context. |
| **Loop** | Repeats a bounded operation over a collection. |
| **Testing** | Runs checks and emits `pass`/`fail` with confidence. |
| **Error recovery** | Diagnoses a failure, repairs and retries, or escalates. |
| **Human approval** | Pauses the run until a person approves or rejects. |
| **Analytics** | Groups metrics into a chart-ready series. |
| **Output** | Produces the durable Markdown report and metrics. |

Runtime guarantees:

- Cycles, duplicate edges and dangling references are rejected before execution.
- A run only visits branches activated by upstream handles; unreachable nodes are marked `skipped`.
- Nodes retry according to their `max_retries`, and failures produce human-readable events.
- A failed verification can route to recovery instead of aborting the graph.
- Human approval parks the run without holding a worker thread and resumes from a saved checkpoint.
- Every run, event, approval and memory is persisted in SQLite.
- Node state is sanitized before persistence — internal timing keys never leak into the API.

### Workflow engineering

The studio treats a workflow as a product, not a throwaway diagram:

- **Command-first creation.** Search every node, switch workflows, run the graph, open version history and trigger maintenance from one palette.
- **Graph intelligence.** The audit checks schema validity, trigger and output presence, reachability, orphaned nodes, branch coverage, dead ends, verification and human checkpoints. It returns a 0–100 score, a letter grade and actionable findings.
- **Recoverable history.** Autosaves are throttled; explicit checkpoints always create a version. The latest 50 versions per workflow are retained. Restoring one first checkpoints the current graph, then writes the restored graph as another version, so nothing is erased.
- **Portable workflows.** Export a versioned JSON envelope and import it on another machine. Imports are revalidated before they reach SQLite.
- **Safe maintenance.** Duplicate, delete and restore actions use explicit confirmation, and an active run blocks destructive edits.

### AI Architect

Describe an outcome, choose an industry and get a validated graph with a trigger, agents, research, verification, recovery, memory and output. The planning agent asks the local model for strict JSON and falls back to deterministic domain routing when the model is unavailable or returns an unusable plan. The graph is then assembled from known-valid node contracts and passed through the same validation layer as any hand-built workflow.

### Human-in-the-loop

The invoice template pauses at a manager approval checkpoint. The modal shows the prompt, run, workflow and objective; approving or rejecting resumes the worker and records the decision and note in the audit trail. The run can also be cancelled from the checkpoint.

### Persistent memory

Memory scopes (`business`, `finance`, `customer`, `operations`, `research`) are searched by token overlap, not just recency. The memory modal supports search, manual notes and deletion. Agent and research nodes can read from the same store.

---

## Architecture

```text
run.py
  └── backend/server.py          stdlib ThreadingHTTPServer + JSON API
        ├── backend/templates.py  demo graphs + AI/deterministic architect
        ├── backend/audit.py      structural graph review, branch coverage, readiness score
        ├── backend/store.py      SQLite: workflows, versions, runs, events, memories, approvals
        ├── backend/engine.py     validated DAG runtime, 15 handlers, retries, recovery
        │     ├── backend/reporting.py  deterministic analysis + Markdown reports
        │     ├── backend/security.py   AST sandbox, template rendering, path safety
        │     └── backend/llm.py        optional Ollama client with strict model selection
        └── frontend/              vanilla HTML/CSS/JS canvas studio (no build step)
```

### Why the stack is intentionally small

The environment had no FastAPI, React or npm build chain available. The project uses only the Python standard library and browser-native modules. That constraint is visible in the architecture: the graph engine, HTTP API, SQLite persistence, expression sandbox and canvas are all first-class and inspectable, with no framework hiding the behavior.

---

## Quickstart

```bash
python run.py                     # http://127.0.0.1:8787 (or the next free port)
python run.py --port 8788         # another port
python run.py --no-open           # do not open a browser
python run.py --data-dir ./my-data
```

### Local AI

Ollama is optional. Without it, every node still runs deterministically and the demo is fully functional. With a small local model, AI agent nodes produce structured plans and report commentary.

```bash
ollama pull qwen2.5:7b          # ~4.7 GB download
ollama serve
python run.py
```

Configuration:

```bash
OLLAMA_HOST=http://127.0.0.1:11434
OLLAMA_MODEL=qwen2.5:7b
```

Leave a node's **Model** field blank to auto-select the configured model. Legacy `llama3.2` node settings are migrated to auto-select on startup.

What the model actually does:

- The planning agent returns strict JSON with an evidence-led analysis and concrete steps.
- Report agents receive the audited deterministic metrics and recommendations, then add a clearly labelled **Agent commentary** section.
- Metrics, verification, recovery, branch routing and approvals remain Python logic. The model cannot rewrite the graph or override a failed gate.

Perseverance never silently substitutes a huge installed model. If no small configured model is available, it reports the missing model and falls back instead of starting a 27B/65B generation behind a spinner. A 7B Q4 model needs roughly 8–12 GB of available RAM (or VRAM) and is intended for short synchronous calls, not open-ended agent loops.

---

## Reliable runs: approvals, Test & Replay, and parallel checks

- **Restart-safe approvals.** Try **Invoice Recovery**. When the run pauses for approval, stop and restart the studio using the same data folder. In **Run History**, open the waiting run and choose Approve or Reject before the original deadline. The same run resumes its saved workflow and inputs without rerunning earlier nodes. Only one studio server can open a data folder at a time. If a process is interrupted *after* it claims an approval, the run is marked interrupted rather than automatically repeating possible side effects. Do not delete the data folder or its SQLite database if you want to keep pending runs.
- **Test & Replay.** Open the desired workflow, save any edits, and select **Test & Replay**. Enter a sample objective and optional assertions, such as `{"status":"completed","metrics":{"transactions":25}}` for the Expense Intelligence template. A fixture pins the saved graph when created. A replay pins the graph, objective, and approval decisions of the original run, even if the workflow was edited later. Replays compare offline results with the original. Both use temporary files and memory, make no model calls, and cannot alter the original run or its files. Missing file inputs or live model outputs may differ; inspect the result rather than treating a dry replay as a retry. Runs recorded before snapshot support cannot be replayed.
- **Bounded parallel checks.** Try **Templates → Parallel Expense Checks** for two independent, read-only Testing nodes followed by one verification node. Opt in on each Testing node with **Allow parallel checks** and connect both directly to the same upstream stage. Use `input` for the checks; expressions that reference `outputs` stay serial. No more than two eligible ready checks run at once per workflow, and results commit in queue order. A join can read both verification results by incoming node ID in `input.get("parallel_checks", {})`. The execution log includes batch timing; lightweight checks may not speed up, and model calls aren't parallelized by this feature.

---

## Tests

```bash
python -m pytest tests -q -p no:cacheprovider
```

Tests cover the CSV report, runtime, recovery, memory, sandbox, architect validity, cycle rejection, legacy model migration, the HTTP contract, template CRUD, version capture/restore, audit scoring, import/checkpoint/restore APIs, an end-to-end expense run, a human approval pause/resume cycle and a local Qwen planning/report integration test. The model test skips cleanly when Ollama or `qwen2.5:7b` is unavailable.

---

## API

| Method | Route | Purpose |
| --- | --- | --- |
| `GET` | `/api/health` | Version, uptime, stats, Ollama status, active runs. |
| `GET` | `/api/catalog` | Node type contracts and default configs. |
| `GET` | `/api/templates` | Template gallery metadata. |
| `GET` | `/api/expenses/sample` | Synthetic current and previous CSVs. |
| `POST` | `/api/expenses/review` | Validate CSVs, review selected conflict rows, and compare the verified period totals. |
| `GET` | `/api/workflows` | Workflow summaries. |
| `GET` | `/api/workflows/{id}` | Full graph. |
| `POST` | `/api/workflows` | Create from `{template_id, name?}`. |
| `PUT` | `/api/workflows/{id}` | Save graph `{workflow, checkpoint?, reason?}`. |
| `POST` | `/api/workflows/import` | Import `{workflow, name?}` after validation. |
| `POST` | `/api/workflows/{id}/checkpoint` | Create an explicit version. |
| `GET` | `/api/workflows/{id}/versions` | Latest checkpoints. |
| `GET`/`POST` | `/api/workflows/{id}/fixtures` | List or save immutable offline evaluation fixtures. |
| `POST` | `/api/fixtures/{id}/run` | Evaluate a saved fixture in isolation. |
| `GET` | `/api/workflows/{id}/evaluations` | Recent evaluation and replay results. |
| `POST` | `/api/runs/{id}/replay` | Compare an offline replay with a terminal run and its pinned snapshot. |
| `POST` | `/api/workflows/{id}/versions/{version}/restore` | Restore a checkpoint. |
| `GET` | `/api/workflows/{id}/audit` | Structural review and readiness score. |
| `POST` | `/api/workflows/{id}/duplicate` | Clone a workflow. |
| `DELETE` | `/api/workflows/{id}` | Delete a workflow and its versions. |
| `POST` | `/api/workflows/{id}/run` | Start a run (202). |
| `GET` | `/api/runs?limit=` | Recent runs. |
| `GET` | `/api/runs/{id}?after=` | Run state, events and node states. |
| `POST` | `/api/runs/{id}/cancel` | Request cancellation. |
| `GET` | `/api/approvals?status=pending` | Pending checkpoints. |
| `POST` | `/api/approvals/{id}/decide` | `{decision, note}`. |
| `GET`/`POST` | `/api/memories` | Search/list or store memory. |
| `POST` | `/api/architect` | `{objective, industry?, name?}` → validated graph. |

---

## Safety and constraints

- Expressions use an AST whitelist. No `eval`, `exec`, imports or filesystem builtins.
- File nodes resolve inside `data/files`; path traversal is rejected.
- Request bodies are capped at 4 MB.
- API responses are `no-store`; static serving rejects traversal.
- Workflows are capped at 120 nodes and 300 edges.
- The server binds to loopback by default. It is a local studio, not a public service.

## Deliberate limitations

- **Single-user local prototype.** There is no authentication, tenancy, rate limiting or TLS.
- **SQLite and in-process background threads.** Fine for a desktop studio; a production deployment needs a queue and durable workers.
- **Bounded AI planning.** The model can propose a plan and commentary, but it cannot invent arbitrary graph shapes or bypass validation, gates or approvals.
- **The sample expense data is static.** The data node demonstrates normalization and analysis, not connector management.
- **Reports are Markdown.** Plotly-style interactive charts are represented as chart-ready analytics series.

## What comes next

1. Let the architect propose novel graphs, then validate, simulate and repair them before a user sees the result.
2. Add connectors and credential handling for real ledgers, CRMs and spreadsheets.
3. Add workflow evaluation: replay fixtures, regression checks and cost/latency budgets.
4. Add a durable queue, authentication and audit export for team deployment.
5. Turn memory into retrieval with embeddings and explicit provenance.

The long-term idea is unchanged: the operator states the outcome, and the system constructs, tests, repairs and improves the workflow — while the graph, the evidence and the human checkpoints stay visible.
