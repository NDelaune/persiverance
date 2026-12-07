"""Starter workflows and the deterministic workflow architect."""
from __future__ import annotations

import copy
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

from .catalog import NODE_TYPE_MAP, NODE_TYPES, SAMPLE_EXPENSES


def _node(node_id: str, node_type: str, title: str, x: float, y: float, config: dict[str, Any] | None = None) -> dict[str, Any]:
    base = copy.deepcopy(NODE_TYPE_MAP[node_type]["defaultConfig"])
    base.update(config or {})
    return {"id": node_id, "type": node_type, "title": title, "x": x, "y": y, "config": base}


def _edge(source: str, target: str, source_handle: str = "out", edge_id: str | None = None) -> dict[str, Any]:
    return {"id": edge_id or f"e-{source}-{source_handle}-{target}", "source": source, "target": target, "sourceHandle": source_handle, "targetHandle": "in"}


def expense_workflow() -> dict[str, Any]:
    nodes = [
        _node("trigger-expense", "trigger", "Monthly expense intake", 60, 310, {"objective": "Analyze monthly business expenses and identify credible cost-saving opportunities."}),
        _node("plan-expense", "ai_agent", "Expense planning agent", 332, 205, {
            "role": "Planning agent",
            "objective": "Develop a rigorous expense analysis strategy: baseline the ledger, normalize categories, find anomalies, then propose savings.",
        }),
        _node("data-expense", "data", "Expense data processing", 604, 310, {"dataset": "sample_expenses", "currency": "USD"}),
        _node("verify-expense", "testing", "Verification agent", 876, 205, {
            "expression": "input.get(\"total\", 0) > 0 and len(input.get(\"rows\", [])) >= 5",
            "min_confidence": 0.85,
            "checks": [
                {"label": "Ledger balances", "expression": "input.get(\"total\", 0) > 0"},
                {"label": "Categories were derived", "expression": "len(input.get(\"by_category\", [])) >= 3"},
                {"label": "Savings are evidence-based", "expression": "input.get(\"potential_savings\", 0) >= 0"},
            ],
        }),
        _node("recover-expense", "error_recovery", "Recovery agent", 876, 430, {
            "strategy": "repair_and_retry",
            "max_retries": 2,
        }),
        _node("report-expense", "ai_agent", "Report generator", 1148, 310, {
            "role": "Report generator",
            "objective": "Produce a concise executive report with findings, savings recommendations and assumptions.",
        }),
        _node("memory-expense", "memory", "Business memory", 1420, 205, {
            "operation": "both",
            "scope": "business",
            "query": "expense savings strategy",
            "title": "Expense intelligence run",
            "content_template": "{{input}}",
            "limit": 4,
        }),
        _node("output-expense", "output", "Executive report", 1692, 310, {
            "title": "Monthly expense intelligence report",
            "format": "markdown",
            "filename": "reports/expense-report.md",
            "include_details": True,
        }),
    ]
    edges = [
        _edge("trigger-expense", "plan-expense"),
        _edge("plan-expense", "data-expense"),
        _edge("data-expense", "verify-expense"),
        _edge("verify-expense", "report-expense", "pass"),
        _edge("verify-expense", "recover-expense", "fail"),
        _edge("recover-expense", "report-expense", "recovered"),
        _edge("report-expense", "memory-expense"),
        _edge("memory-expense", "output-expense"),
    ]
    return {
        "id": "wf-expense-demo",
        "name": "Expense Intelligence",
        "description": "Autonomous monthly expense analysis with a verification gate, persistent memory and a cost-saving executive report.",
        "template": "expense",
        "nodes": nodes,
        "edges": edges,
    }



