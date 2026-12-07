"""Exercise fixture saving and version-pinned dry replay over the local API."""

from test_api import _call, _wait_for_run, studio


def test_replay_uses_original_saved_graph_and_fixture_diffs_are_visible(studio):
    status, response = _call(
        studio, "/api/workflows", "POST", {"template_id": "expense", "name": "Replay HTTP contract"},
    )
    assert status == 201
    workflow = response["workflow"]
    target = f"/api/workflows/{workflow['id']}"
    status, response = _call(studio, f"{target}/run", "POST", {})
    assert status == 202
    original_id = response["run"]["id"]
    original = _wait_for_run(studio, original_id, {"completed", "completed_with_errors", "failed"})
    assert original["status"] == "completed"

    status, response = _call(studio, f"{target}/fixtures", "POST", {
        "name": "Captures a mismatched expected total",
        "expected": {"status": "completed", "metrics": {"transactions": 99}},
    })
    assert status == 201
    fixture_id = response["fixture"]["id"]
    status, response = _call(studio, f"{target}/fixtures")
    assert status == 200 and fixture_id in {f["id"] for f in response["fixtures"]}
    status, response = _call(studio, f"/api/fixtures/{fixture_id}/run", "POST", {})
    assert status == 201
    fixture_report = response["evaluation"]
    assert fixture_report["passed"] is False
    assert any(diff["expected"] == 99 and diff["actual"] == 25 for diff in fixture_report["diffs"])

    # Edit the live graph so it would no longer produce expense totals.
    workflow["nodes"] = [workflow["nodes"][0]]
    workflow["edges"] = []
    status, _ = _call(studio, target, "PUT", {"workflow": workflow})
    assert status == 200

    status, response = _call(studio, f"/api/runs/{original_id}/replay", "POST", {})
    assert status == 201
    replay = response["evaluation"]
    assert replay["source_run_id"] == original_id
    assert replay["metrics"]["transactions"] == 25
    assert replay["workflow_hash"] == fixture_report["workflow_hash"]
    status, response = _call(studio, f"{target}/evaluations")
    assert status == 200
    assert {replay["id"], fixture_report["id"]}.issubset({e["id"] for e in response["evaluations"]})
    assert _call(studio, "/api/runs/unknown/replay", "POST", {})[0] == 404
