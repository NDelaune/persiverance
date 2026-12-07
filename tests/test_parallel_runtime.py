"""Exercise ready-node fan-out and deterministic fan-in in the real engine."""

from threading import Barrier
from time import monotonic_ns

from backend.engine import WorkflowEngine
from backend.llm import OllamaClient
from backend.store import Store


def make_graph(parallel):
    nodes = []
    def add(node_id, kind, config):
        nodes.append({"id": node_id, "type": kind, "title": node_id, "x": 0, "y": 0, "config": config})
    add("start", "trigger", {})
    add("trend", "testing", {"parallel": parallel, "expression": "True"})
    add("policy", "testing", {"parallel": parallel, "expression": "True"})
    add("verify", "testing", {"expression": "input.get('parallel_checks', {}).get('trend', {}).get('passed') and input.get('parallel_checks', {}).get('policy', {}).get('passed')"})
    add("report", "output", {"title": "Verified", "format": "markdown", "filename": "reports/verified.md"})
    edges = []
    for source, target, handle in (
        ("start", "trend", "out"), ("start", "policy", "out"),
        ("trend", "verify", "pass"), ("policy", "verify", "pass"),
        ("verify", "report", "pass"),
    ):
        edges.append({"id": f"{source}-{target}", "source": source, "target": target, "sourceHandle": handle, "targetHandle": "in"})
    return {"id": "wf-parallel-check", "name": "Parallel testing", "nodes": nodes, "edges": edges}


def test_two_opted_in_pure_checks_overlap_before_verification(tmp_path, monkeypatch):
    store = Store(tmp_path / "runs.db")
    engine = WorkflowEngine(store, OllamaClient(base_url="http://127.0.0.1:1"), tmp_path)
    run = store.create_run("wf-parallel-check", "Parallel testing", "")
    barrier = Barrier(2, timeout=3)
    original = engine._node_testing
    times = {}
    def instrument(node, payload):
        if node["id"] not in {"trend", "policy"}:
            return original(node, payload)
        start = monotonic_ns()
        barrier.wait()
        result = original(node, payload)
        times[node["id"]] = (start, monotonic_ns())
        return result
    monkeypatch.setattr(engine, "_node_testing", instrument)
    result = engine.execute(run["id"], make_graph(True))
    assert result["status"] == "completed"
    assert times.keys() == {"trend", "policy"}
    assert max(t[0] for t in times.values()) < min(t[1] for t in times.values())
    assert result["outputs"]["verify"]["passed"] is True
    assert (tmp_path / "files" / "reports" / "verified.md").exists()
    events = store.get_run(run["id"])["events"]
    assert [e["node_id"] for e in events if e["kind"] == "node_completed"] == [
        "start", "trend", "policy", "verify", "report",
    ]


def test_catalog_sample_runs_parallel_checks_before_final_output(tmp_path):
    from backend.templates import instantiate

    workflow = instantiate("parallel-expense")
    store = Store(tmp_path / "sample.db")
    run = store.create_run(workflow["id"], workflow["name"], "")
    result = WorkflowEngine(store, OllamaClient(base_url="http://127.0.0.1:1"), tmp_path).execute(run["id"], workflow)
    assert result["status"] == "completed"
    assert result["outputs"]["parallel-verify"]["passed"] is True
    assert result["outputs"]["parallel-report"]["markdown"].startswith("# Parallel expense checks")
    assert any(e["kind"] == "parallel_checks" for e in store.get_run(run["id"])["events"])
    assert not list(tmp_path.rglob("*.md"))


def test_serial_and_parallel_produce_same_order_and_verification(tmp_path):
    store = Store(tmp_path / "comparison.db")
    expected = ["start", "trend", "policy", "verify", "report"]
    for enabled in (False, True):
        graph = make_graph(enabled)
        run = store.create_run(graph["id"], graph["name"], "")
        result = WorkflowEngine(store, OllamaClient(base_url="http://127.0.0.1:1"), tmp_path).execute(run["id"], graph)
        assert result["status"] == "completed" and result["outputs"]["verify"]["passed"] is True
        events = store.get_run(run["id"])["events"]
        assert [e["node_id"] for e in events if e["kind"] == "node_completed"] == expected
        assert any(e["kind"] == "parallel_checks" for e in events) is enabled


def test_single_failed_parallel_check_never_reaches_report(tmp_path):
    store = Store(tmp_path / "gated.db")
    graph = make_graph(True)
    next(n for n in graph["nodes"] if n["id"] == "policy")["config"]["expression"] = "False"
    run = store.create_run(graph["id"], graph["name"], "")
    result = WorkflowEngine(store, OllamaClient(base_url="http://127.0.0.1:1"), tmp_path).execute(run["id"], graph)
    assert result["status"] == "failed"
    assert result["node_states"]["policy"]["status"] == "warning"
    assert result["outputs"]["verify"]["passed"] is False
    assert result["node_states"]["report"]["status"] == "skipped"
    assert not (tmp_path / "files" / "reports" / "verified.md").exists()
