"""Static workflow review: structural checks, branch coverage and a readiness score."""
from __future__ import annotations

from typing import Any

from .catalog import NODE_TYPE_MAP
from .security import ValidationError, validate_workflow


def _check(check_id: str, label: str, status: str, detail: str) -> dict[str, str]:
    return {"id": check_id, "label": label, "status": status, "detail": detail}


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    return f"{count} {singular if count == 1 else (plural or singular + 's')}"


def _grade(score: int) -> str:
    if score >= 97:
        return "A+"
    if score >= 92:
        return "A"
    if score >= 85:
        return "B+"
    if score >= 78:
        return "B"
    if score >= 70:
        return "C+"
    if score >= 60:
        return "C"
    return "D"


def audit_workflow(workflow: dict[str, Any]) -> dict[str, Any]:
    """Review a workflow without executing it. Never raises on malformed graphs."""
    raw_nodes = workflow.get("nodes") if isinstance(workflow, dict) else []
    raw_edges = workflow.get("edges") if isinstance(workflow, dict) else []
    nodes = [item for item in (raw_nodes or []) if isinstance(item, dict) and item.get("id")]
    node_by_id = {str(item["id"]): item for item in nodes}
    edges = [
        item for item in (raw_edges or [])
        if isinstance(item, dict) and str(item.get("source")) in node_by_id and str(item.get("target")) in node_by_id
    ]

    validation_error = ""
    try:
        validate_workflow(workflow if isinstance(workflow, dict) else {})
    except (ValidationError, ValueError, TypeError) as exc:
        validation_error = str(exc)

    incoming: dict[str, list[dict[str, Any]]] = {node_id: [] for node_id in node_by_id}
    outgoing: dict[str, list[dict[str, Any]]] = {node_id: [] for node_id in node_by_id}
    for edge in edges:
        source = str(edge["source"])
        target = str(edge["target"])
        outgoing[source].append(edge)
        incoming[target].append(edge)

    triggers = [item for item in nodes if item.get("type") == "trigger"]
    outputs = [item for item in nodes if item.get("type") == "output"]
    tests = [item for item in nodes if item.get("type") == "testing"]
    approvals = [item for item in nodes if item.get("type") == "human_approval"]

    reachable: set[str] = set()
    if triggers:
        stack = [str(item["id"]) for item in triggers]
        while stack:
            current = stack.pop()
            if current in reachable:
                continue
            reachable.add(current)
            stack.extend(str(edge["target"]) for edge in outgoing.get(current, []))

    unreachable = [item for item in nodes if triggers and str(item["id"]) not in reachable]
    disconnected = [
        item for item in nodes
        if item.get("type") != "trigger" and not incoming.get(str(item["id"]))
    ]
    dead_ends = [
        item for item in nodes
        if item.get("type") != "output" and not outgoing.get(str(item["id"]))
    ]

    branch_gaps: list[str] = []
    for item in nodes:
        node_type = str(item.get("type") or "")
        meta = NODE_TYPE_MAP.get(node_type) or {}
        ports = (meta.get("ports") or {}).get("out") or []
        if len(ports) < 2:
            continue
        wired = {str(edge.get("sourceHandle") or "out") for edge in outgoing.get(str(item["id"]), [])}
        for port in ports:
            handle = str(port.get("id") or "out")
            if handle not in wired:
                branch_gaps.append(f"{item.get('title') or node_type} · {port.get('label') or handle}")

    checks: list[dict[str, str]] = []
    score = 100

    if validation_error:
        checks.append(_check("structure", "Graph structure", "fail", validation_error))
        score -= 50
    else:
        checks.append(_check("structure", "Graph structure", "pass", f"{_plural(len(nodes), 'node')} · {_plural(len(edges), 'link')} — schema valid"))

    if not triggers:
        checks.append(_check("trigger", "Entry point", "fail", "No trigger node. The workflow cannot start."))
        score -= 25
    elif len(triggers) > 1:
        checks.append(_check("trigger", "Entry point", "warn", f"{len(triggers)} triggers found. Confirm each entry point is intentional."))
        score -= 4
    else:
        checks.append(_check("trigger", "Entry point", "pass", "A trigger defines how the workflow starts."))

    if outputs:
        checks.append(_check("output", "Delivery point", "pass", f"{_plural(len(outputs), 'output node')} will deliver the result."))
    else:
        checks.append(_check("output", "Delivery point", "fail", "No output node. The run has nowhere to deliver its result."))
        score -= 18

    if triggers and unreachable:
        checks.append(_check("reachability", "Reachability", "warn", f"{_plural(len(unreachable), 'node')} cannot be reached from the trigger: " + ", ".join(str(item.get('title')) for item in unreachable[:4]) + ("…" if len(unreachable) > 4 else "")))
        score -= min(24, len(unreachable) * 8)
    elif triggers:
        checks.append(_check("reachability", "Reachability", "pass", "Every node is reachable from the trigger."))

    if disconnected:
        checks.append(_check("connections", "Connections", "warn", f"{_plural(len(disconnected), 'node')} has no incoming link: " + ", ".join(str(item.get('title')) for item in disconnected[:4])))
        score -= min(18, len(disconnected) * 6)
    else:
        checks.append(_check("connections", "Connections", "pass", "No orphaned nodes."))

    if branch_gaps:
        checks.append(_check("branches", "Branch coverage", "warn", f"Unwired branch handles: " + ", ".join(branch_gaps[:6]) + ("…" if len(branch_gaps) > 6 else "")))
        score -= min(16, len(branch_gaps) * 4)
    else:
        checks.append(_check("branches", "Branch coverage", "pass", "Every declared branch has a destination."))

    if dead_ends:
        checks.append(_check("dead_ends", "Flow completion", "warn", f"{_plural(len(dead_ends), 'non-output node')} has no outgoing link: " + ", ".join(str(item.get('title')) for item in dead_ends[:4])))
        score -= min(12, len(dead_ends) * 3)
    else:
        checks.append(_check("dead_ends", "Flow completion", "pass", "The graph has no dead ends."))

    if tests:
        checks.append(_check("verification", "Verification", "pass", f"{_plural(len(tests), 'verification gate')} will check evidence before delivery."))
    else:
        checks.append(_check("verification", "Verification", "info", "No verification gate. Consider adding a Testing node before delivery."))
        score -= 5

    if approvals:
        checks.append(_check("approval", "Human checkpoint", "pass", f"{_plural(len(approvals), 'approval gate')} keeps a human in control."))
    else:
        checks.append(_check("approval", "Human checkpoint", "info", "No human approval gate. Add one for consequential actions."))

    score = max(0, min(100, score))
    grade = _grade(score)
    if validation_error:
        summary = "This graph is not runnable yet. Resolve the structural error first."
    elif score >= 92:
        summary = "Production-minded structure. The graph is ready for a supervised run."
    elif score >= 78:
        summary = "Ready to run with minor cautions. Review the warnings before publishing."
    else:
        summary = "The graph needs work before it can be trusted unsupervised."

    return {
        "score": score,
        "grade": grade,
        "summary": summary,
        "checks": checks,
        "metrics": {
            "nodes": len(nodes),
            "edges": len(edges),
            "triggers": len(triggers),
            "outputs": len(outputs),
            "reachable": len(reachable),
            "unreachable": len(unreachable),
            "dead_ends": len(dead_ends),
            "branch_gaps": len(branch_gaps),
            "approvals": len(approvals),
        },
    }