def parallel_expense_workflow() -> dict[str, Any]:
    """Demonstrate opt-in independent checks with a deterministic join."""
    nodes = [
        _node("parallel-start", "trigger", "Monthly expense intake", 60, 235),
        _node("parallel-data", "data", "Load synthetic expenses", 332, 235, {
            "dataset": "sample_expenses", "currency": "USD",
        }),
        _node("parallel-trend", "testing", "Spending baseline", 604, 100, {
            "parallel": True,
            "expression": 'input.get("total", 0) > 0 and len(input.get("by_category", [])) >= 3',
            "checks": [],
        }),
        _node("parallel-policy", "testing", "Ledger quality", 604, 370, {
            "parallel": True,
            "expression": 'len(input.get("rows", [])) >= 5 and input.get("potential_savings", -1) >= 0',
            "checks": [],
        }),
        _node("parallel-verify", "testing", "Verify both check results", 876, 235, {
            "expression": 'input.get("parallel_checks", {}).get("parallel-trend", {}).get("passed", False) and input.get("parallel_checks", {}).get("parallel-policy", {}).get("passed", False)',
            "checks": [],
        }),
        _node("parallel-report", "output", "Verified expense summary", 1148, 235, {
            "title": "Parallel expense checks",
            "format": "markdown",
            "filename": "",
        }),
    ]
    return {
        "id": "wf-parallel-expense-demo",
        "name": "Parallel Expense Checks",
        "description": "Run two read-only checks on the synthetic ledger and verify both results before reporting.",
        "template": "parallel-expense",
        "nodes": nodes,
        "edges": [
            _edge("parallel-start", "parallel-data"),
            _edge("parallel-data", "parallel-trend"),
            _edge("parallel-data", "parallel-policy"),
            _edge("parallel-trend", "parallel-verify", "pass"),
            _edge("parallel-policy", "parallel-verify", "pass"),
            _edge("parallel-verify", "parallel-report", "pass"),
        ],
    }


def invoice_workflow() -> dict[str, Any]:
    nodes = [
        _node("trigger-invoice", "trigger", "Overdue invoice trigger", 60, 300, {
            "objective": "Recover overdue invoices without damaging customer relationships.",
            "payload": {"invoice_id": "INV-2048", "customer": "Harbor & Co.", "amount": 12400, "days_overdue": 18},
        }),
        _node("plan-invoice", "ai_agent", "Collections strategist", 332, 200, {
            "role": "Collections strategist",
            "objective": "Assess invoice risk, choose a respectful outreach sequence and identify approval thresholds.",
        }),
        _node("risk-invoice", "code", "Risk score", 604, 200, {
            "expression": "min(100, round(input.get(\"amount\", 0) / 200 + input.get(\"days_overdue\", 0) * 2))",
        }),
        _node("decision-invoice", "decision", "High-value account?", 876, 200, {
            "expression": "input.get(\"amount\", 0) > 5000",
            "true_label": "Manager approval",
            "false_label": "Automated reminder",
        }),
        _node("approve-invoice", "human_approval", "Approve outreach", 1148, 100, {
            "prompt": "Approve a manager-level outreach plan for this high-value overdue invoice?",
            "timeout_seconds": 300,
            "auto_approve": False,
        }),
        _node("memory-invoice", "memory", "Reminder policy", 1148, 390, {
            "operation": "retrieve",
            "scope": "business",
            "query": "invoice reminder tone and policy",
            "limit": 3,
        }),
        _node("output-invoice", "output", "Collections action", 1448, 260, {
            "title": "Invoice recovery action plan",
            "format": "markdown",
            "filename": "reports/invoice-action.md",
            "include_details": True,
        }),
    ]
    edges = [
        _edge("trigger-invoice", "plan-invoice"),
        _edge("plan-invoice", "risk-invoice"),
        _edge("risk-invoice", "decision-invoice"),
        _edge("decision-invoice", "approve-invoice", "true"),
        _edge("decision-invoice", "memory-invoice", "false"),
        _edge("approve-invoice", "output-invoice", "approved"),
        _edge("memory-invoice", "output-invoice"),
    ]
    return {
        "id": "wf-invoice-demo",
        "name": "Invoice Recovery",
        "description": "Risk-aware collections workflow with a branch, human approval and policy memory.",
        "template": "invoice",
        "nodes": nodes,
        "edges": edges,
    }


