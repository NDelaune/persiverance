"""Restart, competing decisions and crash-edge coverage for durable approvals."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from backend.security import validate_workflow
from backend.store import Store

ROOT = Path(__file__).resolve().parents[1]
SERVER = """
import sys
from pathlib import Path
from backend.server import create_server
srv = create_server(host="127.0.0.1", port=0, data_dir=Path(sys.argv[1]))
print(srv.server_port, flush=True)
srv.serve_forever()
"""


@contextmanager
def server_process(data_dir):
    with subprocess.Popen(
        [sys.executable, '-u', '-c', SERVER, str(data_dir)],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as proc:
        try:
            port = proc.stdout.readline().strip()
            assert port.isdigit(), proc.stderr.read()
            yield f'http://127.0.0.1:{port}'
        finally:
            proc.kill()
            proc.wait(timeout=10)


def call(base, path, method='GET', body=None):
    request = Request(base + path, method=method,
                      data=None if body is None else json.dumps(body).encode(),
                      headers={'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=3) as response:
            return response.status, json.load(response)
    except HTTPError as response:
        return response.code, json.load(response)


def wait_for(base, run_id, *statuses):
    end = time.monotonic() + 10
    run = None
    while time.monotonic() < end:
        code, payload = call(base, f'/api/runs/{run_id}')
        assert code == 200, payload
        run = payload['run']
        if run['status'] in statuses:
            return run
        time.sleep(0.03)
    raise AssertionError(f'Run did not reach {statuses!r}: {run!r}')


def graph():
    rows = [
        ('trigger', 'trigger', {'objective': 'Original objective'}),
        ('before', 'file', {'operation': 'append', 'path': 'before.txt', 'content_template': 'before'}),
        ('approve', 'human_approval', {'prompt': 'Approve the fixture?', 'timeout_seconds': 60}),
        ('after', 'file', {'operation': 'append', 'path': 'after.txt', 'content_template': 'original'}),
        ('output', 'output', {}),
    ]
    edge_rows = [
        ('trigger', 'before', 'out'), ('before', 'approve', 'out'),
        ('approve', 'after', 'approved'), ('after', 'output', 'out'),
    ]
    return validate_workflow({
        'id': 'durable-fixture', 'name': 'Durable fixture',
        'nodes': [{'id': node_id, 'type': node_type, 'config': config} for node_id, node_type, config in rows],
        'edges': [{'id': f'e{i}', 'source': source, 'target': target,
                   'sourceHandle': handle, 'targetHandle': 'in'}
                  for i, (source, target, handle) in enumerate(edge_rows)],
    }, require_trigger=True)


def test_hard_restart_resumes_same_approval_once_with_original_graph(tmp_path):
    workflow = graph()
    store = Store(tmp_path / 'perseverance.db')
    store.save_workflow(workflow, workflow_id=workflow['id'])
    with server_process(tmp_path) as base:
        status, response = call(base, f"/api/workflows/{workflow['id']}/run", 'POST', {})
        assert status == 202, response
        run_id = response['run']['id']
        wait_for(base, run_id, 'waiting_approval')
        approval = store.pending_approval(run_id)
        assert approval is not None
        assert store.get_run_snapshot(run_id)['objective'] == 'Original objective'
        assert (tmp_path / 'files' / 'before.txt').read_text() == 'before\n'
        assert not (tmp_path / 'files' / 'after.txt').exists()

    workflow['nodes'][3]['config']['content_template'] = 'modified'
    store.save_workflow(workflow, workflow_id=workflow['id'])
    with server_process(tmp_path) as base:
        wait_for(base, run_id, 'waiting_approval')
        assert store.pending_approval(run_id)['id'] == approval['id']
        endpoint = f"/api/approvals/{approval['id']}/decide"
        with ThreadPoolExecutor(max_workers=2) as callers:
            calls = list(callers.map(lambda _: call(base, endpoint, 'POST', {'decision': 'approved'}), range(2)))
        assert sorted(status for status, _ in calls) == [200, 409]
        run = wait_for(base, run_id, 'completed', 'failed')
        assert run['status'] == 'completed', run
        assert run['id'] == run_id

    assert (tmp_path / 'files' / 'before.txt').read_text() == 'before\n'
    assert (tmp_path / 'files' / 'after.txt').read_text() == 'original\n'
    persisted = store.get_run(run_id)
    kinds = [event['kind'] for event in persisted['events']]
    assert kinds.count('approval_required') == kinds.count('approval_resolved') == 1
    assert kinds.count('run_started') == kinds.count('run_completed') == 1
    assert store.get_approval(approval['id'])['status'] == 'approved'
    with store.connect() as connection:
        assert connection.execute('SELECT COUNT(*) FROM approvals WHERE run_id = ?', (run_id,)).fetchone()[0] == 1


def test_started_resume_fails_closed_on_restart(tmp_path):
    workflow = graph()
    store = Store(tmp_path / 'perseverance.db')
    run_id = store.create_run(workflow['id'], workflow['name'], '', workflow=workflow)['id']
    store.park_approval(run_id, 'approve', 'Approve?', time.time() + 60, {}, {})
    approval = store.pending_approval(run_id)
    assert store.record_approval_decision(approval['id'], 'approved', '', time.time())
    # Simulate process death after the claim commits, before its worker completes.
    assert store.claim_approval(run_id, time.time())
    with server_process(tmp_path) as base:
        run = wait_for(base, run_id, 'failed')
        assert 'interrupted' in run['error']
    assert store.claim_approval(run_id, time.time()) is None
    assert store.get_approval(approval['id'])['status'] == 'approved'


def test_expiration_does_not_accept_a_late_approval(tmp_path):
    workflow = graph()
    store = Store(tmp_path / 'perseverance.db')
    run_id = store.create_run(workflow['id'], workflow['name'], '', workflow=workflow)['id']
    store.park_approval(run_id, 'approve', 'Approve?', 5, {}, {})
    approval = store.pending_approval(run_id)
    assert store.record_approval_decision(approval['id'], 'approved', '', 6) is None
    _, expired = store.claim_approval(run_id, 6)
    assert expired['timed_out']
    assert expired['decision'] == 'rejected'
    assert store.claim_approval(run_id, 6) is None


def test_waiting_approval_can_be_cancelled_after_restart(tmp_path):
    workflow = graph()
    store = Store(tmp_path / 'perseverance.db')
    store.save_workflow(workflow, workflow_id=workflow['id'])
    with server_process(tmp_path) as base:
        status, response = call(base, f"/api/workflows/{workflow['id']}/run", 'POST', {})
        assert status == 202, response
        run_id = response['run']['id']
        wait_for(base, run_id, 'waiting_approval')
        approval = store.pending_approval(run_id)
    with server_process(tmp_path) as base:
        assert call(base, f'/api/runs/{run_id}/cancel', 'POST', {})[0] == 200
        wait_for(base, run_id, 'cancelled')
        assert call(base, f"/api/approvals/{approval['id']}/decide", 'POST', {'decision': 'approved'})[0] == 409
    assert store.get_approval(approval['id'])['status'] == 'cancelled'
    assert not (tmp_path / 'files' / 'after.txt').exists()


def test_one_studio_per_folder_without_locking_unrelated_folders(tmp_path):
    first = tmp_path / 'one'
    other = tmp_path / 'two'
    with server_process(first):
        refused = subprocess.run(
            [sys.executable, '-u', '-c', SERVER, str(first)],
            cwd=ROOT, capture_output=True, text=True, timeout=5,
        )
        assert refused.returncode != 0
        assert 'Another studio is already using this data folder' in refused.stderr
        with server_process(other) as base:
            assert call(base, '/api/workflows')[0] == 200
    assert (first / '.perseverance.lock').is_file()
    with server_process(first) as base:
        assert call(base, '/api/workflows')[0] == 200


def test_server_close_keeps_lock_until_live_workers_exit(tmp_path, monkeypatch):
    from threading import Event

    import pytest

    from backend.engine import WorkflowEngine
    from backend.server import create_server

    started, release = Event(), Event()

    def blocked_execute(*args, **kwargs):
        started.set()
        assert release.wait(timeout=10)

    monkeypatch.setattr(WorkflowEngine, 'execute', blocked_execute)
    srv = create_server(port=0, data_dir=tmp_path)
    try:
        srv.app.runs.start(graph())
        assert started.wait(timeout=2)
        srv.server_close()
        with pytest.raises(OSError, match='Another studio is already using'):
            create_server(port=0, data_dir=tmp_path)
    finally:
        release.set()
        srv.server_close()

    end = time.monotonic() + 5
    while time.monotonic() < end:
        try:
            restarted = create_server(port=0, data_dir=tmp_path)
        except OSError:
            time.sleep(0.02)
        else:
            restarted.server_close()
            return
    raise AssertionError('Lock was not released after the worker exited')
