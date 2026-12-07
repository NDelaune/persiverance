"""HTTP contract tests for the Perseverance local API."""
from __future__ import annotations

import json
import shutil
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest

from backend.security import validate_workflow
from backend.server import create_server
from backend.templates import expense_workflow

ROOT = Path(__file__).resolve().parents[1]


def _call(base: str, path: str, method: str = "GET", body: dict | None = None, timeout: float = 15.0):
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read().decode("utf-8")
            return response.status, json.loads(payload) if payload else {}
    except urllib.error.HTTPError as exc:
        payload = exc.read().decode("utf-8")
        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError:
            parsed = {"error": payload}
        return exc.code, parsed


def _wait_for_run(base: str, run_id: str, statuses: set[str], timeout: float = 25.0) -> dict:
    deadline = time.time() + timeout
    latest: dict = {}
    while time.time() < deadline:
        status, payload = _call(base, f"/api/runs/{run_id}")
        assert status == 200, payload
        latest = payload["run"]
        if latest["status"] in statuses:
            return latest
        time.sleep(0.12)
    raise AssertionError(f"Run {run_id} did not reach {statuses}; last status was {latest.get('status')}")


@pytest.fixture(scope="module")
def studio():
    data_dir = ROOT / "tests" / "_api" / uuid.uuid4().hex
    data_dir.mkdir(parents=True, exist_ok=True)
    httpd = create_server("127.0.0.1", 0, ROOT, data_dir)
    httpd.RequestHandlerClass.log_message = lambda *args, **kwargs: None
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    host, port = httpd.server_address[:2]
    base = f"http://{host}:{port}"
    try:
        yield base
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
        shutil.rmtree(data_dir, ignore_errors=True)


def test_health_and_catalog(studio):
    status, health = _call(studio, "/api/health")
    assert status == 200
    assert health["ok"] is True
    assert health["version"]
    assert health["stats"]["workflows"] >= 4
    status, catalog = _call(studio, "/api/catalog")
    assert status == 200
    types = {item["type"] for item in catalog["nodeTypes"]}
    for expected in {
        "trigger", "ai_model", "ai_agent", "memory", "decision", "code", "file",
        "research", "loop", "testing", "error_recovery", "human_approval", "analytics", "output", "data",
    }:
        assert expected in types, f"catalog is missing {expected}"


def test_workflow_crud_and_templates(studio):
    status, payload = _call(studio, "/api/templates")
    assert status == 200
    assert {item["id"] for item in payload["templates"]} >= {"expense", "invoice", "customer", "blank"}
    status, created = _call(studio, "/api/workflows", "POST", {"template_id": "blank", "name": "API contract draft"})
    assert status == 201
    workflow = created["workflow"]
    assert workflow["name"] == "API contract draft"
    assert len(workflow["nodes"]) == 1
    workflow["name"] = "API contract edited"
    status, updated = _call(studio, f"/api/workflows/{workflow['id']}", "PUT", {"workflow": workflow})
    assert status == 200
    assert updated["workflow"]["name"] == "API contract edited"
    status, duplicated = _call(studio, f"/api/workflows/{workflow['id']}/duplicate", "POST", {})
    assert status == 201
    copy = duplicated["workflow"]
    assert copy["id"] != workflow["id"]
    assert "copy" in copy["name"]
    assert _call(studio, f"/api/workflows/{workflow['id']}", "DELETE")[0] == 200
    assert _call(studio, f"/api/workflows/{copy['id']}", "DELETE")[0] == 200
    assert _call(studio, f"/api/workflows/{workflow['id']}")[0] == 404