def customer_workflow() -> dict[str, Any]:
    nodes = [
        _node("trigger-customer", "trigger", "Customer signal intake", 60, 300, {
            "objective": "Understand why strategic accounts are at risk and propose a retention plan.",
            "payload": {"account": "Meridian Labs", "arr": 84000, "health_score": 58, "open_tickets": 4},
        }),
        _node("plan-customer", "ai_agent", "Retention analyst", 332, 200, {
            "role": "Retention analyst",
            "objective": "Separate symptoms from root causes, identify evidence gaps and design a measurable retention plan.",
        }),
        _node("research-customer", "research", "Account research", 604, 300, {
            "query": "What internal knowledge do we have about this account and similar churn risks?",
            "use_memory": True,
            "use_local_ai": True,
        }),
        _node("analytics-customer", "analytics", "Risk analytics", 876, 200, {
            "metric": "health_score",
            "chart_type": "bar",
            "group_by": "by_category",
        }),
        _node("decision-customer", "decision", "Immediate outreach?", 1148, 200, {
            "expression": "input.get(\"health_score\", 100) < 65 or input.get(\"open_tickets\", 0) > 3",
            "true_label": "Escalate",
            "false_label": "Monitor",
        }),
        _node("agent-customer", "ai_agent", "Retention planner", 1420, 100, {
            "role": "Retention planner",
            "objective": "Create a 30-day save plan with owner, actions and leading indicators.",
        }),
        _node("memory-customer", "memory", "Account memory", 1420, 390, {
            "operation": "both",
            "scope": "business",
            "query": "account health retention",
            "title": "Retention analysis",
            "content_template": "{{input}}",
            "limit": 4,
        }),
        _node("output-customer", "output", "Retention brief", 1700, 260, {
            "title": "Strategic account retention brief",
            "format": "markdown",
            "filename": "reports/retention-brief.md",
            "include_details": True,
        }),
    ]
    edges = [
        _edge("trigger-customer", "plan-customer"),
        _edge("plan-customer", "research-customer"),
        _edge("research-customer", "analytics-customer"),
        _edge("analytics-customer", "decision-customer"),
        _edge("decision-customer", "agent-customer", "true"),
        _edge("decision-customer", "memory-customer", "false"),
        _edge("agent-customer", "output-customer"),
        _edge("memory-customer", "output-customer"),
    ]
    return {
        "id": "wf-customer-demo",
        "name": "Customer Retention Triage",
        "description": "Research-backed account triage with analytics, branching and persistent business memory.",
        "template": "customer",
        "nodes": nodes,
        "edges": edges,
    }


def blank_workflow() -> dict[str, Any]:
    return {
        "id": f"wf-{uuid.uuid4().hex[:10]}",
        "name": "Untitled workflow",
        "description": "A blank Perseverance canvas.",
        "template": "blank",
        "nodes": [_node("trigger-1", "trigger", "Start", 160, 280, {"objective": "Describe the business objective this workflow should achieve."})],
        "edges": [],
    }


BUILDERS: dict[str, Callable[[], dict[str, Any]]] = {
    "expense": expense_workflow,
    "parallel-expense": parallel_expense_workflow,
    "invoice": invoice_workflow,
    "customer": customer_workflow,
    "blank": blank_workflow,
}

TEMPLATE_META = [
    {"id": "expense", "name": "Expense Intelligence", "description": "Plan, analyze, verify and write a monthly cost-saving report.", "tag": "Finance", "accent": "#5eead4", "nodes": 8},
    {"id": "parallel-expense", "name": "Parallel Expense Checks", "description": "Run two independent read-only check nodes and verify both before reporting.", "tag": "Reliability", "accent": "#34d399", "nodes": 6},
    {"id": "invoice", "name": "Invoice Recovery", "description": "Risk-score overdue invoices and route high-value accounts to approval.", "tag": "Operations", "accent": "#f5c451", "nodes": 7},
    {"id": "customer", "name": "Customer Retention Triage", "description": "Blend account research, analytics and memory into a save plan.", "tag": "Revenue", "accent": "#c4b5fd", "nodes": 8},
    {"id": "blank", "name": "Blank canvas", "description": "Start from a single trigger and build your own system.", "tag": "Custom", "accent": "#94a3b8", "nodes": 1},
]


def instantiate(template_id: str) -> dict[str, Any]:
    builder = BUILDERS.get(template_id)
    if not builder:
        raise KeyError(f"Unknown template: {template_id}")
    workflow = builder()
    workflow["id"] = f"wf-{uuid.uuid4().hex[:10]}"
    return workflow


