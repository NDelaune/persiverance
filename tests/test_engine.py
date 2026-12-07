"""Engine tests for Project Perseverance."""
from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path

import pytest

from backend.audit import audit_workflow
from backend.engine import WorkflowEngine
from backend.llm import OllamaClient
from backend.security import UnsafeExpression, safe_eval, validate_workflow
from backend.store import Store
from backend.templates import architect_workflow, expense_workflow


@pytest.fixture()
def project():
    root = Path("tests/_runs") / uuid.uuid4().hex
    root.mkdir(parents=True)
    try:
        yield Store(root / "perseverance.db"), root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def run_workflow(store, tmp_path, workflow, objective=""):
    run = store.create_run(workflow["id"], workflow["name"], objective or "test objective")
    engine = WorkflowEngine(store, OllamaClient(), tmp_path)
    return engine.execute(run["id"], workflow)


def test_expense_demo_completes_with_report(project):
    store, tmp_path = project
    workflow = store.get_workflow("wf-expense-demo")
    result = run_workflow(store, tmp_path, workflow)
    assert result["status"] == "completed"
    assert result["metrics"]["total_spend"] > 10000
    assert result["metrics"]["monthly_savings"] > 500
    assert "Monthly Expense Intelligence" in result["markdown"]
    assert result["node_states"]["data-expense"]["status"] == "success"
    assert result["node_states"]["verify-expense"]["status"] == "success"


def test_qwen_agents_produce_model_backed_output(project):
    store, tmp_path = project
    if not OllamaClient().status(force=True).get("ready"):
        pytest.skip("No local Ollama model is available")
    workflow = store.get_workflow("wf-expense-demo")
    result = run_workflow(store, tmp_path, workflow)
    assert result["status"] == "completed"
    planning = result["outputs"]["plan-expense"]
    assert planning["llm"]["model"].startswith("qwen2.5")
    assert planning["llm"]["fallback"] is False
    assert planning["llm"]["parsed"] == "json"
    assert len(planning["steps"]) >= 3
    assert "qwen2.5" in result["node_states"]["plan-expense"]["summary"]
    report = result["report"]
    assert report["agent_model"].startswith("qwen2.5")
    assert report["agent_commentary"]
    assert "## Agent commentary" in result["markdown"]


def test_legacy_model_defaults_migrate_to_auto(project):
    store, _ = project
    workflow = store.get_workflow("wf-expense-demo")
    workflow["nodes"][1]["config"]["model"] = "llama3.2"
    workflow["nodes"][5]["config"]["model"] = "llama3.2"
    store.save_workflow(workflow, workflow_id=workflow["id"])
    reopened = Store(store.path).get_workflow("wf-expense-demo")
    assert reopened["nodes"][1]["config"]["model"] == ""
    assert reopened["nodes"][5]["config"]["model"] == ""


def test_data_node_recovers_from_bad_dataset(project):
    store, tmp_path = project
    workflow = expense_workflow()
    workflow["id"] = "wf-retry"
    workflow["nodes"][2]["config"]["dataset"] = "missing_ledger"
    workflow["nodes"][2]["config"]["max_retries"] = 1
    result = run_workflow(store, tmp_path, workflow)
    assert result["status"] == "completed"
    assert result["node_states"]["data-expense"]["attempts"] == 2
    assert result["recovered_nodes"]


def test_expression_sandbox_rejects_imports():
    with pytest.raises(UnsafeExpression):
        safe_eval("__import__('os').system('whoami')", {})
    with pytest.raises(UnsafeExpression):
        safe_eval("open('/etc/passwd')", {})
    assert safe_eval("round(input.get('total', 0) * 0.1, 1)", {"input": {"total": 123.45}}) == 12.3


def test_memory_store_and_retrieve(project):
    store, tmp_path = project
    store.add_memory("Expense policy", "Software renewals must be approved by finance before renewal.", scope="business")
    workflow = expense_workflow()
    workflow["id"] = "wf-memory"
    result = run_workflow(store, tmp_path, workflow)
    assert result["status"] == "completed"
    memory_state = result["node_states"]["memory-expense"]
    assert memory_state["status"] == "success"
    memories = store.search_memories("software renewal finance", scope="business")
    assert memories