def test_import_versions_audit_and_restore(studio):
    source = expense_workflow()
    source["name"] = "Imported expense contract"
    status, payload = _call(studio, "/api/workflows/import", "POST", {"workflow": source})
    assert status == 201, payload
    workflow = payload["workflow"]
    assert workflow["id"] != source["id"]
    assert workflow["name"] == "Imported expense contract"

    status, review = _call(studio, f"/api/workflows/{workflow['id']}/audit")
    assert status == 200
    assert review["audit"]["score"] >= 70
    assert any(check["id"] == "trigger" and check["status"] == "pass" for check in review["audit"]["checks"])

    status, checkpoint = _call(studio, f"/api/workflows/{workflow['id']}/checkpoint", "POST", {})
    assert status == 201
    assert checkpoint["versions"] and checkpoint["versions"][0]["name"] == "Imported expense contract"

    workflow["name"] = "Imported expense edited"
    status, updated = _call(
        studio,
        f"/api/workflows/{workflow['id']}",
        "PUT",
        {"workflow": workflow, "checkpoint": True, "reason": "api test"},
    )
    assert status == 200
    assert updated["workflow"]["name"] == "Imported expense edited"

    status, versions = _call(studio, f"/api/workflows/{workflow['id']}/versions")
    assert status == 200
    assert len(versions["versions"]) >= 2
    target = next(item for item in versions["versions"] if item["name"] == "Imported expense contract")

    status, restored = _call(
        studio,
        f"/api/workflows/{workflow['id']}/versions/{target['version']}/restore",
        "POST",
        {},
    )
    assert status == 200
    assert restored["workflow"]["name"] == "Imported expense contract"
    assert restored["restored_version"] == target["version"]


def test_expense_workflow_runs_end_to_end(studio):
    _, created = _call(studio, "/api/workflows", "POST", {"template_id": "expense", "name": "API expense run"})
    workflow = created["workflow"]
    status, started = _call(studio, f"/api/workflows/{workflow['id']}/run", "POST", {})
    assert status == 202
    run = _wait_for_run(studio, started["run"]["id"], {"completed", "completed_with_errors", "failed"})
    assert run["status"] == "completed", run.get("result", {}).get("error")
    result = run["result"]
    assert "January 2025" in result["title"]
    assert result["metrics"].get("transactions") == 25
    assert result["metrics"].get("monthly_savings", 0) > 500
    assert "Monthly Expense Intelligence" in result["markdown"]
    assert run["events"] and run["events"][0]["kind"] == "run_started"
    for state in run["node_states"].values():
        assert not any(key.startswith("_") for key in state)
    status, memories = _call(studio, "/api/memories?limit=10")
    assert status == 200
    assert isinstance(memories["memories"], list)
    status, scoped = _call(studio, "/api/memories?scope=business&limit=10")
    assert status == 200
    assert all(item["scope"] == "business" for item in scoped["memories"])


def test_human_approval_pauses_and_resumes(studio):
    nodes = [
        {"id": "t", "type": "trigger", "title": "Approval test", "x": 0, "y": 0, "config": {"objective": "Approve the draft expense action plan."}},
        {"id": "a", "type": "human_approval", "title": "Controller review", "x": 320, "y": 0, "config": {"prompt": "Approve the $2,400 supplier consolidation?", "approver_role": "Finance controller"}},
        {"id": "o", "type": "output", "title": "Decision record", "x": 640, "y": 0, "config": {"title": "Approval decision", "format": "markdown", "filename": "reports/approval.md"}},
    ]
    edges = [
        {"id": "e1", "source": "t", "target": "a", "sourceHandle": "out", "targetHandle": "in"},
        {"id": "e2", "source": "a", "target": "o", "sourceHandle": "approved", "targetHandle": "in"},
        {"id": "e3", "source": "a", "target": "o", "sourceHandle": "rejected", "targetHandle": "in"},
    ]
    workflow = validate_workflow({"name": "Approval contract", "nodes": nodes, "edges": edges}, require_trigger=True)
    status, created = _call(studio, "/api/workflows", "POST", {"template_id": "blank", "name": "Approval flow"})
    assert status == 201
    target = created["workflow"]
    workflow["id"] = target["id"]
    status, _ = _call(studio, f"/api/workflows/{target['id']}", "PUT", {"workflow": workflow})
    assert status == 200
    status, started = _call(studio, f"/api/workflows/{target['id']}/run", "POST", {})
    assert status == 202
    run_id = started["run"]["id"]
    paused = _wait_for_run(studio, run_id, {"waiting_approval", "failed"}, timeout=15)
    assert paused["status"] == "waiting_approval", paused
    approvals = _call(studio, "/api/approvals?status=pending")[1]["approvals"]
    pending = [item for item in approvals if item["run_id"] == run_id]
    assert len(pending) == 1
    status, decided = _call(studio, f"/api/approvals/{pending[0]['id']}/decide", "POST", {"decision": "approved", "note": "Reviewed and approved by test controller."})
    assert status == 200
    assert decided["approval"]["status"] == "approved"
    resumed = _wait_for_run(studio, run_id, {"completed", "completed_with_errors", "failed"})
    assert resumed["status"] in {"completed", "completed_with_errors"}
    kinds = [event["kind"] for event in resumed["events"]]
    assert "approval_required" in kinds
    assert "approval_resolved" in kinds