def _generic_workflow(objective: str, industry: str) -> dict[str, Any]:
    suffix = uuid.uuid4().hex[:6]
    prefix = f"arc-{suffix}"
    nodes = [
        _node(f"{prefix}-trigger", "trigger", "Objective intake", 60, 300, {"objective": objective, "payload": {"industry": industry}}),
        _node(f"{prefix}-plan", "ai_agent", "Workflow architect", 332, 200, {"role": "Planning agent", "objective": f"Decompose this objective into verifiable steps: {objective}"}),
        _node(f"{prefix}-research", "research", "Context research", 604, 300, {"query": objective, "use_memory": True, "use_local_ai": True}),
        _node(f"{prefix}-analysis", "ai_agent", "Analysis agent", 876, 200, {"role": "Business analyst agent", "objective": f"Analyze evidence for: {objective}"}),
        _node(f"{prefix}-verify", "testing", "Quality gate", 1148, 300, {"expression": "len(str(input.get(\"analysis\", input.get(\"text\", input)))) > 40", "min_confidence": 0.7, "checks": []}),
        _node(f"{prefix}-recovery", "error_recovery", "Recovery agent", 1420, 440, {"strategy": "repair_and_retry", "max_retries": 2}),
        _node(f"{prefix}-report", "ai_agent", "Report generator", 1420, 160, {"role": "Report generator", "objective": "Write a decision-ready report with evidence, assumptions and next actions."}),
        _node(f"{prefix}-memory", "memory", "Business memory", 1692, 160, {"operation": "both", "scope": "business", "query": objective, "title": f"{industry} objective memory", "content_template": "{{input}}", "limit": 4}),
        _node(f"{prefix}-output", "output", "Decision brief", 1964, 280, {"title": "Autonomous decision brief", "format": "markdown", "filename": "reports/decision-brief.md", "include_details": True}),
    ]
    edges = [
        _edge(f"{prefix}-trigger", f"{prefix}-plan"),
        _edge(f"{prefix}-plan", f"{prefix}-research"),
        _edge(f"{prefix}-research", f"{prefix}-analysis"),
        _edge(f"{prefix}-analysis", f"{prefix}-verify"),
        _edge(f"{prefix}-verify", f"{prefix}-report", "pass"),
        _edge(f"{prefix}-verify", f"{prefix}-recovery", "fail"),
        _edge(f"{prefix}-report", f"{prefix}-memory"),
        _edge(f"{prefix}-memory", f"{prefix}-output"),
        _edge(f"{prefix}-recovery", f"{prefix}-output", "recovered"),
    ]
    return {
        "id": f"wf-{uuid.uuid4().hex[:10]}",
        "name": objective[:60].strip().rstrip(".") or "Autonomous workflow",
        "description": f"AI-assembled workflow for {industry.lower()} objective: {objective}",
        "template": "architect",
        "nodes": nodes,
        "edges": edges,
    }


def architect_workflow(objective: str, industry: str = "Business operations") -> dict[str, Any]:
    """Build a safe starter workflow from an objective using deterministic rules.

    When Ollama is available the caller can layer model-generated guidance on top,
    but the graph itself is always assembled from validated node contracts.
    """
    objective = (objective or "Improve a core business process").strip()[:500]
    industry = (industry or "Business operations").strip()[:80]
    text = objective.lower()
    if any(word in text for word in ["expense", "spend", "cost", "budget", "finance", "saving"]):
        workflow = expense_workflow()
        workflow["id"] = f"wf-{uuid.uuid4().hex[:10]}"
        workflow["name"] = objective[:58].rstrip(".")
        workflow["template"] = "architect"
        workflow["description"] = f"Architect-generated finance workflow for: {objective}"
        workflow["nodes"][0]["config"]["objective"] = objective
        workflow["nodes"][4]["config"]["objective"] = objective
        workflow["nodes"][-1]["config"]["title"] = objective[:80]
        return workflow
    if any(word in text for word in ["invoice", "receivable", "collection", "cash", "payment"]):
        workflow = invoice_workflow()
        workflow["id"] = f"wf-{uuid.uuid4().hex[:10]}"
        workflow["name"] = objective[:58].rstrip(".")
        workflow["template"] = "architect"
        workflow["description"] = f"Architect-generated collections workflow for: {objective}"
        workflow["nodes"][0]["config"]["objective"] = objective
        return workflow
    if any(word in text for word in ["customer", "churn", "retention", "account", "satisfaction"]):
        workflow = customer_workflow()
        workflow["id"] = f"wf-{uuid.uuid4().hex[:10]}"
        workflow["name"] = objective[:58].rstrip(".")
        workflow["template"] = "architect"
        workflow["description"] = f"Architect-generated retention workflow for: {objective}"
        workflow["nodes"][0]["config"]["objective"] = objective
        return workflow
    return _generic_workflow(objective, industry)


def catalog() -> dict[str, Any]:
    return {
        "nodeTypes": NODE_TYPES,
        "templates": TEMPLATE_META,
        "sampleExpenses": SAMPLE_EXPENSES,
        "version": "1.0.0",
        "generatedAt": datetime.now(timezone.utc).isoformat(),
    }