def test_architect_builds_valid_generic_workflow():
    workflow = architect_workflow("Reduce onboarding time for new operations hires", "Operations")
    validated = validate_workflow(workflow, require_trigger=True)
    assert len(validated["nodes"]) >= 8
    assert any(node["type"] == "error_recovery" for node in validated["nodes"])


def test_cycle_is_rejected():
    workflow = expense_workflow()
    workflow["edges"].append({"id": "cycle", "source": "output-expense", "target": "trigger-expense", "sourceHandle": "out", "targetHandle": "in"})
    with pytest.raises(ValueError):
        validate_workflow(workflow)


def test_versions_capture_and_restore(project):
    store, _ = project
    first = store.get_workflow("wf-expense-demo")
    first["name"] = "Checkpoint one"
    store.save_workflow(first, workflow_id=first["id"], checkpoint=True)
    versions = store.list_workflow_versions(first["id"])
    assert versions and versions[0]["name"] == "Checkpoint one"
    assert versions[0]["node_count"] == 8

    second = store.get_workflow(first["id"])
    second["name"] = "Checkpoint two"
    store.save_workflow(second, workflow_id=second["id"], checkpoint=True)
    versions = store.list_workflow_versions(second["id"])
    assert len(versions) >= 2
    target = next(item for item in versions if item["name"] == "Checkpoint one")

    restored = store.restore_workflow_version(second["id"], target["version"])
    assert restored is not None
    assert restored["name"] == "Checkpoint one"
    assert store.list_workflow_versions(second["id"])[0]["reason"].startswith("restore")


def test_audit_scores_healthy_workflow_and_flags_missing_output():
    healthy = audit_workflow(expense_workflow())
    assert healthy["score"] >= 85
    assert healthy["grade"] in {"A+", "A", "B+"}
    assert any(check["id"] == "output" and check["status"] == "pass" for check in healthy["checks"])

    broken = expense_workflow()
    broken["nodes"] = [node for node in broken["nodes"] if node["id"] != "output-expense"]
    broken["edges"] = [edge for edge in broken["edges"] if edge["source"] != "output-expense" and edge["target"] != "output-expense"]
    review = audit_workflow(broken)
    assert review["score"] < healthy["score"]
    assert any(check["id"] == "output" and check["status"] == "fail" for check in review["checks"])


@pytest.mark.parametrize(("expression", "chosen", "inactive"), [("True", "yes", "no"), ("False", "no", "yes")])
def test_inactive_decision_branch_never_writes_a_report(project, expression, chosen, inactive):
    store, directory = project
    def node(id, kind, config):
        return {"id": id, "type": kind, "title": id, "x": 0, "y": 0, "config": config}
    def edge(id, source, target, handle="out"):
        return {"id": id, "source": source, "target": target, "sourceHandle": handle, "targetHandle": "in"}
    graph = {
        "id": "wf-branch-isolation",
        "name": "Branch isolation",
        "nodes": [
            node("trigger", "trigger", {}),
            node("decide", "decision", {"expression": expression}),
            node("yes", "code", {"expression": "1"}),
            node("no", "code", {"expression": "2"}),
            node("yes-report", "output", {"title": "Yes", "format": "markdown", "filename": "reports/yes.md"}),
            node("no-report", "output", {"title": "No", "format": "markdown", "filename": "reports/no.md"}),
        ],
        "edges": [
            edge("start", "trigger", "decide"),
            edge("true", "decide", "yes", "true"),
            edge("false", "decide", "no", "false"),
            edge("yes-next", "yes", "yes-report"),
            edge("no-next", "no", "no-report"),
        ],
    }
    result = run_workflow(store, directory, graph)
    assert result["status"] == "completed"
    assert result["node_states"][inactive]["status"] == "skipped"
    assert result["node_states"][f"{inactive}-report"]["status"] == "skipped"
    assert (directory / "files" / "reports" / f"{chosen}.md").is_file()
    assert not (directory / "files" / "reports" / f"{inactive}.md").exists()
    run_id = store.list_runs(graph["id"], limit=1)[0]["id"]
    events = store.get_run(run_id)["events"]
    assert [e["node_id"] for e in events if e["kind"] == "node_completed"] == [
        "trigger", "decide", chosen, f"{chosen}-report"
    ]