def test_architect_builds_valid_graph(studio):
    objective = "Reduce customer churn by identifying at-risk accounts and drafting save plays."
    status, payload = _call(studio, "/api/architect", "POST", {"objective": objective, "industry": "SaaS & technology", "name": "Churn architect"})
    assert status == 201
    workflow = payload["workflow"]
    assert workflow["name"] == "Churn architect"
    assert len(workflow["nodes"]) >= 7
    normalized = validate_workflow(workflow, require_trigger=True)
    types = {node["type"] for node in normalized["nodes"]}
    assert {"trigger", "ai_agent", "research", "analytics", "decision", "memory", "output"} <= types
    assert payload["explanation"]


def test_expense_import_sample_and_comparison(studio):
    status, sample = _call(studio, "/api/expenses/sample")
    assert status == 200
    status, response = _call(studio, "/api/expenses/review", "POST", sample)
    assert status == 200 and response["status"] == "ready"
    assert response["current"]["report"]["unique_records"] == 5
    assert response["current"]["report"]["duplicate_rows"] == 2
    assert response["current"]["report"]["grand_total"] == "90.75"
    comparison = response["comparison"]
    assert (comparison["previous_total"], comparison["delta"]) == ("89.00", "1.75")
    assert comparison["categories"][0]["category"] == "Software"
    assert "90.75" in comparison["openclaw_prompt"]


def test_expense_import_requires_all_period_conflicts_to_be_reviewed(studio):
    payload = {
        "current_csv": "id,category,amount\nE01,Travel,3.25\nE01,Travel,8.00\nE02,Office,1.50\n",
        "previous_csv": "id,category,amount\nP1,Travel,2.00\nP1,Office,2.00\n",
    }
    status, result = _call(studio, "/api/expenses/review", "POST", payload)
    assert status == 200 and result["status"] == "needs_review"
    assert result["current"]["report"] is None
    assert result["previous"]["report"] is None
    assert result["comparison"] is None
    assert result["current"]["conflicts"] == [{
        "id": "E01",
        "options": [
            {"line": 2, "category": "Travel", "amount": "3.25"},
            {"line": 3, "category": "Travel", "amount": "8.00"},
        ],
    }]
    payload["choices"] = {"current": {"E01": 3}}
    status, result = _call(studio, "/api/expenses/review", "POST", payload)
    assert status == 200 and result["status"] == "needs_review"
    assert result["current"]["report"] is None and result["comparison"] is None
    payload["choices"]["previous"] = {"P1": 3}
    status, result = _call(studio, "/api/expenses/review", "POST", payload)
    assert status == 200 and result["status"] == "ready"
    assert result["current"]["report"]["grand_total"] == "9.50"
    assert result["previous"]["report"]["category_totals"] == {"Office": "2.00"}
    assert result["comparison"]["delta"] == "7.50"
    payload["choices"]["current"]["E01"] = 4
    assert _call(studio, "/api/expenses/review", "POST", payload)[0] == 400


def test_expense_import_checks_types_and_size_without_requiring_previous(studio):
    valid = "id,category,amount\nA,Office,2.50\n"
    status, one_period = _call(studio, "/api/expenses/review", "POST", {"current_csv": valid})
    assert status == 200
    assert one_period["previous"] is None and one_period["comparison"] is None
    assert one_period["current"]["report"]["grand_total"] == "2.50"
    for body in (
        {"current_csv": 123},
        {"current_csv": valid, "previous_csv": ""},
        {"current_csv": valid, "choices": {"current": []}},
        {"current_csv": valid, "choices": {"unexpected": {}}},
        {"current_csv": valid, "choices": {"previous": {"A": 2}}},
    ):
        assert _call(studio, "/api/expenses/review", "POST", body)[0] == 400
    assert _call(studio, "/api/expenses/review", "POST", {"current_csv": "x" * (256 * 1024 + 1)})[0] == 413
