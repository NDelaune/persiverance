"""Offline evaluations use pinned state and cannot touch real run outputs."""
from __future__ import annotations

import copy

import pytest

from backend.engine import WorkflowEngine
from backend.llm import OllamaClient
from backend.replay import ReplayService
from backend.store import Store


def workflow(approval=False):
    def node(key, kind, **config):
        return {'id': key, 'type': kind, 'title': key, 'config': config}

    nodes = [
        node('trigger', 'trigger'),
        node('code', 'code', expression="{'metrics': {'total': 25, 'label': 'original'}}"),
        node('memory', 'memory', operation='store', title='Replay only'),
        node('output', 'output', filename='reports/replay.md'),
    ]
    if approval:
        nodes.insert(1, node('gate', 'human_approval', timeout_seconds=3600))
    edges = [
        {'source': a['id'], 'target': b['id'], 'sourceHandle': 'approved' if a['id'] == 'gate' else 'out'}
        for a, b in zip(nodes, nodes[1:])
    ]
    return {'id': 'wf-replay', 'name': 'Replay test', 'nodes': nodes, 'edges': edges}


@pytest.fixture
def context(tmp_path):
    store = Store(tmp_path / 'live.db')
    graph = store.create_workflow(workflow())
    return store, ReplayService(store), graph


def test_fixture_follows_pinned_graph_and_asserts_metrics(context, tmp_path, monkeypatch):
    store, replay, graph = context
    monkeypatch.setattr(OllamaClient, 'status', lambda *a, **k: pytest.fail('Live Ollama client called'))
    fixture = replay.save_fixture(graph['id'], {
        'name': 'original', 'expected': {
            'status': 'completed', 'metrics': {'total': 25, 'label': 'original'}, 'nodes': {'code': 'success'},
        },
    })
    edited = copy.deepcopy(graph)
    next(node for node in edited['nodes'] if node['id'] == 'code')['config']['expression'] = "{'metrics': {'total': 99}}"
    store.update_workflow(graph['id'], edited)
    evaluation = ReplayService(Store(store.path)).run_fixture(fixture['id'])
    assert evaluation['passed']
    assert evaluation['metrics']['total'] == 25
    assert evaluation['workflow_hash'] == fixture['workflow_hash']
    assert replay.list_fixtures(graph['id']) == [fixture]
    assert replay.list_evaluations(graph['id']) == [evaluation]
    assert not store.list_runs()
    assert not store.list_memories()
    assert not (tmp_path / 'files').exists()


def test_original_run_uses_snapshot_after_later_workflow_edit(context, tmp_path):
    store, replay, graph = context
    run = store.create_run(graph['id'], graph['name'], 'pinned objective', workflow=graph)
    result = WorkflowEngine(store, OllamaClient(), tmp_path).execute(run['id'], graph, 'pinned objective')
    assert result['metrics']['total'] == 25
    current = copy.deepcopy(graph)
    next(node for node in current['nodes'] if node['id'] == 'code')['config']['expression'] = "{'metrics': {'total': 99}}"
    store.update_workflow(graph['id'], current)
    marker = tmp_path / 'files' / 'reports' / 'replay.md'
    marker.write_text('live contents must not change')
    before = store.get_run(run['id'])
    evaluation = replay.replay_run(run['id'])
    assert evaluation['passed']
    assert evaluation['source_run_id'] == run['id']
    assert evaluation['metrics']['total'] == 25
    assert marker.read_text() == 'live contents must not change'
    assert len(store.list_memories()) == 1
    assert store.get_run(run['id']) == before


def test_report_mismatches_and_missing_metrics(context):
    _, replay, graph = context
    fixture = replay.save_fixture(graph['id'], {'name': 'bad baseline', 'expected': {
        'nodes': {'code': 'failed'}, 'metrics': {'total': '25', 'missing': None},
    }})
    evaluation = replay.run_fixture(fixture['id'])
    assert not evaluation['passed']
    assert evaluation['diffs'] == [
        {'field': 'metrics.missing', 'actual': None, 'expected': None, 'missing': True},
        {'field': 'metrics.total', 'actual': 25, 'expected': '25'},
        {'field': 'nodes.code', 'actual': 'success', 'expected': 'failed'},
    ]


def test_manual_approval_is_simulated_and_defaults_to_rejected(context):
    store, replay, _ = context
    graph = store.create_workflow(workflow(approval=True))
    approved = replay.save_fixture(graph['id'], {'name': 'approve', 'approvals': {'gate': 'approved'}})
    rejected = replay.save_fixture(graph['id'], {'name': 'reject', 'expected': {
        'status': 'failed', 'nodes': {'gate': 'warning', 'output': 'skipped'},
    }})
    assert replay.run_fixture(approved['id'])['passed']
    assert replay.run_fixture(rejected['id'])['passed']
    assert not store.list_runs()


def test_active_and_legacy_runs_are_not_replayed(context):
    store, replay, graph = context
    queued = store.create_run(graph['id'], graph['name'], '', workflow=graph)
    with pytest.raises(ValueError, match='finishes'):
        replay.replay_run(queued['id'])
    legacy = store.create_run(graph['id'], graph['name'], '')
    store.update_run(legacy['id'], status='completed')
    with pytest.raises(KeyError, match='no pinned workflow snapshot'):
        replay.replay_run(legacy['id'])


def test_malformed_assertions_are_rejected(context):
    _, replay, graph = context
    with pytest.raises(ValueError, match='Expected metric values'):
        replay.save_fixture(graph['id'], {'name': 'NaN', 'expected': {'metrics': {'total': float('nan')}}})
    with pytest.raises(ValueError, match='Expected node IDs'):
        replay.save_fixture(graph['id'], {'name': 'missing', 'expected': {'nodes': {'missing': 'success'}}})


def test_local_model_node_stays_offline_even_when_enabled(context, monkeypatch):
    store, replay, _ = context
    def live_call(*args, **kwargs):
        pytest.fail('Offline replay tried to use a live Ollama client')
    monkeypatch.setattr(OllamaClient, 'status', live_call)
    monkeypatch.setattr(OllamaClient, 'generate', live_call)
    graph = workflow()
    graph['nodes'][1].update(type='ai_model', config={'use_local_ai': True})
    graph = store.create_workflow(graph)
    fixture = replay.save_fixture(graph['id'], {'name': 'model disabled offline'})
    evaluation = replay.run_fixture(fixture['id'])
    assert evaluation['passed']
    assert evaluation['node_states']['code'] == 'success'
